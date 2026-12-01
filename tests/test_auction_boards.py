"""竞价异动三榜单测：抢筹（高开×竞价额）/ 高开 / 低开风险，以及对公共快照的注入。"""
from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))

import market_sources as ms


ITEMS = [
    {"code": "600001", "name": "大额高开", "industry": "电池", "amount_yi": 5.0, "pct_chg": 4.2},
    {"code": "600002", "name": "大额低开", "industry": "电池", "amount_yi": 6.0, "pct_chg": -3.1},
    {"code": "600003", "name": "一字方向", "industry": "黄金", "amount_yi": 0.8, "pct_chg": 10.0},
    {"code": "600004", "name": "平开", "industry": "黄金", "amount_yi": 0.1, "pct_chg": 0.0},
    {"code": "600005", "name": "深低开", "industry": "地产", "amount_yi": 0.2, "pct_chg": -9.9},
]


def _row(code: str, name: str, industry: str, amount_yi: float, pct: float) -> dict:
    """wencai 原始行：金额单位元（列名带日期后缀）。"""
    return {
        "股票代码": code, "股票简称": name, "所属同花顺行业": industry,
        "竞价金额[20260821]": amount_yi * 100_000_000,
        "竞价涨幅[20260821]": pct,
    }


class AuctionBoardsTests(unittest.TestCase):
    def test_grab_board_ranks_upside_by_amount(self):
        boards = ms._auction_boards(ITEMS, size=2)
        # 抢筹榜：高开(pct>0)按竞价额降序——平开票即便有钱也不算抢筹
        self.assertEqual([row["code"] for row in boards["grab"]], ["600001", "600003"])

    def test_gap_boards_rank_by_pct(self):
        boards = ms._auction_boards(ITEMS, size=2)
        self.assertEqual([row["code"] for row in boards["gap_up"]], ["600003", "600001"])
        self.assertEqual([row["code"] for row in boards["gap_down"]], ["600005", "600002"])

    def test_board_rows_carry_judgment_fields(self):
        row = ms._auction_boards(ITEMS)["grab"][0]
        self.assertEqual(
            row,
            {"code": "600001", "name": "大额高开", "industry": "电池", "amount_yi": 5.0, "pct_chg": 4.2},
        )

    def test_boards_skip_incomplete_items(self):
        boards = ms._auction_boards([
            {"code": "x", "name": "缺额", "industry": "I", "pct_chg": 5.0},
            {"code": "y", "name": "缺幅", "industry": "I", "amount_yi": 1.0},
        ])
        self.assertEqual(boards["grab"], [])

    def test_boards_exclude_beijing_exchange(self):
        # 口径纯沪深（f7dc489 先例）：北交所新股无涨跌幅限制，会把高开榜占成新股榜
        boards = ms._auction_boards([
            {"code": "920093.BJ", "name": "北交所新股", "industry": "I", "amount_yi": 9.0, "pct_chg": 95.0},
            {"code": "600006.SH", "name": "沪深票", "industry": "I", "amount_yi": 1.0, "pct_chg": 2.0},
        ])
        self.assertEqual([row["code"] for row in boards["gap_up"]], ["600006.SH"])
        self.assertEqual([row["code"] for row in boards["grab"]], ["600006.SH"])

    def test_boards_exclude_st_stocks(self):
        # ST 剔出三榜（8/23 拍板）：5%涨跌幅与主板口径不可比，*ST/ST 同剔
        boards = ms._auction_boards([
            {"code": "600007.SH", "name": "*ST威领", "industry": "I", "amount_yi": 9.0, "pct_chg": 10.0},
            {"code": "600008.SH", "name": "ST花王", "industry": "I", "amount_yi": 5.0, "pct_chg": 4.9},
            {"code": "600009.SH", "name": "正常票", "industry": "I", "amount_yi": 1.0, "pct_chg": 2.0},
        ])
        self.assertEqual([row["code"] for row in boards["gap_up"]], ["600009.SH"])
        self.assertEqual([row["code"] for row in boards["grab"]], ["600009.SH"])
        # 低开榜是升序全排：只剩正常票时它自然落在榜里（唯一行既是头也是尾）
        self.assertEqual([row["code"] for row in boards["gap_down"]], ["600009.SH"])

    def test_public_snapshot_injects_boards_strips_items(self):
        public = ms._public_auction_snapshot({"status": "ready", "total_amount_yi": 1.0, "items": ITEMS})
        self.assertNotIn("items", public)
        self.assertEqual([row["code"] for row in public["boards"]["gap_down"][:1]], ["600005"])

    def test_summarizer_keeps_full_market_money_caliber(self):
        # 口径拍板（8/23 终版）：ST/北交所只在「上榜」层过滤，
        # 汇总资金保持全市场——BJ 大额照进总额与行业聚合，防止未来再扩大过滤面
        snap = ms._summarize_auction_rows([
            _row("600100.SH", "沪票", "银行", 2.0, 1.0),
            _row("920038.BJ", "北交所票", "机械", 9.0, 5.0),
        ], "2026-08-21", "2026-08-21 09:25:08")
        self.assertEqual([i["code"] for i in snap["items"]], ["600100.SH", "920038.BJ"])
        self.assertAlmostEqual(snap["total_amount_yi"], 11.0, places=2)
        mech = next(i for i in snap["industries"] if i["industry"] == "机械")
        self.assertAlmostEqual(mech["total_amount_yi"], 9.0, places=2)


if __name__ == "__main__":
    unittest.main()
