import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))

import decision_engine


def direct_item(sector: str, state: str = "sustained_inflow") -> dict:
    return {
        "sector": sector,
        "board_code": f"BK-{sector}",
        "board_kind": "theme",
        "taxonomy_level": "parent",
        "state": state,
        "state_label": "持续流入",
        "today_net_yi": 5,
        "five_day_net_yi": 10,
        "ten_day_net_yi": 20,
        "pct_chg": 2.0,
        "up_ratio": 60,
        "amount_yi": 100,
    }


class EtfSurrogateTests(unittest.TestCase):
    def test_concept_board_matches_theme_etf(self):
        """CPO 板名对不上标准行业键 → 主题关键词挂通信代表 ETF，窗口与流量取代理源。"""
        validation = [{
            "sector": "通信", "ts_code": "515880.SH", "name": "通信ETF",
            "etf_net_inflow_5d_yi": 8.5,
        }]
        states = decision_engine.build_decision_states(
            validation, None, {"items": []},
            {"status": "ready", "items": [direct_item("CPO")]},
        )
        self.assertEqual(len(states), 1)
        item = states[0]
        self.assertEqual(item["etf_code"], "515880.SH")
        self.assertEqual(item["etf_name"], "通信ETF")
        self.assertEqual(item["etf_match"], "theme")
        self.assertAlmostEqual(item["recent_etf_flow_yi"], 8.5)
        self.assertEqual(item["etf_flow_window"], "5日")

    def test_exact_sector_keeps_exact_match(self):
        validation = [{
            "sector": "通信", "ts_code": "515880.SH", "name": "通信ETF",
            "etf_net_inflow_5d_yi": 8.5,
        }]
        states = decision_engine.build_decision_states(
            validation, None, {"items": []},
            {"status": "ready", "items": [direct_item("通信")]},
        )
        self.assertEqual(states[0]["etf_match"], "exact")

    def test_family_fallback_uses_repair_window(self):
        """机械板无关键词命中 → 家族默认机器人；验证源无该键时取低位修复源（3日口径）。"""
        repair_items = [{
            "sector": "机器人", "ts_code": "159530.SZ", "name": "机器人ETF",
            "flow_3d_yi": -2.1,
        }]
        states = decision_engine.build_decision_states(
            [], None, {"items": repair_items},
            {"status": "ready", "items": [direct_item("机械")]},
        )
        item = states[0]
        self.assertEqual(item["etf_code"], "159530.SZ")
        self.assertEqual(item["etf_match"], "family")
        self.assertAlmostEqual(item["recent_etf_flow_yi"], -2.1)
        self.assertEqual(item["etf_flow_window"], "3日")

    def test_interconnect_board_is_compute_not_copper(self):
        """铜缆高速连接是算力互连不是铜矿：通信规则必须先于资源类裸词命中。"""
        resolved = decision_engine._surrogate_etf_sector("铜缆高速连接")
        self.assertEqual(resolved, ("通信", "theme"))

    def test_pharma_boards_never_land_on_chemical_etf(self):
        """化学制药/CAR-T 是医药：医药规则先于化工，裸词 ar 也不许吸走 CAR-T。"""
        self.assertEqual(decision_engine._surrogate_etf_sector("化学制药"), ("创新药", "theme"))
        self.assertEqual(decision_engine._surrogate_etf_sector("CAR-T细胞疗法"), ("创新药", "theme"))

    def test_wind_board_maps_to_power_etf(self):
        """无风电主题 ETF：风电板按电力 ETF 验证（用户口径：风电=电力ETF）。"""
        self.assertEqual(decision_engine._surrogate_etf_sector("风电"), ("电力", "theme"))
        self.assertEqual(decision_engine._surrogate_etf_sector("海上风电"), ("电力", "theme"))

    def test_heterogeneous_families_stay_unmatched(self):
        """资源周期家族不设默认：找不到主题键就留空，不硬凑别的行业 ETF。"""
        self.assertIsNone(decision_engine._surrogate_etf_sector("其他未知方向"))


if __name__ == "__main__":
    unittest.main()
