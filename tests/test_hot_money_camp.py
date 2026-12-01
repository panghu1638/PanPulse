"""龙虎榜阵营概念叠加单测：壳行业票按实际跟涨概念判营。

案例锚点（2026-08-14 审查发现）：杭电股份 行业壳=电气设备（旧口径判
camp=None，陌生席位漏标主线），实际跟光纤概念（+10%，核心梯队已正确显示），
改判后 camp=technology·算力硬件，能命中领涨阵营进「关注」档。
"""
from __future__ import annotations

import unittest
from unittest import mock

import hot_money


def _tables(**overrides):
    """家族表：通信算力当日最强，其余默认。"""
    base = {"通信算力": 1.5, "新能源电力": 0.2, "消费白酒": -1.78}
    base.update(overrides)
    members = {"通信算力": ["算力概念", "光纤概念", "液冷服务器"]}
    return base, members


class CampOfStockTest(unittest.TestCase):
    def test_diverted_shell_maps_concept_camp(self):
        with mock.patch.object(hot_money, "_cached_family_tables", return_value=_tables()), \
             mock.patch("concept_overlay.get_stock_concepts",
                        side_effect=lambda s, d, **k: {"603618": ["光纤概念"]}.get(s, [])):
            camp, label, board, concept = hot_money._camp_of_stock(
                "603618", "电气设备", 10.0, "2026-08-14",
            )
        self.assertEqual(camp, "technology")
        self.assertEqual(label, "科技")
        self.assertEqual(board, "光纤概念")
        self.assertEqual(concept, "光纤概念")

    def test_undiverted_keeps_industry_camp(self):
        # 行业家族解释得了（个股仅+1%）→ 不查概念、维持行业口径
        # 银行自避险名单改版起归防守簇（market_sources:175），不再挂 finance
        provider = mock.MagicMock()
        with mock.patch.object(hot_money, "_cached_family_tables", return_value=_tables()), \
             mock.patch("concept_overlay.get_stock_concepts", provider):
            camp, label, board, concept = hot_money._camp_of_stock(
                "600000", "银行", 1.0, "2026-08-14",
            )
        self.assertEqual(camp, "defense")
        self.assertEqual(board, "银行")
        self.assertIsNone(concept)
        provider.assert_not_called()

    def test_peek_provider_used_verbatim(self):
        # peek 只读：命中缓存就用，冷缓存回退行业（不触发网络）
        import concept_overlay

        with mock.patch.object(hot_money, "_cached_family_tables", return_value=_tables()), \
             mock.patch.object(concept_overlay, "peek_stock_concepts",
                               side_effect=lambda s, d: {"603618": ["光纤概念"]}.get(s, [])):
            camp, _label, board, _concept = hot_money._camp_of_stock(
                "603618", "电气设备", 10.0, "2026-08-14",
                concepts_provider=concept_overlay.peek_stock_concepts,
            )
        self.assertEqual(camp, "technology")
        self.assertEqual(board, "光纤概念")

    def test_no_tables_falls_back(self):
        with mock.patch.object(hot_money, "_cached_family_tables", return_value=({}, {})):
            camp, _label, board, concept = hot_money._camp_of_stock(
                "603618", "电气设备", 10.0, "2026-08-14",
            )
        self.assertEqual(board, "电气设备")
        self.assertIsNone(concept)


class WatchlistResolverTest(unittest.TestCase):
    """明日清单：线上传 resolver 壳票带概念板块；回放不传=旧行业口径。"""

    RECORDS = [
        {"ts_code": "603618.SH", "stock_name": "杭电股份", "industry": "电气设备",
         "pct_chg": 10.0, "period": "当日榜", "net_yi": 0.8, "seat": "情绪观察营业部A"},
        {"ts_code": "603618.SH", "stock_name": "杭电股份", "industry": "电气设备",
         "pct_chg": 10.0, "period": "当日榜", "net_yi": 0.3, "seat": "情绪观察营业部B"},
    ]

    def _resolver(self, symbol, industry, pct_chg):
        if symbol.startswith("603618"):
            return "technology", "科技", "光纤概念", "光纤概念"
        return hot_money._camp_of_industry(industry) + (industry, None)

    def test_resolver_enriches_board_display(self):
        # 用合力票路径验证：两个不同追踪席位同日净买同一只壳票
        records = [
            {**self.RECORDS[0], "seat": "席位一营业部"},
            {**self.RECORDS[1], "seat": "席位二营业部"},
        ]
        with mock.patch.object(
            hot_money, "match_seat_config",
            side_effect=lambda seat: {
                "key": f"key-{seat[:3]}", "name": seat[:3], "tier": "一线游资",
            },
        ):
            items = hot_money.build_watchlist_core(
                records, {}, None,
                {"leader_camps": ["technology"]},
                camp_resolver=self._resolver,
            )
        self.assertTrue(items)
        self.assertEqual(items[0]["board_display"], "光纤概念")
        self.assertIn("命中当日领涨阵营", items[0]["reasons"][0])

    def test_legacy_replay_keeps_industry_camp(self):
        records = [
            {**self.RECORDS[0], "seat": "席位一营业部"},
            {**self.RECORDS[1], "seat": "席位二营业部"},
        ]
        with mock.patch.object(
            hot_money, "match_seat_config",
            side_effect=lambda seat: {
                "key": f"key-{seat[:3]}", "name": seat[:3], "tier": "一线游资",
            },
        ):
            items = hot_money.build_watchlist_core(
                records, {}, None, {"leader_camps": ["technology"]},
            )
        self.assertTrue(items)
        # 电气设备不在领涨阵营 → 无命中注记；board_display 回退行业
        self.assertEqual(items[0]["board_display"], "电气设备")
        self.assertNotIn("领涨阵营", items[0]["reasons"][0])


class UnknownAlertsResolverTest(unittest.TestCase):
    def test_unknown_shell_hits_focus_verdict(self):
        records = [
            {"ts_code": "603618.SH", "stock_name": "杭电股份", "industry": "电气设备",
             "pct_chg": 10.0, "period": "当日榜", "net_yi": 0.6,
             "seat": "某未知营业部一号"},
        ]
        unknown_history = {"某未知营业部一号": {"active_days": 3}}
        mainline = {
            "leader_camps": ["technology"], "laggard_camps": [],
            "confirmed_camps": ["technology"], "confirmed_families": ["通信算力"],
        }

        def resolver(symbol, industry, pct_chg):
            return "technology", "科技", "光纤概念", "光纤概念"

        alerts = hot_money.build_unknown_stock_alerts(
            records, unknown_history, [], mainline, camp_resolver=resolver,
        )
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["mainline_state"], "resonance")
        self.assertEqual(alerts[0]["board_display"], "光纤概念")
        # 与确认主线同阵营 + 席位有历史 → 关注档（旧口径只到观察）
        self.assertEqual(alerts[0]["verdict"], "focus")

    def test_leader_camp_without_confirmed_demotes_to_leader(self):
        # L2门控：判词无共振确认主线（confirmed_camps空）时，当日净额前三
        # 阵营只算「领涨阵营」降级档，不再自称主线共振，也不进关注档
        records = [
            {"ts_code": "002491.SZ", "stock_name": "通鼎互联", "industry": "通信设备",
             "pct_chg": 10.0, "period": "当日榜", "net_yi": 0.6,
             "seat": "某未知营业部一号"},
        ]
        unknown_history = {"某未知营业部一号": {"active_days": 3}}
        mainline = {"leader_camps": ["technology"], "laggard_camps": [], "confirmed_camps": []}

        def resolver(symbol, industry, pct_chg):
            return "technology", "科技", "通信设备", None

        alerts = hot_money.build_unknown_stock_alerts(
            records, unknown_history, [], mainline, camp_resolver=resolver,
        )
        self.assertEqual(alerts[0]["mainline_state"], "leader")
        self.assertEqual(alerts[0]["verdict"], "observe")


class MainlineContextTest(unittest.TestCase):
    def test_confirmed_camps_union_from_family_verdicts(self):
        # 判词家族表 state=mainline 的成员板块名→阵营并集；非mainline家族不计入
        import decision_engine
        import market_sources as ms

        verdict_map = {
            "通信算力": {"state": "mainline", "members": ["通信设备", "算力概念"]},
            "消费白酒": {"state": "reflow", "members": ["白酒"]},
        }
        with mock.patch.object(
            ms, "_read_sector_snapshots", return_value=[{"snapshot_key": "k", "payload": {}}],
        ), mock.patch.object(
            ms, "_summarize_snapshot",
            return_value={"leader_camps": ["科技", "周期"], "laggard_camps": ["医药"]},
        ), mock.patch.object(
            decision_engine, "get_family_verdict_map", return_value=verdict_map,
        ):
            ctx = hot_money._mainline_context("2026-08-21")
        self.assertTrue(ctx["available"])
        self.assertEqual(ctx["leader_camps"], ["technology", "cyclical"])
        self.assertIn("technology", ctx["confirmed_camps"])
        self.assertEqual(ctx["confirmed_families"], ["通信算力"])


if __name__ == "__main__":
    unittest.main()
