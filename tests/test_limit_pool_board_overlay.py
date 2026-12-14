"""涨停池板块归属（池内同线聚集口径）单测：8/20 概念错标修复的回归网。"""
from __future__ import annotations

import unittest
from unittest import mock

import concept_overlay


def _stock(symbol: str, industry: str, name: str = "样本", streak: int = 1) -> dict:
    return {"symbol": symbol, "name": name, "industry": industry, "pct_chg": 9.99, "streak": streak}


class LimitPoolBoardOverlayTests(unittest.TestCase):
    def _overlay(
        self,
        stocks: list[dict],
        concepts: dict[str, list[str]],
        members: set[str] | None = None,
        protected_symbols: set[str] | None = None,
    ):
        pool = {"trade_date": "2026-08-20", "stocks": stocks}
        with mock.patch.object(
            concept_overlay, "peek_stock_concepts",
            side_effect=lambda sym, td, **_: concepts.get(sym.split(".")[0], []),
        ), mock.patch.object(concept_overlay, "_enrich_concepts_background"):  # 测试不触网
            concept_overlay.overlay_limit_pool_boards(
                pool, "2026-08-20", members, protected_symbols,
            )
        return pool

    def test_industry_cluster_keeps_industry(self):
        # 行业 ≥2 家涨停：行业就是今日的线，不被概念拆碎（化学制药×12 案例）。
        # 2026-09-03 美诺华拍板后的语义更新：概念簇把行业簇**完整聚起**（聚集数
        # ≥行业家数）时改用市场线名——精准医疗×2 恰是化学制药×2 同一批票
        pool = self._overlay(
            [_stock("000001", "化学制药"), _stock("000002", "化学制药")],
            {"000001": ["精准医疗", "单抗概念"], "000002": ["精准医疗"]},
        )
        by = {st["symbol"]: st["board_display"] for st in pool["stocks"]}
        self.assertEqual(by["000001"], "精准医疗")
        self.assertEqual(by["000002"], "精准医疗")
        # 单抗概念×1 弱簇不构成线，只作为 000001 的次选证据存在
        self.assertEqual(pool["stocks"][0]["concept"], "精准医疗")

    def test_solo_industry_with_concept_cluster_overlays(self):
        # 莲花控股式壳票：行业孤票 + 同概念 ≥2 家涨停 → 改判聚集概念
        pool = self._overlay(
            [
                _stock("600186", "食品", "莲花控股"),
                _stock("000101", "互联网服务", "甲"),
                _stock("000102", "消费电子", "乙"),
            ],
            {"600186": ["算力概念", "食品加工"], "000101": ["算力概念"], "000102": ["算力概念"]},
        )
        first = pool["stocks"][0]
        self.assertEqual(first["board_display"], "算力概念")
        self.assertEqual(first["concept"], "算力概念")
        self.assertEqual(first["shell_industry"], "食品")
        self.assertEqual(first["concept_count"], 3)

    def test_no_cluster_falls_back_to_industry(self):
        # 8/20 京投发展案例：行业孤票、概念也无聚集 → 维持行业，不标北交所概念
        pool = self._overlay(
            [_stock("600683", "房地产开", "京投发展"), _stock("000001", "生物制品")],
            {"600683": ["北交所概念", "央国企改革", "创投"], "000001": []},
        )
        self.assertEqual(pool["stocks"][0]["board_display"], "房地产开")
        self.assertNotIn("concept", pool["stocks"][0])

    def test_bigger_cluster_wins_and_member_board_breaks_tie(self):
        # 聚集家数优先；平票时判词成员板优先（标注可点可追溯）
        pool = self._overlay(
            [
                _stock("600186", "食品", "壳票"),
                _stock("000101", "互联网服务"),
                _stock("000102", "消费电子"),
                _stock("000103", "房地产开"),
            ],
            {
                "600186": ["冷门概念", "算力概念"],
                "000101": ["算力概念"],
                "000102": ["算力概念"],
                "000103": ["冷门概念"],
            },
            members={"算力概念"},
        )
        self.assertEqual(pool["stocks"][0]["board_display"], "算力概念")

    def test_cold_cache_keeps_industry(self):
        # 概念缓存冷（F10 未预热）：全部回退行业口径，接口不受影响
        pool = self._overlay([_stock("000001", "医疗服务")], {})
        self.assertEqual(pool["stocks"][0]["board_display"], "医疗服务")
        self.assertNotIn("concept", pool["stocks"][0])

    def test_umbrella_concept_cluster_excluded(self):
        # 8/20 实锤回归：央国企改革聚 11 家（京投·地产/橡胶·种植/商旅·旅游
        # 互不相干）是属性伞不是线——聚集再多也不得赢得归属，回退行业
        pool = self._overlay(
            [
                _stock("600683", "房地产开", "京投发展"),
                _stock("601118", "种植业", "海南橡胶"),
                _stock("600250", "旅游及景", "南京商旅"),
                _stock("000101", "化学制药", "药甲"),
                _stock("000102", "化学制药", "药乙"),
            ],
            {
                "600683": ["央国企改革", "一带一路"],
                "601118": ["央国企改革"],
                "600250": ["央国企改革", "一带一路"],
                "000101": ["创新药"],
                "000102": ["创新药"],
            },
        )
        # 行业聚集（化学制药×2）优先不动；三个国企孤行业票维持行业
        self.assertEqual(pool["stocks"][0]["board_display"], "房地产开")
        self.assertEqual(pool["stocks"][1]["board_display"], "种植业")
        self.assertEqual(pool["stocks"][2]["board_display"], "旅游及景")

    def test_multi_board_leader_keeps_industry(self):
        # 连板票（金健米业 4板·农产品加案例）是线的龙头，身份就是行业，
        # 不拆到概念——哪怕它挂着当日聚集的概念
        pool = self._overlay(
            [
                _stock("600127", "农产品加", "金健米业", streak=4),
                _stock("000101", "综合Ⅱ", "甲"),
                _stock("000102", "一般零售", "乙"),
            ],
            {"600127": ["新零售"], "000101": ["新零售"], "000102": ["新零售"]},
        )
        self.assertEqual(pool["stocks"][0]["board_display"], "农产品加")
        self.assertNotIn("concept", pool["stocks"][0])

    def test_regional_umbrella_excluded(self):
        # 深圳特区 5 家聚集（8/20 深中华A 案例）同为地域散属性：不参与归属
        pool = self._overlay(
            [_stock("000017", "饰品", "深中华A"), _stock("000101", "一般零售"), _stock("000102", "房地产开")],
            {"000017": ["深圳特区"], "000101": ["深圳特区"], "000102": ["深圳特区"]},
        )
        self.assertEqual(pool["stocks"][0]["board_display"], "饰品")

    def test_rural_revitalization_umbrella_excluded(self):
        # 乡村振兴（2026-09-02 补收）：政策属性伞不参与归属——9/1 青山纸业·造纸
        # 被 16 家乡村振兴聚集抢走的实锤案；孤票无概念证据时诚实回退行业
        pool = self._overlay(
            [_stock("600103", "造纸"), _stock("600371", "种植业"), _stock("000998", "种植业")],
            {"600103": ["共封装光学(CPO)", "乡村振兴"], "600371": ["乡村振兴"], "000998": ["乡村振兴"]},
        )
        by = {st["symbol"]: st["board_display"] for st in pool["stocks"]}
        self.assertEqual(by["600103"], "造纸")   # CPO 聚集=1 进不了门槛，伞不抢 → 行业回退
        self.assertEqual(by["600371"], "种植业")  # 行业≥2 家聚集保持行业

    def test_umbrella_variant_substring_excluded(self):
        # 2026-09-03 实锤：信达地产·房地产被「央企国企改革」抢标——F10 同时存在
        # 央国企改革/央企国企改革 两个变体名，精确表拦不住变体；子串根一网打尽
        self.assertTrue(concept_overlay.is_umbrella_concept("央企国企改革"))
        self.assertTrue(concept_overlay.is_umbrella_concept("央国企改革"))
        self.assertFalse(concept_overlay.is_umbrella_concept("车路云一体化"))  # 真实交易线勿误伤
        pool = self._overlay(
            [
                _stock("600657", "房地产开发", "信达地产"),
                _stock("600011", "电力"),
                _stock("600012", "证券"),
                _stock("600013", "公交"),
                _stock("600014", "航运"),
            ],
            {"600657": ["央企国企改革", "物业管理"],
             "600011": ["央企国企改革"], "600012": ["央企国企改革"],
             "600013": ["央企国企改革"], "600014": ["央企国企改革"]},
        )
        by = {st["symbol"]: st["board_display"] for st in pool["stocks"]}
        # 伞变体聚集 5 家也不得抢：行业孤票诚实回退行业，其余成员各自回退
        self.assertEqual(by["600657"], "房地产开发")
        self.assertEqual(by["600011"], "电力")

    def test_concept_cluster_covering_industry_uses_market_line(self):
        # 2026-09-03 美诺华实锤：化学制药×2（美诺华+德展健康）恰是减肥药×2
        # 同一批票——概念簇完整聚起行业簇时用市场线名，不写行业分类
        pool = self._overlay(
            [
                _stock("603538", "化学制药", "美诺华"),
                _stock("000813", "化学制药", "德展健康"),
                _stock("600000", "银行"),
            ],
            {"603538": ["减肥药", "合成生物"], "000813": ["减肥药", "合成生物"],
             "600000": ["减肥药"]},
        )
        by = {st["symbol"]: st["board_display"] for st in pool["stocks"]}
        self.assertEqual(by["603538"], "减肥药")
        self.assertEqual(by["000813"], "减肥药")

    def test_weaker_concept_cluster_keeps_industry_line(self):
        # 8/20 化药×12 原意：概念簇（CRO×2）弱于行业簇（化学制药×3）→ 保行业不拆碎
        pool = self._overlay(
            [
                _stock("603538", "化学制药", "美诺华"),
                _stock("000813", "化学制药", "德展健康"),
                _stock("600XXX", "化学制药", "第三只"),
            ],
            {"603538": ["CRO概念"], "000813": ["CRO概念"]},
        )
        for stock in pool["stocks"]:
            self.assertEqual(stock["board_display"], "化学制药")

    def test_streak_leader_keeps_industry_identity(self):
        # 连板票的行业龙头身份不参与概念改判（即使概念簇盖满行业簇）
        pool = self._overlay(
            [
                _stock("603538", "化学制药", "美诺华", streak=2),
                _stock("000813", "化学制药", "德展健康"),
            ],
            {"603538": ["减肥药"], "000813": ["减肥药"]},
        )
        by = {st["symbol"]: st["board_display"] for st in pool["stocks"]}
        self.assertEqual(by["603538"], "化学制药")
        self.assertEqual(by["000813"], "减肥药")

    def test_covering_path_immune_to_strong_cross_family_wide_label(self):
        # 9/3 美诺华案第二刀：减肥药×2 覆盖化学制药×2，美诺华 F10 边缘挂着
        # 机器人概念×10（全场最强簇）——覆盖路径只认同族概念，宽标签不抢
        pool = self._overlay(
            [
                _stock("603538", "化学制药", "美诺华"),
                _stock("000813", "化学制药", "德展健康"),
                _stock("300001", "自动化设备", "机器人甲"),
                _stock("300002", "机械设备", "机器人乙"),
            ],
            {"603538": ["减肥药", "机器人概念"], "000813": ["减肥药"],
             "300001": ["机器人概念"], "300002": ["机器人概念"]},
        )
        by = {st["symbol"]: st["board_display"] for st in pool["stocks"]}
        self.assertEqual(by["603538"], "减肥药")
        self.assertEqual(by["000813"], "减肥药")
        # 机器人簇自己的票按原路径归机器人概念
        self.assertEqual(by["300001"], "机器人概念")

    def test_empty_pool_noop(self):
        pool = {"trade_date": "2026-08-20", "stocks": []}
        concept_overlay.overlay_limit_pool_boards(pool, "2026-08-20")
        self.assertEqual(pool["stocks"], [])

    def test_generic_attribute_concepts_never_win(self):
        # 8/26 同宇新材案：专精特新/新材料这类资质/超大类标签聚 2 家也不得
        # 抢走行业，无其他聚集证据就诚实回退行业
        pool = self._overlay(
            [
                _stock("301630", "电子化学品", "同宇新材"),
                _stock("603396", "光伏设备", "金辰股份"),
            ],
            {
                "301630": ["PCB", "PCB概念", "专精特新", "新材料"],
                "603396": ["专精特新", "新材料"],
            },
        )
        self.assertEqual(pool["stocks"][0]["board_display"], "电子化学品")
        self.assertNotIn("concept", pool["stocks"][0])
        self.assertEqual(pool["stocks"][1]["board_display"], "光伏设备")

    def test_protected_identity_not_reanchored_by_concept_cluster(self):
        # 覆盖表生效中的 symbol（同宇→PCB概念/上海洗霸→固态电池）已人工拍板，
        # 即使池内有更强的概念簇也不得改判（8/26 华为概念×4 抢上海洗霸案）
        pool = self._overlay(
            [
                _stock("603200", "固态电池", "上海洗霸"),
                _stock("003040", "通信设备", "楚天龙"),
                _stock("000536", "光学光电子", "华映科技"),
            ],
            {
                "603200": ["固态电池", "华为概念", "液冷服务器"],
                "003040": ["华为概念"],
                "000536": ["华为概念", "液冷服务器"],
            },
            protected_symbols={"603200"},
        )
        first = pool["stocks"][0]
        self.assertEqual(first["board_display"], "固态电池")
        self.assertNotIn("concept", first)
        # 其余两票仍可随华为概念簇改判，不受保护票株连
        self.assertEqual(pool["stocks"][1]["board_display"], "华为概念")

    def test_true_industry_prefers_same_family_concept_cluster(self):
        # 8/26 实锤：千金药业·中药被数字经济×7、万泰生物·医疗器械被
        # DeepSeek×5 抢走——真行业孤票若有同行业家族内的概念簇（病原体防治×4，
        # 医药医疗族）必须优先，跨家族宽标签不得带偏
        pool = self._overlay(
            [
                _stock("603392", "医疗器械", "万泰生物"),
                _stock("688185", "生物制品", "康希诺"),
                _stock("600479", "中药", "千金药业"),
                _stock("000536", "光学光电子", "华映科技"),
            ],
            {
                "603392": ["病原体防治", "DeepSeek概念", "数字经济"],
                "688185": ["病原体防治", "DeepSeek概念", "数字经济"],
                "600479": ["病原体防治", "DeepSeek概念", "数字经济"],
                "000536": ["病原体防治", "DeepSeek概念", "数字经济"],
            },
        )
        # 医药医疗族三票聚到同族概念，不再被 DeepSeek/数字经济跨族簇抢走
        self.assertEqual(pool["stocks"][0]["board_display"], "病原体防治")
        self.assertEqual(pool["stocks"][1]["board_display"], "病原体防治")
        self.assertEqual(pool["stocks"][2]["board_display"], "病原体防治")
        # 非医药真行业无同族候选，维持原跨族簇口径
        self.assertEqual(pool["stocks"][3]["board_display"], "DeepSeek概念")

    def test_weak_same_family_cluster_does_not_beat_strong_cross_family(self):
        # 同族优先有门槛：消费电子×2 弱标签不得压过华为×5 强线（华映科技
        # 8/26 实锤），但病原体防治×3 ≥ 最强簇一半仍抢回医药线
        pool = self._overlay(
            [
                _stock("603392", "医疗器械", "万泰生物"),
                _stock("688185", "生物制品", "康希诺"),
                _stock("600479", "中药", "千金药业"),
                _stock("000536", "光学光电子", "华映科技"),
                _stock("002855", "消费电子", "捷荣技术"),
                _stock("003040", "通信设备", "楚天龙"),
                _stock("603083", "通信设备", "剑桥科技"),
                _stock("603200", "环境治理", "上海洗霸"),
                _stock("000017", "贵金属", "深中华A"),
            ],
            {
                "603392": ["病原体防治", "DeepSeek概念"],
                "688185": ["病原体防治", "DeepSeek概念"],
                "600479": ["病原体防治", "DeepSeek概念"],
                "000536": ["消费电子概念", "华为概念"],
                "002855": ["消费电子概念"],
                "003040": ["华为概念"],
                "603083": ["华为概念"],
                "603200": ["华为概念"],
                "000017": ["华为概念"],
            },
        )
        self.assertEqual(pool["stocks"][0]["board_display"], "病原体防治")
        self.assertEqual(pool["stocks"][3]["board_display"], "华为概念")

class LimitPoolStaleCacheTests(unittest.TestCase):
    """2026-11-10 盘中实锤：池内票概念缓存停在前一日，peek 只认当日 →
    整批票不参与聚集计数；后台富化只补泛壳/孤票，行业≥2 家的票永不刷新。"""

    def setUp(self):
        self._orig_cache = concept_overlay._concept_cache
        self._orig_loaded = concept_overlay._cache_loaded
        concept_overlay._cache_loaded = True
        concept_overlay._concept_cache = {
            "600001": {"date": "2026-11-09", "concepts": ["机器人概念"]},
            "600002": {"date": "2026-11-10", "concepts": ["机器人概念"]},
            "600003": {"date": "2026-11-06", "concepts": ["机器人概念"]},
            "600004": {"date": "2026-11-10", "concepts": ["汽车热管理"]},
            "600005": {"date": "2026-11-10", "concepts": ["汽车热管理"]},
        }

    def tearDown(self):
        concept_overlay._concept_cache = self._orig_cache
        concept_overlay._cache_loaded = self._orig_loaded

    def _run(self, stocks):
        pool = {"trade_date": "2026-11-10", "stocks": stocks}
        with mock.patch("threading.Thread") as thread:
            concept_overlay.overlay_limit_pool_boards(pool, "2026-11-10")
        return pool, thread

    def test_stale_cache_counts_toward_cluster(self):
        pool, _ = self._run([
            _stock("600001", "塑料"), _stock("600002", "专用设备"), _stock("600003", "通用设备"),
        ])
        for stock in pool["stocks"]:
            self.assertEqual(stock["concept"], "机器人概念")
            self.assertEqual(stock["concept_count"], 3)

    def test_enrich_targets_include_multi_industry_stale_stocks(self):
        _, thread = self._run([
            _stock("600004", "汽车零部件"), _stock("600005", "汽车零部件"),
            _stock("600001", "汽车零部件"),
        ])
        targets = thread.call_args.kwargs["args"][0]
        # 600001 行业×3、非泛壳、未改判，旧逻辑不进富化；缓存非当日必须补
        self.assertIn("600001", targets)
        # 当日缓存、行业≥2 家的票维持旧口径不重复富化
        self.assertNotIn("600004", targets)

    def test_legacy_ths_entry_without_f10_count_triggers_refresh(self):
        # 2026-12-10 L2 审查：老格式 ths=True 缺 f10_count 的当日条目必须补刷，
        # 否则 F10/THS 边界永远无法恢复；当日正常无 ths 缓存不重复触发
        concept_overlay._concept_cache = {
            "600010": {"date": "2026-11-10", "concepts": ["x"], "ths": True},
            "600011": {"date": "2026-11-10", "concepts": ["x"], "f10_count": 1},
        }
        _, thread = self._run([
            _stock("600010", "汽车零部件"), _stock("600011", "汽车零部件"),
            _stock("600012", "汽车零部件"),
        ])
        targets = thread.call_args.kwargs["args"][0]
        self.assertIn("600010", targets)
        self.assertNotIn("600011", targets)


class LimitPoolCrossFamilyOverlayTests(unittest.TestCase):
    """2026-12-10 L2 深度审查：跨类覆盖收口 + F10/THS 边界隔离。"""

    def _overlay(self, stocks, concepts):
        pool = {"trade_date": "2026-12-10", "stocks": stocks}
        with mock.patch.object(
            concept_overlay, "peek_stock_concepts",
            side_effect=lambda sym, td, **_: concepts.get(sym.split(".")[0], []),
        ), mock.patch.object(concept_overlay, "_enrich_concepts_background"):
            concept_overlay.overlay_limit_pool_boards(pool, "2026-12-10")
        return pool

    def test_tourism_industry_not_covered_by_wenxin_consumption(self):
        # 旅游及景区×2 只挂「文娱消费」：宽拼盘概念不得覆盖已有 ≥2 家的具体真行业
        pool = self._overlay(
            [_stock("600021", "旅游及景区", "桂林旅游"), _stock("600022", "旅游及景区", "丽江股份")],
            {"600021": ["文娱消费"], "600022": ["文娱消费"]},
        )
        for stock in pool["stocks"]:
            self.assertEqual(stock["board_display"], "旅游及景区")
            self.assertNotIn("concept", stock)

    def test_tourism_same_bucket_concept_still_covers_industry(self):
        # 不可退化闭环：同子桶真线（旅游概念）完整聚起 旅游及景区×2 时仍改名，
        # 只拦跨子桶/宽拼盘，不把合法覆盖一起拦死
        pool = self._overlay(
            [_stock("600021", "旅游及景区", "桂林旅游"), _stock("600022", "旅游及景区", "丽江股份")],
            {"600021": ["旅游概念"], "600022": ["旅游概念"]},
        )
        for stock in pool["stocks"]:
            self.assertEqual(stock["board_display"], "旅游概念")

    def test_shede_solo_stock_immune_to_ths_tail_tourism_cluster(self):
        # 舍得酒业（白酒）孤票：F10 只有「白酒」，THS 尾巴挂「旅游概念」；
        # 池内 旅游概念×5 聚集 → 不得被 THS 尾巴/跨子桶簇抢标（走真实缓存 +
        # prefer_f10 切片，不 mock peek）
        stock = _stock("600702", "白酒", "舍得酒业")
        orig_cache = concept_overlay._concept_cache
        orig_loaded = concept_overlay._cache_loaded
        concept_overlay._cache_loaded = True
        concept_overlay._concept_cache = {
            "600702": {"date": "2026-12-10", "concepts": ["白酒", "旅游概念"], "f10_count": 1, "ths": True},
            **{
                f"60003{i}": {"date": "2026-12-10", "concepts": ["旅游概念"], "f10_count": 1}
                for i in range(1, 6)
            },
        }
        try:
            pool = {"trade_date": "2026-12-10", "stocks": [
                stock, *(_stock(f"60003{i}", f"行业{i}") for i in range(1, 6)),
            ]}
            with mock.patch.object(
                concept_overlay, "_enrich_concepts_background",
            ):
                concept_overlay.overlay_limit_pool_boards(pool, "2026-12-10")
        finally:
            concept_overlay._concept_cache = orig_cache
            concept_overlay._cache_loaded = orig_loaded
        first = pool["stocks"][0]
        self.assertEqual(first["board_display"], "白酒")
        self.assertNotIn("concept", first)
        # 其余 5 票照常随 旅游概念 簇改名，证明只收口了跨子桶/THS 尾巴路径
        for other in pool["stocks"][1:]:
            self.assertEqual(other["board_display"], "旅游概念")


if __name__ == "__main__":
    unittest.main()
