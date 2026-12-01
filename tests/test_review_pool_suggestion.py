import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from reviews_api import _build_pool_suggestion


REPAIR_MARKET = {
    "suggested_emotion": "修复期",
    "market_structure_label": "科技右侧修复",
    "market_structure_detail": "科技链先行，宽基ETF回流",
}


def holding_item(**overrides):
    payload = {
        "latest_position_status": "holding",
        "active_stop_price": 98,
        "auto_current_price": 99.5,
        "auto_stop_triggered": 0,
        "stop_order_confirmed": 1,
        "logic_status": "valid",
        "risk_score": 0,
    }
    payload.update(overrides)
    return payload


class ReviewPoolSuggestionTests(unittest.TestCase):
    def test_invalid_logic_repair_context_reduces_instead_of_sells(self):
        action, label, reason = _build_pool_suggestion(
            holding_item(logic_status="invalid", risk_score=100),
            REPAIR_MARKET,
        )
        self.assertEqual(action, "reduce")
        self.assertEqual(label, "先减不清")
        self.assertIn("防守价未破", reason)

    def test_invalid_logic_without_repair_still_sells(self):
        action, _, _ = _build_pool_suggestion(
            holding_item(logic_status="invalid", risk_score=100),
            {"suggested_emotion": "退潮期"},
        )
        self.assertEqual(action, "sell")

    def test_triggered_stop_still_forces_sell(self):
        action, _, reason = _build_pool_suggestion(
            holding_item(auto_current_price=97.9, auto_stop_triggered=1),
            REPAIR_MARKET,
        )
        self.assertEqual(action, "sell")
        self.assertIn("触发防守价", reason)

    def test_medium_risk_in_repair_context_becomes_rebound_observation(self):
        action, label, _ = _build_pool_suggestion(
            holding_item(risk_score=68),
            REPAIR_MARKET,
        )
        self.assertEqual(action, "hold")
        self.assertEqual(label, "反弹观察")

    def test_latest_close_breaking_stop_overrides_hold(self):
        """没跑智能复盘的持仓（auto_current_price 空）：池行注入的当日收盘
        破位同样触发清仓建议——与左栏账户风险闸门同口径（2026-09-18 二轮）。"""
        action, label, reason = _build_pool_suggestion(
            holding_item(auto_current_price=None, latest_close=97.5),
            REPAIR_MARKET,
        )
        self.assertEqual(action, "sell")
        self.assertIn("机械止损优先", reason)

    def test_latest_close_intact_falls_back_to_auto_price(self):
        action, _, _ = _build_pool_suggestion(
            holding_item(auto_current_price=99.5, latest_close=99.8),
            REPAIR_MARKET,
        )
        self.assertEqual(action, "hold")


if __name__ == "__main__":
    unittest.main()
