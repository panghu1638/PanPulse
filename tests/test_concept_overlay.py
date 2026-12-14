"""概念板块叠加层单测：改判规则 + F10 解析 + 按日缓存 + 龙头池修正。

案例锚点（2026-08-14 莲花控股 600186）：行业壳=调味发酵→消费白酒(-1.78%)，
实际跟 BK1134 算力概念；同池的康盛股份(002418, 家电壳)也是算力壳票，
桂发祥(002820, 食品)是真消费票——改判只该动前两只。
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import concept_overlay


class _FakeResp:
    def __init__(self, payload: dict, gzip_body: bool = False):
        self._payload = payload
        self.headers = {}
        self._gzip = gzip_body

    def read(self) -> bytes:
        body = json.dumps(self._payload).encode("utf-8")
        if self._gzip:
            import gzip as _gzip
            self.headers["Content-Encoding"] = "gzip"
            return _gzip.compress(body)
        return body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class EffectiveFamilyTest(unittest.TestCase):
    """effective_family 改判规则：背离才改、概念须更强、普票零扰动。"""

    PCTS = {"消费白酒": -1.78, "通信算力": 1.5, "半导体电子": 1.2}

    def test_divert_lotus_to_compute_family(self):
        provider = mock.MagicMock(
            return_value=["DeepSeek概念", "AI智能体", "算力概念", "半导体概念", "调味品概念"],
        )
        family, concept = concept_overlay.effective_family(
            "600186", "调味发酵", 9.97, self.PCTS, "2026-08-14",
            concepts_provider=provider,
            family_members={"通信算力": ["算力概念", "液冷服务器"]},
        )
        self.assertEqual(family, "通信算力")
        # 同族并列时择据引用判词引擎跟踪的成员板（DeepSeek概念自成单板家族无账，被跳过）
        self.assertEqual(concept, "算力概念")
        provider.assert_called_once()

    def test_divert_without_members_keeps_rank_order(self):
        family, concept = concept_overlay.effective_family(
            "600186", "调味发酵", 9.97, self.PCTS, "2026-08-14",
            concepts_provider=lambda *a: ["AI智能体", "算力概念"],
        )
        self.assertEqual((family, concept), ("通信算力", "AI智能体"))

    def test_umbrella_concept_never_used_as_divert_evidence(self):
        # 2026-09-02 #12 实锤：芒果超媒(影视音像·消费白酒族)被 F10「乡村振兴」
        # 改挂进消费白酒家族、误标乡村振兴板块——政策伞不作改挂证据
        family, concept = concept_overlay.effective_family(
            "300413", "影视音像", 20.0,
            {"消费白酒": -1.0, "乡村振兴": 5.0}, "2026-09-01",
            concepts_provider=lambda *a: ["乡村振兴"],
        )
        self.assertEqual((family, concept), ("消费白酒", None))

    def test_quiet_stock_stays_and_skips_fetch(self):
        provider = mock.MagicMock()
        family, concept = concept_overlay.effective_family(
            "600199", "调味发酵", 1.0, self.PCTS, "2026-08-14",
            concepts_provider=provider,
        )
        self.assertEqual((family, concept), ("消费白酒", None))
        provider.assert_not_called()

    def test_negative_concept_family_not_chosen(self):
        family, concept = concept_overlay.effective_family(
            "600186", "调味发酵", 9.97,
            {"消费白酒": -1.78, "通信算力": -0.5}, "2026-08-14",
            concepts_provider=lambda *a: ["算力概念"],
        )
        self.assertEqual((family, concept), ("消费白酒", None))

    def test_concept_family_must_beat_industry(self):
        # 概念家族涨了但不如行业家族涨得多：行业解释力更强，不改
        family, concept = concept_overlay.effective_family(
            "600186", "调味发酵", 9.97,
            {"消费白酒": 2.0, "通信算力": 1.5}, "2026-08-14",
            concepts_provider=lambda *a: ["算力概念"],
        )
        self.assertEqual((family, concept), ("消费白酒", None))

    def test_no_pcts_or_no_concepts_stays(self):
        provider = mock.MagicMock(return_value=[])
        self.assertEqual(
            concept_overlay.effective_family(
                "600186", "调味发酵", 9.97, {}, "2026-08-14",
                concepts_provider=provider,
            ),
            ("消费白酒", None),
        )
        provider.assert_not_called()
        self.assertEqual(
            concept_overlay.effective_family(
                "600186", "调味发酵", 9.97, self.PCTS, "2026-08-14",
                concepts_provider=lambda *a: [],
            ),
            ("消费白酒", None),
        )

    def test_untracked_industry_family_diverts_on_big_move(self):
        # 东财口径行业（电气设备）自成单板家族、判词无账：当日大涨按概念改判
        family, concept = concept_overlay.effective_family(
            "603618", "电气设备", 10.0, self.PCTS, "2026-08-14",
            concepts_provider=lambda *a: ["光纤概念"],
        )
        self.assertEqual((family, concept), ("通信算力", "光纤概念"))
        # 普票（当日无像样涨幅）不动
        family, concept = concept_overlay.effective_family(
            "603618", "电气设备", 1.0, self.PCTS, "2026-08-14",
            concepts_provider=lambda *a: ["光纤概念"],
        )
        self.assertEqual((family, concept), ("电气设备", None))

    def test_string_pct_tolerated(self):
        family, concept = concept_overlay.effective_family(
            "600186", "调味发酵", "9.97", self.PCTS, "2026-08-14",
            concepts_provider=lambda *a: ["算力概念"],
        )
        self.assertEqual((family, concept), ("通信算力", "算力概念"))


class F10ParseTest(unittest.TestCase):
    """F10 ssbk 解析：IS_PRECISE=1 才是精确概念，行业壳/风格标签剔除。"""

    PAYLOAD = {
        "ssbk": [
            {"BOARD_NAME": "食品饮料", "IS_PRECISE": "0", "BOARD_RANK": 1},
            {"BOARD_NAME": "调味发酵品Ⅱ", "IS_PRECISE": None, "BOARD_RANK": 2},
            {"BOARD_NAME": "河南板块", "IS_PRECISE": "0", "BOARD_RANK": 4},
            {"BOARD_NAME": "昨日涨停", "IS_PRECISE": "0", "BOARD_RANK": 17},
            {"BOARD_NAME": "机构重仓", "IS_PRECISE": "0", "BOARD_RANK": 20},
            {"BOARD_NAME": "DeepSeek概念", "IS_PRECISE": "1", "BOARD_RANK": 23},
            {"BOARD_NAME": "算力概念", "IS_PRECISE": "1", "BOARD_RANK": 25},
            {"BOARD_NAME": "半导体概念", "IS_PRECISE": "1", "BOARD_RANK": 27},
        ],
    }

    def test_precise_only_rank_order(self):
        with mock.patch.object(
            concept_overlay.urllib.request, "urlopen",
            return_value=_FakeResp(self.PAYLOAD),
        ):
            concepts = concept_overlay._fetch_concepts_raw("600186")
        self.assertEqual(concepts, ["DeepSeek概念", "算力概念", "半导体概念"])

    def test_gzip_response_handled(self):
        with mock.patch.object(
            concept_overlay.urllib.request, "urlopen",
            return_value=_FakeResp(self.PAYLOAD, gzip_body=True),
        ):
            concepts = concept_overlay._fetch_concepts_raw("600186")
        self.assertEqual(concepts, ["DeepSeek概念", "算力概念", "半导体概念"])

    def test_market_prefix(self):
        self.assertEqual(concept_overlay._f10_market_prefix("600186"), "SH600186")
        self.assertEqual(concept_overlay._f10_market_prefix("002418"), "SZ002418")
        self.assertEqual(concept_overlay._f10_market_prefix("600186.SH"), "SH600186")
        self.assertEqual(concept_overlay._f10_market_prefix("832566"), "BJ832566")

    def test_pcb_alias_canonicalized_and_deduped(self):
        # 8/26 同宇新材案：F10 同时给 PCB 与 PCB概念，归一后只留全称一次，
        # 避免同一条线被拆成两个候选簇
        payload = {"ssbk": [
            {"BOARD_NAME": "PCB", "IS_PRECISE": "1", "BOARD_RANK": 1},
            {"BOARD_NAME": "PCB概念", "IS_PRECISE": "1", "BOARD_RANK": 2},
            {"BOARD_NAME": "专精特新", "IS_PRECISE": "1", "BOARD_RANK": 3},
        ]}
        with mock.patch.object(
            concept_overlay.urllib.request, "urlopen",
            return_value=_FakeResp(payload),
        ):
            concepts = concept_overlay._fetch_concepts_raw("301630")
        self.assertEqual(concepts, ["PCB概念", "专精特新"])
        self.assertEqual(concept_overlay.canonical_concept("PCB"), "PCB概念")
        self.assertEqual(concept_overlay.canonical_concept("固态电池"), "固态电池")
        # 2026-11-10 实测同线异写：储能/储能概念、短剧游戏/短剧互动游戏
        self.assertEqual(concept_overlay.canonical_concept("储能概念"), "储能")
        self.assertEqual(concept_overlay.canonical_concept("储能"), "储能")
        self.assertEqual(concept_overlay.canonical_concept("短剧游戏"), "短剧互动游戏")
        self.assertEqual(concept_overlay.canonical_concept("短剧互动游戏"), "短剧互动游戏")


class ConceptCacheTest(unittest.TestCase):
    """按日文件缓存：同日只拉一次、换日重拉、失败返回空。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._file = Path(self._tmp.name) / "concepts.json"
        self._orig_file = concept_overlay._CACHE_FILE
        self._orig_cache = dict(concept_overlay._concept_cache)
        self._orig_loaded = concept_overlay._cache_loaded
        concept_overlay._CACHE_FILE = self._file
        concept_overlay._concept_cache = {}
        concept_overlay._cache_loaded = False

    def tearDown(self):
        concept_overlay._CACHE_FILE = self._orig_file
        concept_overlay._concept_cache = self._orig_cache
        concept_overlay._cache_loaded = self._orig_loaded
        self._tmp.cleanup()

    def test_same_day_cached_across_calls_and_reload(self):
        calls = []

        def fake_fetch(symbol):
            calls.append(symbol)
            return ["算力概念"]

        with mock.patch.object(concept_overlay, "_fetch_concepts_raw", fake_fetch):
            first = concept_overlay.get_stock_concepts("600186", "2026-08-14")
            second = concept_overlay.get_stock_concepts("600186", "2026-08-14")
        self.assertEqual(first, ["算力概念"])
        self.assertEqual(second, ["算力概念"])
        self.assertEqual(calls, ["600186"])

        # 重启语义：丢内存缓存、从文件恢复，同日仍不重拉
        concept_overlay._concept_cache = {}
        concept_overlay._cache_loaded = False
        with mock.patch.object(concept_overlay, "_fetch_concepts_raw", fake_fetch):
            reloaded = concept_overlay.get_stock_concepts("600186", "2026-08-14")
        self.assertEqual(reloaded, ["算力概念"])
        self.assertEqual(calls, ["600186"])

        # 换日重拉
        with mock.patch.object(concept_overlay, "_fetch_concepts_raw", fake_fetch):
            concept_overlay.get_stock_concepts("600186", "2026-08-15")
        self.assertEqual(calls, ["600186", "600186"])

    def test_peek_allow_stale_returns_older_cache(self):
        # 2026-11-10 盘中实锤：缓存停在 11-09，涨停池改判路径查不到概念
        concept_overlay._cache_loaded = True
        concept_overlay._concept_cache = {
            "600186": {"date": "2026-11-09", "concepts": ["算力概念"]},
        }
        self.assertEqual(concept_overlay.peek_stock_concepts("600186", "2026-11-10"), [])
        self.assertEqual(
            concept_overlay.peek_stock_concepts("600186", "2026-11-10", allow_stale=True),
            ["算力概念"],
        )
        self.assertEqual(
            concept_overlay.peek_stock_concepts("000000", "2026-11-10", allow_stale=True),
            [],
        )

    def test_historical_fetch_keeps_newer_cache(self):
        # 8/26 实测：历史审查跑 8/24 会把 8/26 概念缓存冲成旧日，盘中概念簇
        # 随之错位——已有更新日期缓存时，旧日期查询直接复用、不得覆盖
        calls = []

        def fake_fetch(symbol):
            calls.append(symbol)
            return ["算力概念"]

        with mock.patch.object(concept_overlay, "_fetch_concepts_raw", fake_fetch):
            today = concept_overlay.get_stock_concepts("600186", "2026-08-14")
        self.assertEqual(today, ["算力概念"])

        with mock.patch.object(concept_overlay, "_fetch_concepts_raw", fake_fetch):
            older = concept_overlay.get_stock_concepts("600186", "2026-08-12")
        self.assertEqual(older, ["算力概念"])
        self.assertEqual(calls, ["600186"])
        self.assertEqual(
            concept_overlay.peek_stock_concepts("600186", "2026-08-14"),
            ["算力概念"],
        )

    def test_fetch_failure_returns_empty(self):
        def boom(symbol):
            raise RuntimeError("f10 down")

        with mock.patch.object(concept_overlay, "_fetch_concepts_raw", boom):
            self.assertEqual(
                concept_overlay.get_stock_concepts("600186", "2026-08-14"), [],
            )


class ConceptCacheF10BoundaryTest(unittest.TestCase):
    """2026-12-10 L2 深度审查拍板：F10 / THS 边界隔离与 F10 失败防覆写。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._file = Path(self._tmp.name) / "concepts.json"
        self._orig_file = concept_overlay._CACHE_FILE
        self._orig_cache = dict(concept_overlay._concept_cache)
        self._orig_loaded = concept_overlay._cache_loaded
        self._orig_ths_enriched = set(concept_overlay._ths_enriched)
        concept_overlay._CACHE_FILE = self._file
        concept_overlay._concept_cache = {}
        concept_overlay._cache_loaded = True
        concept_overlay._ths_enriched = set()

    def tearDown(self):
        concept_overlay._CACHE_FILE = self._orig_file
        concept_overlay._concept_cache = self._orig_cache
        concept_overlay._cache_loaded = self._orig_loaded
        concept_overlay._ths_enriched = self._orig_ths_enriched
        self._tmp.cleanup()

    def test_get_stock_concepts_writes_f10_count_and_peek_slices(self):
        with mock.patch.object(concept_overlay, "_fetch_concepts_raw", return_value=["算力概念", "CPO"]):
            self.assertEqual(
                concept_overlay.get_stock_concepts("600186", "2026-12-10"),
                ["算力概念", "CPO"],
            )
        self.assertEqual(concept_overlay._concept_cache["600186"]["f10_count"], 2)
        # THS 尾巴追加后：默认返回全量，prefer_f10=True 切回纯 F10
        concept_overlay._concept_cache["600186"]["concepts"].append("影视概念")
        concept_overlay._concept_cache["600186"]["ths"] = True
        self.assertEqual(
            concept_overlay.peek_stock_concepts("600186", "2026-12-10"),
            ["算力概念", "CPO", "影视概念"],
        )
        self.assertEqual(
            concept_overlay.peek_stock_concepts("600186", "2026-12-10", prefer_f10=True),
            ["算力概念", "CPO"],
        )

    def test_peek_prefer_f10_legacy_and_zero_count_fall_back_to_full(self):
        # 老格式（无 f10_count）与纯 THS 兜底（f10_count=0）→ 返回全量，向后兼容
        concept_overlay._concept_cache = {
            "600001": {"date": "2026-12-10", "concepts": ["旅游概念", "影视概念"], "ths": True},
            "600002": {"date": "", "concepts": ["旅游概念"], "f10_count": 0, "ths": True},
            "600003": {"date": "2026-12-10", "concepts": ["a", "b"], "f10_count": "2"},  # 非法类型
        }
        self.assertEqual(
            concept_overlay.peek_stock_concepts("600001", "2026-12-10", prefer_f10=True),
            ["旅游概念", "影视概念"],
        )
        self.assertEqual(
            concept_overlay.peek_stock_concepts("600002", "2026-12-10", allow_stale=True, prefer_f10=True),
            ["旅游概念"],
        )
        self.assertEqual(
            concept_overlay.peek_stock_concepts("600003", "2026-12-10", prefer_f10=True),
            ["a", "b"],
        )

    def test_legacy_ths_entry_triggers_f10_recovery_and_keeps_cache_on_failure(self):
        # 老格式 ths=True 缺 f10_count 的当日条目：补拉一次 F10 恢复边界
        concept_overlay._concept_cache = {
            "600010": {"date": "2026-12-10", "concepts": ["旅游概念", "影视概念"], "ths": True},
        }
        calls = []

        def fake_fetch(symbol):
            calls.append(symbol)
            return ["旅游概念"]

        with mock.patch.object(concept_overlay, "_fetch_concepts_raw", fake_fetch):
            got = concept_overlay.get_stock_concepts("600010", "2026-12-10")
        self.assertEqual(got, ["旅游概念"])
        self.assertEqual(calls, ["600010"])
        self.assertEqual(concept_overlay._concept_cache["600010"]["f10_count"], 1)

        # F10 补拉失败：保留原缓存原样返回，不清空
        concept_overlay._concept_cache = {
            "600011": {"date": "2026-12-10", "concepts": ["旅游概念", "影视概念"], "ths": True},
        }
        with mock.patch.object(concept_overlay, "_fetch_concepts_raw", side_effect=RuntimeError("down")):
            got = concept_overlay.get_stock_concepts("600011", "2026-12-10")
        self.assertEqual(got, ["旅游概念", "影视概念"])
        self.assertEqual(
            concept_overlay._concept_cache["600011"],
            {"date": "2026-12-10", "concepts": ["旅游概念", "影视概念"], "ths": True},
        )

    def test_prefetch_targets_legacy_ths_entries_and_skips_fresh_entries(self):
        concept_overlay._concept_cache = {
            "600020": {"date": "2026-12-10", "concepts": ["a"], "f10_count": 1},        # 当日正常
            "600021": {"date": "2026-12-10", "concepts": ["a", "b"], "ths": True},      # 老格式
            "600022": {"date": "2026-12-09", "concepts": ["a"]},                        # 过期
            "600023": {"date": "", "concepts": ["a"], "f10_count": 0, "ths": True},      # 纯 THS 救壳
        }
        fetched: list[str] = []
        with mock.patch.object(
            concept_overlay, "get_stock_concepts",
            side_effect=lambda sym, td: fetched.append(sym) or ["x"],
        ):
            concept_overlay.prefetch_concepts(["600020", "600021", "600022", "600023"], "2026-12-10")
        self.assertEqual(sorted(fetched), ["600021", "600022", "600023"])


class EnrichConceptsBoundaryTest(unittest.TestCase):
    """`_enrich_concepts_background` 三分支：F10 成功 / F10 失败有旧缓存 / 冷缓存。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._file = Path(self._tmp.name) / "concepts.json"
        self._orig_file = concept_overlay._CACHE_FILE
        self._orig_cache = dict(concept_overlay._concept_cache)
        self._orig_loaded = concept_overlay._cache_loaded
        self._orig_ths_enriched = set(concept_overlay._ths_enriched)
        concept_overlay._CACHE_FILE = self._file
        concept_overlay._concept_cache = {}
        concept_overlay._cache_loaded = True
        concept_overlay._ths_enriched = set()
        self._sleep_patcher = mock.patch.object(concept_overlay.time, "sleep")
        self._sleep_patcher.start()

    def tearDown(self):
        self._sleep_patcher.stop()
        concept_overlay._CACHE_FILE = self._orig_file
        concept_overlay._concept_cache = self._orig_cache
        concept_overlay._cache_loaded = self._orig_loaded
        concept_overlay._ths_enriched = self._orig_ths_enriched
        self._tmp.cleanup()

    def _run(self, symbols, trade_date="2026-12-10"):
        with mock.patch.object(concept_overlay, "_ths_concepts_raw", return_value=["影视概念"]):
            concept_overlay._enrich_concepts_background(symbols, trade_date)

    def test_f10_success_appends_ths_keeping_f10_count(self):
        concept_overlay._concept_cache = {
            "600030": {"date": "2026-12-10", "concepts": ["旅游概念", "免税店"], "f10_count": 2},
        }
        with mock.patch.object(concept_overlay, "prefetch_concepts") as prefetch:
            self._run(["600030"])
        prefetch.assert_not_called()  # 当日正常条目不重复刷新
        entry = concept_overlay._concept_cache["600030"]
        self.assertEqual(entry["date"], "2026-12-10")
        self.assertEqual(entry["concepts"], ["旅游概念", "免税店", "影视概念"])
        self.assertEqual(entry["f10_count"], 2)
        self.assertTrue(entry["ths"])

    def test_f10_failure_with_old_cache_keeps_old_f10_and_date(self):
        # 本次 F10 拉取失败，仅存旧日（12-09）缓存：不丢旧 F10、不伪改 date
        concept_overlay._concept_cache = {
            "600031": {"date": "2026-12-09", "concepts": ["旅游概念"], "f10_count": 1},
        }
        with mock.patch.object(concept_overlay, "get_stock_concepts", return_value=[]):
            self._run(["600031"])
        entry = concept_overlay._concept_cache["600031"]
        self.assertEqual(entry["date"], "2026-12-09")
        self.assertEqual(entry["concepts"], ["旅游概念", "影视概念"])
        self.assertEqual(entry["f10_count"], 1)
        self.assertTrue(entry["ths"])

    def test_f10_failure_old_cache_without_f10_count_records_length(self):
        # 旧日条目非 ths 且缺 f10_count → 记旧列表长度，不伪造当日
        concept_overlay._concept_cache = {
            "600032": {"date": "2026-12-09", "concepts": ["旅游概念", "酒店"]},
        }
        with mock.patch.object(concept_overlay, "get_stock_concepts", return_value=[]):
            self._run(["600032"])
        entry = concept_overlay._concept_cache["600032"]
        self.assertEqual(entry["date"], "2026-12-09")
        self.assertEqual(entry["concepts"], ["旅游概念", "酒店", "影视概念"])
        self.assertEqual(entry["f10_count"], 2)
        self.assertTrue(entry["ths"])

    def test_cold_cache_f10_failure_writes_empty_date_zero_count(self):
        with mock.patch.object(concept_overlay, "get_stock_concepts", return_value=[]):
            self._run(["600033"])
        self.assertEqual(
            concept_overlay._concept_cache["600033"],
            {"date": "", "concepts": ["影视概念"], "f10_count": 0, "ths": True},
        )

    def test_old_day_legacy_ths_entry_appends_without_faking_f10_count(self):
        # 旧日老格式（ths=True 缺 f10_count）：仅追加去重，不伪造 f10_count
        concept_overlay._concept_cache = {
            "600034": {"date": "2026-12-09", "concepts": ["旅游概念"], "ths": True},
        }
        with mock.patch.object(concept_overlay, "get_stock_concepts", return_value=[]):
            self._run(["600034"])
        entry = concept_overlay._concept_cache["600034"]
        self.assertEqual(entry, {"date": "2026-12-09", "concepts": ["旅游概念", "影视概念"], "ths": True})

    def test_f10_failure_with_prior_f10_count_does_not_absorb_old_ths_tail(self):
        # 昨日缓存已带 f10_count=1 + 旧 THS 尾巴，今日 F10 失败后 THS 富化：
        # f10_count 必须保持 1，不得把旧 THS 尾巴吞进 F10 前缀
        concept_overlay._concept_cache = {
            "600035": {
                "date": "2026-12-09",
                "concepts": ["旅游概念", "旧THS概念"],
                "f10_count": 1,
                "ths": True,
            },
        }
        with mock.patch.object(concept_overlay, "get_stock_concepts", return_value=[]):
            self._run(["600035"])
        entry = concept_overlay._concept_cache["600035"]
        self.assertEqual(entry["date"], "2026-12-09")
        self.assertEqual(entry["f10_count"], 1)
        self.assertEqual(entry["concepts"], ["旅游概念", "旧THS概念", "影视概念"])
        self.assertEqual(
            concept_overlay.peek_stock_concepts("600035", "2026-12-10", allow_stale=True, prefer_f10=True),
            ["旅游概念"],
        )


class UmbrellaConceptTest(unittest.TestCase):
    """财报伪伞正则 + 2026-12-10 新增伪伞标签。"""

    def test_period_report_prefixed_labels_are_umbrella(self):
        for name in ("2026中报预增", "2025年报", "2026一季报预增", "2026三季报扭亏",
                     "2026Q1业绩预增", "2025H1业绩"):
            self.assertTrue(concept_overlay.is_umbrella_concept(name), name)

    def test_plain_report_words_are_not_umbrella(self):
        for name in ("中报预增", "业绩预增", "年报", "一季报", "三季报"):
            self.assertFalse(concept_overlay.is_umbrella_concept(name), name)

    def test_new_pseudo_umbrella_labels(self):
        for name in ("摘帽", "北交所概念", "中字头股票", "科创次新股", "新股与次新股",
                     "股权转让", "股权转让(并购重组)", "并购重组概念", "创投"):
            self.assertTrue(concept_overlay.is_umbrella_concept(name), name)

    def test_overlay_same_family_consumer_subbuckets(self):
        self.assertTrue(concept_overlay._overlay_same_family("旅游及景区", "旅游概念"))
        self.assertTrue(concept_overlay._overlay_same_family("白酒", "白酒概念"))
        # 未命中任何明确子桶的概念（文娱消费）退回家族相等 → 同族；
        # 其跨类覆盖由覆盖路径的 DIGEST_BROAD_CONCEPTS 排除兜住
        self.assertTrue(concept_overlay._overlay_same_family("旅游及景区", "文娱消费"))
        self.assertFalse(concept_overlay._overlay_same_family("旅游及景区", "影视概念"))
        self.assertFalse(concept_overlay._overlay_same_family("白酒", "旅游概念"))
        self.assertTrue(concept_overlay._overlay_same_family("化学制药", "减肥药"))
        self.assertFalse(concept_overlay._overlay_same_family("化学制药", "机器人概念"))


class BatchQuotesTest(unittest.TestCase):
    def test_board_and_stock_keys(self):
        payload = {"data": {"diff": [
            {"f2": 12.02, "f3": 9.97, "f12": "600186", "f14": "莲花控股"},
            {"f2": 1958.94, "f3": 1.06, "f12": "BK1134", "f14": "算力概念"},
        ]}}
        with mock.patch.object(
            concept_overlay.urllib.request, "urlopen",
            return_value=_FakeResp(payload),
        ):
            quotes = concept_overlay.batch_quotes(["1.600186", "90.BK1134"])
        self.assertEqual(quotes["600186"]["name"], "莲花控股")
        self.assertEqual(quotes["600186"]["pct_chg"], 9.97)
        self.assertEqual(quotes["BK1134"]["name"], "算力概念")


class SectorLeadersDiversionTest(unittest.TestCase):
    """涨停池龙头：壳行业票改挂概念家族，真行业票不动。"""

    def test_lotus_and_kangsheng_move_to_compute(self):
        import decision_engine

        pool = {"stocks": [
            {"ts_code": "600186.SH", "symbol": "600186", "name": "莲花控股",
             "industry": "调味发酵", "streak": 1, "pct_chg": 9.97},
            {"ts_code": "002418.SZ", "symbol": "002418", "name": "康盛股份",
             "industry": "家电", "streak": 1, "pct_chg": 10.0},
            {"ts_code": "002820.SZ", "symbol": "002820", "name": "桂发祥",
             "industry": "食品", "streak": 1, "pct_chg": 9.98},
        ]}
        verdicts = {
            "消费白酒": {"state": "retreat", "state_label": "主动撤退",
                          "direction": "bearish", "member_count": 3,
                          "members": ["白酒", "人造肉", "调味品概念"],
                          "five_day_net_yi": None, "pct_chg": -1.78},
            "通信算力": {"state": "mainline", "state_label": "共振确认",
                          "direction": "bullish", "member_count": 4,
                          "members": ["算力概念", "液冷服务器"],
                          "five_day_net_yi": 16.0, "pct_chg": 1.5},
        }
        # 成员表由 _sector_leaders 内部从同一判词 map 提取（_family_tables）
        concepts = {
            "600186": ["算力概念", "半导体概念"],
            "002418": ["算力概念"],
            "002820": [],
        }
        sectors = ["白酒", "调味品概念", "算力概念", "液冷服务器"]

        import tushare_client as tc
        with mock.patch.object(tc, "get_market_limit_pool", return_value=pool), \
             mock.patch.object(decision_engine, "get_family_verdict_map",
                               return_value=verdicts), \
             mock.patch.object(concept_overlay, "prefetch_concepts"), \
             mock.patch.object(concept_overlay, "get_stock_concepts",
                               side_effect=lambda s, d, **k: concepts.get(s, [])):
            leaders = decision_engine._sector_leaders("2026-08-14", sectors)

        consume_names = [l["name"] for l in leaders.get("白酒", [])]
        self.assertNotIn("莲花控股", consume_names)
        self.assertNotIn("康盛股份", consume_names)
        self.assertIn("桂发祥", consume_names)

        compute_names = [l["name"] for l in leaders.get("算力概念", [])]
        self.assertIn("莲花控股", compute_names)
        self.assertIn("康盛股份", compute_names)
        lotus = next(l for l in leaders["算力概念"] if l["name"] == "莲花控股")
        self.assertEqual(lotus["concept"], "算力概念")
        guifa = leaders["白酒"][0]
        self.assertIsNone(guifa.get("concept"))


class ConceptSectorGateTest(unittest.TestCase):
    """自动复盘草稿的确认榜对齐：壳行业票按概念家族找最强验证行。"""

    ROWS = [
        {"sector": "食品饮料", "validation_group": "watch", "signal_label": "单日脉冲"},
        {"sector": "通信", "validation_group": "confirmed", "signal_label": "共振确认"},
        {"sector": "煤炭", "validation_group": "avoid", "signal_label": "回避"},
    ]

    def test_shell_maps_to_confirmed_family_row(self):
        import auto_review

        with mock.patch("decision_engine._family_tables",
                        return_value=({"通信算力": 1.5, "消费白酒": -1.78},
                                       {"通信算力": ["算力概念"]})), \
             mock.patch("concept_overlay.get_stock_concepts",
                        side_effect=lambda s, d, **k: {"600186": ["算力概念"]}.get(s, [])):
            gate_row, concept = auto_review._concept_sector_gate(
                "600186", "调味发酵", 9.97, "2026-08-14", self.ROWS,
            )
        self.assertIsNotNone(gate_row)
        self.assertEqual(gate_row["sector"], "通信")
        self.assertEqual(gate_row["validation_group"], "confirmed")
        self.assertEqual(concept, "算力概念")

    def test_no_diversion_returns_none(self):
        import auto_review

        provider = mock.MagicMock(return_value=[])
        with mock.patch("decision_engine._family_tables",
                        return_value=({"消费白酒": -1.78}, {})), \
             mock.patch("concept_overlay.get_stock_concepts", provider):
            gate_row, concept = auto_review._concept_sector_gate(
                "600199", "食品", 1.0, "2026-08-14", self.ROWS,
            )
        self.assertIsNone(gate_row)
        self.assertIsNone(concept)


class BoardForwardTest(unittest.TestCase):
    """BK 正向：板块名→代码→成分股（push2 限流回退 push2delay 由 _clist 内部处理）。"""

    def setUp(self):
        self._orig_list = concept_overlay._board_list_cache
        self._orig_cons = dict(concept_overlay._constituents_cache)
        concept_overlay._board_list_cache = None
        concept_overlay._constituents_cache = {}

    def tearDown(self):
        concept_overlay._board_list_cache = self._orig_list
        concept_overlay._constituents_cache = self._orig_cons

    def test_board_map_paging(self):
        pages = [
            {"data": {"total": 501, "diff": [{"f12": "BK1", "f14": "甲概念"}, {"f12": "BK2", "f14": "乙概念"}]}},
            {"data": {"total": 501, "diff": [{"f12": "BK1134", "f14": "算力概念"}]}},
        ]
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as td:
            # 成功路径会全量落盘——必须指向临时文件，禁止污染真实存档
            fake = Path(td) / "concept_board_map.json"
            with mock.patch.object(concept_overlay, "_BOARD_MAP_FILE", fake), \
                 mock.patch.object(concept_overlay, "_clist", side_effect=pages):
                board_map = concept_overlay._concept_board_map("2026-08-14")
            self.assertEqual(board_map, {"甲概念": "BK1", "乙概念": "BK2", "算力概念": "BK1134"})
        with mock.patch.object(concept_overlay, "_clist") as no_call:
            self.assertEqual(concept_overlay.get_concept_board_code("算力概念", "2026-08-14"), "BK1134")
            no_call.assert_not_called()

    def test_constituents_parse_and_dedupe(self):
        pages = [
            {"data": {"total": 4, "diff": [{"f12": "600186"}, {"f12": "002418"},
                                            {"f12": "600186"}, {"f12": "920924"}]}},
        ]
        with mock.patch.object(concept_overlay, "_clist", side_effect=pages):
            codes = concept_overlay.get_board_constituents("BK1134", "2026-08-14")
        self.assertEqual(codes, ["600186", "002418", "920924"])


class OutageFallbackTest(unittest.TestCase):
    """2026-09-30 东财 push2 断供事故：清单映射与成分的存档兜底。

    push2 clist 全客户端封锁时：①概念名→BK 映射从文件存档恢复（快照是
    月级慢变量）；②板块成分回退 ≤当日 的最近日档。无任何存档才返回空。
    """

    def setUp(self):
        self._orig_list = concept_overlay._board_list_cache
        self._orig_cons = dict(concept_overlay._constituents_cache)
        concept_overlay._board_list_cache = None
        concept_overlay._constituents_cache = {}

    def tearDown(self):
        concept_overlay._board_list_cache = self._orig_list
        concept_overlay._constituents_cache = self._orig_cons

    def test_board_map_falls_back_to_file_archive(self):
        """push2 与 bkzj 全挂 → 从文件存档恢复映射；成功路径全量落盘。"""
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "concept_board_map.json"
            f.write_text(json.dumps(
                {"date": "2026-09-22", "map": {"算力概念": "BK1134", "PCB概念": "BK0448"}},
                ensure_ascii=False), "utf-8",
            )
            with mock.patch.object(concept_overlay, "_BOARD_MAP_FILE", f), \
                 mock.patch.object(concept_overlay, "_clist", side_effect=RuntimeError("断供")), \
                 mock.patch.object(concept_overlay, "_fetch_board_map_bkzj", side_effect=RuntimeError("bkzj也断供")):
                m = concept_overlay._concept_board_map("2026-09-30")
            self.assertEqual(m["算力概念"], "BK1134")
            self.assertEqual(m["PCB概念"], "BK0448")
            # 成功日：全量落盘（同日内存缓存先重置，避免上一段污染）
            concept_overlay._board_list_cache = None
            ok_pages = [{"data": {"total": 1, "diff": [
                {"f12": "BK9999", "f14": "新概念"}]}}]
            f2 = Path(td) / "concept_board_map2.json"
            with mock.patch.object(concept_overlay, "_BOARD_MAP_FILE", f2), \
                 mock.patch.object(concept_overlay, "_clist", side_effect=ok_pages):
                m2 = concept_overlay._concept_board_map("2026-09-30")
            self.assertEqual(m2, {"新概念": "BK9999"})
            saved = json.loads(f2.read_text("utf-8"))
            self.assertEqual(saved["map"], {"新概念": "BK9999"})
            self.assertEqual(saved["date"], "2026-09-30")

    def test_board_map_no_archive_returns_empty(self):
        """断供且无存档 → 保持原语义返回 {}。"""
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "nonexistent.json"
            with mock.patch.object(concept_overlay, "_BOARD_MAP_FILE", f), \
                 mock.patch.object(concept_overlay, "_clist", side_effect=RuntimeError("断供")), \
                 mock.patch.object(concept_overlay, "_fetch_board_map_bkzj", side_effect=RuntimeError("bkzj也断供")):
                m = concept_overlay._concept_board_map("2026-09-30")
            self.assertEqual(m, {})

    def test_board_map_bkzj_fallback(self):
        """push2 断供 → bkzj HTML 反解兜底（data.eastmoney.com 主机族）。"""
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "concept_board_map.json"
            fake_html = '<a href="/bkzj/BK1134.html">算力概念</a><a href="/bkzj/BK0877.html">PCB</a>'
            # 两个 bkzj URL（概念页+行业页）都返回同一份假 HTML
            import urllib.request

            def fake_urlopen(req, timeout=None):
                class R:
                    def read(self_inner):
                        return fake_html.encode("utf-8")

                    def __enter__(self_inner):
                        return self_inner

                    def __exit__(self_inner, *a):
                        return False
                return R()

            with mock.patch.object(concept_overlay, "_BOARD_MAP_FILE", f), \
                 mock.patch.object(concept_overlay, "_clist", side_effect=RuntimeError("断供")), \
                 mock.patch.object(urllib.request, "urlopen", side_effect=fake_urlopen):
                m = concept_overlay._concept_board_map("2026-09-30")
            self.assertEqual(m["算力概念"], "BK1134")
            self.assertEqual(m["PCB"], "BK0877")
            # 兜底成功也落盘（供全源断供日使用）
            saved = json.loads(f.read_text("utf-8"))
            self.assertEqual(saved["map"]["算力概念"], "BK1134")

    def test_alias_retry_on_board_code_lookup(self):
        """F10 全称「PCB概念」查映射未命中 → 反向别名「PCB」重试命中。"""
        with mock.patch.object(
            concept_overlay, "_concept_board_map",
            return_value={"PCB": "BK0877"},
        ):
            self.assertEqual(
                concept_overlay.get_concept_board_code("PCB概念", "2026-09-30"),
                "BK0877",
            )

    def test_constituents_fall_back_to_recent_archive(self):
        """东财成分空手 → 回退 ≤当日 最近日档；无档才空。

        注意 mock 目标必须是 concept_overlay.get_conn（from db import get_conn
        持有的是自有引用，patch db 模块对本模块不生效）。
        """
        import sqlite3
        import tempfile
        from pathlib import Path

        import tushare_client as tc

        with tempfile.TemporaryDirectory() as tmp_dir:
            db_path = Path(tmp_dir) / "constituents.db"

            def _open_conn():
                c = sqlite3.connect(db_path)
                c.row_factory = sqlite3.Row
                return c

            init_conn = _open_conn()
            with init_conn:
                init_conn.execute(
                    """CREATE TABLE board_constituents_archive (
                        board_code TEXT NOT NULL, trade_date TEXT NOT NULL,
                        codes_json TEXT NOT NULL,
                        fetched_at TEXT DEFAULT '',
                        PRIMARY KEY (board_code, trade_date))""",
                )
                init_conn.execute(
                    "INSERT INTO board_constituents_archive VALUES ('BK1','20260922','[\"600001\",\"600002\"]','')",
                )
                # 未来档（20261001 > 当日 20260930）不得被回退用到
                init_conn.execute(
                    "INSERT INTO board_constituents_archive VALUES ('BK1','20261001','[\"688999\"]','')",
                )
            init_conn.close()
            with mock.patch.object(tc, "resolve_calendar_trade_date", return_value="20260930"), \
                 mock.patch.object(concept_overlay, "_clist", side_effect=RuntimeError("断供")), \
                 mock.patch.object(concept_overlay, "get_conn", side_effect=_open_conn):
                codes = concept_overlay.get_board_constituents("BK1", "2026-09-30")
            self.assertEqual(codes, ["600001", "600002"])
            # 无档板块：返回空（无兜底可用）
            with mock.patch.object(tc, "resolve_calendar_trade_date", return_value="20260930"), \
                 mock.patch.object(concept_overlay, "_clist", side_effect=RuntimeError("断供")), \
                 mock.patch.object(concept_overlay, "get_conn", side_effect=_open_conn):
                codes2 = concept_overlay.get_board_constituents("BK-无档", "2026-09-30")
            self.assertEqual(codes2, [])


if __name__ == "__main__":
    unittest.main()


class ConstituentsArchiveTest(unittest.TestCase):
    """F8（2026-09-08 外部审查）：trade_date 不再只是缓存键——当日成分落档，
    历史日期优先读存档（时点一致），无存档才降级当前成分并告警。"""

    def _run(self):
        import sqlite3
        from unittest import mock
        import concept_overlay as co
        import tushare_client as tc
        import db as db_mod

        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row

        def clist_factory(codes):
            def clist(params):
                return {"data": {"total": len(codes),
                                 "diff": [{"f12": c} for c in codes]}}
            return clist

        # 9/4 当天：成分 A 落档
        with mock.patch.object(tc, "resolve_calendar_trade_date", return_value="20260904"),              mock.patch.object(co, "_clist", side_effect=clist_factory(["600001", "600002", "600003"])),              mock.patch.object(db_mod, "get_conn", return_value=conn):
            co._constituents_cache.clear()
            co.get_board_constituents("BK1", "2026-09-04")
        # 9/8 当天：成分已变
        with mock.patch.object(tc, "resolve_calendar_trade_date", return_value="20260908"),              mock.patch.object(co, "_clist", side_effect=clist_factory(["688999"])),              mock.patch.object(db_mod, "get_conn", return_value=conn):
            co._constituents_cache.clear()
            co.get_board_constituents("BK1", "2026-09-08")
            # 9/8 再查 9/4：必须命中 9/4 存档（时点一致），不是当前成分
            co._constituents_cache.clear()
            hist_codes = co.get_board_constituents("BK1", "2026-09-04")
        co._constituents_cache.clear()
        conn.close()
        return hist_codes

    def test_history_reads_archive_not_current(self):
        hist_codes = self._run()
        # 历史日命中当日存档：拿到的是当时的成分，不是变化后的当前成分
        self.assertEqual(hist_codes, ["600001", "600002", "600003"])
