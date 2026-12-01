import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))

from contrarian_core_screener import (
    MAX_DAILY_PICKS,
    MAX_PER_BOARD,
    select_contrarian_cores,
)


class SelectContrarianCoresTest(unittest.TestCase):
    def test_dedup_keeps_strongest_board(self):
        """同一票挂多板块：保留逆市涨幅最大的板块归属，只出一次。"""
        boards = [
            {"sector": "生物制品", "state": "mainline", "sector_pct": 8.6},
            {"sector": "维生素", "state": "reflow", "sector_pct": 2.1},
        ]
        constituents = {"生物制品": ["600001"], "维生素": ["600001", "600002"]}
        picks = select_contrarian_cores(
            boards, constituents, {"600001", "600002"},
        )
        self.assertEqual(len(picks), 2)
        hit = next(p for p in picks if p["symbol"] == "600001")
        self.assertEqual(hit["sector"], "生物制品")

    def test_cap_per_board_and_total(self):
        """单板块上限2只、全日上限20只。"""
        boards = [{"sector": f"B{i}", "state": "mainline", "sector_pct": 9 - i}
                  for i in range(12)]
        constituents = {f"B{i}": [f"6000{i:02d}1", f"6000{i:02d}2", f"6000{i:02d}3"]
                        for i in range(12)}
        limit_set = {f"6000{i:02d}{k}" for i in range(12) for k in "123"}
        picks = select_contrarian_cores(boards, constituents, limit_set)
        per = {}
        for p in picks:
            per[p["sector"]] = per.get(p["sector"], 0) + 1
        self.assertTrue(all(v <= MAX_PER_BOARD for v in per.values()))
        self.assertLessEqual(len(picks), MAX_DAILY_PICKS)

    def test_non_limit_excluded_and_board_ranking(self):
        """非收盘涨停的成分不入选；板块按逆市强度降序供满额让位。"""
        boards = [
            {"sector": "弱板", "state": "reflow", "sector_pct": 1.0},
            {"sector": "强板", "state": "mainline", "sector_pct": 5.0},
        ]
        constituents = {"弱板": ["600001", "600009"], "强板": ["600002", "600003", "600004"]}
        picks = select_contrarian_cores(
            boards, constituents, {"600001", "600002", "600003"},
        )
        self.assertEqual([p["symbol"] for p in picks], ["600002", "600003", "600001"])
        self.assertNotIn("600009", [p["symbol"] for p in picks])


if __name__ == "__main__":
    unittest.main()
