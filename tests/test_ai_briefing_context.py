"""AI 简报上下文提取单测：资金方向画面与空字段修复。

锚点（2026-08-15 审查）：旧 extract_context 直接截 items[:12] 且读
today_net_yi/five_day_net_yi（判词引擎里恒为 None，真实数据在 direct_*），
模型一直在看空资金字段的板块列表；快照概念板（无数据）还会挤占上下文。
"""
from __future__ import annotations

import unittest
from unittest import mock

import ai_briefing


def _item(**kw):
    base = {
        "sector": "测试板", "family": "测试族", "family_state": None,
        "decision_state": "mainline", "decision_label": "共振确认",
        "current_sector_pct": 2.0,
        "large_order_net_yi": None, "direct_today_net_yi": 10.0,
        "direct_five_day_net_yi": 20.0, "flow_rate_5d_pct": 5.0,
        "relative_strength_5d": 1.0, "amount_yi": 400.0,
        "family_member_count": 1,
    }
    base.update(kw)
    return base


class BriefingDirectionTest(unittest.TestCase):
    def test_side_by_family_state_prevents_cross_column(self):
        # 家族=主线时，其撤退成员板不占防御席位
        items = [
            _item(sector="通信", family="通信算力", family_state="mainline",
                  decision_state="mainline"),
            _item(sector="AI应用", family="通信算力", family_state="mainline",
                  decision_state="retreat", direct_today_net_yi=-5.0,
                  direct_five_day_net_yi=-141.0, flow_rate_5d_pct=-11.6),
        ]
        result = ai_briefing._briefing_direction_items(items)
        self.assertEqual(len(result["offense"]), 1)
        self.assertEqual(result["defense"], [])

    def test_evidence_filter_and_verdict_rank(self):
        # 无资金/强弱数据的快照板不进列表；共振确认排在被动承接前
        items = [
            _item(sector="无数据板", family="族A", decision_state="distribution",
                  large_order_net_yi=None, direct_today_net_yi=None,
                  direct_five_day_net_yi=None, flow_rate_5d_pct=None,
                  relative_strength_5d=None),
            _item(sector="承接板", family="族B", family_state="mainline",
                  decision_state="absorption",
                  direct_today_net_yi=1.0, flow_rate_5d_pct=20.0),
            _item(sector="确认板", family="族C", decision_state="mainline",
                  direct_today_net_yi=3.0, flow_rate_5d_pct=3.0),
        ]
        result = ai_briefing._briefing_direction_items(items)
        self.assertEqual([i["sector"] for i in result["offense"]], ["确认板", "承接板"])
        self.assertEqual(result["defense"], [])

    def test_defense_sorted_worst_first(self):
        items = [
            _item(sector="小额撤退", family="族A", family_state="retreat",
                  decision_state="retreat", direct_today_net_yi=-1.0,
                  direct_five_day_net_yi=-2.0, flow_rate_5d_pct=-3.0),
            _item(sector="大额撤退", family="族B", family_state="retreat",
                  decision_state="retreat", direct_today_net_yi=-49.0,
                  direct_five_day_net_yi=-21.0, flow_rate_5d_pct=-9.0),
        ]
        result = ai_briefing._briefing_direction_items(items)
        self.assertEqual([i["sector"] for i in result["defense"]], ["大额撤退", "小额撤退"])


class ExtractContextTest(unittest.TestCase):
    def test_money_fields_not_null_and_split_keys(self):
        items = [_item(sector="通信", family="通信算力", family_state="mainline")]
        with mock.patch("market_verdict.get_market_verdict", return_value={}), \
             mock.patch("decision_engine.get_decision_workbench",
                        return_value={"items": items}):
            context = ai_briefing.extract_context("2026-08-14")
        self.assertIn("attack_sectors", context)
        self.assertIn("defense_sectors", context)
        self.assertNotIn("sectors", context)
        attack = context["attack_sectors"][0]
        # 旧实现的 today_net_yi/five_day_net_yi 恒为 None；现在从 direct_* 取数
        self.assertEqual(attack["today_net_yi"], 10.0)
        self.assertEqual(attack["five_day_net_yi"], 20.0)
        self.assertEqual(attack["flow_rate_5d_pct"], 5.0)


if __name__ == "__main__":
    unittest.main()
