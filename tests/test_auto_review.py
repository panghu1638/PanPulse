import json
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from auto_review import build_auto_review_draft


def make_kline(count=40):
    rows = []
    for index in range(count):
        close = 80 + index * 0.5
        rows.append({
            "date": f"2026-06-{index + 1:02d}",
            "open": close - 0.2,
            "high": close + 1,
            "low": close - 1,
            "close": close,
        })
    return rows


def market(permission="normal", repair=False):
    payload = {
        "tomorrow_plan": {
            "permission": permission,
            "label": "允许正常试仓" if permission == "normal" else "禁止新开仓",
            "max_position_pct": 40 if permission == "normal" else 0,
        },
        "sector_flow_validation": [{
            "sector": "通信",
            "validation_group": "confirmed",
            "signal_label": "持续共振",
        }],
    }
    if repair:
        payload.update({
            "suggested_emotion": "修复期",
            "market_structure_label": "科技右侧修复",
            "market_structure_detail": "半导体先行，科创/创业宽基回流",
        })
    return payload


SETTINGS = {
    "account_equity_yuan": 650000,
    "available_cash_yuan": 100000,
}
PROFILE = {"asset_type": "stock", "sector": "通信"}


class AutoReviewTests(unittest.TestCase):
    def test_holding_stop_never_moves_down(self):
        draft = build_auto_review_draft(
            quote={"close": 99.5, "asset_type": "stock", "trade_date": "2026-07-17"},
            kline=make_kline(),
            market=market(),
            review={
                "position_status": "holding", "holding_shares": 1000,
                "holding_cost": 95, "stop_price": 98,
                "risk_budget_pct": 0.5, "logic_status": "valid",
            },
            risk_settings=SETTINGS,
            profile=PROFILE,
            account_gate_closed=False,
            account_gate_reasons=[],
        )
        self.assertGreaterEqual(draft["auto_stop_price"], 98)

    def test_breached_holding_stop_forces_sell(self):
        draft = build_auto_review_draft(
            quote={"close": 99.5, "asset_type": "stock", "trade_date": "2026-07-17"},
            kline=make_kline(),
            market=market(),
            review={
                "position_status": "holding", "holding_shares": 1000,
                "holding_cost": 110, "stop_price": 100,
                "risk_budget_pct": 0.5, "logic_status": "valid",
            },
            risk_settings=SETTINGS,
            profile=PROFILE,
            account_gate_closed=False,
            account_gate_reasons=[],
        )
        self.assertTrue(draft["auto_stop_triggered"])
        self.assertEqual(draft["auto_action"], "sell")
        self.assertNotIn("1R", draft["auto_execution_plan"])

    def test_invalid_logic_in_repair_market_prefers_reduce(self):
        draft = build_auto_review_draft(
            quote={"close": 99.5, "asset_type": "stock", "trade_date": "2026-07-17"},
            kline=make_kline(),
            market=market(repair=True),
            review={
                "position_status": "holding", "holding_shares": 1000,
                "holding_cost": 95, "stop_price": 98,
                "risk_budget_pct": 0.5, "logic_status": "invalid",
            },
            risk_settings=SETTINGS,
            profile=PROFILE,
            account_gate_closed=False,
            account_gate_reasons=[],
        )
        self.assertEqual(draft["auto_action"], "reduce")
        self.assertIn("修复段", draft["auto_summary"])

    def test_closed_market_gate_gives_watch_item_zero_shares(self):
        draft = build_auto_review_draft(
            quote={"close": 99.5, "asset_type": "stock", "trade_date": "2026-07-17"},
            kline=make_kline(),
            market=market("forbidden"),
            review=None,
            risk_settings=SETTINGS,
            profile=PROFILE,
            account_gate_closed=False,
            account_gate_reasons=[],
        )
        self.assertEqual(draft["auto_max_shares"], 0)
        self.assertEqual(draft["auto_action"], "observe")

    def test_account_gate_overrides_normal_market(self):
        draft = build_auto_review_draft(
            quote={"close": 99.5, "asset_type": "stock", "trade_date": "2026-07-17"},
            kline=make_kline(),
            market=market("normal"),
            review=None,
            risk_settings=SETTINGS,
            profile=PROFILE,
            account_gate_closed=True,
            account_gate_reasons=["当日亏损触发熔断"],
        )
        self.assertEqual(draft["auto_market_permission"], "forbidden")
        self.assertEqual(draft["auto_max_shares"], 0)

    def test_holding_without_shares_keeps_holding_protections(self):
        """库内唯一持仓行 holding_shares 即为 NULL（2026-09-18 二轮 P1）：
        持仓身份只认 position_status——防守价禁自动下调、动作按持仓口径，
        不再被当观察票；股数类建议降级并提示补录。"""
        draft = build_auto_review_draft(
            quote={"close": 99.5, "asset_type": "stock", "trade_date": "2026-07-17"},
            kline=make_kline(),
            market=market(),
            review={
                "position_status": "holding",
                "holding_cost": 95, "stop_price": 98,
                "risk_budget_pct": 0.5, "logic_status": "valid",
            },
            risk_settings=SETTINGS,
            profile=PROFILE,
            account_gate_closed=False,
            account_gate_reasons=[],
        )
        self.assertEqual(draft["auto_action"], "hold")
        self.assertGreaterEqual(draft["auto_stop_price"], 98)
        self.assertTrue(any("股数" in reason for reason in json.loads(draft["auto_warnings"])))

    def test_holding_without_shares_breach_still_sells(self):
        draft = build_auto_review_draft(
            quote={"close": 99.5, "asset_type": "stock", "trade_date": "2026-07-17"},
            kline=make_kline(),
            market=market(),
            review={
                "position_status": "holding",
                "holding_cost": 110, "stop_price": 100,
                "risk_budget_pct": 0.5, "logic_status": "valid",
            },
            risk_settings=SETTINGS,
            profile=PROFILE,
            account_gate_closed=False,
            account_gate_reasons=[],
        )
        self.assertEqual(draft["auto_action"], "sell")
        self.assertEqual(draft["auto_stop_triggered"], 1)

    # ---- 强制卖出（2026-11-03 护栏补强建议3）：与前端 discipline.ts 同口径 ----
    # 5% 止损：close <= cost*0.95；时间止损：持有交易日数 >= max_holding_days
    # 且 close <= cost。优先级高于修复期「先减不清」，触发即清仓。

    def _draft(self, review_extra, quote_close=99.5, repair=False, market_permission="normal"):
        review = {
            "position_status": "holding", "holding_shares": 1000,
            "holding_cost": 100, "stop_price": 90,
            "risk_budget_pct": 0.5, "logic_status": "valid",
        }
        review.update(review_extra)
        return build_auto_review_draft(
            quote={"close": quote_close, "asset_type": "stock", "trade_date": "2026-07-17"},
            kline=make_kline(),
            market=market(permission=market_permission, repair=repair),
            review=review,
            risk_settings=SETTINGS,
            profile=PROFILE,
            account_gate_closed=False,
            account_gate_reasons=[],
        )

    def test_five_pct_loss_forces_sell_even_in_repair(self):
        """-5% 止损触发（99.5 <= 110*0.95=104.5）：修复期+逻辑失效
        （先减不清场景）也必须清仓，优先级压过先减不清。"""
        draft = self._draft(
            {"holding_cost": 110, "logic_status": "invalid"},  # 99.5 <= 110*0.95=104.5 ✓
            repair=True,
        )
        self.assertEqual(draft["auto_action"], "sell")
        self.assertIn("95%", draft["auto_summary"])
        # 口径锁定：-5% 是独立的价格止损信号，不是破防守（stop_price=90 未破）
        self.assertEqual(draft["auto_stop_triggered"], 0)

    def test_five_pct_loss_above_threshold_keeps_reduce_in_repair(self):
        """未到 -5%（close=106 > 110*0.95=104.5）：修复期先减不清照旧生效。"""
        draft = self._draft(
            {"holding_cost": 110, "logic_status": "invalid"}, quote_close=106, repair=True,
        )
        self.assertEqual(draft["auto_action"], "reduce")

    def test_time_stop_forces_sell_at_max_holding_days(self):
        """持有到期（40个交易日 >= max 2）仍未站上成本（99.5<=100）→ 清仓；
        不破防守（90）也不到 -5%（99.5>95），只可能由时间止损触发。"""
        draft = self._draft({"entry_date": "2026-06-01", "max_holding_days": 2})
        self.assertEqual(draft["auto_action"], "sell")
        self.assertIn("时间止损", draft["auto_summary"])

    def test_time_stop_waived_when_above_cost_or_within_days(self):
        """未触发时间止损的两种形态：站上成本 / 持有天数未到 → 不清仓。"""
        above_cost = self._draft({"entry_date": "2026-06-01", "max_holding_days": 2}, quote_close=101)
        self.assertNotEqual(above_cost["auto_action"], "sell")
        within_days = self._draft({"entry_date": "2026-06-01", "max_holding_days": 60})
        self.assertNotEqual(within_days["auto_action"], "sell")


if __name__ == "__main__":
    unittest.main()
