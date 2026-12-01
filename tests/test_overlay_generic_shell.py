# -*- coding: utf-8 -*-
"""涨停池概念富化的泛/壳行业规则（2026-08-25 汇通能源液冷错位案）。

泛/壳行业（GENERIC_SHELL_INDUSTRIES）×N 家不算「行业就是这条线」——
三个不相干的零售各涨各的不是板块效应；壳行业票无论连板与否都允许
概念聚集改判，真行业维持原规则（行业≥2家/连板票不拆）。
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(ROOT / "backend"))

import concept_overlay as co  # noqa: E402


def _stock(symbol, industry, concepts=None, streak=1):
    return {
        "symbol": symbol, "ts_code": f"{symbol}.SZ", "name": symbol,
        "industry": industry, "streak": streak,
        "board_display": industry, "concept": None,
    }


class OverlayGenericShellTests(unittest.TestCase):
    def setUp(self):
        self._peek = co.peek_stock_concepts
        self._enrich = co._enrich_concepts_background
        co._enrich_concepts_background = lambda symbols, trade_date: None  # 测试不触网

    def tearDown(self):
        co.peek_stock_concepts = self._peek
        co._enrich_concepts_background = self._enrich

    def _run(self, stocks):
        co.peek_stock_concepts = lambda symbol, trade_date, **_: {
            "600605": ["液冷服务器", "芯片概念"],
            "002837": ["液冷服务器"],
            "600821": ["抖音概念"],
        }.get(symbol, [])
        pool = {"trade_date": "2026-08-25", "stocks": stocks}
        co.overlay_limit_pool_boards(pool, "2026-08-25")
        return pool["stocks"]

    def test_generic_industry_cluster_does_not_block_concept_reassign(self):
        # 一般零售×3：泛行业聚集不算线，两只液冷票仍被改判到液冷服务器
        stocks = self._run([
            _stock("600605", "一般零售"),  # 液冷
            _stock("002837", "专用设备"),  # 液冷
            _stock("600821", "一般零售"),  # 抖音概念无聚集 → 维持行业
        ])
        by = {s["symbol"]: s for s in stocks}
        self.assertEqual(by["600605"]["board_display"], "液冷服务器")
        self.assertEqual(by["600605"]["shell_industry"], "一般零售")
        self.assertEqual(by["600605"]["concept_count"], 2)
        self.assertEqual(by["002837"]["board_display"], "液冷服务器")
        self.assertEqual(by["600821"]["board_display"], "一般零售")

    def test_generic_industry_multi_board_streak_allows_reassign(self):
        # 壳行业连板票（streak≥2）也允许改判——壳行业的连板票身份本就不在行业
        stocks = self._run([
            _stock("600605", "一般零售", streak=3),
            _stock("002837", "专用设备"),
        ])
        by = {s["symbol"]: s for s in stocks}
        self.assertEqual(by["600605"]["board_display"], "液冷服务器")

    def test_real_industry_keeps_original_rules(self):
        # 真行业（种植业）孤票首板概念聚集 → 照旧可改判（梯队行涨停原因口径）
        co.peek_stock_concepts = lambda symbol, trade_date, **_: ["乡村振兴"] if symbol == "002041" else []
        pool = {"trade_date": "2026-08-25", "stocks": [
            _stock("002041", "种植业"),
            _stock("600605", "一般零售"),  # 无概念聚集伴票
        ]}
        co.overlay_limit_pool_boards(pool, "2026-08-25")
        # 002041 的乡村振兴只有 1 家（<2）不改判；连板真行业不拆的规则另有单测口径
        by = {s["symbol"]: s for s in pool["stocks"]}
        self.assertEqual(by["002041"]["board_display"], "种植业")

    def test_regional_umbrella_never_becomes_line(self):
        # 粤港自贸=区域属性伞（2026-08-25 珠海中富案：曾被当线名改判）：池内
        # 聚集也不改判，壳票维持行业名，区域伞拼写补进 UMBRELLA 后从此拦住
        co.peek_stock_concepts = lambda symbol, trade_date, **_: ["粤港自贸"]
        pool = {"trade_date": "2026-08-25", "stocks": [
            _stock("600605", "一般零售"),
            _stock("002837", "专用设备"),
        ]}
        co.overlay_limit_pool_boards(pool, "2026-08-25")
        by = {s["symbol"]: s for s in pool["stocks"]}
        self.assertEqual(by["600605"]["board_display"], "一般零售")
        self.assertEqual(by["002837"]["board_display"], "专用设备")

    def test_shell_and_umbrella_tables_cover_source_spellings(self):
        # 「综合」=东财 hybk 实际写法（2026-08-25 炸板池实锤），「综合行业」
        # 防御性保留——两个写法都得在泛壳表；与前端 shared.ts 同步维护
        self.assertIn("综合", co.GENERIC_SHELL_INDUSTRIES)
        self.assertIn("综合行业", co.GENERIC_SHELL_INDUSTRIES)
        self.assertIn("粤港自贸", co.UMBRELLA_CONCEPTS)


if __name__ == "__main__":
    unittest.main()
