# -*- coding: utf-8 -*-
"""2026-09-24 趋势确立器审查修复的行为测试。

- P2-1：当日 bar 恒在序列末尾的不变量（i == len(grp)-1）——扫描对末位 bar 的
  切片依赖（i-29 等）不越界，且窗口归一用常量 /5；
- P3-1：窗口内被情绪闸拦截的日子在返回值留痕（days_since_cross + 闸指标）；
- P3-2：无主线日透出 universe_empty_reason，区分「合法空票池」与「成分异常」；
- P3-3：funnel.total_stocks 仅沪深，北交所剔除数单列。
"""

# PEP 604 注解惰性化（系统 python3.9 定义期求值兼容，CI 3.12 零影响）2026-10-17
from __future__ import annotations

import os
import sys
import unittest

import pytest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import pandas as pd

import trend_confirm_screener as tcs


def _bar(date: str, close: float, vol: int = 100, high: float | None = None,
         low: float | None = None) -> dict:
    return {"ts_code": "", "date": date, "open": close, "high": high or close * 1.02,
            "low": low or close * 0.98, "close": close, "vol": vol, "amount": close * vol}


def _panel_rows(code: str, closes: list[float], dates: list[str]) -> list[dict]:
    return [{**_bar(d, c), "ts_code": code} for d, c in zip(dates, closes)]


def _dates(n: int) -> list[str]:
    # n 个连续工作日标签（紧凑格式，扫描只做字符串比较/排序，无需真实日历）
    return [f"2026090{i:02d}" if i < 10 else f"202609{i}" for i in range(1, n + 1)]


class InvariantLastBarTest(unittest.TestCase):
    """P2-1：扫描路径 i == len(grp)-1 恒成立（末位即当日），切片不越界。"""

    def test_scan_uses_last_bar_and_full_slices(self):
        # 40 根单调上行的票：多头排列/反弹/放量全过，市值打桩放行
        dates = _dates(40)
        closes = [10.0 + 0.4 * i for i in range(40)]
        rows = _panel_rows("600000.SH", closes, dates)
        panel = pd.DataFrame(rows)
        with mock.patch.object(tcs, "_bulk_daily_panel", return_value=panel), \
             mock.patch.object(tcs, "bulk_mv_and_names",
                               return_value={"600000.SH": {"circ_mv": 100.0, "name": "n", "industry": "i"}}), \
             mock.patch.object(tcs, "is_stock_excluded", return_value=False):
            out = tcs.scan_trend_confirm("20260940")
        # 40 连涨：距前高跌幅≈0 不满足 < -20% → 零命中；但扫描全程无越界/无异常
        self.assertEqual(out["funnel"]["matched"], 0)
        self.assertEqual(out["funnel"]["total_stocks"], 1)

    def test_oversold_candidate_passes_with_constant_window(self):
        # 先跌（超跌基因）再连续反弹站上均线多头排列（i-29:i+1 与 /5 常量窗口路径）
        dates = _dates(40)
        closes = ([20.0 - 0.30 * i for i in range(28)]          # 28 天下跌 20→11.7
                  + [11.3 + 0.22 * i for i in range(12)])        # 12 天反弹 11.3→13.62
        rows = _panel_rows("600000.SH", closes, dates)
        # 末 5 日放量（量比 5日/20日 > 1.05 才过层3）
        for row in rows[-5:]:
            row["vol"] = 200
        panel = pd.DataFrame(rows)
        with mock.patch.object(tcs, "_bulk_daily_panel", return_value=panel), \
             mock.patch.object(tcs, "bulk_mv_and_names",
                               return_value={"600000.SH": {"circ_mv": 100.0, "name": "n", "industry": "i"}}), \
             mock.patch.object(tcs, "is_stock_excluded", return_value=False):
            out = tcs.scan_trend_confirm("20260940")
        self.assertEqual(out["funnel"]["matched"], 1)
        self.assertEqual(out["results"][0]["code"], "600000")


class FunnelBjExcludedTest(unittest.TestCase):
    """P3-3：total_stocks 仅沪深，北交所单列。"""

    def test_bj_counted_separately(self):
        dates = _dates(35)
        rows = _panel_rows("600000.SH", [10.0] * 35, dates)
        rows += _panel_rows("830001.BJ", [10.0] * 35, dates)   # 北交所
        rows += _panel_rows("688001.SH", [10.0] * 35, dates)   # 科创（is_stock_excluded 拦）
        panel = pd.DataFrame(rows)
        with mock.patch.object(tcs, "_bulk_daily_panel", return_value=panel), \
             mock.patch.object(tcs, "bulk_mv_and_names", return_value={}), \
             mock.patch.object(tcs, "is_stock_excluded",
                               side_effect=lambda code, name="": code.startswith("68")):
            out = tcs.scan_trend_confirm("20260935")
        self.assertEqual(out["funnel"]["total_stocks"], 1)   # 仅 600000
        self.assertEqual(out["funnel"]["excluded_bj"], 1)    # 830001.BJ 单列


@pytest.mark.external_data
class SentimentGateWindowTraceTest(unittest.TestCase):
    """P3-1：窗口内被情绪闸拦截的日子留痕（regime 上下文随 _blocked 透出）。"""

    def test_blocked_by_sentiment_carries_window_context(self):
        regime = {"ok": True, "above": True, "days_since_cross": 0,
                  "reason": "站上MA20第1个交易日，反弹首周有效"}
        gate = {"ok": False, "pool_size": 32, "top_streak": 3, "reason": "涨停32家<40且最高3板<4"}
        with mock.patch.object(tcs.tc, "resolve_trade_date", return_value="20260924"), \
             mock.patch.object(tcs, "_index_regime", return_value=regime), \
             mock.patch.object(tcs, "sentiment_gate_retryable", return_value=gate), \
             mock.patch.object(tcs, "_ensure_screener", return_value=11):
            out = tcs.sync_trend_confirm_today("20260924")
        self.assertEqual(out["added"], 0)
        self.assertIn("情绪门控拦截", out["skipped_reason"])
        # 窗口上下文留痕：上穿第 0 天被拦可数
        self.assertEqual(out["regime_days_since_cross"], 0)
        self.assertEqual(out["sentiment_gate"]["pool_size"], 32)
        self.assertEqual(out["sentiment_gate"]["top_streak"], 3)


@pytest.mark.external_data
class UniverseEmptyReasonTest(unittest.TestCase):
    """P3-2：无主线日 universe_empty_reason 区分合法空池与成分异常。"""

    def _sync_with_universe(self, boards, universe):
        scan = {"funnel": {"total_stocks": 1, "excluded_bj": 0, "matched": 0}, "results": []}
        # resolve_trade_date 打桩（2026-10-15 flaky 根治）：sync 入口
        # tc.resolve_trade_date(td, force=True) 真连 tushare index_daily，
        # 限流/闪断时抛异常→本类三个测试随网络状态轮换假红
        with mock.patch.object(tcs.tc, "resolve_trade_date", return_value="20260924"), \
             mock.patch.object(tcs, "_index_regime",
                               return_value={"ok": True, "above": True, "days_since_cross": 1,
                                             "reason": "ok"}), \
             mock.patch.object(tcs, "sentiment_gate_retryable",
                               return_value={"ok": True}), \
             mock.patch.object(tcs, "_ensure_screener", return_value=11), \
             mock.patch.object(tcs, "scan_trend_confirm", return_value=scan), \
             mock.patch.object(tcs, "universe_boards", return_value=boards), \
             mock.patch.object(tcs, "universe_symbols", return_value=universe), \
             mock.patch.object(tcs, "replace_today_picks"), \
             mock.patch.object(tcs, "evaluate_in_progress"), \
             mock.patch.object(tcs, "count_picks", return_value=0):
            return tcs.sync_trend_confirm_today("20260924")

    def test_no_mainline_boards_marks_legitimate_empty(self):
        out = self._sync_with_universe(boards=[], universe={})
        self.assertIn("合法市场状态", out["universe_empty_reason"])
        self.assertEqual(out["regime_days_since_cross"], 1)

    def test_boards_with_empty_constituents_marks_suspect(self):
        boards = [{"sector": "半导体", "board_code": "BK1036", "state": "mainline"}]
        out = self._sync_with_universe(boards=boards, universe={})
        self.assertIn("成分", out["universe_empty_reason"])

    def test_normal_sync_has_no_empty_reason(self):
        boards = [{"sector": "半导体", "board_code": "BK1036", "state": "mainline"}]
        out = self._sync_with_universe(boards=boards, universe={"600000": {"sector": "半导体", "state": "mainline"}})
        self.assertIsNone(out["universe_empty_reason"])


if __name__ == "__main__":
    unittest.main()
