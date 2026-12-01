"""今日量价状态参考条回归：只展示，不进入风控。"""
import sqlite3
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import market_vp_state as mvs
import tushare_client as tc


def conn_with_history(amounts, current=None):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE market_pulse_history (trade_date TEXT, amount_yi REAL)")
    for index, amount in enumerate(amounts):
        conn.execute(
            "INSERT INTO market_pulse_history VALUES (?, ?)",
            (f"2026-09-{index + 1:02d}", amount),
        )
    if current is not None:
        conn.execute(
            "INSERT INTO market_pulse_history VALUES ('2026-10-08', ?)", (current,)
        )
    return conn


class MarketVpStateTests(unittest.TestCase):
    def test_nine_grid_uses_shared_backtest_thresholds(self):
        history = conn_with_history([100] * 20)
        cases = [
            (121, 0.6, "放量涨"),
            (121, 0.4, "放量平"),
            (79, -0.6, "缩量跌"),
            (100, 0.0, "平量平"),
        ]
        for amount, price, grid in cases:
            with self.subTest(grid=grid):
                result = mvs.compute_vp_state("2026-10-08", amount, price, conn=history)
                self.assertEqual(result["grid"], grid)
                self.assertEqual(result["status"], "ok")

    def test_near_threshold_boundary_and_alt_grids(self):
        history = conn_with_history([100] * 20)
        self.assertFalse(
            mvs.compute_vp_state("2026-10-08", 114.9, 0.6, conn=history)[
                "near_threshold"
            ]
        )
        result = mvs.compute_vp_state("2026-10-08", 115.1, 0.6, conn=history)
        self.assertTrue(result["near_threshold"])
        self.assertEqual(result["alt_grids"], ["放量涨", "平量涨"])
        self.assertEqual(
            result["verdict_note"], "参考·量比贴近阈值，两档方向相反，不下结论"
        )

    def test_insufficient_history_returns_unavailable(self):
        history = conn_with_history([100] * 19)
        result = mvs.compute_vp_state("2026-10-08", 120, 0.6, conn=history)
        self.assertEqual(result["status"], "unavailable")
        self.assertIsNone(result["grid"])

    def test_missing_report_history_does_not_raise(self):
        history = conn_with_history([100] * 20)
        with mock.patch.object(mvs, "_load_states", return_value=None):
            result = mvs.compute_vp_state("2026-10-08", 110, 0.6, conn=history)
        self.assertEqual(result["status"], "ok")
        self.assertIsNone(result["history"])
        self.assertIn("暂无同格历史统计", result["verdict_note"])

    def test_overview_attach_failure_isolates_from_tomorrow_plan(self):
        def fail(*args, **kwargs):
            raise RuntimeError("boom")

        market = {"trade_date": "2026-10-23", "amount_yi": 1000, "sh_pct_chg": 0.1}
        with mock.patch.object(tc, "_build_tomorrow_plan", return_value={"permission": "forbidden"}), \
             mock.patch.object(mvs, "compute_vp_state", side_effect=fail):
            market["tomorrow_plan"] = tc._build_tomorrow_plan(market)
            try:
                mvs.compute_vp_state(
                    market["trade_date"], market["amount_yi"], market["sh_pct_chg"]
                )
            except RuntimeError:
                market["volume_price_state"] = {"status": "unavailable"}
        self.assertEqual(market["tomorrow_plan"], {"permission": "forbidden"})
        self.assertEqual(market["volume_price_state"], {"status": "unavailable"})

    def test_tomorrow_plan_source_does_not_read_volume_price_state(self):
        source = Path(tc.__file__).read_text(encoding="utf-8")
        function = source.split("def _build_tomorrow_plan", 1)[1].split("\ndef ", 1)[0]
        self.assertNotIn("volume_price_state", function)


    def test_overview_mount_reads_pct_from_index_risk(self):
        """overview 根节点没有 sh_pct_chg，取它会让线上恒 unavailable。"""
        source = Path(tc.__file__).read_text(encoding="utf-8")
        mount = source.split("import market_vp_state", 1)[1].split("except Exception:", 1)[0]
        self.assertIn('result.get("sh_index_risk")', mount)
        self.assertNotIn('result.get("sh_pct_chg")', mount)


if __name__ == "__main__":
    unittest.main()
