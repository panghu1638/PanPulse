# -*- coding: utf-8 -*-
"""#20 补涨·卡位轮动：板块标杆闸 + 低位补涨判定的纯规则锁。"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))

from laggard_rotation_screener import board_benchmark, evaluate_laggard


class BoardBenchmarkTest(unittest.TestCase):
    def test_cluster_gate(self):
        """聚集门：板内当日涨停≥3家（无高度）→ 过闸。"""
        entries = [{"symbol": f"60000{i}", "streak": 1} for i in range(3)]
        out = board_benchmark(entries)
        self.assertTrue(out["ok"])
        self.assertEqual(out["cluster"], 3)

    def test_streak_gate(self):
        """高度门：板内出现≥3板标杆（哪怕只1家涨停）→ 过闸。"""
        out = board_benchmark([{"symbol": "600001", "streak": 3}])
        self.assertTrue(out["ok"])
        self.assertEqual(out["top_streak"], 3)

    def test_no_benchmark_blocks(self):
        """无聚集无标杆=主线不存在 → 整板放弃（低位票最先死）。"""
        out = board_benchmark([{"symbol": "600001", "streak": 2}])
        self.assertFalse(out["ok"])


def _rows(closes):
    return [{"close": c, "high": c * 1.01, "low": c * 0.99, "vol": 1.0}
            for c in closes]


class EvaluateLaggardTest(unittest.TestCase):
    def _base_closes(self):
        # 45日高点≈121，MA20≈97，末段横在100（回撤约-17%，仍处趋势上方）
        return [88.0] * 8 + [92.0] * 4 + [120.0] + [100.0] * 11

    def test_quiet_uptrend_passes(self):
        """未启动（近5日<3%）+MA20上方+回撤≤25%+市值换手达标 → 通过。"""
        rows = _rows(self._base_closes())
        out = evaluate_laggard(rows, turnover_pct=6.0, total_mv=80.0)
        self.assertIsNotNone(out)
        self.assertLess(out["ret_5d"], 3.0)

    def test_already_started_rejected(self):
        """近5日涨幅≥3%=已启动，不是补涨候选。"""
        closes = self._base_closes()
        closes[-1] = closes[-6] * 1.05  # 5日涨5%
        self.assertIsNone(evaluate_laggard(_rows(closes), 6.0, 80.0))

    def test_below_ma20_rejected(self):
        """收盘≤MA20=下跌中继接刀，拒。"""
        closes = [60.0] * 30  # 长期下行，MA20远在上方
        self.assertIsNone(evaluate_laggard(_rows(closes), 6.0, 80.0))

    def test_deep_drawdown_rejected(self):
        """距45日高点回撤>25%=腰斩深跌票，非趋势内补涨，拒。"""
        closes = [88.0] * 8 + [92.0] * 4 + [160.0] + [100.0] * 11
        rows = _rows(closes)
        self.assertIsNone(evaluate_laggard(rows, 6.0, 80.0))

    def test_turnover_and_mv_bounds(self):
        rows = _rows(self._base_closes())
        self.assertIsNone(evaluate_laggard(rows, 2.0, 80.0))   # 换手<3 死水
        self.assertIsNone(evaluate_laggard(rows, 18.0, 80.0))  # 换手>15 爆量
        self.assertIsNone(evaluate_laggard(rows, 6.0, 200.0))  # 市值>150亿
        self.assertIsNone(evaluate_laggard(rows, 6.0, 0.0))    # 无市值数据


if __name__ == "__main__":
    unittest.main()


class FullBoardMembersContractTest(unittest.TestCase):
    """F3（2026-09-08 外部审查）：指标口径用每板完整成分，展示去重只在出票层。"""

    def test_cross_board_stock_counts_in_both_boards(self):
        from unittest import mock
        import concept_overlay
        import screener_base

        boards = [
            {"sector": "A板", "board_code": "BK1", "state": "mainline"},
            {"sector": "B板", "board_code": "BK2", "state": "reflow"},
        ]
        constituents = {"BK1": ["600001", "600002", "600003"], "BK2": ["600001", "600002", "600003", "600009"]}
        with mock.patch.object(
            concept_overlay, "get_board_constituents",
            side_effect=lambda code, td: constituents[code],
        ):
            full = screener_base.board_full_members(boards, "2026-09-08")
        # B 板的聚集必须能看见三只共享涨停票（去重表口径会是 0 只）
        self.assertEqual(len(full["B板"]["members"] & {"600001", "600002", "600003"}), 3)
        self.assertEqual(full["B板"]["rank"], 1)
        self.assertEqual(full["A板"]["rank"], 0)

    def test_dedup_keeps_higher_priority_board_entry(self):
        from screener_base import dedup_picks_by_board

        results = [
            {"code": "600001", "sector": "B板", "v": 1},
            {"code": "600001", "sector": "A板", "v": 2},
            {"code": "600009", "sector": "B板", "v": 3},
        ]
        deduped = dedup_picks_by_board(results, {"A板": 0, "B板": 1})
        self.assertEqual([(r["code"], r["sector"]) for r in deduped], [("600001", "A板"), ("600009", "B板")])
