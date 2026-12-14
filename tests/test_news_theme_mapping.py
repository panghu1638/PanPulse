"""Deterministic financial-news -> theme candidate mapping."""
from __future__ import annotations

import sys
import unittest
from datetime import datetime, time as dt_time, timezone, timedelta
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

CN_TZ = timezone(timedelta(hours=8))


def _ts(text: str) -> int:
    return int(datetime.fromisoformat(text).replace(tzinfo=CN_TZ).timestamp() * 1000)


def _item(
    title: str,
    *,
    timestamp: int,
    source: str,
    category: str = "AI算力",
    entities: tuple[str, ...] = ("HBM",),
    signals: tuple[str, ...] = ("发布",),
    url: str | None = None,
    first_seen: int | None = None,
) -> dict:
    return {
        "title": title,
        "detail": "",
        "url": url or f"https://example.com/{source}",
        "source": source,
        "timestamp": timestamp,
        "first_seen": first_seen or timestamp,
        "category": category,
        "matched_entities": list(entities),
        "matched_signals": list(signals),
    }


def _series() -> tuple[dict[str, dict[str, float]], list[str]]:
    dates = ["2026-10-08", "2026-10-09", "2026-10-10"]
    return {
        "CPO": {dates[1]: 0.2, dates[2]: 2.0},
        "人工智能": {dates[1]: 0.1, dates[2]: 1.8},
        "银行": {dates[1]: 0.1, dates[2]: 0.4},
        "煤炭": {dates[1]: 0.1, dates[2]: 0.2},
    }, dates


class BuildThemeEventTests(unittest.TestCase):
    def test_rule_direction_and_cross_source_deduplication(self):
        import theme_mapping

        ts = _ts("2026-10-09 10:00:00")
        items = [
            _item("HBM4标准发布", timestamp=ts, source="财联社"),
            _item("HBM4正式推出", timestamp=ts + 60_000, source="金十数据"),
            _item("HBM4标准发布", timestamp=ts + 90_000, source="财联社"),
            _item("HBM出口管制升级", timestamp=ts + 120_000, source="华尔街见闻",
                  signals=("出口管制", "升级")),
        ]
        events = theme_mapping.build_theme_events(items)
        self.assertEqual(len(events), 2)
        bullish = events[0]
        self.assertEqual(bullish["rule_id"], "ai_compute")
        self.assertEqual(bullish["direction"], "bullish")
        self.assertEqual(bullish["source_count"], 2)
        self.assertEqual(bullish["date"], "2026-10-09")
        self.assertEqual(bullish["matched_entities"], ["HBM"])

    def test_bearish_event_never_becomes_positive_candidate(self):
        import theme_mapping

        item = _item("HBM出口管制升级", timestamp=_ts("2026-10-09 10:00:00"),
                      source="华尔街见闻", signals=("出口管制", "升级"))
        series, dates = _series()
        self.assertEqual(
            theme_mapping.validate_theme_events(
                theme_mapping.build_theme_events([item]), series, dates
            ),
            [],
        )

    def test_asof_filters_events_not_known_before_requested_date(self):
        import theme_mapping

        known = _item("HBM4标准发布", timestamp=_ts("2026-10-09 10:00:00"), source="财联社")
        late_seen = _item("AI芯片扩产", timestamp=_ts("2026-10-09 08:00:00"), source="金十数据",
                          first_seen=_ts("2026-10-10 07:00:00"))
        future = _item("AI芯片扩产", timestamp=_ts("2026-10-10 08:00:00"), source="华尔街见闻")
        events = theme_mapping.build_theme_events(
            [known, late_seen, future], as_of="2026-10-10"
        )
        self.assertEqual([(e["rule_id"], e["title"]) for e in events], [
            ("ai_compute", "HBM4标准发布")
        ])


class ValidateThemeEventTests(unittest.TestCase):
    def test_exact_proxies_reaction_gate_evidence_and_score(self):
        import theme_mapping

        items = [
            _item("HBM4标准发布", timestamp=_ts("2026-10-09 10:00:00"), source="财联社"),
            _item("HBM4正式推出", timestamp=_ts("2026-10-09 10:01:00"), source="金十数据"),
        ]
        events = theme_mapping.build_theme_events(items)
        series, dates = _series()
        candidates = theme_mapping.validate_theme_events(events, series, dates)
        self.assertEqual(len(candidates), 1)
        candidate = candidates[0]
        self.assertEqual(candidate["source_kind"], "news")
        self.assertEqual(candidate["rule_id"], "ai_compute")
        self.assertEqual(candidate["proxies"], ["CPO", "人工智能"])
        self.assertEqual(candidate["since"], "2026-10-09")
        self.assertEqual(candidate["status"], "candidate")
        self.assertEqual(candidate["reaction"], {
            "breadth": 1.0,
            "positive_count": 2,
            "proxy_count": 2,
            "best_pct": 2.0,
            "average_pct": 1.9,
            "market_median_pct": 1.1,
            "excess_pct": 0.8,
        })
        self.assertGreater(candidate["score"], 0)
        self.assertEqual(candidate["score_components"]["source_count"], 2)
        self.assertEqual(len(candidate["sources"]), 2)
        self.assertEqual(candidate["sources"][0]["pub_date"], "2026-10-09 10:00:00")
        self.assertIsInstance(candidate["evidence"], list)
        self.assertTrue(any("反应日 2026-10-10" in line for line in candidate["evidence"]))

    def test_one_three_percent_proxy_needs_nonnegative_family_support(self):
        import theme_mapping

        items = [_item("HBM4标准发布", timestamp=_ts("2026-10-09 10:00:00"), source="财联社")]
        dates = ["2026-10-09", "2026-10-10"]
        series = {
            "CPO": {dates[0]: 0.1, dates[1]: 3.2},
            "人工智能": {dates[0]: 0.1, dates[1]: 0.2},
            "银行": {dates[0]: 0.1, dates[1]: 0.1},
        }
        candidates = theme_mapping.validate_theme_events(
            theme_mapping.build_theme_events(items), series, dates
        )
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["reaction"]["positive_count"], 2)

    def test_single_strong_proxy_requires_same_family_support(self):
        import sector_family
        import theme_mapping

        item = _item("HBM4标准发布", timestamp=_ts("2026-10-09 10:00:00"), source="财联社")
        dates = ["2026-10-09", "2026-10-10"]
        series = {
            "CPO": {dates[0]: 0.1, dates[1]: 3.2},
            "人工智能": {dates[0]: 0.1, dates[1]: 0.2},
            "银行": {dates[0]: 0.1, dates[1]: 0.1},
        }
        with mock.patch.object(
            sector_family,
            "family_of",
            side_effect=lambda name: "通信算力" if name == "CPO" else "半导体电子",
        ):
            candidates = theme_mapping.validate_theme_events(
                theme_mapping.build_theme_events([item]), series, dates
            )
        self.assertEqual(candidates, [])

    def test_market_relative_gate_and_no_commodity_family_fallback(self):
        import theme_mapping

        items = [_item("稀土出口管制放松", timestamp=_ts("2026-10-09 10:00:00"),
                       source="财联社", category="大宗商品",
                       entities=("稀土",), signals=("协议",))]
        dates = ["2026-10-09", "2026-10-10"]
        series = {
            "黄金": {dates[0]: 0.1, dates[1]: 1.6},
            "有色": {dates[0]: 0.1, dates[1]: 1.5},
            "银行": {dates[0]: 0.1, dates[1]: 1.7},
            "煤炭": {dates[0]: 0.1, dates[1]: 1.6},
        }
        candidates = theme_mapping.validate_theme_events(
            theme_mapping.build_theme_events(items), series, dates
        )
        self.assertEqual(candidates, [])
        # 商品主题禁用资源周期家族回退：无精确代理时宁可 unmatched。
        rule = {r["id"]: r for r in theme_mapping.THEME_RULES}["rare_earth"]
        proxies = theme_mapping._resolve_proxies(rule, series)
        self.assertEqual(proxies, [])


class CandidateSafetyTests(unittest.TestCase):
    def test_family_fallback_is_bounded_to_confirm_api_proxy_limit(self):
        import theme_mapping

        rule = {"exact": (), "family": "资源周期"}
        dates = ["2026-10-09", "2026-10-10"]
        series = {
            f"煤炭{i}": {dates[0]: 0.1, dates[1]: 1.0 + i / 100}
            for i in range(15)
        }
        proxies = theme_mapping._resolve_proxies(rule, series)
        self.assertEqual(len(proxies), 12)
        self.assertEqual(len(set(proxies)), 12)

    def test_different_core_entities_do_not_collide_on_candidate_name(self):
        import theme_mapping

        items = [
            _item("HBM4标准发布", timestamp=_ts("2026-10-09 10:00:00"), source="财联社"),
            _item("英伟达订单超预期", timestamp=_ts("2026-10-09 11:00:00"), source="金十数据",
                  entities=("英伟达",), signals=("订单", "超预期")),
        ]
        series, dates = _series()
        candidates = theme_mapping.validate_theme_events(
            theme_mapping.build_theme_events(items), series, dates
        )
        self.assertEqual(len(candidates), 2)
        self.assertEqual(len({candidate["name"] for candidate in candidates}), 2)

    def test_corroborating_sources_preserved_in_source_count(self):
        """P1-7：快讯跨源聚簇后，corroborating_sources 回喂 build_theme_events 保持多源分。"""
        import theme_mapping

        clustered = _item(
            "HBM4量产扩产",
            timestamp=_ts("2026-10-08 10:00:00"),
            source="财联社电报",
        )
        clustered["corroborating_sources"] = ["财联社电报", "金十数据", "东方财富"]
        events = theme_mapping.build_theme_events([clustered])
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["source_count"], 3)


class NewsHistorySnapshotTests(unittest.TestCase):
    def test_history_snapshot_filters_unknown_news_and_returns_copies(self):
        import news_api

        known = _item("HBM4标准发布", timestamp=_ts("2026-10-09 10:00:00"), source="财联社")
        late_seen = _item("AI芯片扩产", timestamp=_ts("2026-10-09 08:00:00"), source="金十数据",
                          first_seen=_ts("2026-10-10 07:00:00"))
        future = _item("AI芯片发布", timestamp=_ts("2026-10-10 00:00:00"), source="华尔街见闻")
        stored = {"known": known, "late": late_seen, "future": future}
        with mock.patch.object(news_api, "_history", stored), \
             mock.patch.object(news_api, "_HISTORY_PATH", Path("/nonexistent-news-history.json")), \
             mock.patch.object(news_api, "_load_history") as load_history:
            snapshot = news_api.history_snapshot(before_ms=_ts("2026-10-10 00:00:00"))
        load_history.assert_called_once_with()
        self.assertEqual([item["title"] for item in snapshot], [known["title"]])
        snapshot[0]["title"] = "mutated"
        snapshot[0]["matched_entities"].append("mutated")
        self.assertEqual(stored["known"]["title"], known["title"])
        self.assertEqual(stored["known"]["matched_entities"], ["HBM"])


class PayloadIntegrationTests(unittest.TestCase):
    def test_build_theme_payload_appends_replay_safe_news_candidates(self):
        import sector_linkage as sl

        dates = ["2026-10-07", "2026-10-08", "2026-10-09"]
        series = {
            "CPO": {dates[1]: 0.1, dates[2]: 2.0},
            "人工智能": {dates[1]: 0.1, dates[2]: 1.8},
            "银行": {dates[1]: 0.1, dates[2]: 0.4},
            "煤炭": {dates[1]: 0.1, dates[2]: 0.2},
        }
        board_candidate = {
            "name": "银行题材", "trigger": "board", "since": "2026-10-08",
            "proxies": ["银行"], "top_pct": 9.9, "days_in_window": 1,
            "status": "candidate",
        }
        news_item = _item("HBM4标准发布", timestamp=_ts("2026-10-08 10:00:00"), source="财联社")
        with mock.patch.object(sl, "_load_theme_series", return_value=(series, dates)), \
             mock.patch.object(sl, "_merged_theme_watches", return_value=[]), \
             mock.patch.object(sl, "build_theme_watch", return_value={"themes": [], "notes": []}), \
             mock.patch.object(sl, "build_theme_candidates", return_value={"candidates": [board_candidate]}), \
             mock.patch("news_api.history_snapshot", return_value=[news_item], create=True) as snapshot:
            payload = sl._build_theme_payload(before_date="2026-10-10")
        self.assertEqual(payload["candidates"][0]["name"], "银行题材")
        self.assertEqual(payload["candidates"][1]["source_kind"], "news")
        self.assertEqual(snapshot.call_args.kwargs["before_ms"], _ts("2026-10-10 00:00:00"))

    def test_news_history_failure_degrades_to_board_candidates(self):
        import sector_linkage as sl

        series, dates = _series()
        with mock.patch.object(sl, "_load_theme_series", return_value=(series, dates)), \
             mock.patch.object(sl, "_merged_theme_watches", return_value=[]), \
             mock.patch.object(sl, "build_theme_watch", return_value={"themes": [], "notes": []}), \
             mock.patch.object(sl, "build_theme_candidates", return_value={"candidates": []}), \
             mock.patch("news_api.history_snapshot", side_effect=RuntimeError("disk"), create=True):
            payload = sl._build_theme_payload()
        self.assertEqual(payload["candidates"], [])



class CommoditySpecificityTests(unittest.TestCase):
    """大宗商品类别只是范围，不能单独把油价/铜/锂错归黄金。"""

    def _series(self):
        dates = ["2026-10-09", "2026-10-10"]
        return {
            "黄金": {dates[0]: 0.1, dates[1]: 4.4},
            "黄金概念": {dates[0]: 0.1, dates[1]: 3.4},
            "有色": {dates[0]: 0.1, dates[1]: 3.2},
            "铜缆": {dates[0]: 0.1, dates[1]: 2.4},
            "油气": {dates[0]: 0.1, dates[1]: 2.4},
            "石油": {dates[0]: 0.1, dates[1]: 3.2},
            "锂矿概念": {dates[0]: 0.1, dates[1]: 3.2},
            "电池": {dates[0]: 0.1, dates[1]: 2.4},
            "化工": {dates[0]: 0.1, dates[1]: 3.2},
            "化纤": {dates[0]: 0.1, dates[1]: 2.4},
            "银行": {dates[0]: 0.1, dates[1]: 0.2},
        }, dates

    def test_commodity_category_alone_produces_no_theme_event(self):
        import theme_mapping

        item = _item(
            "市场上涨", timestamp=_ts("2026-10-09 10:00:00"),
            source="财联社", category="大宗商品", entities=(),
            signals=("上涨",),
        )
        self.assertEqual(theme_mapping.build_theme_events([item]), [])

    def test_specific_entities_map_to_their_own_commodity_themes(self):
        import theme_mapping

        cases = [
            (("原油",), "oil", "石油"),
            (("铜价",), "copper", "有色"),
            (("碳酸锂",), "lithium", "锂矿概念"),
            (("化工",), "chemical", "化工"),
        ]
        series, dates = self._series()
        for entities, rule_id, proxy in cases:
            with self.subTest(entity=entities[0]):
                item = _item(
                    f"{entities[0]}上涨", timestamp=_ts("2026-10-09 10:00:00"),
                    source="财联社", category="大宗商品", entities=entities,
                    signals=("上涨",),
                )
                events = theme_mapping.build_theme_events([item])
                self.assertEqual(len(events), 1)
                self.assertEqual(events[0]["rule_id"], rule_id)
                rule = next(
                    rule for rule in theme_mapping.THEME_RULES
                    if rule["id"] == rule_id
                )
                proxies = theme_mapping._resolve_proxies(rule, series)
                self.assertIn(proxy, proxies)
                self.assertNotIn("黄金", proxies)

    def test_gold_uses_precise_proxies_and_excludes_broad_nonferrous(self):
        import theme_mapping

        item = _item("金价上涨", timestamp=_ts("2026-10-09 10:00:00"),
                     source="财联社", category="大宗商品",
                     entities=("金价",), signals=("上涨",))
        series, dates = self._series()
        candidates = theme_mapping.validate_theme_events(
            theme_mapping.build_theme_events([item]), series, dates
        )
        self.assertEqual(candidates[0]["rule_id"], "gold")
        self.assertEqual(candidates[0]["proxies"], ["黄金", "黄金概念"])

    def test_shipping_without_exact_proxy_stays_unmatched(self):
        import theme_mapping

        item = _item("超大型油轮推高运价", timestamp=_ts("2026-10-09 10:00:00"),
                     source="财联社", category="大宗商品",
                     entities=("油轮", "运价"), signals=("上涨",))
        series, dates = self._series()
        self.assertEqual(
            theme_mapping.validate_theme_events(
                theme_mapping.build_theme_events([item]), series, dates
            ),
            [],
        )

    def test_bounded_title_scan_adds_missing_specific_subject_to_evidence(self):
        import theme_mapping

        item = _item(
            "油价推涨化工板块", timestamp=_ts("2026-10-09 10:00:00"),
            source="财联社", category="大宗商品",
            entities=("油价",), signals=("上涨", "走强"),
        )
        events = theme_mapping.build_theme_events([item])
        self.assertEqual(events[0]["rule_id"], "chemical")
        self.assertEqual(events[0]["core_entity"], "化工")
        self.assertIn("化工", events[0]["matched_entities"])


if __name__ == "__main__":
    unittest.main()
