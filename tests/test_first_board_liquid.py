# -*- coding: utf-8 -*-
"""#21 一进二·换手首板：充分换手首板臂的纯规则锁（与#18冷门臂互补口径）。"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))

from first_board_liquid_screener import select_liquid_first_boards


def _gate_pool(n=40):
    """凑宽度门：n 家同题材首板（首封09:35=早盘板，不过本臂筛选）。"""
    return [
        {"symbol": f"600{i:03d}", "name": f"股{i}", "streak": 1,
         "turnover_pct": 8.0, "open_count": 0, "first_limit_time": "09:35",
         "float_mv_yi": 30.0, "sealed_amount_yi": 1.0, "amount_yi": 3.0,
         "price": 10.0, "concept": "题材A", "industry": "行业A"}
        for i in range(n)
    ]


class GateTest(unittest.TestCase):
    def test_frozen_market_blocks(self):
        pool = [
            {"symbol": "600001", "name": "甲", "streak": 1,
             "turnover_pct": 8.0, "open_count": 0, "first_limit_time": "10:30",
             "float_mv_yi": 30.0, "sealed_amount_yi": 1.0, "amount_yi": 3.0,
             "price": 10.0, "concept": "题材A", "industry": "行业A"},
            {"symbol": "600002", "name": "乙", "streak": 2,
             "turnover_pct": 8.0, "open_count": 0, "first_limit_time": "10:30",
             "float_mv_yi": 30.0, "sealed_amount_yi": 1.0, "amount_yi": 3.0,
             "price": 10.0, "concept": "题材A", "industry": "行业A"},
        ]
        out = select_liquid_first_boards(pool)
        self.assertFalse(out["gate"]["ok"])
        self.assertEqual(out["picks"], [])


class FilterTest(unittest.TestCase):
    def _stock(self, sym="600500", *, first="13:30", turnover=8.0, opens=0,
               streak=1, theme="题材A", mv=30.0):
        return {"symbol": sym, "name": "候选", "streak": streak,
                "turnover_pct": turnover, "open_count": opens,
                "first_limit_time": first, "float_mv_yi": mv,
                "sealed_amount_yi": 1.0, "amount_yi": 3.0, "price": 10.0,
                "concept": theme, "industry": "行业A"}

    def setUp(self):
        # 凑情绪门控（40家聚集）+ 候选一只
        self.pool = _gate_pool(40)[:-1] + [self._stock()]

    def test_liquid_first_board_passes(self):
        out = select_liquid_first_boards(self.pool)
        self.assertTrue(out["gate"]["ok"])
        self.assertEqual(len(out["picks"]), 1)
        p = out["picks"][0]
        self.assertEqual(p["symbol"], "600500")
        self.assertEqual(p["first_time"], "13:30")

    def test_early_board_rejected(self):
        """首封≤10:30 早盘板（一字09:25/秒板/早盘封板）=未充分换手，属#18冷门臂领地。"""
        for early in ("09:40", "10:00", "10:20", "10:30"):
            with self.subTest(first=early):
                self.pool[-1] = self._stock(first=early)
                self.assertEqual(select_liquid_first_boards(self.pool)["picks"], [])

    def test_overlap_band_boundary_split(self):
        """2026-09-08 切界锁：10:30 整点归 #18，10:30 之后才进本臂（两臂互斥）。"""
        self.pool[-1] = self._stock(first="10:30")
        self.assertEqual(select_liquid_first_boards(self.pool)["picks"], [])
        self.pool[-1] = self._stock(first="10:31")
        picks = select_liquid_first_boards(self.pool)["picks"]
        self.assertEqual(len(picks), 1)
        self.assertEqual(picks[0]["first_time"], "10:31")

    def test_turnover_bounds(self):
        """换手<5%（没换过手）或>15%（爆量出货）都拒。"""
        self.pool[-1] = self._stock(turnover=4.0)
        self.assertEqual(select_liquid_first_boards(self.pool)["picks"], [])
        self.pool[-1] = self._stock(turnover=16.0)
        self.assertEqual(select_liquid_first_boards(self.pool)["picks"], [])

    def test_many_opens_rejected(self):
        """开板>2次=分歧票，拒。"""
        self.pool[-1] = self._stock(opens=3)
        self.assertEqual(select_liquid_first_boards(self.pool)["picks"], [])

    def test_second_board_rejected(self):
        """只做首板：streak≥2 不选。"""
        self.pool[-1] = self._stock(streak=2)
        self.assertEqual(select_liquid_first_boards(self.pool)["picks"], [])

    def test_gem_board_rejected(self):
        """创业板20cm整板不选（与#18同口径，保两臂可比）。"""
        self.pool[-1] = self._stock(sym="300500")
        self.assertEqual(select_liquid_first_boards(self.pool)["picks"], [])


if __name__ == "__main__":
    unittest.main()
