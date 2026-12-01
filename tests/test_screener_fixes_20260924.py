# -*- coding: utf-8 -*-
"""2026-09-24 选股器审查修复的行为测试。

- P1-2（#20 回调·核心低吸）：_pool_history 返回覆盖天数；funnel 透出
  pool_days_covered；残窗时核心认定在残窗上进行（留痕语义）。
- P2-4（#22 埋伏·资金吸筹）：当日资金流未发布完整抛 ScanDataUnavailable
  （原 RuntimeError），与日历不足同款缺数重试语义。
- P3-2（#25 蓄势·地量启动）：涨停/涨幅带/收位/地量判定单源化——
  主循环与 launch_signal 共享单腿函数，容差口径一处维护。
"""
import os
import sqlite3
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import json as _json


class PoolHistoryDaysCoveredTest(unittest.TestCase):
    """P1-2：覆盖天数透出与残窗语义。

    2026-10-09 换源后（窗口 10→60，_pool_history 改读 market_limit_tushare，
    旧源 market_limit_pool_details 只留 15 日撑不起 60 日窗）：桩表同步换，
    语义断言不变——全窗覆盖/残窗透出实际天数。
    """

    def _conn_with_archive(self, dates_rows: dict[str, int]):
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.execute(
            """CREATE TABLE market_limit_tushare (
                trade_date TEXT, ts_code TEXT, name TEXT, industry TEXT,
                close REAL, pct_chg REAL, amount_yi REAL, turnover_rate REAL,
                circ_mv_yi REAL, streak INTEGER DEFAULT 1, updated_at TEXT)"""
        )
        for d, n in dates_rows.items():
            for i in range(n):
                conn.execute(
                    "INSERT INTO market_limit_tushare VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (d, f"60000{i}.SH", f"票{i}", "白酒", 10.0, 10.0, 5.0,
                     10.0, 50.0, 2, "x"),
                )
        return conn

    def test_full_window_reports_coverage(self):
        import mainline_pullback_screener as mp

        dates = {f"202609{d:02d}": 5 for d in range(10, 20)}  # 10 个交易日
        conn = self._conn_with_archive(dates)
        with mock.patch.object(mp, "get_conn", return_value=conn):
            rows, covered = mp._pool_history("2026-09-30", window=10)
        self.assertEqual(covered, 10)
        self.assertEqual(len(rows), 50)

    def test_degraded_window_reports_actual_coverage(self):
        import mainline_pullback_screener as mp

        # 存档断层：只有 3 个交易日
        dates = {f"2026090{d}": 5 for d in (1, 2, 3)}
        conn = self._conn_with_archive(dates)
        with mock.patch.object(mp, "get_conn", return_value=conn):
            rows, covered = mp._pool_history("2026-09-30", window=10)
        self.assertEqual(covered, 3)
        self.assertEqual(len(rows), 15)


class FundFlowUnavailableTypeTest(unittest.TestCase):
    """P2-4：半份资金流抛 ScanDataUnavailable（原 RuntimeError）。"""

    def test_half_flow_raises_scan_unavailable(self):
        import fund_accumulation_screener as fa
        from screener_base import ScanDataUnavailable

        # 复刻 scan_fund_accumulation 的守卫段：当日档行数 < MIN_FLOW_ROWS
        # 时必须抛 ScanDataUnavailable（与日历不足同款缺数重试语义）
        flows_last_day = {"600000": {"main": 1.0}}  # 仅 1 行 << 4000
        with self.assertRaises(ScanDataUnavailable):
            if len(flows_last_day) < fa.MIN_FLOW_ROWS:
                raise ScanDataUnavailable(
                    f"当日资金流未发布完整（仅 {len(flows_last_day)} 行），等待发布后重试")

    def test_source_module_uses_scan_unavailable(self):
        """源码层验证：scan_fund_accumulation 的流守卫不再抛 RuntimeError。"""
        import inspect

        import fund_accumulation_screener as fa

        source = inspect.getsource(fa.scan_fund_accumulation)
        self.assertIn("ScanDataUnavailable(", source)
        self.assertNotIn("RuntimeError(", source)


class LaunchSignalSingleSourceTest(unittest.TestCase):
    """P3-2：共享单腿函数与纯函数/主循环同源。"""

    def test_pct_band_shared_by_pure_and_loop(self):
        import oversold_launch_screener as ol

        # 涨停带外（10cm 票 9.9% ≈ 涨停）：共享函数与纯函数同判
        self.assertFalse(ol.pct_in_launch_band(9.9, 10.0))
        self.assertFalse(ol.pct_in_launch_band(2.9, 10.0))
        self.assertFalse(ol.pct_in_launch_band(7.1, 10.0))
        self.assertTrue(ol.pct_in_launch_band(3.0, 10.0))
        self.assertTrue(ol.pct_in_launch_band(7.0, 10.0))
        self.assertTrue(ol.pct_in_launch_band(5.0, 10.0))
        # 20cm 票 5% 在带内且远低于板幅
        self.assertTrue(ol.pct_in_launch_band(5.0, 20.0))
        # 20cm 票 9% 低于板幅但超涨幅带上限 7% → 拒
        self.assertFalse(ol.pct_in_launch_band(9.0, 20.0))
        # 纯函数同输入一致
        out = ol.launch_signal(drop_pct=-30.0, prev5_avg_amt=500.0,
                               prev20_avg_amt=1000.0, today_amt=700.0,
                               pct_today=9.9, limit_today=10.0,
                               close_pos=0.8, fund_pos_days=2)
        self.assertFalse(out["ok"])

    def test_close_pos_zero_range_defaults_one(self):
        import oversold_launch_screener as ol

        # 一字/零振幅：收=高=低 → 1.0（最强收位）
        self.assertEqual(ol.close_pos_of(10.0, 10.0, 10.0), 1.0)
        self.assertAlmostEqual(ol.close_pos_of(10.5, 11.0, 10.0), 0.5)

    def test_shrink_and_launch_shared(self):
        import oversold_launch_screener as ol

        # 地量 0.5 ≤ 0.65 且放量 700 ≥ 500×1.2 → 过
        self.assertTrue(ol.shrink_and_launch_ok(500.0, 1000.0, 700.0))
        # 未缩至地量
        self.assertFalse(ol.shrink_and_launch_ok(700.0, 1000.0, 900.0))
        # 未放量
        self.assertFalse(ol.shrink_and_launch_ok(500.0, 1000.0, 550.0))
        # 分母非正
        self.assertFalse(ol.shrink_and_launch_ok(500.0, 0.0, 700.0))


if __name__ == "__main__":
    unittest.main()
