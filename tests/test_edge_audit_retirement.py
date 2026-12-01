# -*- coding: utf-8 -*-
"""Edge 体检退役锁（2026-11-03 用户拍板，audit_reports/edge-audit-2026-11.md）。

- #22 埋伏·资金吸筹 / #23 右坡·V形确认：archived=1 后链上与手动入口都不再扫描；
- radar etf_repair / sector_mainline：落账入口停记新信号，历史信号照常结算展示。
"""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import db
import fund_accumulation_screener as fa
import radar_ledger
import screener_tiers
import v_rebound_screener as vr


class RetiredScreenersSkipScanTest(unittest.TestCase):
    def test_v_rebound_retired_skips_scan(self):
        with patch.object(vr, "_ensure_screener", return_value=23), \
             patch.object(vr, "is_screener_retired", return_value=True), \
             patch.object(vr, "scan_v_rebound", side_effect=AssertionError("退役器不应扫描")):
            result = vr.sync_v_rebound_today("20261103")
        self.assertEqual(result["date"], "2026-11-03")
        self.assertEqual(result["added"], 0)
        self.assertIn("退役", result["skipped_reason"])

    def test_fund_accumulation_retired_skips_gate_and_scan(self):
        with patch.object(fa.tc, "resolve_trade_date", return_value="20261103"), \
             patch.object(fa, "_ensure_screener", return_value=22), \
             patch.object(fa, "is_screener_retired", return_value=True), \
             patch.object(fa, "sentiment_gate_retryable", side_effect=AssertionError("退役器不应过门控")), \
             patch.object(fa, "scan_fund_accumulation", side_effect=AssertionError("退役器不应扫描")):
            result = fa.sync_fund_accumulation_today("20261103")
        self.assertEqual(result["added"], 0)
        self.assertIn("退役", result["skipped_reason"])

    def test_tiers_mark_22_23_as_c(self):
        self.assertEqual(screener_tiers.tier_of(22), "C")
        self.assertEqual(screener_tiers.tier_of(23), "C")


class RetiredRadarSignalTypesTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.database = str(Path(self._tmp.name) / "reviews.db")

    def tearDown(self):
        self._tmp.cleanup()

    def _count(self):
        conn = db.get_conn()
        n = conn.execute("SELECT COUNT(*) FROM radar_signals").fetchone()[0]
        conn.close()
        return n

    def test_retired_types_registered(self):
        self.assertEqual(radar_ledger.RETIRED_SIGNAL_TYPES, frozenset({"etf_repair", "sector_mainline"}))

    def test_etf_repair_no_longer_recorded(self):
        with patch.object(db, "DB_PATH", self.database):
            db.init_db()
            item = {"ts_code": "512480.SH", "name": "半导体ETF", "sector": "半导体",
                    "stage": "first_repair", "previous_stage": "dormant", "close": 1.0}
            self.assertEqual(radar_ledger.record_fresh_signals([item], "2026-11-03"), 0)
            self.assertEqual(self._count(), 0)

    def test_sector_mainline_no_longer_recorded(self):
        with patch.object(db, "DB_PATH", self.database):
            db.init_db()
            snapshot = {"trade_date": "2026-11-03", "radar": {"mainlines": [{
                "sector": "高带宽内存", "board_code": "BK1234", "state": "sustained_inflow",
                "lifecycle": "launch", "score": 82, "eligible_for_spotlight": True,
            }]}}
            self.assertEqual(radar_ledger.record_sector_mainline_signals(snapshot), 0)
            self.assertEqual(self._count(), 0)


if __name__ == "__main__":
    unittest.main()
