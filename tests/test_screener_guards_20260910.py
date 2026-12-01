# -*- coding: utf-8 -*-
"""2026-09-10 外部审查复核修复的行为测试。

覆盖当日落地的新守卫：
- require_verdict_date：判词日期不符抛错（#12/#20 姿态闸钳日防线）；
- ensure_screener 归档守卫：归档器不被夜间 ensure 复活/改参；
- universe_symbols/board_full_members：成分拉取失败按缺数抛错，不再吞成残缺票池；
- trend_confirm._bulk_daily_panel：日历窗口不足抛错（长假后薄面板不再静默零票）；
- oversold scan：东财涨停池空=数据缺失抛错，不再静默清空当日；
- pick_thesis：按名解析属主 + #13 除权基准漂移守卫。
"""
import sqlite3
import unittest
from contextlib import closing
from unittest import mock

import pandas as pd

import db
import pick_thesis
import screener_base
from screener_base import ScanDataUnavailable


class RequireVerdictDateTest(unittest.TestCase):
    def test_matching_date_passes(self):
        screener_base.require_verdict_date("2026-09-10", {"trade_date": "2026-09-10"})

    def test_mismatched_date_raises(self):
        with self.assertRaises(ScanDataUnavailable):
            screener_base.require_verdict_date(
                "2026-09-10", {"trade_date": "2026-09-09"},
            )

    def test_missing_date_raises(self):
        with self.assertRaises(ScanDataUnavailable):
            screener_base.require_verdict_date("2026-09-10", {"posture_class": "attack"})


class EnsureScreenerArchiveGuardTest(unittest.TestCase):
    """归档守卫：archived=1 的器 ensure 只返回 id，不复活不改参。"""

    def setUp(self):
        import tempfile
        from pathlib import Path

        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self._orig_path = db.DB_PATH
        db.DB_PATH = str(Path(self._tmp.name) / "reviews.db")
        self.addCleanup(setattr, db, "DB_PATH", self._orig_path)
        db.init_db()

    def test_archived_row_frozen_but_id_returned(self):
        sid = screener_base.ensure_screener(
            "测试器甲", "desc-v1", hold_days=2, benchmark="000300.SH", sort_order=99,
        )
        with closing(db.get_conn()) as conn:
            conn.execute("UPDATE screeners SET archived=1 WHERE id=?", (sid,))
            conn.commit()

        again = screener_base.ensure_screener(
            "测试器甲", "desc-v2", hold_days=5, benchmark="000905.SH",
            sort_order=98, target_pct=20.0,
        )
        self.assertEqual(again, sid)
        with closing(db.get_conn()) as conn:
            row = conn.execute("SELECT * FROM screeners WHERE id=?", (sid,)).fetchone()
        self.assertEqual(int(row["archived"]), 1)     # 不复活
        self.assertEqual(row["description"], "desc-v1")  # 描述冻结
        self.assertEqual(int(row["hold_days"]), 2)    # 参数不回滚
        self.assertEqual(row["benchmark"], "000300.SH")

    def test_active_row_still_refreshed(self):
        sid = screener_base.ensure_screener(
            "测试器乙", "desc-v1", hold_days=2, benchmark="000300.SH", sort_order=99,
        )
        screener_base.ensure_screener(
            "测试器乙", "desc-v2", hold_days=3, benchmark="000905.SH",
            sort_order=99, target_pct=15.0,
        )
        with closing(db.get_conn()) as conn:
            row = conn.execute("SELECT * FROM screeners WHERE id=?", (sid,)).fetchone()
        self.assertEqual(int(row["archived"]), 0)
        self.assertEqual(row["description"], "desc-v2")
        self.assertEqual(int(row["hold_days"]), 3)


def _board(code: str, state: str = "mainline") -> dict:
    return {"sector": f"板块{code}", "board_code": code, "state": state}


class UniverseFailureRaisesTest(unittest.TestCase):
    """成分拉取失败：吞成残缺票池 → 抛错走链式重试。"""

    def _patch_constituents(self, fail_codes: set[str]):
        import concept_overlay

        def fake_get(board_code, td_iso):
            if board_code in fail_codes:
                raise RuntimeError("eastmoney down")
            return ["600000"]

        patcher = mock.patch.object(concept_overlay, "get_board_constituents", fake_get)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_universe_symbols_raises_on_board_failure(self):
        self._patch_constituents({"BK9999"})
        with self.assertRaises(ScanDataUnavailable):
            screener_base.universe_symbols([_board("BK0001"), _board("BK9999")], "2026-09-10")

    def test_board_full_members_raises_on_board_failure(self):
        self._patch_constituents({"BK9999"})
        with self.assertRaises(ScanDataUnavailable):
            screener_base.board_full_members([_board("BK9999")], "2026-09-10")

    def test_all_ok_still_returns(self):
        self._patch_constituents(set())
        best = screener_base.universe_symbols([_board("BK0001")], "2026-09-10")
        self.assertEqual(set(best), {"600000"})


class TrendPanelCalendarTest(unittest.TestCase):
    """#11 日历窗口：limit=LOOKBACK*2 后仍不足 LOOKBACK 个交易日=缺数抛错。"""

    def _fake_pro(self, open_days: int):
        import trend_confirm_screener

        rows = []
        # 90 个自然日，前 open_days 天开市（最近的在末尾，模拟长假后）
        dates = pd.date_range(end="2026-10-15", periods=90, freq="D")
        for i, d in enumerate(dates):
            rows.append({
                "cal_date": d.strftime("%Y%m%d"),
                "is_open": 1 if i >= 90 - open_days else 0,
            })
        cal = pd.DataFrame(rows)

        class _Pro:
            def trade_cal(self, **_kw):
                return cal

        patcher = mock.patch.object(trend_confirm_screener.tc, "pro", _Pro())
        patcher.start()
        self.addCleanup(patcher.stop)
        return trend_confirm_screener

    def test_thin_calendar_raises(self):
        trend = self._fake_pro(open_days=28)  # 国庆后一周：45 自然日窗内不足 30
        with self.assertRaises(ScanDataUnavailable):
            trend._bulk_daily_panel("20261015")

    def test_full_calendar_passes_calendar_gate(self):
        import trend_confirm_screener

        trend = self._fake_pro(open_days=trend_confirm_screener.LOOKBACK + 2)
        with mock.patch.object(trend, "_base_bulk_daily_panel", return_value=pd.DataFrame()):
            panel = trend._bulk_daily_panel("20261015")
        self.assertTrue(panel.empty)  # 日历闸已过，进入正常拉数路径


class OversoldEmptyPoolTest(unittest.TestCase):
    """#8：东财涨停池空列表=数据缺失，抛错而非静默零票。"""

    def test_empty_pool_raises_scan_unavailable(self):
        import oversold_rebound_screener

        with mock.patch.object(oversold_rebound_screener, "_fetch_zt_pool", return_value=[]):
            with self.assertRaises(ScanDataUnavailable):
                oversold_rebound_screener.scan_oversold_rebound("20260910")


class ThesisNameResolutionTest(unittest.TestCase):
    """pick_thesis 属主：按名解析 + 兜底 id + 除权漂移守卫。"""

    def _conn_with_screeners(self):
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.execute("CREATE TABLE screeners (id INTEGER PRIMARY KEY, name TEXT)")
        conn.executemany(
            "INSERT INTO screeners (id, name) VALUES (?,?)",
            [(13, "企稳·支撑低吸"), (18, "接力·连板晋级"), (22, "埋伏·资金吸筹"), (2, "板块·右侧异动")],
        )
        return conn

    def _conn_picks_only(self):
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.execute(
            """CREATE TABLE screener_picks (
                id INTEGER PRIMARY KEY, screener_id INTEGER, pick_date TEXT, symbol TEXT,
                note TEXT DEFAULT '', entry_close REAL, day_returns TEXT DEFAULT '',
                settled INTEGER DEFAULT 0, unbuyable INTEGER DEFAULT 0)"""
        )
        return conn

    def test_resolves_by_name(self):
        with closing(self._conn_with_screeners()) as conn:
            ids = pick_thesis.thesis_screener_ids(conn)
        self.assertEqual(set(ids), {13, 18, 22})
        self.assertEqual(ids[13], "企稳·支撑低吸")
        self.assertTrue(pick_thesis.is_thesis_screener(13, conn))
        self.assertFalse(pick_thesis.is_thesis_screener(2, conn))

    def test_missing_screeners_table_falls_back_to_legacy_ids(self):
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row  # 无 screeners 表 → 兜底 id，不抛
        ids = pick_thesis.thesis_screener_ids(conn)
        self.assertEqual(set(ids), {13, 18, 22})
        conn.close()

    def test_drift_guard_downgrades_false_break(self):
        conn = self._conn_picks_only()
        self.addCleanup(conn.close)
        conn.execute(
            "INSERT INTO screener_picks (screener_id, pick_date, symbol, note, entry_close, day_returns) "
            "VALUES (?,?,?,?,?,?)",
            (13, "2026-09-08", "300001", "支撑10.00 x", 10.4, "[1.0, -10.0]"),
        )
        conn.commit()
        with mock.patch.object(pick_thesis, "_basis_drifted", return_value=True):
            self.assertEqual(pick_thesis.refresh_thesis_statuses(13, conn), 1)
        m = pick_thesis.get_thesis_map(13, conn)
        self.assertEqual(m["300001@2026-09-08"]["status"], "数据不足")  # 除权不误判破位
        self.assertIn("除权基准漂移", m["300001@2026-09-08"]["detail"])

    def test_no_drift_keeps_break_verdict(self):
        conn = self._conn_picks_only()
        self.addCleanup(conn.close)
        conn.execute(
            "INSERT INTO screener_picks (screener_id, pick_date, symbol, note, entry_close, day_returns) "
            "VALUES (?,?,?,?,?,?)",
            (13, "2026-09-08", "300001", "支撑10.00 x", 10.4, "[1.0, -10.0]"),
        )
        conn.commit()
        with mock.patch.object(pick_thesis, "_basis_drifted", return_value=False):
            pick_thesis.refresh_thesis_statuses(13, conn)
        m = pick_thesis.get_thesis_map(13, conn)
        self.assertEqual(m["300001@2026-09-08"]["status"], "条件失效")


class ManualPickDateValidationTest(unittest.TestCase):
    """手动录入：非已发布交易日的 pick_date 直接 400，杜绝僵尸行。"""

    WRITE_HEADERS = {"X-Stock-Review-Client": "decision-workbench"}
    # 2026-10-30 审查 C1：无浏览器头的本机脚本写请求须持代理密钥（conftest 注入 env）
    from local_security import PROXY_SECRET_HEADER, _PROXY_SECRET
    if _PROXY_SECRET:
        WRITE_HEADERS[PROXY_SECRET_HEADER] = _PROXY_SECRET

    def setUp(self):
        import tempfile
        from pathlib import Path

        import main as main_module

        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self._orig_path = db.DB_PATH
        db.DB_PATH = str(Path(self._tmp.name) / "reviews.db")
        self.addCleanup(setattr, db, "DB_PATH", self._orig_path)
        db.init_db()
        with closing(db.get_conn()) as conn:
            conn.execute(
                "INSERT INTO screeners (name, description, hold_days, benchmark, sort_order) "
                "VALUES ('手测器','x',2,'000300.SH',99)",
            )
            conn.commit()
            self.sid = int(conn.execute(
                "SELECT id FROM screeners WHERE name='手测器'"
            ).fetchone()["id"])
        from fastapi.testclient import TestClient

        self.client = TestClient(main_module.app, client=("127.0.0.1", 50000))

    def _post(self, pick_date: str):
        return self.client.post(
            f"/api/screeners/{self.sid}/picks",
            json={"pick_date": pick_date, "symbols": ["600519"], "note": ""},
            headers=self.WRITE_HEADERS,
        )

    def test_non_published_date_rejected(self):
        # 周六录入：resolve 返回最近已发布日（周五）→ 400 带指引
        import tushare_client as tc

        with mock.patch.object(tc, "resolve_trade_date", return_value="20260911"):
            resp = self._post("2026-09-12")
        self.assertEqual(resp.status_code, 400)
        self.assertIn("不是已发布交易日", resp.json()["detail"])

    def test_malformed_date_rejected(self):
        resp = self._post("2026/09/12")
        self.assertEqual(resp.status_code, 400)
        self.assertIn("格式", resp.json()["detail"])


if __name__ == "__main__":
    unittest.main()
