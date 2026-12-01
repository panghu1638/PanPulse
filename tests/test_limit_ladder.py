import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))

from limit_ladder_screener import select_ladder_picks


def _stock(sym, name, streak, *, turnover=5.0, opens=0, first="09:35",
           mv=30.0, theme=None, industry=None, amount=3.0, seal=1.0, price=10.0):
    return {
        "symbol": sym, "name": name, "streak": streak,
        "turnover_pct": turnover, "open_count": opens,
        "first_limit_time": first, "float_mv_yi": mv,
        "concept": theme, "industry": industry,
        "amount_yi": amount, "sealed_amount_yi": seal, "price": price,
    }


class GateTest(unittest.TestCase):
    def test_frozen_market_blocks(self):
        """冰点门控：涨停<40家且无4板高度 → 零出票。"""
        pool = [_stock("600001", "甲", 1), _stock("600002", "乙", 2)]
        out = select_ladder_picks(pool)
        self.assertFalse(out["gate"]["ok"])
        self.assertEqual(out["picks"], [])

    def test_width_gate_passes(self):
        """宽度门：凑足40家涨停（无高度）→ 放行。"""
        pool = [_stock(f"6000{i:02d}", f"股{i}", 1, theme="同题") for i in range(40)]
        pool.append(_stock("600100", "龙头", 2, theme="同题"))
        out = select_ladder_picks(pool)
        self.assertTrue(out["gate"]["ok"])

    def test_height_gate_passes(self):
        """高度门：有4板标杆，即使宽度不足也放行。"""
        pool = [_stock("600001", "甲", 1, theme="同题"),
                _stock("600002", "乙", 4)]
        out = select_ladder_picks(pool)
        self.assertTrue(out["gate"]["ok"])


class HealthFilterTest(unittest.TestCase):
    def setUp(self):
        # 门槛池：同题材 2 家聚集（1 只是候选、另 1 只垫聚集数）+ 4板标杆过情绪门控
        self.pool_base = [_stock("600009", "垫", 1, theme="题材A", first="14:00"),
                          _stock("600099", "标杆", 4)]

    def test_open_count_over_limit_rejected(self):
        """末板开板>2 次（断板组画像）→ 剔。"""
        pool = self.pool_base + [
            _stock("600001", "甲", 2, opens=7, turnover=11.0, theme="题材A")]
        picks = select_ladder_picks(pool)["picks"]
        self.assertEqual([p["symbol"] for p in picks], [])

    def test_turnover_over_limit_rejected(self):
        """末板换手≥15%（断板前兆）→ 剔。"""
        pool = self.pool_base + [
            _stock("600001", "甲", 2, opens=1, turnover=18.3, theme="题材A")]
        picks = select_ladder_picks(pool)["picks"]
        self.assertEqual([p["symbol"] for p in picks], [])

    def test_healthy_second_board_passes(self):
        """健康二板（开板≤2、换手<15）→ 入选。"""
        pool = self.pool_base + [
            _stock("600001", "甲", 2, opens=1, turnover=11.2, theme="题材A")]
        picks = select_ladder_picks(pool)["picks"]
        self.assertEqual([p["symbol"] for p in picks], ["600001"])

    def test_third_board_never_picked(self):
        """3板以上不接力（接刀区），只进梯队全景。"""
        pool = self.pool_base + [
            _stock("600001", "甲", 3, opens=0, turnover=5.0, theme="题材A")]
        out = select_ladder_picks(pool)
        self.assertEqual([p["symbol"] for p in out["picks"]], [])
        self.assertIn("600001", [s["symbol"] for s in out["ladder"]])


class FirstBoardColdStartTest(unittest.TestCase):
    def setUp(self):
        self.pool_base = [_stock("600009", "垫", 1, theme="题材A", first="14:00"),
                          _stock("600099", "标杆", 4)]

    def test_hot_first_board_rejected(self):
        """首板换手>15%（誉衡式天量点火）→ 剔。"""
        pool = self.pool_base + [
            _stock("600001", "甲", 1, turnover=23.0, theme="题材A")]
        self.assertEqual(select_ladder_picks(pool)["picks"], [])

    def test_big_mv_first_board_rejected(self):
        """首板流通市值>80亿（资金接不动）→ 剔。"""
        pool = self.pool_base + [
            _stock("600001", "甲", 1, mv=116.0, theme="题材A")]
        self.assertEqual(select_ladder_picks(pool)["picks"], [])

    def test_late_seal_first_board_rejected(self):
        """首板 10:30 后才封（盘中分歧板）→ 剔。"""
        pool = self.pool_base + [
            _stock("600001", "甲", 1, first="10:45", theme="题材A")]
        self.assertEqual(select_ladder_picks(pool)["picks"], [])

    def test_early_seal_small_mv_passes(self):
        """冷门缩量早盘首板（深中华A画像）→ 入选。"""
        pool = self.pool_base + [
            _stock("600001", "甲", 1, turnover=2.4, mv=28.5,
                   first="09:34", theme="题材A")]
        picks = select_ladder_picks(pool)["picks"]
        self.assertEqual([p["symbol"] for p in picks], ["600001"])


class ThemeClusterTest(unittest.TestCase):
    def test_lone_theme_rejected(self):
        """孤板（同题材当日仅1家涨停）→ 剔（支线一日游画像）。"""
        pool = [_stock("600009", "垫", 1, theme="别的题材", first="14:00"),
                _stock("600001", "甲", 2, theme="孤题材"),
                _stock("600099", "标杆", 4)]
        picks = select_ladder_picks(pool)["picks"]
        self.assertEqual([p["symbol"] for p in picks], [])

    def test_concept_missing_falls_back_to_industry(self):
        """concept 缺失回退 industry 聚集。"""
        pool = [_stock("600009", "垫", 1, industry="中药", first="14:00"),
                _stock("600001", "甲", 1, industry="中药"),
                _stock("600099", "标杆", 4)]
        picks = select_ladder_picks(pool)["picks"]
        self.assertEqual([p["symbol"] for p in picks], ["600001"])


class ExclusionAndRankTest(unittest.TestCase):
    def test_st_star_and_20cm_rejected(self):
        """ST/科创/创业板 20cm 全剔（20cm 无 4 板先例）。"""
        pool = [
            _stock("600009", "垫", 1, theme="题材A", first="14:00"),
            _stock("600001", "ST差", 1, theme="题材A"),
            _stock("600002", "科创差", 1, theme="题材A"),
            _stock("600003", "创差", 1, theme="题材A"),
            _stock("600099", "标杆", 4),
        ]
        pool[1]["symbol"] = "600001"  # 名字带 ST
        pool[2]["symbol"] = "688002"  # 科创
        pool[3]["symbol"] = "300003"  # 创业板
        picks = select_ladder_picks(pool)["picks"]
        self.assertEqual([p["symbol"] for p in picks], [])

    def test_rank_by_cluster_then_streak_then_seal(self):
        """排序：题材聚集 > 板数 > 封单/市值比。"""
        pool = [
            _stock("600099", "标杆", 4),
            _stock("600001", "独苗", 2, theme="题材甲", seal=5.0),      # 聚集2
            _stock("600002", "强聚首板", 1, theme="题材乙", seal=5.0),  # 聚集3
            _stock("600003", "强聚二板", 2, theme="题材乙", seal=0.5),  # 聚集3·板高
            _stock("600004", "强聚二板硬封", 2, theme="题材乙", seal=3.0),
            _stock("600005", "乙垫", 1, theme="题材乙", first="14:00"),
            _stock("600006", "甲垫", 1, theme="题材甲", first="14:00"),
        ]
        picks = select_ladder_picks(pool)["picks"]
        self.assertEqual(
            [p["symbol"] for p in picks],
            ["600004", "600003", "600002", "600001"],
        )


class UmbrellaThemeTest(unittest.TestCase):
    """2026-09-03：伞/属性概念不算题材线——聚集与标签都回退行业。"""

    def test_umbrella_concept_falls_back_to_industry(self):
        from limit_ladder_screener import _cluster_counts, _theme_of
        pool = [
            {"symbol": "a", "concept": "乡村振兴", "industry": "种植业"},
            {"symbol": "b", "concept": "种植业", "industry": "种植业"},
            {"symbol": "c", "concept": "", "industry": "种植业"},
            {"symbol": "d", "concept": "央企国企改革", "industry": "电力"},
        ]
        self.assertEqual(_theme_of(pool[0]), "种植业")
        counts = _cluster_counts(pool)
        self.assertEqual(counts.get("种植业"), 3)
        self.assertNotIn("乡村振兴", counts)
        self.assertNotIn("央企国企改革", counts)
        self.assertEqual(counts.get("电力"), 1)


if __name__ == "__main__":
    unittest.main()
