"""次日交易建议卡判定依据回归（2026-10-18 复盘卡审查 P1/P2）。

锁四件事：
1. 指数/杠杆硬否决的理由必须进入可见区（前端只渲染前 6 条）；
2. 主线解封理由不能被第 7 条截掉；
3. ETF 负向文案不再与「宽基ETF净流入」表面打架；
4. 涨跌家数带平盘、结构判断带 detail。
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import tushare_client as tc


def market(**overrides):
    m = {
        "limit_down": 10,
        "operation_score": 56,
        "up": 3301,
        "down": 2128,
        "flat": 138,
        "amount_percentile": 20.0,
        "limit_down_history": [
            {"count": 19}, {"count": 8}, {"count": 11}, {"count": 26}, {"count": 10},
        ],
        "sector_flow_validation": [],
        "market_structure_label": "宽基托底",
        "market_structure_detail": (
            "宽基ETF先托底，市场还在等待主线确认；上证仍在20日线下，整体仍按修复段看"
        ),
        "margin_leverage_risk": {
            "status": "ready",
            "range_days": 5,
            "cumulative_financing_change_yi": -331.87,
            "relation_label": "共振走弱",
            "risk_level": "defense",
            "risk_label": "持续去杠杆",
        },
        "market_fund_behavior": {
            "status": "ready",
            "range_days": 5,
            "main_5d_yi": -1422.25,
            "etf_5d_yi": 855.37,
            "state_5d_label": "大单流出 · 宽基ETF部分承接",
        },
        "sh_index_risk": {
            "status": "ready",
            "risk_level": "defense",
            "risk_label": "跌破20日线",
            "close": 3716.28,
            "ma5": 3757.82,
            "ma10": 3791.11,
            "ma20": 3847.74,
        },
        "confirmed_mainlines": [],
    }
    m.update(overrides)
    return m


class TomorrowPlanReasonsTests(unittest.TestCase):
    def test_high_heat_below_ma20_still_counts_as_repair(self):
        m = market(
            **{"limit_up": 82},
            limit_down=6,
            limit_down_history=[{"count": 6}, {"count": 6}],
            operation_score=83,
            amount_percentile=85.0,
            suggested_emotion="修复期",
            sh_index_risk={
                "status": "ready",
                "risk_level": "defense",
                "risk_label": "跌破20日线",
                "below_ma20": True,
                "close": 3716.28,
                "ma5": 3757.82,
                "ma10": 3791.11,
                "ma20": 3847.74,
            },
            margin_leverage_risk={
                "status": "ready",
                "range_days": 5,
                "cumulative_financing_change_yi": 10.0,
                "relation_label": "共振走强",
                "risk_level": "normal",
                "risk_label": "杠杆资金平稳",
            },
            market_fund_behavior={
                "status": "ready",
                "range_days": 5,
                "main_net_yi": 100.0,
                "etf_broad_net_yi": 100.0,
                "main_5d_yi": 100.0,
                "etf_5d_yi": 100.0,
                "state_5d_label": "资金回流",
            },
            short_term_relay={"state": "strengthening"},
        )

        self.assertEqual(tc._classify_market_phase(m)[0], "修复期")

    def test_index_defense_ladder_unlocks_on_hot_repair_day(self):
        plan = tc._build_tomorrow_plan(market(
            **{"limit_up": 82},
            limit_down=6,
            limit_down_history=[{"count": 6}, {"count": 6}],
            operation_score=83,
            amount_percentile=85.0,
            suggested_emotion="修复期",
            confirmed_mainlines=[{"name": "可控核聚变"}],
            sh_index_risk={
                "status": "ready",
                "risk_level": "defense",
                "risk_label": "跌破20日线",
                "below_ma20": True,
                "close": 3716.28,
                "ma5": 3757.82,
                "ma10": 3791.11,
                "ma20": 3847.74,
            },
            margin_leverage_risk={
                "status": "ready",
                "range_days": 5,
                "cumulative_financing_change_yi": 10.0,
                "relation_label": "共振走强",
                "risk_level": "normal",
                "risk_label": "杠杆资金平稳",
            },
        ))

        self.assertEqual(plan["permission"], "trial")
        self.assertEqual(plan["max_position_pct"], 10)

    def test_index_defense_reason_in_visible_six(self):
        plan = tc._build_tomorrow_plan(market())
        visible = plan["reasons"][:6]
        self.assertEqual(plan["permission"], "forbidden")
        self.assertTrue(any("上证3716.28跌破20日线" in r and "MA20 3847.74" in r for r in visible))

    def test_index_defense_unlocks_when_all_conditions_pass(self):
        plan = tc._build_tomorrow_plan(market(
            limit_down=6,
            limit_down_history=[{"count": 6}, {"count": 6}],
            suggested_emotion="修复期",
            confirmed_mainlines=[{"name": "可控核聚变"}],
            **{"limit_up": 73},
            margin_leverage_risk={
                "status": "ready", "range_days": 5,
                "cumulative_financing_change_yi": 10.0,
                "relation_label": "共振走强", "risk_level": "normal",
                "risk_label": "杠杆资金平稳",
            },
        ))
        self.assertEqual(plan["permission"], "trial")
        self.assertEqual(plan["max_position_pct"], 10)
        self.assertTrue(any("指数防守阶梯解锁" in r for r in plan["permission_reasons"]))

    def test_index_defense_forbidden_when_phase_not_repair_or_advance(self):
        plan = tc._build_tomorrow_plan(market(
            limit_down=6,
            limit_down_history=[{"count": 6}, {"count": 6}],
            suggested_emotion="混沌期",
            confirmed_mainlines=[{"name": "可控核聚变"}],
            **{"limit_up": 73},
            margin_leverage_risk={
                "status": "ready", "range_days": 5,
                "cumulative_financing_change_yi": 10.0,
                "relation_label": "共振走强", "risk_level": "normal",
                "risk_label": "杠杆资金平稳",
            },
        ))
        self.assertEqual(plan["permission"], "forbidden")
        self.assertEqual(plan["max_position_pct"], 0)
        self.assertIn("上证3716.28 收在MA20下方（MA20 3847.74）", plan["permission_reasons"])
        self.assertTrue(any("阶梯未解锁" in r for r in plan["permission_reasons"]))

    def test_index_defense_forbidden_when_limit_up_below_70(self):
        plan = tc._build_tomorrow_plan(market(
            limit_down=6,
            limit_down_history=[{"count": 6}, {"count": 6}],
            suggested_emotion="修复期",
            confirmed_mainlines=[{"name": "可控核聚变"}],
            **{"limit_up": 69},
            margin_leverage_risk={
                "status": "ready", "range_days": 5,
                "cumulative_financing_change_yi": 10.0,
                "relation_label": "共振走强", "risk_level": "normal",
                "risk_label": "杠杆资金平稳",
            },
        ))
        self.assertEqual(plan["permission"], "forbidden")
        self.assertEqual(plan["max_position_pct"], 0)

    def test_index_defense_forbidden_without_confirmed_mainline(self):
        plan = tc._build_tomorrow_plan(market(
            limit_down=6,
            limit_down_history=[{"count": 6}, {"count": 6}],
            suggested_emotion="修复期",
            **{"limit_up": 73},
        ))
        self.assertEqual(plan["permission"], "forbidden")
        self.assertEqual(plan["max_position_pct"], 0)
        self.assertIn("板块确认 0 个", plan["permission_reasons"])

    def test_leverage_defense_still_forbids_all_positions(self):
        plan = tc._build_tomorrow_plan(market(
            limit_down=6,
            limit_down_history=[{"count": 6}, {"count": 6}],
            suggested_emotion="修复期",
            confirmed_mainlines=[{"name": "可控核聚变"}],
            **{"limit_up": 73},
            sh_index_risk={
                "status": "ready", "risk_level": "normal", "risk_label": "站上5/10/20日线",
                "close": 3900.0, "ma5": 3850.0, "ma10": 3800.0, "ma20": 3750.0,
            },
        ))
        self.assertEqual(plan["permission"], "forbidden")
        self.assertEqual(plan["max_position_pct"], 0)
        self.assertTrue(any("杠杆防线全禁" in r for r in plan["permission_reasons"]))

    def test_leverage_reason_carries_defense_label(self):
        plan = tc._build_tomorrow_plan(market())
        self.assertTrue(any("（持续去杠杆）" in r for r in plan["reasons"][:6]))

    def test_breadth_includes_flat(self):
        plan = tc._build_tomorrow_plan(market())
        self.assertIn("平盘138家", plan["reasons"][0])

    def test_structure_reason_keeps_ma20_caveat(self):
        plan = tc._build_tomorrow_plan(market())
        self.assertTrue(any("结构判断：宽基托底" in r and "上证仍在20日线下" in r
                            for r in plan["reasons"][:6]))

    def test_etf_negative_branch_symmetric_with_sector_board(self):
        plan = tc._build_tomorrow_plan(market())
        joined = "；".join(plan["reasons"])
        self.assertIn("板块资金持续性榜暂无同时满足5日资金与价格确认的方向", joined)
        self.assertNotIn("ETF近5日资金尚未得到板块价格", joined)

    def test_mainline_reason_survives_six_cap(self):
        plan = tc._build_tomorrow_plan(market(
            margin_leverage_risk={
                "status": "ready", "range_days": 5,
                "cumulative_financing_change_yi": 10.0,
                "relation_label": "共振走强", "risk_level": "normal",
                "risk_label": "杠杆资金平稳",
            },
            sh_index_risk={
                "status": "ready", "risk_level": "normal", "risk_label": "站上5/10/20日线",
                "close": 3900.0, "ma5": 3850.0, "ma10": 3800.0, "ma20": 3750.0,
            },
            confirmed_mainlines=[{"name": "PCB"}],
        ))
        self.assertEqual(plan["permission"], "trial")
        self.assertTrue(any("板块主线确认：PCB" in r for r in plan["reasons"][:6]))

    def test_index_risk_reason_helper_all_levels(self):
        risk = {"close": 3800.0, "ma5": 3810.0, "ma10": 3820.0, "ma20": 3830.0}
        self.assertIn("MA20 3830.00", tc._index_risk_reason("defense", risk))
        self.assertIn("MA10 3820.00", tc._index_risk_reason("risk", risk))
        self.assertIn("MA5 3810.00", tc._index_risk_reason("caution", risk))
        self.assertIsNone(tc._index_risk_reason("normal", risk))


if __name__ == "__main__":
    unittest.main()
