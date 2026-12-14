import re
import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path

import news_api
from news_api import attach_stock_hits, filter_focus_items, match_focus_news, merge_history


class FocusNewsFilterTest(unittest.TestCase):
    def setUp(self):
        # 实体层含 A股公司层（依赖 tushare 名单）：单测注入空词典+冷却，
        # 保持封闭；需要公司层的用例在 StockHitTest 注入小型词典
        self._saved_aliases = (
            news_api._STOCK_ALIAS_MAP, news_api._STOCK_ALIAS_RE, news_api._STOCK_ALIAS_FAILED_AT,
        )
        news_api._STOCK_ALIAS_MAP = {}
        news_api._STOCK_ALIAS_RE = None
        news_api._STOCK_ALIAS_FAILED_AT = time.time()

    def tearDown(self):
        news_api._STOCK_ALIAS_MAP, news_api._STOCK_ALIAS_RE, news_api._STOCK_ALIAS_FAILED_AT = self._saved_aliases

    def test_rejects_entity_only_noise(self):
        self.assertIsNone(match_focus_news("美联储大楼停电", ""))

    def test_accepts_entity_and_signal_from_title_and_detail(self):
        match = match_focus_news("华为举行新品发布会", "昇腾服务器订单超预期")

        self.assertIsNotNone(match)
        self.assertIn("华为", match["matched_entities"])
        self.assertIn("昇腾", match["matched_entities"])
        self.assertIn("新品", match["matched_signals"])
        self.assertIn("订单", match["matched_signals"])
        self.assertEqual(match["category"], "人物公司")

    def test_matches_english_terms_case_insensitively_without_substrings(self):
        match = match_focus_news("TESLA公布季度交付量", "销量超预期")

        self.assertIsNotNone(match)
        self.assertIn("Tesla", match["matched_entities"])
        self.assertIsNone(match_focus_news("联邦档案馆更新资料", "利率不变"))

    def test_matches_frontier_ai_labs_and_compute_leaders(self):
        cases = (
            ("SK海力士考虑扩产HBM", "产能规划即将发布", "SK海力士", "扩产"),
            ("OpenAI发布新模型", "算力投入继续增加", "OpenAI", "模型"),
            ("Anthropic完成新一轮融资", "最新估值上升", "Anthropic", "融资"),
            ("英伟达获得数据中心芯片订单", "", "英伟达", "芯片"),
            ("DeepSeek宣布模型升级", "", "DeepSeek", "模型"),
        )

        for title, detail, entity, signal in cases:
            with self.subTest(entity=entity):
                match = match_focus_news(title, detail)
                self.assertIsNotNone(match)
                self.assertIn(entity, match["matched_entities"])
                self.assertIn(signal, match["matched_signals"])

        hynix_match = match_focus_news("SK海力士考虑扩产HBM", "产能规划即将发布")
        self.assertNotIn("海力士", hynix_match["matched_entities"])
        self.assertIsNone(match_focus_news("OpenAI高管参加行业晚宴", ""))

    def test_collapses_same_ai_event_across_sources(self):
        items = [
            {
                "source": "金十数据",
                "title": "高盛据悉正洽谈参与英伟达5000亿美元AI融资计划",
                "detail": "",
                "timestamp": 3,
            },
            {
                "source": "财联社电报",
                "title": "高盛正与投资者磋商参与英伟达人工智能融资计划",
                "detail": "",
                "timestamp": 2,
            },
            {
                "source": "金十数据",
                "title": "AMD完成47.5亿美元融资用于AI基础设施扩张",
                "detail": "",
                "timestamp": 1,
            },
        ]

        filtered = filter_focus_items(items)

        self.assertEqual([item["title"] for item in filtered], [items[0]["title"], items[2]["title"]])

    def test_deduplicates_normalized_titles_across_sources(self):
        items = [
            {
                "source": "财联社电报",
                "title": "美国CPI不及预期，市场提高降息预期",
                "detail": "",
                "url": "https://example.com/1",
                "pub_date": "2026-08-14 11:18:00",
                "timestamp": 2,
            },
            {
                "source": "金十数据",
                "title": "美国 CPI 不及预期：市场提高降息预期",
                "detail": "",
                "url": "https://example.com/2",
                "pub_date": "2026-08-14 11:17:00",
                "timestamp": 1,
            },
            {
                "source": "华尔街见闻",
                "title": "普通公司举办员工活动",
                "detail": "",
                "url": "https://example.com/3",
                "pub_date": "2026-08-14 11:16:00",
                "timestamp": 0,
            },
        ]

        filtered = filter_focus_items(items)

        self.assertEqual(len(filtered), 1)
        self.assertEqual(filtered[0]["source"], "财联社电报")
        self.assertIn("美国CPI", filtered[0]["matched_entities"])
        self.assertIn("不及预期", filtered[0]["matched_signals"])

    def test_collapses_consecutive_bulletins_from_the_same_subject(self):
        items = [
            {
                "source": "财联社电报",
                "title": "财联社8月14日电，日本央行表示，预计通胀将保持温和。",
                "detail": "",
                "timestamp": 3,
            },
            {
                "source": "金十数据",
                "title": "日本央行：价格上涨将对通胀构成压力。",
                "detail": "",
                "timestamp": 2,
            },
            {
                "source": "金十数据",
                "title": "欧洲央行或为配合政策进一步加息",
                "detail": "",
                "timestamp": 1,
            },
        ]

        filtered = filter_focus_items(items)

        self.assertEqual([item["title"] for item in filtered], [items[0]["title"], items[2]["title"]])


class ExpandedEntityCoverageTest(unittest.TestCase):
    """词表扩容（two_layer_v4）：美股巨头/指数汇率/机器人/中概/医药/大宗/前沿产业/A股政策机构。"""

    def setUp(self):
        # 与 FocusNewsFilterTest 同款隔离：A股公司层置空保持封闭
        self._saved_aliases = (
            news_api._STOCK_ALIAS_MAP, news_api._STOCK_ALIAS_RE, news_api._STOCK_ALIAS_FAILED_AT,
        )
        news_api._STOCK_ALIAS_MAP = {}
        news_api._STOCK_ALIAS_RE = None
        news_api._STOCK_ALIAS_FAILED_AT = time.time()

    def tearDown(self):
        news_api._STOCK_ALIAS_MAP, news_api._STOCK_ALIAS_RE, news_api._STOCK_ALIAS_FAILED_AT = self._saved_aliases

    def test_us_mega_caps_cn_internet_and_pharma(self):
        apple = match_focus_news("苹果发布iPhone 17", "")
        self.assertEqual(apple["category"], "美股巨头")
        self.assertIn("iPhone", apple["matched_entities"])
        self.assertIn("发布", apple["matched_signals"])

        tencent = match_focus_news("腾讯与阿里达成合作协议", "")
        self.assertEqual(tencent["category"], "中概互联")
        self.assertIn("腾讯", tencent["matched_entities"])

        lilly = match_focus_news("礼来司美格鲁肽产能扩张", "")
        self.assertEqual(lilly["category"], "医药")
        self.assertIn("司美格鲁肽", lilly["matched_entities"])

    def test_index_rates_fx_need_direction_signals(self):
        rates = match_focus_news("美元指数走强，离岸人民币贬值", "")
        self.assertEqual(rates["category"], "指数利率汇率")
        self.assertIn("走强", rates["matched_signals"])
        self.assertIn("贬值", rates["matched_signals"])

        nasdaq = match_focus_news("纳指收跌1.2%，十年期美债收益率上涨", "")
        self.assertEqual(nasdaq["category"], "指数利率汇率")

    def test_robot_commodity_and_frontier_themes(self):
        robot = match_focus_news("宇树科技人形机器人启动量产", "")
        self.assertEqual(robot["category"], "机器人")
        self.assertIn("宇树科技", robot["matched_entities"])

        gold = match_focus_news("金价创新高，OPEC宣布减产", "")
        self.assertEqual(gold["category"], "大宗商品")
        self.assertIn("减产", gold["matched_signals"])

        solid = match_focus_news("固态电池量产上车", "")
        self.assertEqual(solid["category"], "前沿产业")

    def test_cn_policy_institutions(self):
        csrc = match_focus_news("证监会发布减持新规", "")
        self.assertEqual(csrc["category"], "宏观政策")

        huijin = match_focus_news("汇金增持ETF", "")
        self.assertEqual(huijin["category"], "宏观政策")
        self.assertIn("增持", huijin["matched_signals"])

    def test_ambiguous_words_stay_blocked(self):
        # 「黄金」不收词表：黄金周旅游稿过不了实体层（防「黄金周」误命中）
        self.assertIsNone(match_focus_news("黄金周旅游预订火爆，销量大涨", ""))
        # 「理想」只收「理想汽车」：日常语义不命中
        self.assertIsNone(match_focus_news("多数机构认为理想情况下成本可控", ""))


_NOW_MS = time.time() * 1000.0


def _focused(title: str, timestamp: float, detail: str = "") -> dict:
    match = match_focus_news(title, detail)
    assert match is not None, title
    return {
        "source": "财联社电报",
        "title": title,
        "detail": detail,
        "url": "",
        "pub_date": "",
        "timestamp": timestamp,
        **match,
    }


class NewsHistoryTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_path = news_api._HISTORY_PATH
        self._orig_history = news_api._history
        news_api._HISTORY_PATH = Path(self._tmp.name) / "history.json"
        news_api._history = {}

    def tearDown(self):
        news_api._HISTORY_PATH = self._orig_path
        news_api._history = self._orig_history
        self._tmp.cleanup()

    def test_accumulates_across_fetches(self):
        first = merge_history([_focused("英伟达获得数据中心芯片订单", 2)])
        second = merge_history([_focused("美联储宣布降息25个基点", 3)])

        titles = [item["title"] for item in second]
        self.assertEqual(titles, ["美联储宣布降息25个基点", "英伟达获得数据中心芯片订单"])
        self.assertEqual(len(first), 1)

    def test_dedupes_same_event_and_backfills_detail(self):
        merge_history([_focused("英伟达获得数据中心芯片订单", 2)])
        snapshot = merge_history([
            _focused("英伟达获得数据中心芯片订单", 3, detail="订单金额超预期"),
        ])

        self.assertEqual(len(snapshot), 1)
        self.assertEqual(snapshot[0]["detail"], "订单金额超预期")
        self.assertEqual(snapshot[0]["timestamp"], 3)

    def test_keeps_history_when_upstream_returns_nothing(self):
        merge_history([_focused("英伟达获得数据中心芯片订单", 2)])
        snapshot = merge_history([])

        self.assertEqual(len(snapshot), 1)

    def test_prunes_expired_items(self):
        merge_history([_focused("英伟达获得数据中心芯片订单", 2)])
        for item in news_api._history.values():
            item["first_seen"] = 0
            item["timestamp"] = 0

        snapshot = merge_history([])

        self.assertEqual(snapshot, [])

    def test_persists_to_disk_and_reloads(self):
        merge_history([_focused("英伟达获得数据中心芯片订单", 2)])

        news_api._history = {}
        news_api._load_history()

        self.assertEqual(len(news_api._history), 1)


class StockHitTest(unittest.TestCase):
    """attach_stock_hits：标题/正文直接命名的 A股公司 → 可点标的片；公司层作为实体层一员。"""

    ALIASES = {
        "宁德时代": "300750.SZ",
        "时代出版": "601999.SH",
        "中际旭创": "300308.SZ",
        "贵州茅台": "600519.SH",
        "中信证券": "600030.SH",
    }

    def setUp(self):
        self._saved = (
            news_api._STOCK_ALIAS_MAP, news_api._STOCK_ALIAS_RE, news_api._STOCK_ALIAS_FAILED_AT,
        )
        news_api._STOCK_ALIAS_MAP = dict(self.ALIASES)
        news_api._STOCK_ALIAS_RE = re.compile("|".join(
            re.escape(name) for name in sorted(self.ALIASES, key=len, reverse=True)
        ))
        news_api._STOCK_ALIAS_FAILED_AT = 0.0

    def tearDown(self):
        news_api._STOCK_ALIAS_MAP, news_api._STOCK_ALIAS_RE, news_api._STOCK_ALIAS_FAILED_AT = self._saved

    def test_company_news_passes_the_entity_layer(self):
        """A股公司层：直接点名上市公司=实体命中，配公司类信号词即可入池。"""
        match = match_focus_news("宁德时代中标30亿元储能项目", "")

        self.assertIsNotNone(match)
        self.assertEqual(match["category"], "A股公司")
        self.assertIn("宁德时代", match["matched_entities"])
        self.assertIn("中标", match["matched_signals"])

    def test_broker_commentary_without_action_still_dropped(self):
        """券商策略观点（无动作信号词）不该因为券商是上市公司就入池。"""
        self.assertIsNone(match_focus_news("中信证券：二季度基金拉久度的交易特征延续", ""))

    def test_marks_directly_named_companies(self):
        items = [{
            "source": "财联社电报",
            "title": "宁德时代发布三季度财报",
            "detail": "中际旭创同步公布订单",
        }]

        attach_stock_hits(items)

        self.assertEqual(
            items[0]["stock_hits"],
            [{"ts_code": "300750.SZ", "name": "宁德时代"}, {"ts_code": "300308.SZ", "name": "中际旭创"}],
        )

    def test_no_company_no_hits(self):
        items = [{"source": "金十数据", "title": "美联储公布利率决议", "detail": ""}]

        attach_stock_hits(items)

        self.assertEqual(items[0]["stock_hits"], [])

    def test_generic_word_company_names_are_blocked(self):
        """“机器人”是常用词：满篇 AI 新闻都提机器人，但不是在说 300024。"""
        self.assertIn("机器人", news_api._GENERIC_STOCK_NAMES)
        items = [{"source": "金十数据", "title": "马斯克发布人形机器人新品", "detail": ""}]

        attach_stock_hits(items)

        self.assertEqual(items[0]["stock_hits"], [])

    def test_cap_per_item(self):
        items = [{
            "source": "财联社电报",
            "title": "宁德时代 贵州茅台 中际旭创 时代出版",
            "detail": "",
        }]

        attach_stock_hits(items, limit=2)

        self.assertEqual(len(items[0]["stock_hits"]), 2)


class BoardHitTest(unittest.TestCase):
    """东财 stockList 结构化关联码：板块码保留，基金/港股码丢弃。"""

    def test_extracts_board_codes_only(self):
        stock_list = ["90.BK0428", "150.014238", "116.03690", "90.BK1161", "90.BK0428"]
        codes = news_api._eastmoney_board_codes(stock_list)

        self.assertEqual(codes, ["BK0428", "BK1161"])

    def test_attach_board_hits_dedupes_and_translates(self):
        saved = (news_api._BOARD_NAME_CACHE, news_api._BOARD_NAME_TS, set(news_api._BOARD_NAME_PENDING))
        try:
            news_api._BOARD_NAME_CACHE = {"BK0428": "电力"}
            news_api._BOARD_NAME_TS = time.time()
            news_api._BOARD_NAME_PENDING = set()
            items = [{"source": "东方财富", "title": "测试", "stockList": ["90.BK0428", "90.BK0428", "150.014238"]}]

            news_api.attach_board_hits(items)

            self.assertEqual(items[0]["board_hits"][0]["board_code"], "BK0428")
            self.assertEqual(items[0]["board_hits"][0]["sector"], "电力")
        finally:
            news_api._BOARD_NAME_CACHE, news_api._BOARD_NAME_TS = saved[0], saved[1]
            news_api._BOARD_NAME_PENDING.clear()
            news_api._BOARD_NAME_PENDING.update(saved[2])


class DigestExpansionTest(unittest.TestCase):
    """合集类快讯拆条：子条目独立成条、剥编号、非合集原样通过。"""

    DIGEST = {
        "source": "金十数据",
        "title": "金十数据整理：每日科技要闻速递（8月15日）",
        "detail": (
            '<br/>人工智能：<br/>'
            '<span class="section-news">1. 甲骨文：AI数据中心园区项目仍按计划推进。</span><br/>'
            '<span class="section-news">2. 高盛据悉正洽谈参与英伟达5000亿美元AI融资计划。</span><br/>'
            '其他：<br/>'
            '<span class="section-news">1. 土耳其拟明年初发射月球探测器。</span>'
        ),
        "timestamp": 3,
        "url": "https://example.com",
    }

    def test_expands_digest_into_sub_items_with_categories(self):
        expanded = news_api.expand_digest_items([dict(self.DIGEST)])

        self.assertEqual(len(expanded), 3)
        self.assertTrue(all(item["digest_parent"] == self.DIGEST["title"] for item in expanded))
        titles = [item["title"] for item in expanded]
        self.assertTrue(all(not title.startswith(("1.", "2.")) for title in titles))
        # 2026-09-18 P2-12：「选自+分类」注记挪到 provenance，detail 必须干净
        self.assertEqual(all(item["detail"] == "" for item in expanded), True)
        self.assertIn("人工智能", expanded[0]["provenance"])
        self.assertIn("其他", expanded[2]["provenance"])
        # 子条目沿用合集的时间戳与原文链接
        self.assertTrue(all(item["timestamp"] == 3 and item["url"] for item in expanded))

    def test_non_digest_item_passes_through(self):
        plain = {"source": "财联社电报", "title": "英伟达获得数据中心芯片订单", "detail": "", "timestamp": 1}
        expanded = news_api.expand_digest_items([plain])

        self.assertEqual(len(expanded), 1)
        self.assertIs(expanded[0], plain)

    def test_filter_runs_per_sub_item(self):
        kept = news_api.filter_focus_items([dict(self.DIGEST)])

        # 甲骨文+数据中心（two_layer_v4 起甲骨文入实体层）与英伟达+融资存活；
        # 探测器子条无实体被丢；合集本体不再整条入池
        self.assertEqual(
            [item["title"] for item in kept],
            [
                "甲骨文：AI数据中心园区项目仍按计划推进。",
                "高盛据悉正洽谈参与英伟达5000亿美元AI融资计划。",
            ],
        )


class StockNewsLookupTest(unittest.TestCase):
    """GET /api/news/stock/{symbol}：历史池按标的片/公司名反查。"""

    def setUp(self):
        self._saved_history = dict(news_api._history)
        now = time.time() * 1000
        news_api._history = {
            "hit": {
                "source": "财联社电报", "title": "宁德时代中标30亿", "detail": "",
                "timestamp": now, "stock_hits": [{"ts_code": "300750.SZ", "name": "宁德时代"}],
            },
            "stale": {
                "source": "财联社电报", "title": "宁德时代旧闻", "detail": "",
                "timestamp": now - 8 * 86400000, "stock_hits": [{"ts_code": "300750.SZ", "name": "宁德时代"}],
            },
            "other": {
                "source": "金十数据", "title": "美联储加息", "detail": "",
                "timestamp": now, "stock_hits": [],
            },
        }

    def tearDown(self):
        news_api._history = self._saved_history

    def test_looks_up_by_symbol_within_days(self):
        result = news_api.stock_news("300750", days=7, limit=12)

        self.assertEqual(result["symbol"], "300750")
        self.assertEqual(result["total"], 1)
        self.assertEqual([item["title"] for item in result["items"]], ["宁德时代中标30亿"])

    def test_no_match_returns_empty(self):
        result = news_api.stock_news("600519", days=7, limit=12)

        self.assertEqual(result["total"], 0)
        self.assertEqual(result["items"], [])


class RepublishedDuplicateTest(unittest.TestCase):
    """东财改题重发的判重（用户实拍案例：17:20 同一条推了两次）。

    两条标题差「出手」二字、正文一条带【标题】回显一条不带——
    事件键不同导致双双入池。修法：通用回显剥除 + 正文指纹判重。
    """

    LONG_TITLE = "黄仁勋出手安抚AI算力市场：英伟达可能会“为单个投资项目提供最高25%的残值支持机制”"
    SHORT_TITLE = "黄仁勋安抚AI算力市场：英伟达可能会“为单个投资项目提供最高25%的残值支持机制”"
    BODY = ("最新计划引发了投资者对“循环融资”和债务风险的担忧，面对质疑，"
            "黄仁勋再次出面安抚市场。他表示，英伟达可能会“为单个投资项目"
            "提供最高25%的残值支持机制”，并会审慎评估每个项目。此后市场情绪稍微得到缓解。")

    def _pair(self) -> list[dict]:
        ts = 1755258000000
        return [
            {"source": "东方财富", "title": self.LONG_TITLE, "detail": self.BODY, "timestamp": ts},
            {"source": "东方财富", "title": self.SHORT_TITLE,
             "detail": f"【{self.LONG_TITLE}】{self.BODY}", "timestamp": ts},
        ]

    def test_strip_title_echo(self):
        from news_api import _strip_title_echo

        # 精确回显与改题回显都剥掉；无回显不动；超长【】段不误剥
        self.assertEqual(_strip_title_echo(f"【{self.LONG_TITLE}】{self.BODY}"), self.BODY)
        self.assertEqual(_strip_title_echo(f"【标题不同也照样剥】{self.BODY}"), self.BODY)
        self.assertEqual(_strip_title_echo(self.BODY), self.BODY)
        long_bracket = "【" + "长" * 80 + "】正文"
        self.assertEqual(_strip_title_echo(long_bracket), long_bracket)

    def test_filter_collapses_retitle_republish(self):
        filtered = filter_focus_items(self._pair())
        self.assertEqual(len(filtered), 1)
        self.assertNotIn("【", filtered[0]["detail"])

    def test_history_prunes_persisted_pair(self):
        tmp = tempfile.TemporaryDirectory()
        orig_path, orig_history = news_api._HISTORY_PATH, news_api._history
        news_api._HISTORY_PATH = Path(tmp.name) / "history.json"
        news_api._history = {}
        try:
            pair = self._pair()
            focused = [
                {**item, **match_focus_news(item["title"], item["detail"])}
                for item in pair
            ]
            snapshot = merge_history(focused)
            self.assertEqual(len(snapshot), 1)
            self.assertNotIn("【", snapshot[0]["detail"])
        finally:
            news_api._HISTORY_PATH = orig_path
            news_api._history = orig_history
            tmp.cleanup()

    def test_same_story_requires_same_source_and_window(self):
        from news_api import _same_story

        base, other_source, late = self._pair()[0], self._pair()[1], dict(self._pair()[1])
        other_source = {**other_source, "source": "财联社电报"}
        late = {**late, "timestamp": late["timestamp"] + 31 * 60 * 1000}
        self.assertTrue(_same_story(self._pair()[0], self._pair()[1]))
        self.assertFalse(_same_story(base, other_source))
        self.assertFalse(_same_story(base, late))


if __name__ == "__main__":
    unittest.main()


class NewsAuditFixes20260918Test(unittest.TestCase):
    """9/18 七板块审查快讯修复：P1-2 合集子项误吞 / P1-3 subject 键无窗 /
    P2-11 整批无时间戳走降级 / P2-12 父标题不进匹配文本 / P2-13 by_code 入池。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_path = news_api._HISTORY_PATH
        self._orig_history = news_api._history
        news_api._HISTORY_PATH = Path(self._tmp.name) / "history.json"
        news_api._history = {}
        self._saved_aliases = (
            news_api._STOCK_ALIAS_MAP, news_api._STOCK_ALIAS_RE, news_api._STOCK_ALIAS_FAILED_AT,
        )
        news_api._STOCK_ALIAS_MAP = {}
        news_api._STOCK_ALIAS_RE = None
        news_api._STOCK_ALIAS_FAILED_AT = time.time()

    def tearDown(self):
        news_api._HISTORY_PATH = self._orig_path
        news_api._history = self._orig_history
        news_api._STOCK_ALIAS_MAP, news_api._STOCK_ALIAS_RE, news_api._STOCK_ALIAS_FAILED_AT = self._saved_aliases
        self._tmp.cleanup()

    def test_history_cleanup_keeps_digest_siblings(self):
        """同父同分类的合集子项正文指纹必然相同，清理段不得互吞（P1-2）。"""
        base = {
            "source": "金十数据", "detail": "选自「金十整理：科技市场要点」 · 人工智能",
            "digest_parent": "金十整理：科技市场要点",
            "url": "", "pub_date": "", "timestamp": _NOW_MS, "first_seen": _NOW_MS,
            "matched_entities": ["英伟达"], "matched_signals": ["订单"], "category": "前沿AI",
        }
        news_api._history["t1"] = {**base, "title": "英伟达获得数据中心订单"}
        news_api._history["t2"] = {**base, "title": "英伟达宣布芯片涨价", "timestamp": _NOW_MS + 10_000}

        snapshot = merge_history([])

        titles = {item["title"] for item in snapshot}
        self.assertIn("英伟达获得数据中心订单", titles)
        self.assertIn("英伟达宣布芯片涨价", titles)

    def test_history_cleanup_merges_only_within_window(self):
        """同源同正文相隔数小时=两条不同新闻都留；半小时内=改题重发只留新（P3-1 补窗）。"""
        head = "正文主体完全一致的一条快讯内容足够长可以进指纹"
        old = {
            "source": "财联社电报", "title": "旧题", "detail": head, "url": "", "pub_date": "",
            "timestamp": _NOW_MS, "first_seen": _NOW_MS,
            "matched_entities": ["美联储"], "matched_signals": ["降息"], "category": "海外宏观",
        }
        same_window = {**old, "title": "改题重发", "timestamp": _NOW_MS + 10 * 60 * 1000}
        far_apart = {**old, "title": "隔日新稿", "timestamp": _NOW_MS + 5 * 3600 * 1000}
        news_api._history["a"] = dict(old)
        news_api._history["b"] = dict(same_window)
        news_api._history["c"] = dict(far_apart)

        snapshot = merge_history([])

        titles = [item["title"] for item in snapshot]
        self.assertNotIn("旧题", titles)               # 窗口内被新条顶掉
        self.assertIn("改题重发", titles)
        self.assertIn("隔日新稿", titles)              # 窗口外独立保留

    def test_subject_key_new_event_replaces_stale_one(self):
        """同主体超窗=新事件顶替旧闻；窗口内=同一事件不重复（P1-3）。"""
        T = time.time() * 1000.0
        merge_history([_focused("美联储：加息路径仍取决于经济数据", T)])
        snapshot = merge_history([_focused("美联储：通胀顽固性显著上升", T + 2 * 3600 * 1000)])
        titles = [item["title"] for item in snapshot]
        self.assertEqual(titles, ["美联储：通胀顽固性显著上升"])  # 新事件顶旧闻

        snapshot = merge_history([_focused("美联储：加息路径仍取决于经济数据", T + 20 * 60 * 1000)])
        self.assertEqual(len(snapshot), 1)                      # 窗口内同事件去重

    def test_digest_subitem_match_text_is_clean(self):
        """合集子条只按自身文本匹配；父标题的实体词不得击穿两层 AND（P2-12）。"""
        parent_detail = (
            '<br/>人工智能：<br/>'
            '<span class="section-news">1. 土耳其拟明年初发射月球探测器。</span><br/>'
            '<span class="section-news">2. 某国公布新的旅游签证便利措施。</span>'
        )
        raw = [{
            "source": "金十数据", "title": "金十整理：美联储降息后科技市场最全要点汇总",
            "detail": parent_detail, "url": "", "pub_date": "", "timestamp": 5,
        }]
        subs = news_api.expand_digest_items(raw)
        self.assertEqual(len(subs), 2)
        self.assertEqual(subs[0]["detail"], "")                       # 匹配文本干净
        self.assertIn("选自", subs[0]["provenance"])                  # 注记挪独立字段
        filtered = filter_focus_items(raw)
        self.assertEqual(filtered, [])  # 子条自身无实体/信号词，不得借父标题入池

    def test_fetch_source_all_null_timestamps_falls_back(self):
        """NewsNow「请求成功但整批 pubDate=null」= 静默源失败，走官方降级（P2-11）。"""
        import io
        import json as json_mod

        payload = json_mod.dumps({"items": [
            {"title": "无时间戳快讯", "pubDate": None, "url": "u"},
        ]}).encode("utf-8")

        class FakeResp:
            def read(self):
                return payload

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        with unittest.mock.patch.object(
            news_api.urllib.request, "urlopen", return_value=FakeResp()
        ), unittest.mock.patch.object(
            news_api, "_OFFICIAL_FALLBACKS",
            {"wallstreetcn-quick": lambda: [{
                "source": "华尔街见闻", "title": "官方接口条目", "detail": "",
                "url": "", "pub_date": "2026-09-18 00:00:00", "timestamp": 42,
            }]},
        ):
            items = news_api._fetch_source("wallstreetcn-quick")
        self.assertEqual(items[0]["title"], "官方接口条目")

    def test_merge_attaches_stock_hits_when_aliases_ready(self):
        """词典就绪时标的片随入池落库，by_code 反查不再恒空（P2-13）。"""
        import re as re_mod

        fake_map = {"三环集团": "300408.SZ"}
        fake_re = re_mod.compile("三环集团")
        news_api._STOCK_ALIAS_MAP = fake_map
        news_api._STOCK_ALIAS_RE = fake_re
        merge_history([_focused("三环集团获得大额订单", 10)])
        entry = next(iter(news_api._history.values()))
        self.assertEqual(
            [hit["ts_code"] for hit in entry.get("stock_hits")], ["300408.SZ"]
        )

    def test_stock_news_by_name_guards_generic_and_short_names(self):
        """by_name 排除两字短名与通用名词；by_code 命中池内 stock_hits（P2-13）。"""
        import types

        T = time.time() * 1000
        news_api._history = {
            "k1": {
                "source": "财联社电报", "title": "机器人产业链大会召开", "detail": "",
                "url": "", "pub_date": "", "timestamp": T,
                "matched_entities": ["机器人"], "matched_signals": ["订单"], "category": "前沿产业",
                "stock_hits": [],
            },
            "k2": {
                "source": "财联社电报", "title": "三环集团发布业绩预告", "detail": "",
                "url": "", "pub_date": "", "timestamp": T,
                "matched_entities": ["三环集团"], "matched_signals": ["业绩预告"], "category": "其他",
                "stock_hits": [{"ts_code": "300408.SZ", "name": "三环集团"}],
            },
        }
        fake_tc = types.SimpleNamespace(get_stock_name=lambda symbol: {
            "300024": "机器人", "300408": "三环集团",
        }.get(symbol))

        with unittest.mock.patch.dict(
            "sys.modules", {"tushare_client": fake_tc}
        ):
            robot = news_api.stock_news("300024", days=7, limit=12, end_ms=None)
            real = news_api.stock_news("300408", days=7, limit=12, end_ms=None)

        self.assertEqual(robot["total"], 0)   # 通用名词不入 by_name
        self.assertEqual(real["total"], 1)    # by_name + by_code 双命中


class NewsEvolutionAuditP0P1Test(unittest.TestCase):
    """2026-12-09 L2 进化审 P0+P1 不可退化回归护栏。"""

    def setUp(self):
        self._saved_aliases = (
            news_api._STOCK_ALIAS_MAP, news_api._STOCK_ALIAS_RE, news_api._STOCK_ALIAS_FAILED_AT,
        )
        news_api._STOCK_ALIAS_MAP = {}
        news_api._STOCK_ALIAS_RE = None
        news_api._STOCK_ALIAS_FAILED_AT = time.time()

    def tearDown(self):
        news_api._STOCK_ALIAS_MAP, news_api._STOCK_ALIAS_RE, news_api._STOCK_ALIAS_FAILED_AT = self._saved_aliases

    def test_fetch_source_parses_extra_date_ms_and_sec_and_drops_zero_ts(self):
        """P0-1：NewsNow wallstreetcn-quick 的 extra.date 正常解析（兼容秒/毫秒），个别无时间戳条目被丢弃。"""
        import json as json_mod

        payload = json_mod.dumps({"items": [
            {"title": "华尔街见闻毫秒条", "extra": {"date": 1796818956000}, "url": "u1"},
            {"title": "华尔街见闻秒级条", "extra": {"date": 1796818799}, "url": "u2"},
            {"title": "缺时间戳脏条", "pubDate": None, "url": "u3"},
        ]}).encode("utf-8")

        class FakeResp:
            def read(self):
                return payload
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False

        with unittest.mock.patch.object(news_api.urllib.request, "urlopen", return_value=FakeResp()):
            items = news_api._fetch_source("wallstreetcn-quick")

        self.assertEqual([it["title"] for it in items], ["华尔街见闻毫秒条", "华尔街见闻秒级条"])
        self.assertEqual(items[0]["timestamp"], 1796818956000)
        self.assertEqual(items[1]["timestamp"], 1796818799000)
        self.assertTrue(items[0]["pub_date"].startswith("2026-12-09"))

    def test_get_news_filters_full_pool_by_range_and_date_before_truncation(self):
        """P0-2：服务端按 range/date 过滤全池后再截断，昨日/历史日不被今日 500 条挤空。"""
        today_str = news_api.datetime.now(news_api._CN_TZ).date().isoformat()
        yest_str = (news_api.datetime.now(news_api._CN_TZ).date() - news_api.timedelta(days=1)).isoformat()
        old_str = (news_api.datetime.now(news_api._CN_TZ).date() - news_api.timedelta(days=4)).isoformat()

        pool = [
            {"source": "财联社电报", "title": f"今日条{i}", "detail": "", "url": "",
             "pub_date": f"{today_str} 10:{i // 60:02d}:{i % 60:02d}", "timestamp": 2000 + i,
             "matched_entities": ["谷歌"], "matched_signals": ["发布"], "category": "前沿AI"}
            for i in range(520)
        ] + [
            {"source": "金十数据", "title": "昨日重要快讯", "detail": "", "url": "",
             "pub_date": f"{yest_str} 09:30:00", "timestamp": 1000,
             "matched_entities": ["Alphabet"], "matched_signals": ["合作"], "category": "前沿AI"},
            {"source": "东方财富", "title": "四天前快讯", "detail": "", "url": "",
             "pub_date": f"{old_str} 14:00:00", "timestamp": 500,
             "matched_entities": ["纳斯达克"], "matched_signals": ["上涨"], "category": "指数利率汇率"},
        ]
        snap = {"items": pool, "sources": ["财联社电报"], "errors": [], "updated_at": f"{today_str} 15:00:00"}

        with unittest.mock.patch.object(news_api, "_get_full_pool_snapshot", return_value=snap), \
             unittest.mock.patch.object(news_api, "_board_names", return_value={}):
            yest_res = news_api.get_news(range_key="yesterday")
            old_res = news_api.get_news(date=old_str)
            today_res = news_api.get_news(range_key="today")

        self.assertEqual(yest_res["range_total"], 1)
        self.assertEqual(yest_res["pool_total"], 522)
        self.assertEqual(yest_res["items"][0]["title"], "昨日重要快讯")
        self.assertEqual(yest_res["items"][0]["canonical_entities"], ["谷歌"])
        self.assertEqual(old_res["range_total"], 1)
        self.assertEqual(old_res["items"][0]["canonical_entities"], ["纳指"])
        self.assertEqual(len(today_res["items"]), 520)

    def test_board_name_pending_releases_on_failure_with_cooldown(self):
        """P0-4：板块名异步查名失败时必须释放 _BOARD_NAME_PENDING 并记录冷却时间。"""
        saved = (
            dict(news_api._BOARD_NAME_CACHE),
            set(news_api._BOARD_NAME_PENDING),
            dict(news_api._BOARD_NAME_FAILED_AT),
        )
        try:
            news_api._BOARD_NAME_CACHE.clear()
            news_api._BOARD_NAME_PENDING.clear()
            news_api._BOARD_NAME_FAILED_AT.clear()
            news_api._BOARD_NAME_PENDING.add("BK9999")
            with unittest.mock.patch("concept_overlay.batch_quotes", side_effect=RuntimeError("circuit_open")):
                threads = []
                orig_thread = news_api.threading.Thread
                def capture_thread(*args, **kwargs):
                    t = orig_thread(*args, **kwargs)
                    threads.append(t)
                    return t
                with unittest.mock.patch.object(news_api.threading, "Thread", side_effect=capture_thread):
                    news_api._resolve_board_names_async(["BK9999"])
                for t in threads:
                    t.join(timeout=2)
            self.assertNotIn("BK9999", news_api._BOARD_NAME_PENDING)
            self.assertIn("BK9999", news_api._BOARD_NAME_FAILED_AT)
        finally:
            news_api._BOARD_NAME_CACHE.clear()
            news_api._BOARD_NAME_CACHE.update(saved[0])
            news_api._BOARD_NAME_PENDING.clear()
            news_api._BOARD_NAME_PENDING.update(saved[1])
            news_api._BOARD_NAME_FAILED_AT.clear()
            news_api._BOARD_NAME_FAILED_AT.update(saved[2])

    def test_generic_stock_names_block_solar_driver_digital_human(self):
        """P0-4：通用词股票简称（太阳能/驱动力/数字人/数字认证）不进入词典。"""
        for generic in ("机器人", "太阳能", "驱动力", "数字人", "数字认证"):
            self.assertIn(generic, news_api._GENERIC_STOCK_NAMES)

    def test_p1_lexicon_canonical_and_noise_filters(self):
        """P1-5/P1-6：谷歌系/算力补词命中、canonical 归一、4 类负向降噪拦截、核心央行放行。"""
        # 补词命中
        tpu = match_focus_news("谷歌TPU算力集群订单供不应求", "")
        self.assertIsNotNone(tpu)
        self.assertEqual(news_api.canonical_entities_of(tpu["matched_entities"]), ["谷歌"])

        ssd = match_focus_news("群联：11月营收创同期新高 企业级SSD仍将供不应求", "")
        self.assertIsNotNone(ssd)
        self.assertEqual(ssd["category"], "AI算力")

        # 马斯克不得强归特斯拉
        self.assertEqual(news_api.canonical_entities_of(["马斯克", "SpaceX"]), ["马斯克", "SpaceX"])

        # 4 类负向降噪拦截
        self.assertIsNone(match_focus_news("纳指ETF易方达(159696)将于开市起至10:30停牌", ""))
        self.assertIsNone(match_focus_news("荣盛石化：拟使用不超45亿元自有资金进行投资理财", ""))
        self.assertIsNone(match_focus_news("【盘中宝】谷歌、Meta密集发布新品，产业链提速", ""))
        self.assertIsNone(match_focus_news("马来西亚央行表示预计通胀将保持温和", ""))
        self.assertIsNone(match_focus_news("墨西哥通胀低于预期 央行下周暂停降息", ""))
        # 边缘央行掩码不应误杀复合快讯中的美联储
        combo = match_focus_news("墨西哥央行暂停降息，美联储维持利率不变", "")
        self.assertIsNotNone(combo)
        self.assertIn("美联储", combo["matched_entities"])
        # 核心央行正常放行
        self.assertIsNotNone(match_focus_news("欧洲央行管委表示可能需再次加息", ""))
        self.assertIsNotNone(match_focus_news("中国人民银行开展逆回购操作，利率持平", ""))

    def test_cross_round_clustering_merges_google_mit_into_corroborated_event(self):
        """P1-7：4 条谷歌 MIT 量子计算跨源跨轮电报聚簇合并为 1 条，并保留多源印证与标的。"""
        with tempfile.TemporaryDirectory() as tmp:
            orig_path, orig_bak, orig_hist = (
                news_api._HISTORY_PATH, news_api._HISTORY_BACKUP_PATH, news_api._history,
            )
            try:
                news_api._HISTORY_PATH = Path(tmp) / "history.json"
                news_api._HISTORY_BACKUP_PATH = Path(tmp) / "history.json.bak"
                news_api._history = {}
                t0 = time.time() * 1000.0
                round1 = filter_focus_items([
                    {"source": "财联社电报", "title": "谷歌与MIT达成量子计算机部署协议 将在麻省理工校园部署专用系统",
                     "detail": "", "timestamp": t0, "pub_date": "2026-12-09 19:34:01"},
                    {"source": "东方财富", "title": "谷歌与麻省理工学院签署本地部署量子计算协议",
                     "detail": "详情内容", "timestamp": t0 + 1000, "pub_date": "2026-12-09 19:34:02",
                     "stockList": ["90.BK1100"]},
                ])
                merge_history(round1)
                round2 = filter_focus_items([
                    {"source": "金十数据", "title": "谷歌量子计算系统首次走出公司园区 MIT成为首个合作机构",
                     "detail": "", "timestamp": t0 + 10 * 60 * 1000, "pub_date": "2026-12-09 19:44:01"},
                ])
                merged = merge_history(round2)
                self.assertEqual(len(merged), 1)
                self.assertEqual(
                    set(merged[0].get("corroborating_sources") or []),
                    {"财联社电报", "东方财富", "金十数据"},
                )
                self.assertIn("90.BK1100", merged[0].get("stockList") or [])
                self.assertEqual(merged[0]["detail"], "详情内容")
            finally:
                news_api._HISTORY_PATH = orig_path
                news_api._HISTORY_BACKUP_PATH = orig_bak
                news_api._history = orig_hist
