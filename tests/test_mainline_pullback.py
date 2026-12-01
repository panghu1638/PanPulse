# -*- coding: utf-8 -*-
"""#20 回调·核心低吸：核心票认定 + 浅回调判定的纯规则锁。"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))

from mainline_pullback_screener import (
    CORE_WINDOW,
    HOLD_DAYS,
    evaluate_pullback,
    select_core_symbols,
)


class ParamsTest(unittest.TestCase):
    """参数锁：60日核心窗（2026-10-09）+ T+1 持有（2026-10-24）。

    回测依据（35信号日，8/11-10/8）：60日窗对10日窗全面占优
    （T+2 -0.52%→-0.07%、T+5 -2.67%→-0.56%）；持有期 2026-10-24 改 T+1。
    """

    def test_core_window_60(self):
        self.assertEqual(CORE_WINDOW, 60)

    def test_hold_days_1(self):
        self.assertEqual(HOLD_DAYS, 1)


def _row(close, high=None, vol=1.0):
    return {"close": close, "high": high if high is not None else close,
            "low": close * 0.98, "vol": vol}


class CoreSymbolsTest(unittest.TestCase):
    def test_height_core_requires_streak_ge2(self):
        """高度核心：窗口内板内最高板（≥2板才算高度）；1板不叫核心。"""
        hist = [
            {"date": "2026-09-04", "symbol": "600001", "streak": 1,
             "turnover": 5.0, "opens": 0},
            {"date": "2026-09-04", "symbol": "600002", "streak": 1,
             "turnover": 5.0, "opens": 0},
        ]
        tags = select_core_symbols(hist, {"600001", "600002"}, {})
        self.assertEqual(tags, {})  # 全1板 → 无高度核心

    def test_height_core_top_streak(self):
        hist = [
            {"date": "2026-09-03", "symbol": "600001", "streak": 3,
             "turnover": 8.0, "opens": 1},
            {"date": "2026-09-04", "symbol": "600002", "streak": 2,
             "turnover": 6.0, "opens": 0},
            {"date": "2026-09-04", "symbol": "600099", "streak": 4,
             "turnover": 9.0, "opens": 0},  # 非成分：不计
        ]
        tags = select_core_symbols(hist, {"600001", "600002"}, {})
        self.assertIn("3板高度核心", tags.get("600001", []))
        self.assertNotIn("600099", tags)

    def test_amount_core_top3(self):
        """地位核心：当日板内成交额前3（成交额0不入选）。"""
        amounts = {"600001": 20.0, "600002": 15.0, "600003": 10.0,
                   "600004": 5.0, "600005": 0.0}
        tags = select_core_symbols([], {"600001", "600002", "600003",
                                        "600004", "600005"}, amounts)
        self.assertIn("板内成交额前3", tags["600001"])
        self.assertIn("板内成交额前3", tags["600003"])
        self.assertNotIn("600004", tags)  # 第4名
        self.assertNotIn("600005", tags)  # 成交额0


def _flat_then_pullback(pullback_pct, *, ma10_ok=True, n=25):
    """构造：横盘90、10日窗内冲高110、末段回调到 110*(1+pct/100)。

    平台90保证回调目标(≥92)落在 MA10(≈93以下) 上方——回调不破十日线。
    """
    rows = [_row(90.0, high=91.0) for _ in range(n)]
    rows[-8] = _row(105.0, high=110.0)    # 高点110 落在近10日窗内
    target = 110.0 * (1 + pullback_pct / 100)
    for i in range(1, 5):
        rows[-i] = _row(target, high=target * 1.005)
    if not ma10_ok:  # 压 MA10：末段砸穿
        for i in range(1, 6):
            rows[-i] = _row(target * 0.9, high=target * 0.91)
    return rows


class EvaluatePullbackTest(unittest.TestCase):
    def test_sweet_spot_passes(self):
        """回调 5%~15% 且 MA10 上方 → 通过，指标正确。"""
        rows = _flat_then_pullback(-10.0)
        out = evaluate_pullback(rows, "600001", last_pool={"turnover": 8.0, "opens": 1})
        self.assertIsNotNone(out)
        self.assertTrue(-15.0 <= out["pullback"] <= -5.0)

    def test_too_shallow_rejected(self):
        self.assertIsNone(evaluate_pullback(_flat_then_pullback(-3.0), "600001"))

    def test_too_deep_rejected(self):
        """回调>15%：仍在 MA10 上方（t≈93>MA10≈92.7），单纯深度线拒。"""
        self.assertIsNone(evaluate_pullback(_flat_then_pullback(-15.5), "600001"))

    def test_break_ma10_rejected(self):
        self.assertIsNone(
            evaluate_pullback(_flat_then_pullback(-10.0, ma10_ok=False), "600001"))

    def test_broken_core_rejected(self):
        """末板断板信号（换手>20% 或开板≥5）：分歧票不是核心，拒。"""
        rows = _flat_then_pullback(-10.0)
        self.assertIsNone(evaluate_pullback(
            rows, "600001", last_pool={"turnover": 25.0, "opens": 1}))
        self.assertIsNone(evaluate_pullback(
            rows, "600001", last_pool={"turnover": 8.0, "opens": 5}))

    def test_healthy_last_pool_passes(self):
        rows = _flat_then_pullback(-8.0)
        out = evaluate_pullback(rows, "600001",
                                last_pool={"turnover": 12.0, "opens": 2})
        self.assertIsNotNone(out)


if __name__ == "__main__":
    unittest.main()
