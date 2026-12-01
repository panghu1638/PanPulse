import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))

from offense_screener import (
    BREWING_MAX_PICKS,
    OFFENSE_MAX_PICKS,
    OFFENSE_MAX_STREAK,
    W_BOARD_MAINLINE,
    W_ETF_FLOW,
    W_FAMILY_FLOW,
    W_HOT_NET,
    W_NEWS_CATALYST,
    W_SEAT,
    W_STREAK,
    cap_brewing_picks,
    compose_offense_candidates,
    select_offense_boards,
)

MAINLINE_ITEMS = [
    {"sector": "CPO", "family": "通信算力", "family_state": "mainline",
     "decision_state": "mainline", "recent_etf_flow_yi": 5.0},
    {"sector": "液冷概念", "family": "通信算力", "family_state": "mainline",
     "decision_state": "reflow", "recent_etf_flow_yi": None},
    {"sector": "煤炭", "family": "资源周期", "family_state": "mainline",
     "decision_state": "mainline", "recent_etf_flow_yi": 4.2},
]
FAMILY_VERDICTS = {
    "通信算力": {"five_day_net_yi": 265.5},
    "资源周期": {"five_day_net_yi": -3.0},
}


class ComposeOffenseTest(unittest.TestCase):
    def test_leader_and_hot_money_features_merge_for_same_stock(self):
        """同一票既是 2 连板龙头又是游资 3 席：特征并集计分，证据都展示。"""
        leaders = {"CPO": [{"ts_code": "603118.SH", "name": "共进股份", "streak": 2, "pct_chg": 10.0}]}
        synergy = [{"ts_code": "603118.SH", "stock_name": "共进股份", "industry": "通信设备",
                    "seat_count": 3, "total_net_yi": 1.5, "pct_chg": 10.0}]

        picked, overheated = compose_offense_candidates(
            MAINLINE_ITEMS, leaders, synergy, FAMILY_VERDICTS, {"603118"},
        )

        self.assertEqual(len(picked), 1)
        self.assertEqual(overheated, [])
        top = picked[0]
        expected = (W_BOARD_MAINLINE + 2 * W_STREAK + 3 * W_SEAT
                    + 1.5 * W_HOT_NET + W_NEWS_CATALYST + W_FAMILY_FLOW + W_ETF_FLOW)
        self.assertEqual(top["score"], round(expected, 1))
        for token in ("板块共振", "2连板", "游资3席", "快讯催化", "家族5日资金", "ETF同向"):
            self.assertIn(token, top["note"])

    def test_non_frontline_synergy_stock_never_enters(self):
        """游资票的行业不属于任何共振家族成员板：候选为空（前排是必要条件）。"""
        synergy = [{"ts_code": "600000.SH", "stock_name": "浦发银行", "industry": "银行",
                    "seat_count": 5, "total_net_yi": 8.0}]

        picked, _ = compose_offense_candidates(
            MAINLINE_ITEMS, {}, synergy, FAMILY_VERDICTS, set(),
        )

        self.assertEqual(picked, [])

    def test_cap_per_family(self):
        """单家族最多 3 只：同族第 4 只让位，避免一个方向占满前排。"""
        leaders = {
            "CPO": [
                {"ts_code": f"60000{i}.SH", "name": f"龙头{i}", "streak": 2}
                for i in range(1, 5)
            ],
        }

        picked, _ = compose_offense_candidates(
            MAINLINE_ITEMS, leaders, [], FAMILY_VERDICTS, set(),
        )

        cpo = [c for c in picked if c["family"] == "通信算力"]
        self.assertEqual(len(cpo), 3)
        self.assertLessEqual(len(picked), OFFENSE_MAX_PICKS)

    def test_retreat_member_board_excluded(self):
        """家族共振但该成员板自身在撤退（族内分歧）：不出票。"""
        items = [{
            "sector": "AI眼镜", "family": "通信算力", "family_state": "mainline",
            "decision_state": "retreat", "recent_etf_flow_yi": 5.0,
        }]
        leaders = {"AI眼镜": [{"ts_code": "300622.SZ", "name": "博士眼镜", "streak": 2}]}

        picked, _ = compose_offense_candidates(items, leaders, {}, FAMILY_VERDICTS, set())

        self.assertEqual(picked, [])

    def test_streak_over_limit_goes_to_overheated(self):
        """≥3连板不进正式池：单独进过热观察池，2连板照常正式入选。"""
        leaders = {
            "CPO": [
                {"ts_code": "603330.SH", "name": "天洋新材", "streak": 4},
                {"ts_code": "000936.SZ", "name": "华西股份", "streak": 3},
                {"ts_code": "603118.SH", "name": "共进股份", "streak": 2},
            ],
        }

        picked, overheated = compose_offense_candidates(
            MAINLINE_ITEMS, leaders, [], FAMILY_VERDICTS, set(),
        )

        self.assertEqual([c["name"] for c in picked], ["共进股份"])
        self.assertEqual(
            sorted(c["name"] for c in overheated), ["华西股份", "天洋新材"],
        )
        self.assertEqual(OFFENSE_MAX_STREAK, 2)



BREWING_ITEMS = [
    # 家族资金持续流入、非避险：酝酿档参战
    {"sector": "CPO", "family": "通信算力", "family_state": "reflow",
     "decision_state": "reflow", "decision_label": "轮动强势",
     "direct_state": "sustained_inflow", "haven_board": False},
    {"sector": "煤炭", "family": "资源周期", "family_state": "reflow",
     "decision_state": "reflow", "decision_label": "主线酝酿",
     "direct_state": "sustained_inflow", "haven_board": False},
    # 避险阵营：永不参战
    {"sector": "银行", "family": "大金融", "family_state": "reflow",
     "decision_state": "reflow", "decision_label": "避险强势",
     "direct_state": "sustained_inflow", "haven_board": True},
    # 家族在撤退：不参战
    {"sector": "房地产", "family": "地产链", "family_state": "retreat",
     "decision_state": "reflow", "decision_label": "轮动强势",
     "direct_state": "sustained_inflow", "haven_board": False},
    # 资金非持续流入：不参战
    {"sector": "白酒", "family": "消费", "family_state": "reflow",
     "decision_state": "reflow", "decision_label": "主动回流",
     "direct_state": "active_reflow", "haven_board": False},
]


class SelectOffenseBoardsTest(unittest.TestCase):
    def test_mainline_family_takes_priority_without_brewing(self):
        """主升期有共振确认家族：只出正式主线，不进酝酿档。"""
        boards, brewing = select_offense_boards(MAINLINE_ITEMS + BREWING_ITEMS)

        self.assertFalse(brewing)
        self.assertEqual(len(boards), 3)

    def test_brewing_boards_selected_when_no_mainline(self):
        """无共振家族：5日持续流入+非避险+家族非撤退/兑现的板块降酝酿档。"""
        boards, brewing = select_offense_boards(BREWING_ITEMS)

        self.assertTrue(brewing)
        self.assertEqual([b["sector"] for b in boards], ["CPO", "煤炭"])

    def test_no_candidates_means_no_brewing(self):
        """连酝酿板块都没有：返回空且不进入酝酿模式（sync 里照旧零出票）。"""
        boards, brewing = select_offense_boards([BREWING_ITEMS[2]])

        self.assertEqual(boards, [])
        self.assertFalse(brewing)


class CapBrewingPicksTest(unittest.TestCase):
    def test_family_dedup_and_pool_cap(self):
        """每家族 1 只、全池封顶：按传入（分数降序）顺序取，超出丢弃。"""
        picked = [
            {"family": "通信算力", "name": "甲", "note": "板块回流"},
            {"family": "通信算力", "name": "乙", "note": "板块回流"},
            {"family": "资源周期", "name": "丙", "note": "板块回流"},
            {"family": "大金融", "name": "丁", "note": "板块回流"},
            {"family": "消费", "name": "戊", "note": "板块回流"},
        ]

        capped = cap_brewing_picks(picked, max_picks=3)

        self.assertEqual([c["name"] for c in capped], ["甲", "丙", "丁"])
        self.assertLessEqual(len(capped), BREWING_MAX_PICKS)

    def test_note_prefixed_for_ui_distinction(self):
        """酝酿批 note 打「主线酝酿·」标，跟踪页与正式主线批一眼区分。"""
        capped = cap_brewing_picks([{"family": "通信算力", "name": "甲", "note": "板块回流"}])

        self.assertTrue(capped[0]["note"].startswith("主线酝酿·"))
        self.assertIn("板块回流", capped[0]["note"])


class UmbrellaBoardFilterTest(unittest.TestCase):
    """2026-09-03 全局审查：伞/属性板块不参战——判词跟踪着 央企国企改革/
    乡村振兴 这类政策伞板块，其"持续流入"是跨行业噪声，参战会把票错挂伞线。"""

    def test_umbrella_board_never_becomes_mainline_item(self):
        items = [
            {"sector": "央企国企改革", "family_state": "mainline",
             "decision_state": "mainline", "family": "央企国企改革"},
            {"sector": "液冷概念", "family": "通信算力", "family_state": "mainline",
             "decision_state": "reflow"},
        ]
        picked, brewing = select_offense_boards(items)
        self.assertEqual([i["sector"] for i in picked], ["液冷概念"])
        self.assertFalse(brewing)

    def test_umbrella_board_excluded_from_brewing_too(self):
        items = [
            {"sector": "乡村振兴", "family_state": "reflow", "direct_state": "sustained_inflow"},
        ]
        picked, brewing = select_offense_boards(items)
        self.assertEqual(picked, [])
        self.assertFalse(brewing)


class BoardMembershipTest(unittest.TestCase):
    """2026-09-02 板块归属对账：真实成分优先；非成分标「家族关联」并按家族归因。

    旧病实锤：芒果超媒误标乡村振兴板块、星网锐捷误标消费白酒——板块列曾是
    「同家族第一个参战板块」的任意值。
    """

    def test_real_constituent_gets_real_board(self):
        # 龙头路径把票挂到同家族另一板块（液冷概念），成分表纠正回真实板块（CPO）
        leaders = {"液冷概念": [{"ts_code": "603118.SH", "name": "共进股份",
                                 "streak": 2, "pct_chg": 10.0}]}
        picked, _ = compose_offense_candidates(
            MAINLINE_ITEMS, leaders, [], FAMILY_VERDICTS, set(),
            board_membership={"603118": "CPO"},
        )
        self.assertEqual(picked[0]["sector"], "CPO")
        self.assertNotIn("家族关联", picked[0]["note"])
        self.assertIn("板块共振", picked[0]["note"])

    def test_non_constituent_marked_family_assoc(self):
        leaders = {"CPO": [{"ts_code": "603118.SH", "name": "共进股份",
                            "streak": 2, "pct_chg": 10.0}]}
        picked, _ = compose_offense_candidates(
            MAINLINE_ITEMS, leaders, [], FAMILY_VERDICTS, set(),
            board_membership={"603118": "人工智能"},  # 成分板不在参战列表
        )
        # 板块列显示家族名，note 诚实标注非成分
        self.assertEqual(picked[0]["sector"], "通信算力")
        self.assertIn("家族关联·非板块成分", picked[0]["note"])

    def test_synergy_membership_preferred_over_family_match(self):
        synergy = [{"ts_code": "600683.SH", "stock_name": "京投发展",
                    "industry": "通信设备", "seat_count": 3,
                    "total_net_yi": 2.0, "pct_chg": 6.0}]
        picked, _ = compose_offense_candidates(
            MAINLINE_ITEMS, {}, synergy, FAMILY_VERDICTS, set(),
            board_membership={"600683": "液冷概念"},
        )
        self.assertEqual(picked[0]["sector"], "液冷概念")

    def test_no_membership_keeps_legacy_behavior(self):
        # board_membership 缺省（成分表故障退化）：老行为可用，但不再有任意板块纠错
        leaders = {"CPO": [{"ts_code": "603118.SH", "name": "共进股份",
                            "streak": 2, "pct_chg": 10.0}]}
        picked, _ = compose_offense_candidates(
            MAINLINE_ITEMS, leaders, [], FAMILY_VERDICTS, set(),
        )
        self.assertEqual(picked[0]["sector"], "CPO")


if __name__ == "__main__":
    unittest.main()


class SynergyStreakContractTest(unittest.TestCase):
    """F2（2026-09-08 外部审查）：仅从合力入口进入的 3 板+ 票必须被过热剔除。

    合力 _collect 原不传 limit_streak（默认 0），streak>max_streak 的过热
    剔除对合力票失效，4 板票能进正式池且记录 streak=0。
    """

    def test_synergy_only_high_streak_goes_overheated(self):
        synergy = [{"ts_code": "600506.SH", "stock_name": "统一股份", "industry": "通信设备",
                    "seat_count": 3, "total_net_yi": 1.0, "pct_chg": 10.0,
                    "limit_streak": 4}]
        picked, overheated = compose_offense_candidates(
            MAINLINE_ITEMS, {}, synergy, FAMILY_VERDICTS, set(),
        )
        self.assertEqual(picked, [])
        self.assertEqual([o["streak"] for o in overheated], [4])

    def test_synergy_streak_merged_when_leader_overlaps(self):
        synergy = [{"ts_code": "603118.SH", "stock_name": "共进股份", "industry": "通信设备",
                    "seat_count": 3, "total_net_yi": 1.5, "pct_chg": 10.0,
                    "limit_streak": 2}]
        picked, _ = compose_offense_candidates(
            MAINLINE_ITEMS, {}, synergy, FAMILY_VERDICTS, set(),
        )
        self.assertEqual([p["streak"] for p in picked], [2])


class ExclusionBeforeQuotaTest(unittest.TestCase):
    """F6（2026-09-08 外部审查）：资格排除发生在名额截断之前，合格票递补。"""

    def test_excluded_stocks_do_not_consume_family_quota(self):
        leaders = {"CPO": [
            {"ts_code": "688001.SH", "name": "科创甲", "streak": 2, "pct_chg": 10.0},
            {"ts_code": "688002.SH", "name": "科创乙", "streak": 2, "pct_chg": 10.0},
            {"ts_code": "688003.SH", "name": "科创丙", "streak": 2, "pct_chg": 10.0},
            {"ts_code": "600100.SH", "name": "主板合格", "streak": 2, "pct_chg": 10.0},
        ]}
        picked, _ = compose_offense_candidates(
            MAINLINE_ITEMS, leaders, [], FAMILY_VERDICTS, set(),
        )
        symbols = [p["symbol"] for p in picked]
        self.assertIn("600100", symbols)
        self.assertNotIn("688001", symbols)
