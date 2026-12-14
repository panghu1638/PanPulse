# -*- coding: utf-8 -*-
"""选股跟踪单源实证法庭回归与外部证伪测试（2026-12-09）。"""
from __future__ import annotations

import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
SCRIPTS = ROOT / "scripts"
for p in (str(BACKEND), str(SCRIPTS)):
    if p not in sys.path:
        sys.path.insert(0, p)

import db  # noqa: E402
import edge_audit  # noqa: E402
import main as app_main  # noqa: E402
import screener_court as sc  # noqa: E402
import verify_screener_court as vsc  # noqa: E402


class ScreenerCourtVerificationTest(unittest.TestCase):
    def test_null_placebo_permutation_fpr_controlled(self):
        """零假设置换证伪测试：纯零均值随机收益不应被误判为强证有Edge。"""
        res = vsc.verify_null_placebo(trials=200, n_strategies=10, seed=20261209)
        self.assertTrue(res["passed"], f"假阳性率失控: {res}")
        self.assertLessEqual(res["strong_fpr"], 0.03)

    def test_synthetic_ground_truth_analytical_match(self):
        """合成行情解析解：除权不变 MFE/MAE、跌停锁死、一字剔除、t0_close 等权基准、少日硬锁。"""
        res = vsc.verify_synthetic_ground_truth()
        self.assertTrue(res["passed"], f"解析解对账失败: {res['details']}")

    def test_differential_sql_reconciliation_on_synthetic_and_live(self):
        """双引擎独立 SQL 差分对账：纯 SQL 聚合与 Python 法庭内核逐位一致。"""
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "diff.db"
            vsc.build_synthetic_ground_truth_db(db_path)
            res = vsc.verify_differential_sql(str(db_path))
            self.assertTrue(res["passed"], f"差分对账不一致: {res['mismatches']}")

        live_db = ROOT / "backend" / "reviews.db"
        if live_db.exists():
            with sqlite3.connect(f"file:{live_db}?mode=ro", uri=True) as live_conn:
                has_tables = (
                    live_conn.execute(
                        "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name IN ('screeners', 'screener_picks')"
                    ).fetchone()[0]
                    == 2
                )
            if has_tables:
                res_live = vsc.verify_differential_sql(str(live_db))
                self.assertTrue(res_live["passed"], f"线上只读库差分不一致: {res_live['mismatches']}")

    def test_edge_audit_single_source_compatibility(self):
        """scripts/edge_audit.py 与 screener_court 严格共用单源常量与统计函数。"""
        self.assertIs(edge_audit.stats, sc.compute_pair_stats)
        self.assertIs(edge_audit.verdict, sc.audit_verdict)
        self.assertEqual(edge_audit.MIN_N, sc.MIN_N)
        self.assertEqual(edge_audit.MIN_DAYS, sc.MIN_DAYS)

        # 60 笔但只有 3 个交易日 -> 仍必须判 "样本不足"
        clustered = [(f"2026-11-0{d}", 5.0) for d in (2, 3, 4) for _ in range(20)]
        st = edge_audit.stats(clustered, 0.2, 1)
        self.assertEqual(edge_audit.verdict(st), "样本不足")

    def test_survivorship_n_trials_includes_archived_and_snapshot_integrity(self):
        """幸存者偏差：已退役器必须计入 total_trials；不可变快照 SHA-256 必须可验真。"""
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "court_snap.db"
            vsc.build_synthetic_ground_truth_db(db_path)
            conn = sqlite3.connect(str(db_path))
            conn.row_factory = sqlite3.Row
            # 增加一个已退役器（archived=1）且有 live 已结算样本
            conn.execute(
                "INSERT INTO screeners (id, name, hold_days, target_pct, benchmark, archived) VALUES (99, '已退役旧器', 2, 5.0, '000300.SH', 1)"
            )
            conn.execute("INSERT INTO scan_batches VALUES (99, '2026-10-01', 'v0', 'live', '')")
            conn.execute(
                """INSERT INTO screener_picks
                   (screener_id, pick_date, entry_trade_date, symbol, name, entry_close,
                    day_returns, end_return_pct, next_day_return_pct, settled, unbuyable, note)
                   VALUES (99, '2026-10-01', '2026-10-01', '000005', '退役样本', 10.0,
                           '[-2.0, -3.0]', -3.0, -2.0, 1, 0, '')"""
            )
            conn.commit()

            court = sc.evaluate_court(conn, include_archived=False, boot=500)
            # 2 个现役器 + 1 个已退役有样本器 => total_trials 必须为 3
            self.assertEqual(court["trial_space"]["active_count"], 2)
            self.assertEqual(court["trial_space"]["archived_with_live_trials"], 1)
            self.assertEqual(court["trial_space"]["total_trials"], 3)

            snap = sc.record_court_snapshot(conn, cost=0.2, snapshot_date="2026-12-09", boot=500)
            self.assertEqual(snap["total_trials"], 3)
            self.assertEqual(len(snap["sha256_digest"]), 64)

            snaps = sc.list_court_snapshots(conn, limit=5)
            self.assertEqual(len(snaps), 1)
            self.assertEqual(snaps[0]["sha256_digest"], snap["sha256_digest"])
            conn.close()

    def test_court_api_endpoints_readonly_and_detail(self):
        """API 端点测试：GET /court、GET /{id}/court-detail、GET /court/snapshots 只读零副作用。"""
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "api_court.db"
            vsc.build_synthetic_ground_truth_db(db_path)
            sc.clear_court_cache()
            with patch.object(db, "DB_PATH", str(db_path)):
                client = TestClient(app_main.app)
                r1 = client.get("/api/screeners/court")
                self.assertEqual(r1.status_code, 200)
                body = r1.json()
                self.assertEqual(body["contract_version"], sc.CONTRACT_VERSION)
                self.assertEqual(len(body["items"]), 2)

                r2 = client.get("/api/screeners/1/court-detail")
                self.assertEqual(r2.status_code, 200)
                detail = r2.json()
                self.assertEqual(detail["item"]["screener_id"], 1)
                self.assertEqual(len(detail["cost_sensitivity"]), 3)

                r404 = client.get("/api/screeners/9999/court-detail")
                self.assertEqual(r404.status_code, 404)

                r_snaps = client.get("/api/screeners/court/snapshots")
                self.assertEqual(r_snaps.status_code, 200)
                self.assertEqual(r_snaps.json()["items"], [])


if __name__ == "__main__":
    unittest.main()
