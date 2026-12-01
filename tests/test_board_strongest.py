import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))

from board_strongest_screener import (
    MAX_BOARDS,
    dip_quality_rule,
    select_board_strongest,
)


def _cand(sym, pct5, pct_today, amount):
    return {"symbol": sym, "pct5": pct5, "pct_today": pct_today, "amount": amount}


class SelectBoardStrongestTest(unittest.TestCase):
    def setUp(self):
        self.names = {
            "600001": "甲", "600002": "乙", "600003": "丙", "600004": "丁",
            "600005": "戊", "600006": "己", "600007": "ST垃圾", "688001": "科创",
        }
        self.boards = [{"board": "PCB", "limit_count": 6}]

    def test_three_step_filter(self):
        """5日涨幅前5 → 留红盘 → 按成交额取前2，每板块两只。"""
        cands = [
            _cand("600001", 50.0, 5.0, 3e6),    # 前5·红·额3亿
            _cand("600002", 45.0, 5.0, 8e6),    # 前5·红·额8亿 ← 资金集中第1
            _cand("600003", 40.0, -1.0, 20e6),  # 前5但收绿 → 剔（抗跌不成立）
            _cand("600004", 35.0, 5.0, 5e6),    # 前5·红·额5亿 ← 第2
            _cand("600005", 30.0, 5.0, 4e6),    # 前5·红·额4亿（第3不入）
            _cand("600006", 25.0, 5.0, 99e6),   # 5日第6名，额再大也不入前5
        ]
        picks = select_board_strongest(self.boards, {"PCB": cands}, self.names)
        self.assertEqual([p["symbol"] for p in picks], ["600002", "600004"])
        self.assertEqual([p["rank"] for p in picks], [1, 2])
        self.assertEqual(picks[0]["pct5"], 45.0)

    def test_top5_boundary_and_exclusion(self):
        """前5边界（并列取代码序）与 ST/科创剔除；额前二出票。"""
        cands = [
            _cand("600001", 50.0, 3.0, 1e6),
            _cand("600007", 48.0, 3.0, 99e6),   # ST → 剔
            _cand("688001", 47.0, 3.0, 99e6),   # 科创 → 剔
            _cand("600002", 46.0, 3.0, 2e6),
            _cand("600003", 44.0, 3.0, 6e6),    # ← 红盘额第1
            _cand("600004", 42.0, 3.0, 3e6),
            _cand("600005", 40.0, 3.0, 4e6),    # ← 红盘额第2
            _cand("600006", 38.0, 3.0, 5e6),    # 第6名（剔ST/科创后仍在窗口外）
        ]
        picks = select_board_strongest(self.boards, {"PCB": cands}, self.names)
        self.assertEqual([p["symbol"] for p in picks], ["600003", "600005"])

    def test_all_green_board_yields_nothing(self):
        """前5全收绿（无人维护）→ 该板块零出票。"""
        cands = [_cand(f"60000{i}", 50 - i, -2.0, 5e6) for i in range(1, 6)]
        picks = select_board_strongest(self.boards, {"PCB": cands}, self.names)
        self.assertEqual(picks, [])

    def test_board_ranking_and_cap(self):
        """涨停聚集更多的线优先，线数上限 MAX_BOARDS，每线至多两只。"""
        boards = [
            {"board": "弱线", "limit_count": 3},
            {"board": "强线", "limit_count": 8},
        ] + [{"board": f"线{i}", "limit_count": 3} for i in range(2, 8)]
        # 每线两只独立候选（额大者为第1名）
        cands = {
            b["board"]: [
                _cand(f"6002{i}01", 40.0, 2.0, 5e6),
                _cand(f"6002{i}02", 35.0, 2.0, 3e6),
            ]
            for i, b in enumerate(boards)
        }
        picks = select_board_strongest(boards, cands, self.names)
        self.assertEqual(picks[0]["board"], "强线")
        self.assertLessEqual(len(picks), MAX_BOARDS * 2)
        per_board: dict[str, int] = {}
        for p in picks:
            per_board[p["board"]] = per_board.get(p["board"], 0) + 1
        self.assertTrue(all(v <= 2 for v in per_board.values()))
        strong = [p for p in picks if p["board"] == "强线"]
        self.assertEqual(len(strong), 2)
        self.assertEqual([p["rank"] for p in strong], [1, 2])
        self.assertEqual(strong[0]["symbol"], "6002101")

    def test_cross_board_dedup(self):
        """同票是多条线的答案时只留聚集最强的一条，不重复入池。"""
        boards = [
            {"board": "A线", "limit_count": 5},
            {"board": "B线", "limit_count": 3},
        ]
        cands = {
            "A线": [_cand("600001", 40.0, 2.0, 5e6)],
            "B线": [_cand("600001", 40.0, 2.0, 4e6),
                    _cand("600002", 30.0, 2.0, 4e6),
                    _cand("600003", 28.0, 2.0, 3e6)],
        }
        picks = select_board_strongest(boards, cands, self.names)
        syms = [p["symbol"] for p in picks]
        self.assertEqual(syms.count("600001"), 1)
        self.assertEqual(picks[0]["board"], "A线")
        self.assertIn("600002", syms)  # B线由次强票顶上
        self.assertIn("600003", syms)  # 每板块2只：B线第3顺位也入池


if __name__ == "__main__":
    unittest.main()


class DipQualityRuleTest(unittest.TestCase):
    """旧三阈值判段器（2026-08-31 校准）：中继三条件 + 8月8个已结算收跌日校验。

    2026-10-02 假摔门重画后本函数不再是 #17 的拦截门——保留为 #24 四桶
    标注输入与 #17 note 遥测（旧门判段:中继/宽度塌/退潮/假摔）分类器，
    判段语义不变（#24 零改动依赖它）。#17 现行门见 dip_gate_by_regime
    （tests/test_board_strongest_screener.py）。
    """

    def test_shallow_dip_with_breadth_passes(self):
        out = dip_quality_rule(-0.24, -1.21, 76, 65)
        self.assertTrue(out["ok"])
        self.assertEqual(out["kind"], "假摔")

    def test_deep_dip_blocked(self):
        out = dip_quality_rule(-1.21, 0.57, 26, 46)
        self.assertFalse(out["ok"])
        self.assertEqual(out["kind"], "中继")

    def test_weak_breadth_blocked(self):
        # 浅跌但红盘塌 = 结构性弱市（8/13 实录 -6.4%）
        out = dip_quality_rule(-0.57, 0.58, 21, 59)
        self.assertFalse(out["ok"])
        self.assertEqual(out["kind"], "宽度塌")

    def test_consecutive_down_with_thin_pool_blocked(self):
        out = dip_quality_rule(-0.3, -0.5, 45, 30)
        self.assertFalse(out["ok"])
        self.assertEqual(out["kind"], "退潮")

    def test_august_historical_days_reproduced(self):
        # (index_pct, prev_pct, red%, pool, 应放行) —— 8月9个收跌日的 T0 特征
        days = {
            "20260803": (-0.98, 0.85, 72, 0, False),   # 深跌拦截（当日实际亏-1.3%）
            "20260806": (-0.15, 1.24, 50, 0, True),    # 假摔（+2.7%）池缺档放行
            "20260811": (-0.81, 0.16, 29, 58, True),   # 假摔（+4.7%）
            "20260813": (-0.57, 0.58, 21, 59, False),  # 宽度塌（-6.4%）
            "20260818": (-0.32, 1.61, 38, 79, True),   # 假摔（+3.3%）
            "20260819": (-2.90, -0.32, 8, 36, False),  # 深跌+宽度塌（-17.9%）
            "20260824": (-1.21, 0.57, 26, 46, False),  # 深跌（-4.2%）
            "20260825": (-0.24, -1.21, 76, 65, True),  # 连跌但池宽65≥40放行（+1.2%）
        }
        for day, (pct, prev, red, pool, expect_ok) in days.items():
            out = dip_quality_rule(pct, prev, red, pool)
            self.assertEqual(out["ok"], expect_ok, f"{day}: {out}")


class BenchMissingFailClosedTest(unittest.TestCase):
    """基准缺失改 fail-closed（2026-10-02 假摔门重画，判据切 regime_stats 单源）。

    旧语义（2026-09-08 F4）：指数未发布抛 ScanDataUnavailable 走链式重试。
    重画后判词链后置扫描时段基准当日已发布，缺档属异常路径——fail-closed
    零出票 + scan_gate_blocks 留痕（kind=bench_missing），不借邻日
    （screener-scan-integrity spec）。完整口径见 test_board_strongest_screener.py。
    """

    def test_missing_bench_fail_closed_zero_picks(self):
        import time
        from unittest import mock

        import pandas as pd

        import regime_stats
        import tushare_client as tc
        from board_strongest_screener import scan_board_strongest

        # bench 有 9/07 无 9/08：直灌缓存（TTL 置新防真拉），9/08 fail-closed
        with mock.patch.object(regime_stats, "_bench_cache", {"2026-09-07": 0.5}), \
             mock.patch.object(regime_stats, "_bench_cache_at", time.monotonic()), \
             mock.patch.object(tc.pro, "index_daily",
                               side_effect=lambda **kw: pd.DataFrame()), \
             mock.patch.object(tc.pro, "daily", side_effect=lambda **kw: pd.DataFrame(
                 [{"ts_code": f"{600100 + i}.SH", "trade_date": "20260908",
                   "close": 10.0, "pct_chg": 0.5, "amount": 1000.0}
                  for i in range(4100)])), \
             mock.patch.object(tc, "_get_stock_list", return_value=pd.DataFrame(
                 {"ts_code": ["600100.SH"], "name": ["甲"]})):
            try:
                scan = scan_board_strongest("2026-09-08")
            except Exception as exc:
                self.fail(f"基准缺失应 fail-closed 返回零票，旧语义抛了 {type(exc).__name__}: {exc}")
        self.assertEqual(scan["results"], [])
        self.assertEqual(scan.get("gate_kind"), "bench_missing")
        self.assertIsNone(scan.get("gate"))  # 不借邻日：不是 9/07 的 +0.5


class DiscoverBoardsOutageTest(unittest.TestCase):
    """东财概念源断供时板块发现必须抛错（2026-09-30 事故，9/23 实锤漏票）。

    push2 clist 对全客户端封锁（curl 双栈也不通）时 _concept_board_map 返回
    {}、get_board_constituents 返回 []——_discover_boards 会把「市场明明有
    ≥3 家聚集线（概念预聚集可证）」的日子静默降级成零出票记账，当日票
    永久丢失（调度链记账已完成，不会重试）。F4 同款纪律：有聚集线索而
    板块产出为空 = 数据断供，必须抛 ScanDataUnavailable 走链式重试。
    """

    def _discover(self, boards_returned, max_precluster):
        from unittest import mock

        import board_strongest_screener as bss
        from screener_base import ScanDataUnavailable

        with mock.patch.object(
            bss, "_boards_from_constituents", return_value=boards_returned,
        ):
            return bss._discover_boards(
                {"600001", "600002", "600003"}, {"600001": "甲"}, "2026-09-30",
                _max_precluster=max_precluster,
            )

    def test_cluster_evidence_but_no_boards_raises(self):
        """预聚集有 ≥BOARD_MIN_LIMITS 家线索（东财外数据可证）而板块空 → 抛错。"""
        from screener_base import ScanDataUnavailable

        with self.assertRaises(ScanDataUnavailable):
            self._discover(boards_returned=[], max_precluster=3)

    def test_no_cluster_evidence_no_boards_returns_empty(self):
        """预聚集本身无线（真实退潮日）→ 板块空是正常结果，返回空不抛错。"""
        out = self._discover(boards_returned=[], max_precluster=2)
        self.assertEqual(out, [])

    def test_boards_found_returns_normally(self):
        """东财正常 → 板块正常产出，不受断供判别影响。"""
        out = self._discover(
            boards_returned=[{"board": "PCB概念", "limit_count": 5,
                              "constituents": ["600001", "600002"]}],
            max_precluster=5,
        )
        self.assertEqual(out[0]["board"], "PCB概念")
