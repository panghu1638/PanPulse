"""联动图谱 P0：传导信号入账、三日结算与战绩统计。"""
from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import unittest
from unittest import mock


def _graph() -> dict:
    return {
        "trade_date": "2026-09-30",
        "t1_watch": [
            {
                "leader": "转基因",
                "leader_pct_today": 3.42,
                "follower": "煤炭",
                "lag": 3,
                "follow_prob": 0.636,
                "baseline_prob": 0.5,
                "mechanism": {"type": "other"},
            },
            {
                "leader": "转基因",
                "leader_pct_today": 3.42,
                "follower": "航空装备",
                "lag": 3,
                "follow_prob": 0.545,
                "baseline_prob": 0.441,
                "mechanism": {"type": "other"},
            },
        ],
        "conduction": {
            "phase_context": {"current_phase": "混沌期"},
        },
    }


class LinkageSignalLedgerTests(unittest.TestCase):
    def _db_path(self):
        fd, path = tempfile.mkstemp(suffix=".sqlite3")
        os.close(fd)
        self.addCleanup(os.unlink, path)
        return path

    def _patch_conn(self, module, path):
        def connect():
            conn = sqlite3.connect(path)
            conn.row_factory = sqlite3.Row
            return conn

        return mock.patch.object(
            module,
            "get_conn",
            side_effect=connect,
        )

    def test_capture_is_idempotent_and_stores_context(self):
        import linkage_signals as ls

        with self._patch_conn(ls, self._db_path()):
            first = ls.capture_linkage_signals("2026-09-30", graph=_graph())
            second = ls.capture_linkage_signals("2026-09-30", graph=_graph())
            rows = ls.list_linkage_signals()

        self.assertEqual(first["captured"], 2)
        self.assertEqual(second["captured"], 0)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["trigger_date"], "2026-09-30")
        self.assertEqual(rows[0]["phase"], "混沌期")
        self.assertEqual(rows[0]["settled"], 0)
        self.assertEqual(rows[0]["mechanism"], {"type": "other"})

    def test_stale_graph_date_is_not_captured(self):
        import linkage_signals as ls
        import sector_linkage

        with self._patch_conn(ls, self._db_path()), \
             mock.patch.object(sector_linkage, "get_linkage_graph", return_value=_graph()):
            result = ls.capture_linkage_signals("2026-09-29", graph=_graph())
            rows = ls.list_linkage_signals()
        self.assertEqual(result["captured"], 0)
        self.assertEqual(rows, [])

    def test_settlement_requires_three_post_trigger_ready_dates(self):
        import linkage_signals as ls

        pending = [{
            "id": 1, "trigger_date": "2026-09-30", "follower": "煤炭",
            "settled": 0,
        }]
        two_dates = ["2026-10-01", "2026-10-02"]
        self.assertEqual(
            ls.settle_linkage_signal_rows(pending, two_dates, {}),
            [],
            "不足三个后置交易日不得提前结算",
        )

        three_dates = ["2026-10-01", "2026-10-02", "2026-10-03"]
        pct = {
            ("2026-10-01", "煤炭"): 0.2,
            ("2026-10-02", "煤炭"): 2.1,
            ("2026-10-03", "煤炭"): -0.4,
        }
        updates = ls.settle_linkage_signal_rows(pending, three_dates, pct)
        self.assertEqual(len(updates), 1)
        self.assertEqual(updates[0]["hit"], 1)
        self.assertEqual(updates[0]["max_follow_pct"], 2.1)
        self.assertEqual(updates[0]["follow_pcts"], [0.2, 2.1, -0.4])

    def test_pending_signal_view_exposes_settlement_progress(self):
        """P1 信号时间线：待决信号展示触发后 ready 窗口进度，不改结算规则。"""
        import linkage_signals as ls

        with self._patch_conn(ls, self._db_path()):
            ls.capture_linkage_signals("2026-09-30", graph=_graph())
            with mock.patch.object(
                ls,
                "_load_ready_sector_pcts",
                return_value=(["2026-10-01", "2026-10-02"], {}),
            ):
                view = ls.get_linkage_signal_view()

        self.assertEqual(len(view["pending"]), 2)
        for signal in view["pending"]:
            progress = signal["settlement_progress"]
            self.assertEqual(progress["ready_dates_after_trigger"], ["2026-10-01", "2026-10-02"])
            self.assertEqual(progress["settled_sessions"], 2)
            self.assertEqual(progress["required_sessions"], 3)
            self.assertEqual(progress["missing_sessions"], 1)

    def test_db_settlement_updates_pending_once(self):
        import linkage_signals as ls

        with self._patch_conn(ls, self._db_path()):
            ls.capture_linkage_signals("2026-09-30", graph=_graph())
            ready_dates = ["2026-10-01", "2026-10-02", "2026-10-03"]
            pct = {
                (d, row["follower"]): (-0.2 if row["follower"] == "煤炭" else 1.6)
                for d in ready_dates
                for row in ls.list_linkage_signals()
            }
            first = ls.settle_linkage_signals(
                ready_dates=ready_dates, pct_by_sector=pct
            )
            second = ls.settle_linkage_signals(
                ready_dates=ready_dates, pct_by_sector=pct
            )
            view = ls.get_linkage_signal_view()

        self.assertEqual(first["settled"], 2)
        self.assertEqual(second["settled"], 0)
        self.assertEqual(view["stats"]["settled"], 2)
        self.assertEqual(view["stats"]["hits"], 1)
        self.assertEqual(view["stats"]["hit_rate"], 0.5)
        self.assertEqual(view["stats"]["avg_max_follow_pct"], 0.7)
        self.assertEqual(view["by_phase"][0]["phase"], "混沌期")

    def test_scheduler_maintenance_requires_ready_snapshot(self):
        import sector_history

        with mock.patch.object(sector_history, "has_ready_sector_close_snapshot", return_value=False), \
             mock.patch.object(sector_history, "capture_linkage_signals") as capture, \
             mock.patch.object(sector_history, "settle_linkage_signals") as settle:
            blocked = sector_history.maintain_linkage_signals("2026-09-30")
        self.assertFalse(blocked["ran"])
        capture.assert_not_called()
        settle.assert_not_called()

        with mock.patch.object(sector_history, "has_ready_sector_close_snapshot", return_value=True), \
             mock.patch.object(
                 sector_history,
                 "capture_linkage_signals",
                 return_value={"trade_date": "2026-09-30", "captured": 2},
             ) as capture, \
             mock.patch.object(
                 sector_history,
                 "settle_linkage_signals",
                 return_value={"settled": 1, "pending": 2},
             ) as settle:
            result = sector_history.maintain_linkage_signals("2026-09-30")
        self.assertTrue(result["ran"])
        capture.assert_called_once_with("2026-09-30")
        settle.assert_called_once_with()

    def test_graph_date_mismatch_is_not_marked_ran(self):
        """P1（2026-10-10 审查）：mismatch 时 ran 必须为 False——
        否则调度器把 last_linkage_signal_date 标记成当日后永不重试，
        当日信号被静默丢弃。"""
        import sector_history

        with mock.patch.object(sector_history, "has_ready_sector_close_snapshot", return_value=True), \
             mock.patch.object(
                 sector_history,
                 "capture_linkage_signals",
                 return_value={"trade_date": "2026-09-30", "captured": 0,
                               "reason": "graph_date_mismatch"},
             ) as capture, \
             mock.patch.object(sector_history, "settle_linkage_signals") as settle:
            result = sector_history.maintain_linkage_signals("2026-09-30")
        self.assertFalse(result["ran"])
        self.assertEqual(result.get("reason"), "graph_date_mismatch")
        settle.assert_not_called()

    def test_capture_retries_past_stale_graph_cache(self):
        """P1（2026-10-10 审查）：图谱 30 分钟缓存可能持有上一日档
        （用户收盘前浏览 /linkage 灌入 D-1 档，收盘档 15:05 落库后缓存
        未过期）——capture 须失效缓存重取一次，不得按 mismatch 丢弃。"""
        import sector_linkage
        import linkage_signals as ls

        stale = {"trade_date": "2026-09-29", "t1_watch": []}
        fresh = _graph()  # trade_date 2026-09-30, t1_watch 2 条
        with self._patch_conn(ls, self._db_path()), \
             mock.patch.object(
                 sector_linkage, "get_linkage_graph",
                 side_effect=[stale, fresh],
             ) as graph_fetch, \
             mock.patch.object(sector_linkage, "_graph_cache", mock.MagicMock()) as graph_cache, \
             mock.patch.object(sector_linkage, "_linkage_cache", mock.MagicMock()) as overview_cache:
            result = ls.capture_linkage_signals("2026-09-30")
            rows = ls.list_linkage_signals()

        self.assertEqual(graph_fetch.call_count, 2, "缓存档不匹配须重取一次")
        graph_cache.clear.assert_called_once()
        overview_cache.clear.assert_called_once()
        self.assertEqual(result["captured"], 2)
        self.assertEqual(len(rows), 2)

    def test_signal_api_is_registered(self):
        import stocks_api

        paths = {route.path for route in stocks_api.router.routes}
        self.assertIn("/market/sector-linkage-signals", paths)

    def test_ai_briefing_context_includes_linkage_signals(self):
        import ai_briefing
        import decision_engine
        import market_verdict

        view = get_linkage_signal_view_fixture()
        with mock.patch.object(market_verdict, "get_market_verdict", return_value={"trade_date": "2026-09-30"}), \
             mock.patch.object(decision_engine, "get_decision_workbench", return_value={"items": []}), \
             mock.patch.object(ai_briefing, "get_linkage_signal_view", return_value=view):
            context = ai_briefing.extract_context("2026-09-30")
        self.assertEqual(context["linkage_signals"]["stats"]["hit_rate"], 0.5)
        self.assertEqual(context["linkage_signals"]["pending"][0]["follower"], "煤炭")


def get_linkage_signal_view_fixture() -> dict:
    signal = {
        "trigger_date": "2026-09-30", "leader": "转基因", "follower": "煤炭",
        "lag": 3, "follow_prob": 0.636, "baseline_prob": 0.5,
        "phase": "混沌期", "mechanism": {"type": "other"},
        "settled": 0, "hit": None, "follow_pcts": [], "max_follow_pct": None,
    }
    return {
        "trade_date": "2026-09-30",
        "pending": [signal],
        "recent": [],
        "stats": {"total": 3, "pending": 1, "settled": 2, "hits": 1,
                  "hit_rate": 0.5, "avg_max_follow_pct": 1.2},
        "by_phase": [], "by_mechanism": [],
    }


if __name__ == "__main__":
    unittest.main()
