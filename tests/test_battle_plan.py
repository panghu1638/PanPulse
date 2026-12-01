import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import battle_plan
import decision_engine


class BattlePlanUniverseTests(unittest.TestCase):
    def test_actual_boards_define_the_decision_universe_when_available(self):
        states = decision_engine.build_decision_states(
            [
                {
                    "sector": "半导体",
                    "ts_code": "512480.SH",
                    "name": "半导体ETF",
                    "etf_net_inflow_5d_yi": 8.0,
                },
                {
                    "sector": "农业",
                    "ts_code": "159825.SZ",
                    "name": "农业ETF",
                    "etf_net_inflow_5d_yi": 3.0,
                },
            ],
            {
                "direct_sector_funds": {
                    "status": "ready",
                    "items": [{
                        "sector": "半导体",
                        "board_name": "半导体",
                        "board_code": "BK1036",
                        "board_kind": "industry",
                        "is_dynamic": False,
                        "pct_chg": 2.5,
                        "up_ratio": 78.0,
                        "today_net_yi": 20.0,
                        "five_day_net_yi": 35.0,
                        "ten_day_net_yi": 50.0,
                        "state": "sustained_inflow",
                        "state_label": "持续流入",
                    }],
                },
            },
            None,
        )

        self.assertEqual([item["sector"] for item in states], ["半导体"])
        self.assertEqual(states[0]["name"], "半导体")
        self.assertEqual(states[0]["board_code"], "BK1036")
        self.assertEqual(states[0]["etf_code"], "512480.SH")
        self.assertEqual(states[0]["etf_name"], "半导体ETF")

    def test_sustained_actual_board_flow_is_mainline_without_etf_input(self):
        states = decision_engine.build_decision_states(
            [],
            {
                "direct_sector_funds": {
                    "status": "ready",
                    "items": [{
                        "sector": "半导体",
                        "board_name": "半导体",
                        "board_code": "BK1036",
                        "board_kind": "industry",
                        "is_dynamic": False,
                        "pct_chg": 2.5,
                        "up_ratio": 78.0,
                        "today_net_yi": 20.0,
                        "five_day_net_yi": 35.0,
                        "ten_day_net_yi": 50.0,
                        "state": "sustained_inflow",
                        "state_label": "持续流入",
                    }],
                },
            },
            None,
        )

        self.assertEqual(states[0]["decision_state"], "mainline")
        self.assertEqual(states[0]["decision_label"], "共振确认")

    def test_vehicle_boards_share_one_decision_slot_without_summing_funds(self):
        states = decision_engine.build_decision_states(
            [],
            {
                "direct_sector_funds": {
                    "status": "ready",
                    "items": [
                        {
                            "sector": "乘用车",
                            "board_code": "BK1262",
                            "board_kind": "industry",
                            "is_dynamic": False,
                            "pct_chg": 3.24,
                            "up_ratio": 100.0,
                            "today_net_yi": 10.79,
                            "five_day_net_yi": 20.55,
                            "state": "active_reflow",
                        },
                        {
                            "sector": "汽车整车",
                            "board_code": "BK1029",
                            "board_kind": "theme",
                            "is_dynamic": True,
                            "pct_chg": 2.77,
                            "up_ratio": 92.3,
                            "today_net_yi": 14.03,
                            "five_day_net_yi": 27.72,
                            "state": "active_reflow",
                        },
                        {
                            "sector": "商用车",
                            "board_code": "BK1264",
                            "board_kind": "industry",
                            "is_dynamic": True,
                            "pct_chg": 2.38,
                            "up_ratio": 85.7,
                            "today_net_yi": 2.80,
                            "five_day_net_yi": 6.27,
                            "state": "active_reflow",
                        },
                        {
                            "sector": "汽车零部件",
                            "board_code": "BK0481",
                            "board_kind": "industry",
                            "is_dynamic": False,
                            "pct_chg": -1.24,
                            "up_ratio": 35.1,
                            "today_net_yi": -10.55,
                            "five_day_net_yi": -30.76,
                            "state": "active_retreat",
                        },
                    ],
                },
            },
            None,
        )

        by_sector = {item["sector"]: item for item in states}
        self.assertEqual(set(by_sector), {"乘用车", "汽车零部件"})
        self.assertEqual(by_sector["乘用车"]["direct_today_net_yi"], 10.79)
        self.assertEqual(by_sector["乘用车"]["direct_five_day_net_yi"], 20.55)

    def test_concept_aliases_do_not_duplicate_fixed_decision_directions(self):
        states = decision_engine.build_decision_states(
            [],
            {
                "direct_sector_funds": {
                    "status": "ready",
                    "items": [
                        {
                            "sector": "白酒",
                            "board_code": "BK0477A",
                            "is_dynamic": False,
                            "pct_chg": 2.5,
                            "up_ratio": 80.0,
                            "today_net_yi": 6.0,
                            "five_day_net_yi": 8.0,
                        },
                        {
                            "sector": "酿酒概念",
                            "board_code": "BK0477B",
                            "is_dynamic": True,
                            "pct_chg": 2.8,
                            "up_ratio": 85.0,
                            "today_net_yi": 9.0,
                            "five_day_net_yi": 12.0,
                        },
                        {
                            "sector": "消费电子",
                            "board_code": "BK1036A",
                            "is_dynamic": False,
                            "pct_chg": -4.3,
                            "up_ratio": 20.0,
                            "today_net_yi": -20.0,
                            "five_day_net_yi": -30.0,
                        },
                        {
                            "sector": "消费电子概念",
                            "board_code": "BK1036B",
                            "is_dynamic": True,
                            "pct_chg": -4.6,
                            "up_ratio": 18.0,
                            "today_net_yi": -25.0,
                            "five_day_net_yi": -35.0,
                        },
                    ],
                },
            },
            None,
        )

        by_sector = {item["sector"]: item for item in states}
        self.assertEqual(set(by_sector), {"白酒", "消费电子"})
        self.assertEqual(by_sector["白酒"]["direct_today_net_yi"], 6.0)
        self.assertEqual(by_sector["消费电子"]["direct_today_net_yi"], -20.0)

    def test_only_fixed_actual_boards_enter_execution_candidates(self):
        items = battle_plan._classify_items([
            {
                "sector": "DRG/DIP",
                "board_code": "BK1054",
                "decision_state": "reflow",
                "current_sector_pct": 3.11,
                "is_dynamic": True,
            },
            {
                "sector": "乘用车",
                "board_code": "BK1262",
                "decision_state": "reflow",
                "current_sector_pct": 1.59,
                "is_dynamic": False,
            },
            {
                "sector": "养殖",
                "decision_state": "reflow",
                "current_sector_pct": 1.16,
                "is_dynamic": False,
            },
            {
                "sector": "房地产",
                "decision_state": "repair",
                "current_sector_pct": 0.60,
                "is_dynamic": False,
            },
        ], market_tier=0)

        execution_items = battle_plan._execution_items(items)

        self.assertEqual(
            {item["sector"]: item["search_code"] for item in execution_items},
            {"乘用车": "884099"},
        )

    def test_decision_state_preserves_dynamic_board_metadata(self):
        states = decision_engine.build_decision_states(
            [],
            {
                "direct_sector_funds": {
                    "status": "ready",
                    "items": [{
                        "sector": "DRG/DIP",
                        "board_code": "BK1054",
                        "board_kind": "theme",
                        "is_dynamic": True,
                        "pct_chg": 3.11,
                        "up_ratio": 78.0,
                    }],
                },
            },
            None,
        )

        self.assertTrue(states[0]["is_dynamic"])
        self.assertEqual(states[0]["board_kind"], "theme")


if __name__ == "__main__":
    unittest.main()
