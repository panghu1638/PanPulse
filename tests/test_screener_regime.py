import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))

from screener_base import GATE_MIN_POOL, GATE_MIN_TOP_STREAK, sentiment_gate_rule
from trend_confirm_screener import REGIME_WINDOW_DAYS, rebound_regime_state


def _series(days_since: int, below_days: int = 5) -> list[float]:
    """精确控制上穿日的指数序列：20天常数(MA20=100) → 5天下跌(99) → 上穿(101)。

    days_since=最后一次上穿距今的交易日数（0=当天刚上穿）。
    """
    pre = [100.0] * 20
    below = [99.0] * below_days
    above = [101.0] * (days_since + 1)
    return pre + below + above


class SentimentGateRuleTest(unittest.TestCase):
    def test_width_pass(self):
        """涨停≥40家 → 放行（即使无高度）。"""
        self.assertTrue(sentiment_gate_rule(40, 1))
        self.assertTrue(sentiment_gate_rule(82, 7))

    def test_height_pass(self):
        """有4板标杆 → 放行（即使宽度不足）。"""
        self.assertTrue(sentiment_gate_rule(20, GATE_MIN_TOP_STREAK))

    def test_frozen_blocked(self):
        """涨停<40家且无4板 → 冰点拦截（8-19 实录：38家、晋级率4%）。"""
        self.assertFalse(sentiment_gate_rule(38, 3))
        self.assertFalse(sentiment_gate_rule(0, 0))


class ReboundRegimeTest(unittest.TestCase):
    def test_insufficient_data_blocked(self):
        """数据不足保守拦截。"""
        out = rebound_regime_state([100.0] * 10)
        self.assertFalse(out["ok"])

    def test_below_ma20_blocked(self):
        """沪深300在MA20下方：反弹未确认，拦截。"""
        closes = [100.0 - i * 0.5 for i in range(40)]  # 单边下跌
        out = rebound_regime_state(closes)
        self.assertFalse(out["ok"])
        self.assertIs(out["above"], False)

    def test_fresh_cross_passes(self):
        """刚上穿MA20（≤5个交易日内）→ 反弹首周，放行。"""
        for since in range(REGIME_WINDOW_DAYS + 1):
            out = rebound_regime_state(_series(since))
            self.assertTrue(out["ok"], f"days_since={since} 应放行: {out}")
            self.assertEqual(out["days_since_cross"], since)

    def test_stale_cross_blocked(self):
        """上穿超过5个交易日 → 反弹走老，拦截。"""
        out = rebound_regime_state(_series(REGIME_WINDOW_DAYS + 1))
        self.assertFalse(out["ok"])
        self.assertTrue(out["above"])

    def test_never_crossed_blocked(self):
        """从未上穿（单边缓涨但始终贴MA20下方爬行被截断序列）→ 无上穿记录拦截。"""
        # 全程缓跌后横盘：仍在 MA20 下方
        closes = [100.0 - i * 0.2 for i in range(40)]
        out = rebound_regime_state(closes)
        self.assertFalse(out["ok"])


if __name__ == "__main__":
    unittest.main()
