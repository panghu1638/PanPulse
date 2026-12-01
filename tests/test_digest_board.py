"""定格分组口径（概念线为纲）单测：digest_board 规则回归网（2026-11-10 子任务 B）。

离线：peek_stock_concepts 打桩，同花顺一级行业 l1_map 直接传入。
"""
from __future__ import annotations

import unittest
from unittest import mock

import concept_overlay

TD = "2026-11-10"


def _stock(symbol: str, industry: str, streak: int = 1, **extra) -> dict:
    suffix = ".SH" if symbol.startswith("6") else ".SZ"
    return {
        "symbol": symbol, "ts_code": symbol + suffix, "name": f"票{symbol}",
        "industry": industry, "streak": streak, "board_display": industry, **extra,
    }


def _assign(stocks, concepts, *, direction="up", l1_map=None, protected=None, keep_existing=False):
    with mock.patch.object(
        concept_overlay, "peek_stock_concepts",
        side_effect=lambda sym, td, **_: concepts.get(sym.split(".")[0], []),
    ):
        concept_overlay.assign_digest_boards(
            stocks, TD, direction, l1_map or {}, protected or set(), keep_existing=keep_existing,
        )
    return {s["symbol"]: s for s in stocks}


class DigestCoreConceptTests(unittest.TestCase):
    def test_fourth_concept_does_not_form_line(self):
        # 杂票的强概念标签排位靠后（新炬网络 机器人 #17）→ 不入线，落一级大类
        stocks = [_stock("600001", "IT服务"), _stock("600002", "汽车零部件"),
                  _stock("600003", "专用设备"), _stock("600004", "通用设备")]
        concepts = {
            "600001": ["云计算", "数据中心", "信创", "机器人概念"],
            "600002": ["机器人概念"], "600003": ["机器人概念"], "600004": ["机器人概念"],
        }
        by = _assign(stocks, concepts, l1_map={"600001.SH": "计算机"})
        self.assertEqual(by["600001"]["digest_board"], "计算机")
        for sym in ("600002", "600003", "600004"):
            self.assertEqual(by[sym]["digest_board"], "机器人")
            self.assertEqual(by[sym]["digest_line_count"], 3)

    def test_umbrella_and_broad_tags_skipped_before_top3(self):
        # 伞概念/宽标签不占前 3 名额，也不计入核心概念
        # 跨大类样本（同大类小线会被「小线并大类」并回，见 DigestFoldTests）
        stocks = [_stock("600011", "电池"), _stock("600012", "化学制品"), _stock("600013", "通用设备")]
        concepts = {s: ["融资融券", "电池技术", "新能源车", "固态电池"] for s in ("600011", "600012", "600013")}
        by = _assign(stocks, concepts)
        for s in by.values():
            self.assertEqual(s["digest_board"], "固态电池")

    def test_line_family_merges_counts(self):
        # 人形机器人 + 减速器 + 机器人概念 各 1 家 → 机器人×3 成线
        stocks = [_stock("600021", "汽车零部件"), _stock("600022", "通用设备"), _stock("600023", "专用设备")]
        concepts = {"600021": ["人形机器人"], "600022": ["减速器"], "600023": ["机器人概念"]}
        by = _assign(stocks, concepts)
        for s in by.values():
            self.assertEqual(s["digest_board"], "机器人")
            self.assertEqual(s["digest_line_count"], 3)

    def test_media_subthemes_merge_with_media_l1_group(self):
        # 2026-11-10 用户拍板：文娱消费/短剧/谷子经济… 并成「传媒」一条线，
        # 线名与同花顺一级「传媒」同名 → 未入线的传媒散票落进同一组
        stocks = [_stock(s, "游戏") for s in ("600121", "600122", "600123", "600124")]
        concepts = {
            "600121": ["文娱消费"], "600122": ["短剧互动游戏"], "600123": ["谷子经济"],
            "600124": ["小红书概念"],
        }
        l1 = {f"{s}.SH": "传媒" for s in concepts}
        by = _assign(stocks, concepts, l1_map=l1)
        for sym in ("600121", "600122", "600123"):
            self.assertEqual(by[sym]["digest_board"], "传媒")
            self.assertEqual(by[sym]["digest_line_count"], 3)
        self.assertEqual(by["600124"]["digest_board"], "传媒")
        self.assertNotIn("digest_line_count", by["600124"])

    def test_two_stocks_do_not_form_line(self):
        stocks = [_stock("600031", "文化传媒"), _stock("600032", "出版")]
        concepts = {"600031": ["短剧互动游戏"], "600032": ["短剧互动游戏"]}
        by = _assign(stocks, concepts, l1_map={"600031.SH": "传媒", "600032.SH": "传媒"})
        for s in by.values():
            self.assertEqual(s["digest_board"], "传媒")
            self.assertNotIn("digest_line_count", s)

    def test_line_with_fewer_than_three_actual_members_is_pruned(self):
        # 短剧挂标 3 家，但其中 1 家被更强的 AI应用 线分走 → 实际 2 家 → 解散回大类
        stocks = [_stock(s, "游戏") for s in ("600041", "600042", "600043", "600044", "600045")]
        concepts = {
            "600041": ["人工智能", "短剧互动游戏"],
            "600042": ["AIGC概念"],
            "600043": ["AI应用"],
            "600044": ["短剧互动游戏"],
            "600045": ["短剧互动游戏"],
        }
        l1 = {f"{s}.SH": "传媒" for s in concepts}
        l1.update({"600042.SH": "计算机", "600043.SH": "通信"})  # AI应用 跨大类，不触发小线并大类
        by = _assign(stocks, concepts, l1_map=l1)
        for sym in ("600041", "600042", "600043"):
            self.assertEqual(by[sym]["digest_board"], "AI应用")
        for sym in ("600044", "600045"):
            self.assertEqual(by[sym]["digest_board"], "传媒")

    def test_streak_stock_joins_line(self):
        stocks = [_stock("600051", "汽车零部件", streak=4), _stock("600052", "专用设备"),
                  _stock("600053", "通用设备")]
        concepts = {s: ["机器人概念"] for s in ("600051", "600052", "600053")}
        by = _assign(stocks, concepts)
        self.assertEqual(by["600051"]["digest_board"], "机器人")

    def test_protected_stock_keeps_industry_and_not_counted(self):
        stocks = [_stock("600061", "光模块"), _stock("600062", "通信设备"), _stock("600063", "通信设备")]
        concepts = {s: ["CPO概念"] for s in ("600061", "600062", "600063")}
        by = _assign(stocks, concepts, protected={"600061"},
                     l1_map={"600062.SH": "通信", "600063.SH": "通信"})
        self.assertEqual(by["600061"]["digest_board"], "光模块")
        # 保护票不计数 → CPO 只剩 2 家不成线
        self.assertEqual(by["600062"]["digest_board"], "通信")

    def test_l1_missing_falls_back_to_industry(self):
        by = _assign([_stock("600071", "出版")], {})
        self.assertEqual(by["600071"]["digest_board"], "出版")
        self.assertEqual(by["600071"]["digest_l2"], "出版")

    def test_board_display_untouched(self):
        stocks = [_stock(s, ind, board_display="机器人概念")
                  for s, ind in (("600081", "汽车零部件"), ("600082", "通用设备"), ("600083", "专用设备"))]
        concepts = {s: ["机器人概念"] for s in ("600081", "600082", "600083")}
        by = _assign(stocks, concepts)
        for s in by.values():
            self.assertEqual(s["board_display"], "机器人概念")
            self.assertEqual(s["digest_board"], "机器人")


class DigestOtherPoolsTests(unittest.TestCase):
    def test_broken_and_down_use_l1_only(self):
        for direction in ("broken", "down"):
            stocks = [_stock(s, "汽车零部件") for s in ("600091", "600092", "600093")]
            concepts = {s: ["机器人概念"] for s in ("600091", "600092", "600093")}
            by = _assign(stocks, concepts, direction=direction, l1_map={"600091.SH": "汽车"})
            self.assertEqual(by["600091"]["digest_board"], "汽车")
            self.assertEqual(by["600092"]["digest_board"], "汽车零部件")

    def test_keep_existing_archive_values(self):
        stocks = [_stock("600101", "出版", digest_board="传媒")]
        by = _assign(stocks, {}, l1_map={"600101.SH": "其他"}, keep_existing=True)
        self.assertEqual(by["600101"]["digest_board"], "传媒")

    def test_live_pool_recomputes_stale_values(self):
        # live 池对象在接口缓存里原位复用：不得沿用上一轮写下的 digest_board
        stocks = [_stock("600111", "出版", digest_board="旧组")]
        by = _assign(stocks, {}, l1_map={"600111.SH": "传媒"})
        self.assertEqual(by["600111"]["digest_board"], "传媒")


class DigestFundBoardsTests(unittest.TestCase):
    """子任务 C：组名 → 东财资金板块候选（同名 → 线族成员 → 一级别名）。"""

    def test_line_candidates_are_name_then_family_members(self):
        self.assertEqual(
            concept_overlay.digest_fund_boards("机器人"),
            ["机器人", "机器人概念", "人形机器人", "减速器"],
        )

    def test_l1_alias_appended_after_name(self):
        self.assertEqual(concept_overlay.digest_fund_boards("机械设备"), ["机械设备", "机械"])
        self.assertEqual(concept_overlay.digest_fund_boards("计算机"), ["计算机"])

    def test_up_stocks_carry_candidates_broken_does_not(self):
        stocks = [_stock(s, ind) for s, ind in (("600131", "汽车零部件"), ("600132", "通用设备"), ("600133", "专用设备"))]
        concepts = {s: ["机器人概念"] for s in ("600131", "600132", "600133")}
        by = _assign(stocks, concepts)
        self.assertEqual(by["600131"]["digest_fund_boards"][0], "机器人")
        broken = [_stock("600134", "通用设备", digest_fund_boards=["旧"])]
        by = _assign(broken, {}, direction="broken", l1_map={"600134.SH": "机械设备"})
        self.assertNotIn("digest_fund_boards", by["600134"])


class DigestFoldTests(unittest.TestCase):
    """2026-11-10 用户拍板：小线并大类（D1）+ 第 3 位跨大类不入线（D2）。"""

    def test_small_line_dominated_by_one_l1_folds_back(self):
        # 创新药×4（3 家医药 + 1 家化工）→ 解散，各回自己的一级大类
        stocks = [_stock(s, "化学制药") for s in ("600201", "600202", "600203", "600204")]
        concepts = {s: ["创新药"] for s in ("600201", "600202", "600203", "600204")}
        l1 = {"600201.SH": "医药生物", "600202.SH": "医药生物", "600203.SH": "医药生物", "600204.SH": "基础化工"}
        by = _assign(stocks, concepts, l1_map=l1)
        for sym in ("600201", "600202", "600203"):
            self.assertEqual(by[sym]["digest_board"], "医药生物")
            self.assertNotIn("digest_line_count", by[sym])
        self.assertEqual(by["600204"]["digest_board"], "基础化工")

    def test_five_member_line_stays(self):
        syms = ("600211", "600212", "600213", "600214", "600215")
        by = _assign([_stock(s, "半导体") for s in syms], {s: ["存储芯片"] for s in syms},
                     l1_map={f"{s}.SH": "电子" for s in syms})
        for s in by.values():
            self.assertEqual(s["digest_board"], "存储芯片")

    def test_mixed_l1_small_line_stays(self):
        # 同大类占 50% < 60% → 跨板块题材，保留成线
        syms = ("600221", "600222", "600223", "600224")
        l1 = dict(zip((f"{s}.SH" for s in syms), ("电力设备", "电力设备", "有色金属", "机械设备")))
        by = _assign([_stock(s, "x") for s in syms], {s: ["光伏概念"] for s in syms}, l1_map=l1)
        for s in by.values():
            self.assertEqual(s["digest_board"], "光伏概念")

    def test_third_position_cross_l1_tag_does_not_join(self):
        # 机器人主体大类=汽车（第1位挂标票）；锦江式第3位跨大类票不计挂标不入线，
        # 同大类第3位、跨大类第2位照入
        main = ("600231", "600232", "600233")
        stocks = [_stock(s, "汽车零部件") for s in main] + [
            _stock("600234", "酒店"), _stock("600235", "汽车零部件"), _stock("600236", "IT服务"),
        ]
        concepts = {s: ["机器人概念"] for s in main}
        concepts.update({
            "600234": ["免税店", "旅游", "人形机器人"],
            "600235": ["汽车热管理", "一体化压铸", "减速器"],
            "600236": ["信创", "人形机器人"],
        })
        l1 = {f"{s}.SH": "汽车" for s in (*main, "600235")}
        l1.update({"600234.SH": "社会服务", "600236.SH": "计算机"})
        by = _assign(stocks, concepts, l1_map=l1)
        self.assertEqual(by["600234"]["digest_board"], "社会服务")
        for sym in (*main, "600235", "600236"):
            self.assertEqual(by[sym]["digest_board"], "机器人")
            self.assertEqual(by[sym]["digest_line_count"], 5)

    def test_line_of_only_third_position_tags_uses_all_holders(self):
        # 氢能源×3 全是第 3 位、三个大类 → 主体大类按全部挂标票取，跨大类者不入线
        syms = ("600241", "600242", "600243")
        concepts = {s: [f"甲{s}", f"乙{s}", "氢能源"] for s in syms}
        l1 = dict(zip((f"{s}.SH" for s in syms), ("电子", "医药生物", "机械设备")))
        by = _assign([_stock(s, "x") for s in syms], concepts, l1_map=l1)
        self.assertEqual([by[s]["digest_board"] for s in syms], ["电子", "医药生物", "机械设备"])

    def test_concept_fund_aliases(self):
        self.assertEqual(concept_overlay.digest_fund_boards("消费电子概念"), ["消费电子概念", "消费电子"])
        self.assertEqual(concept_overlay.digest_fund_boards("PCB概念"), ["PCB概念", "PCB"])


if __name__ == "__main__":
    unittest.main()
