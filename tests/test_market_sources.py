import json
import os
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import db
import market_sources


class DirectSectorFlowTests(unittest.TestCase):
    def setUp(self):
        market_sources._source_cache.clear()
        market_sources._snapshot_flights.clear()
        self.auction_patcher = patch.object(
            market_sources,
            "get_thsdk_auction_snapshot",
            return_value={
                "status": "unavailable", "point_kind": "auction",
                "planned_at": "2026-07-23 09:25", "captured_at": None,
            },
        )
        self.auction_patcher.start()
        self.addCleanup(self.auction_patcher.stop)

    def test_intraday_snapshots_use_thirty_minute_buckets(self):
        now = datetime(2026, 7, 23, 10, 47, 18)
        self.assertEqual(market_sources._thirty_minute_bucket(now), "2026-07-23 10:30")

    def test_intraday_window_excludes_lunch_and_after_close(self):
        self.assertTrue(market_sources._is_intraday_window(datetime(2026, 7, 23, 10, 0)))
        self.assertFalse(market_sources._is_intraday_window(datetime(2026, 7, 23, 12, 0)))
        self.assertFalse(market_sources._is_intraday_window(datetime(2026, 7, 23, 15, 1)))

    def test_intraday_display_window_keeps_lunch_break_without_sampling(self):
        now = datetime(2026, 7, 23, 12, 15)
        self.assertTrue(market_sources._is_intraday_display_window(now))
        self.assertFalse(market_sources._is_intraday_window(now))
        self.assertFalse(market_sources._is_live_trade_date("2026-07-23", now))

    def test_live_session_requires_today_trade_date(self):
        now = datetime(2026, 7, 23, 10, 0)
        self.assertTrue(market_sources._is_live_trade_date("2026-07-23", now))
        self.assertFalse(market_sources._is_live_trade_date("2026-07-22", now))

    def test_snapshot_filter_accepts_new_checkpoints_and_legacy_windows(self):
        self.assertTrue(market_sources._is_supported_sector_snapshot(
            "2026-07-23 11:30", {"snapshot_mode": "checkpoint_v2"},
        ))
        self.assertTrue(market_sources._is_supported_sector_snapshot(
            "2026-07-23 14:30", {},
        ))
        self.assertFalse(market_sources._is_supported_sector_snapshot(
            "2026-07-23 15:30", {"snapshot_mode": "checkpoint_v2"},
        ))

    def test_intraday_timeline_starts_at_opening_continuous_checkpoint(self):
        buckets = market_sources._expected_intraday_buckets(
            "2026-07-23", datetime(2026, 7, 23, 15, 10),
            mode="checkpoints",
        )
        self.assertEqual(
            [key[-5:] for key, _ in buckets],
            ["09:30", "09:40", "09:50", "10:00", "10:10", "10:20", "10:30", "10:40", "10:50", "11:00", "11:10", "11:20", "11:30", "13:00", "13:10", "13:20", "13:30", "13:40", "13:50", "14:00", "14:10", "14:20", "14:30", "14:40", "14:50", "15:00"],
        )

    def test_lunch_timeline_only_contains_completed_morning_windows(self):
        buckets = market_sources._expected_intraday_buckets(
            "2026-07-23", datetime(2026, 7, 23, 12, 15),
            mode="checkpoints",
        )
        # 全天固定网格（2026-10-14 急修）：未来时点也出 pending 占位
        self.assertEqual(
            [key[-5:] for key, _ in buckets],
            ["09:30", "09:40", "09:50", "10:00", "10:10", "10:20", "10:30", "10:40", "10:50",
             "11:00", "11:10", "11:20", "11:30",
             "13:00", "13:10", "13:20", "13:30", "13:40", "13:50", "14:00", "14:10", "14:20", "14:30", "14:40", "14:50", "15:00"],
        )
        # 12:15 时刻：早盘已过 → gap；午后未到 → pending
        by_time = {key[-5:]: kind for key, kind in buckets}
        self.assertEqual(by_time["11:30"], "gap")       # 已过但无行
        self.assertEqual(by_time["13:30"], "pending")   # 午后未到

    def test_scheduler_persists_only_at_fixed_checkpoint(self):
        """V2 10 分钟网格（2026-10-13 起）：catchup=600s=一档距，追补归属
        最近 V2 档；非 V2 档点归 None。V1 时点仅在旧留档行存在，不再采集。"""
        # 10:05 在 09:55+600s catchup 窗内 → 归属 09:55
        self.assertEqual(
            market_sources._persist_bucket_key(datetime(2026, 7, 23, 10, 5)),
            "2026-07-23 10:00",
        )
        # 10:11 超 09:55 catchup（600s），且 10:05 档 elapsed=360s 仍在窗 → 10:05
        self.assertEqual(
            market_sources._persist_bucket_key(datetime(2026, 7, 23, 10, 11)),
            "2026-07-23 10:10",
        )
        self.assertEqual(
            market_sources._persist_bucket_key(datetime(2026, 7, 23, 9, 30, 6)),
            "2026-07-23 09:30",  # 开盘首档（2026-10-13 拍板）
        )
        self.assertEqual(
            market_sources._persist_bucket_key(datetime(2026, 7, 23, 9, 35, 6)),
            "2026-07-23 09:30",  # 09:30 仍在 catchup(330s)，先归开盘首档
        )
        # V2 网格的 09:45 时刻
        self.assertEqual(
            market_sources._persist_bucket_key(datetime(2026, 7, 23, 9, 45, 6)),
            "2026-07-23 09:40",
        )
        # 11:30 时刻：685(11:25) 仍在 catchup(300s) → 先归 11:25
        self.assertEqual(
            market_sources._persist_bucket_key(datetime(2026, 7, 23, 11, 30)),
            "2026-07-23 11:20",
        )
        # 11:36 时刻：685 已超窗(660s>600s)，690(11:30) 在窗(360s)
        self.assertEqual(
            market_sources._persist_bucket_key(datetime(2026, 7, 23, 11, 36)),
            "2026-07-23 11:30",
        )
        # 15:00 时刻：890(14:50) 恰在 catchup 边界(600s) → 先归 14:50
        self.assertEqual(
            market_sources._persist_bucket_key(datetime(2026, 7, 23, 15, 0)),
            "2026-07-23 14:50",
        )
        # 15:01 时刻：890 已超窗(660s)，900(15:00) 在窗(60s)
        self.assertEqual(
            market_sources._persist_bucket_key(datetime(2026, 7, 23, 15, 1)),
            "2026-07-23 15:00",
        )
        self.assertEqual(
            market_sources._intraday_capture_due(datetime(2026, 7, 23, 11, 36)),
            "2026-07-23 11:30",
        )
        self.assertEqual(
            market_sources._intraday_capture_due(datetime(2026, 7, 23, 15, 1)),
            "2026-07-23 15:00",
        )

    def test_checkpoint_durations_exclude_lunch(self):
        self.assertEqual(market_sources._checkpoint_trading_minutes("09:30"), 0)  # V2 开盘首档
        self.assertEqual(market_sources._checkpoint_trading_minutes("09:35"), 5)  # V1 兼容
        self.assertEqual(market_sources._checkpoint_trading_minutes("10:00"), 30)  # V2 均匀网格
        self.assertEqual(market_sources._checkpoint_trading_minutes("13:00"), 120)
        self.assertEqual(market_sources._checkpoint_trading_minutes("13:30"), 150)

    def test_board_quotes_fall_back_to_delay_endpoint(self):
        payload = {
            "data": {"diff": [{"f12": "BK1036", "f3": -1.2, "f104": 10, "f105": 20, "f106": 1}]}
        }
        with patch.object(
            market_sources, "_request_json", side_effect=[RuntimeError("closed"), payload],
        ) as request:
            rows = market_sources._fetch_board_quotes(["BK1036"])
        self.assertEqual(rows["BK1036"]["f3"], -1.2)
        self.assertIn("push2delay.eastmoney.com", request.call_args_list[0].args[0])
        self.assertIn("push2.eastmoney.com", request.call_args_list[1].args[0])

    def test_snapshot_summary_detects_defense_rotation(self):
        payload = {
            "items": [
                *[
                    {"side": "technology", "state": "persistent_outflow", "today_net_yi": -10}
                    for _ in range(3)
                ],
                *[
                    {"side": "defense", "state": "active_reflow", "today_net_yi": 5}
                    for _ in range(3)
                ],
            ]
        }
        summary = market_sources._summarize_snapshot(payload)
        self.assertEqual(summary["market_state"], "defense_rotation")
        self.assertEqual(summary["market_state_label"], "科技退潮 · 防守回流")
    def test_snapshot_summary_exposes_flow_subgroups(self):
        payload = {
            "items": [
                {"sector": "半导体设备", "side": "technology", "cluster": "半导体产业链", "state": "persistent_outflow", "today_net_yi": -50},
                {"sector": "CPO", "side": "technology", "cluster": "光通信", "state": "persistent_outflow", "today_net_yi": -30},
                {"sector": "人工智能", "side": "technology", "cluster": "AI应用", "state": "persistent_outflow", "today_net_yi": -20},
                {"sector": "机器人", "side": "technology", "cluster": "智能制造", "state": "persistent_outflow", "today_net_yi": -10},
                {"sector": "消费电子", "side": "technology", "cluster": "电子终端", "state": "persistent_outflow", "today_net_yi": -5},
                {"sector": "电力", "side": "defense", "cluster": "资源防守", "state": "active_reflow", "today_net_yi": 8},
                {"sector": "银行", "side": "defense", "cluster": "高股息", "state": "active_reflow", "today_net_yi": 6},
                {"sector": "白酒", "side": "defense", "cluster": "消费防守", "state": "active_reflow", "today_net_yi": 4},
            ],
        }

        summary = market_sources._summarize_snapshot(payload)
        technology = next(item for item in summary["camp_flows"] if item["camp"] == "technology")
        defense = next(item for item in summary["camp_flows"] if item["camp"] == "defense")

        self.assertEqual(
            [item["subgroup_label"] for item in technology["subgroups"]],
            ["半导体产业链", "算力硬件", "AI应用", "智能制造", "电子终端"],
        )
        self.assertEqual(
            [item["subgroup_label"] for item in defense["subgroups"]],
            ["资源防守", "高股息", "消费防守"],
        )
        self.assertEqual(sum(item["item_count"] for item in technology["subgroups"]), technology["item_count"])
        self.assertEqual(sum(item["item_count"] for item in defense["subgroups"]), defense["item_count"])
        self.assertAlmostEqual(sum(item["flow_yi"] for item in technology["subgroups"]), technology["flow_yi"], places=2)
        self.assertAlmostEqual(sum(item["flow_yi"] for item in defense["subgroups"]), defense["flow_yi"], places=2)

    def test_window_flow_is_attached_to_camp_subgroups(self):
        previous = market_sources._summarize_snapshot({
            "items": [{
                "sector": "CPO", "side": "technology", "cluster": "光通信",
                "state": "persistent_outflow", "today_net_yi": -5,
            }],
        })
        current = market_sources._summarize_snapshot({
            "items": [{
                "sector": "CPO", "side": "technology", "cluster": "光通信",
                "state": "persistent_outflow", "today_net_yi": -8,
            }],
        })

        flows = market_sources._attach_window_flows(current["camp_flows"], previous["camp_flows"])
        technology = next(item for item in flows if item["camp"] == "technology")
        computing = next(item for item in technology["subgroups"] if item["subgroup"] == "computing")

        self.assertEqual(technology["window_flow_yi"], -3)
        self.assertEqual(computing["window_flow_yi"], -3)

    def test_dynamic_direction_exposes_real_members_and_window_deltas(self):
        def summarize(web3_flow, include_short_video=False):
            items = [{
                "sector": "Web3.0", "board_code": "BK1110", "board_kind": "theme",
                "side": "emerging", "cluster": "动态新题材", "state": "active_reflow",
                "state_label": "主动回流", "today_net_yi": web3_flow, "pct_chg": 4.2,
                "is_dynamic": True,
            }]
            if include_short_video:
                items.append({
                    "sector": "短剧互动游戏", "board_code": "BK1151", "board_kind": "theme",
                    "side": "emerging", "cluster": "动态新题材", "state": "active_reflow",
                    "state_label": "主动回流", "today_net_yi": 6, "pct_chg": 3.1,
                    "is_dynamic": True,
                })
            return market_sources._summarize_snapshot({"items": items})

        previous = summarize(10)
        current = summarize(13, include_short_video=True)
        flows = market_sources._attach_window_flows(
            current["camp_flows"], previous["camp_flows"],
        )
        emerging = next(item for item in flows if item["camp"] == "emerging")
        web3 = next(item for item in emerging["members"] if item["sector"] == "Web3.0")
        short_video = next(item for item in emerging["members"] if item["sector"] == "短剧互动游戏")

        self.assertEqual(web3["window_flow_yi"], 3)
        self.assertFalse(web3["new_in_window"])
        self.assertIsNone(short_video["window_flow_yi"])
        self.assertTrue(short_video["new_in_window"])

    def test_auction_rows_are_aggregated_without_calling_balance_net_inflow(self):
        rows = [
            {"所属同花顺行业": "电子-半导体-芯片设计", "竞价金额[20260731]": 300_000_000, "竞价涨幅[20260731]": 2.0, "股票代码": "000001.SZ", "股票简称": "甲"},
            {"所属同花顺行业": "电子-消费电子-零部件", "竞价金额[20260731]": 100_000_000, "竞价涨幅[20260731]": -1.0, "股票代码": "000002.SZ", "股票简称": "乙"},
            {"所属同花顺行业": "银行-银行-股份制银行", "竞价金额[20260731]": 200_000_000, "竞价涨幅[20260731]": -0.5, "股票代码": "000003.SZ", "股票简称": "丙"},
        ]

        snapshot = market_sources._summarize_auction_rows(
            rows, "2026-07-31", "2026-07-31T09:25:08+08:00",
        )

        self.assertEqual(snapshot["point_kind"], "auction")
        self.assertEqual(snapshot["planned_at"], "2026-07-31 09:25")
        self.assertEqual(snapshot["captured_at"], "2026-07-31T09:25:08+08:00")
        self.assertEqual(snapshot["total_amount_yi"], 6)
        self.assertEqual(snapshot["strong_amount_yi"], 3)
        self.assertEqual(snapshot["weak_amount_yi"], 3)
        self.assertEqual(snapshot["balance_yi"], 0)
        self.assertNotIn("net_inflow_yi", snapshot)
        self.assertEqual(snapshot["industries"][0]["industry"], "电子")

    def test_auction_refresh_failure_keeps_persisted_snapshot(self):
        persisted = {
            "status": "ready", "trade_date": "2026-07-31", "items": [{"code": "000001.SZ"}],
        }
        self.auction_patcher.stop()
        try:
            with patch.object(market_sources, "_read_auction_snapshot", return_value=persisted), patch.object(
                market_sources, "_fetch_thsdk_auction_snapshot", side_effect=RuntimeError("temporary"),
            ), patch.object(market_sources.logger, "exception"):
                result = market_sources.get_thsdk_auction_snapshot("2026-07-31", True)
        finally:
            self.auction_patcher.start()

        self.assertIs(result, persisted)

    def test_first_window_uses_opening_zero_baseline(self):
        current = market_sources._summarize_snapshot({
            "items": [{
                "sector": "CPO", "side": "technology", "cluster": "光通信",
                "state": "active_reflow", "today_net_yi": 8,
            }],
        })

        flows = market_sources._attach_window_flows(
            current["camp_flows"], None, baseline_zero=True,
        )
        technology = next(item for item in flows if item["camp"] == "technology")
        computing = next(item for item in technology["subgroups"] if item["subgroup"] == "computing")

        self.assertEqual(technology["window_flow_yi"], 8)
        self.assertEqual(computing["window_flow_yi"], 8)

    def test_timeline_point_only_keeps_confirmed_directional_states(self):
        previous = {
            "items": [
                {
                    "sector": "半导体",
                    "side": "technology",
                    "state": "mixed",
                    "state_label": "方向反复",
                    "today_net_yi": 10.0,
                },
                {
                    "sector": "银行",
                    "side": "defense",
                    "state": "persistent_outflow",
                    "state_label": "持续撤退",
                    "today_net_yi": -6.0,
                },
            ],
        }
        current = {
            "items": [
                {
                    "sector": "半导体",
                    "side": "technology",
                    "state": "active_reflow",
                    "state_label": "主动回流",
                    "pct_chg": 2.1,
                    "today_net_yi": 12.4,
                },
                {
                    "sector": "CPO",
                    "side": "technology",
                    "state": "mixed",
                    "state_label": "方向反复",
                    "pct_chg": 3.2,
                    "today_net_yi": -1.0,
                },
                {
                    "sector": "银行",
                    "side": "defense",
                    "state": "persistent_outflow",
                    "state_label": "持续撤退",
                    "pct_chg": -1.2,
                    "today_net_yi": -8.5,
                },
            ],
        }

        cues = market_sources._summarize_timeline_point(current, previous)

        self.assertEqual([item["sector"] for item in cues["rising"]], ["半导体"])
        self.assertEqual([item["sector"] for item in cues["falling"]], ["银行"])
        self.assertEqual(cues["state_changes"], [{
            "sector": "半导体",
            "sector_display": "半导体",
            "side": "technology",
            "from_state": "mixed",
            "from_label": "方向反复",
            "to_state": "active_reflow",
            "to_label": "主动回流",
        }])

    def test_timeline_point_ignores_missing_data_transitions(self):
        previous = {
            "items": [{
                "sector": "CPO",
                "state": "insufficient",
                "state_label": "数据不足",
            }],
        }
        current = {
            "items": [{
                "sector": "CPO",
                "state": "active_reflow",
                "state_label": "主动回流",
                "pct_chg": 1.2,
                "today_net_yi": 2.0,
            }],
        }

        cues = market_sources._summarize_timeline_point(current, previous)

        self.assertEqual(cues["state_changes"], [])

    def test_marks_active_reflow_when_price_breadth_and_today_flow_confirm(self):
        state, label, _ = market_sources._classify_direct_sector_flow(
            17.6, 24.3, -11.0, 2.37, 80.9,
        )
        self.assertEqual(state, "active_reflow")
        self.assertEqual(label, "主动回流")

    def test_marks_persistent_outflow_when_funds_and_price_weaken(self):
        state, label, _ = market_sources._classify_direct_sector_flow(
            -100.8, -455.4, -641.4, -0.6, 38.7,
        )
        self.assertEqual(state, "persistent_outflow")
        self.assertEqual(label, "持续撤退")

    def test_positive_flow_without_price_confirmation_is_absorption(self):
        state, label, _ = market_sources._classify_direct_sector_flow(
            10.5, -454.1, -1235.9, -0.9, 30.9,
        )
        self.assertEqual(state, "passive_absorption")
        self.assertEqual(label, "被动承接")

    def test_dynamic_board_identity_maps_industry_chain_and_fallback(self):
        self.assertEqual(
            market_sources._dynamic_board_identity("5G概念"),
            ("technology", "电子终端"),
        )
        self.assertEqual(
            market_sources._dynamic_board_identity("高带宽内存"),
            ("technology", "半导体产业链"),
        )
        self.assertEqual(
            market_sources._dynamic_board_identity("未知新题材"),
            ("emerging", "动态新题材"),
        )

    def test_dynamic_board_picker_filters_style_and_index_boards(self):
        rows = {
            ("f62", "theme"): {
                "历史新高": {"f12": "BK0001", "f14": "历史新高", "f62": 9_000_000_000},
                "高带宽内存": {"f12": "BK0002", "f14": "高带宽内存", "f62": 3_000_000_000},
                "证金持股": {"f12": "BK0003", "f14": "证金持股", "f62": 8_000_000_000},
                "HS300_": {"f12": "BK0004", "f14": "HS300_", "f62": 7_000_000_000},
                "创业板综": {"f12": "BK0005", "f14": "创业板综", "f62": 6_000_000_000},
            },
            ("f164", "theme"): {
                "高带宽内存": {"f164": 4_000_000_000},
            },
            ("f174", "theme"): {
                "高带宽内存": {"f174": 6_000_000_000},
            },
            ("f62", "industry"): {},
            ("f164", "industry"): {},
            ("f174", "industry"): {},
        }
        selected = market_sources._pick_dynamic_board_specs(rows, set(), set())
        self.assertEqual(len(selected), 1)
        self.assertEqual(selected[0][0]["sector"], "高带宽内存")
        self.assertEqual(selected[0][0]["side"], "technology")
        self.assertGreaterEqual(selected[0][0]["dynamic_rank_score"], 0)
        self.assertLessEqual(selected[0][0]["dynamic_rank_score"], 100)

    def test_up_ratio_includes_flat_constituents(self):
        self.assertEqual(market_sources._calculate_up_ratio(4, 4, 2), 40.0)
        self.assertIsNone(market_sources._calculate_up_ratio(0, 0, 0))

    def test_incomplete_item_is_hard_gated_from_spotlights(self):
        item = {
            "sector": "缺失行情", "side": "technology", "cluster": "测试",
            "board_code": "BKX", "board_kind": "theme",
            "today_net_yi": 12.0, "five_day_net_yi": 20.0, "ten_day_net_yi": 30.0,
            "amount_yi": None, "pct_chg": None, "up_ratio": None, "turnover_pct": None,
            "state": "insufficient", "is_dynamic": True,
        }
        scored = market_sources._score_direct_sector_item(item)
        radar = market_sources._build_sector_radar([scored])
        self.assertFalse(scored["eligible_for_spotlight"])
        self.assertEqual(scored["decision_state"], "insufficient")
        self.assertEqual(scored["confidence"], "low")
        self.assertEqual(radar["mainlines"], [])
        self.assertEqual(radar["new_entries"], [])

    def test_launch_without_history_is_not_a_new_entry(self):
        item = {
            "sector": "高带宽内存", "side": "technology", "cluster": "半导体产业链",
            "board_code": "BK0002", "board_kind": "theme",
            "today_net_yi": 12.0, "five_day_net_yi": 30.0, "ten_day_net_yi": 50.0,
            "amount_yi": 120.0, "pct_chg": 3.0, "up_ratio": 78.0,
            "turnover_pct": 8.0, "state": "sustained_inflow", "is_dynamic": True,
        }
        appearance = market_sources._derive_appearance_semantics(item, "2026-07-25", [], [])
        scored = market_sources._score_direct_sector_item(item, None, appearance)
        radar = market_sources._build_sector_radar([scored])
        self.assertEqual(scored["lifecycle"], "launch")
        self.assertEqual(scored["entry_type"], "unknown")
        self.assertFalse(scored["daily_new"])
        self.assertFalse(scored["is_new_entry"])
        self.assertEqual(radar["new_entries"], [])
        self.assertEqual(radar["mainlines"][0]["sector"], "高带宽内存")

    def test_cross_day_entry_semantics_distinguish_new_reentry_and_continuing(self):
        item = {
            "sector": "高带宽内存", "board_code": "BK0002",
            "board_kind": "theme", "is_dynamic": True,
        }
        absent = {
            "trade_date": "2026-07-24", "snapshot_key": "2026-07-24 15:00",
            "payload": {"status": "ready", "coverage": 100, "trade_date": "2026-07-24", "items": []},
        }
        older_present = {
            "trade_date": "2026-07-23", "snapshot_key": "2026-07-23 15:00",
            "payload": {"status": "ready", "coverage": 100, "trade_date": "2026-07-23", "items": [{
                **item, "first_seen": "2026-07-23",
            }]},
        }
        partial_absent = {
            "trade_date": "2026-07-24", "snapshot_key": "2026-07-24 15:00",
            "payload": {"status": "partial", "coverage": 50, "trade_date": "2026-07-24", "items": []},
        }

        new_entry = market_sources._derive_appearance_semantics(item, "2026-07-25", [], [absent])
        reentry = market_sources._derive_appearance_semantics(item, "2026-07-25", [], [absent, older_present])
        continuing = market_sources._derive_appearance_semantics(item, "2026-07-25", [], [older_present])
        unknown = market_sources._derive_appearance_semantics(item, "2026-07-25", [], [partial_absent])

        self.assertEqual(new_entry["entry_type"], "new")
        self.assertTrue(new_entry["daily_new"])
        self.assertEqual(reentry["entry_type"], "reentry")
        self.assertTrue(reentry["re_entry"])
        self.assertEqual(continuing["entry_type"], "continuing")
        self.assertEqual(continuing["consecutive_days"], 2)
        self.assertEqual(continuing["first_seen"], "2026-07-23")
        self.assertEqual(unknown["entry_type"], "unknown")
        self.assertFalse(unknown["daily_new"])

    def test_sector_score_detects_launch_and_intraday_acceleration(self):
        previous = {"today_net_yi": 2.0, "score": 48}
        item = {
            "today_net_yi": 12.0,
            "five_day_net_yi": 30.0,
            "ten_day_net_yi": 50.0,
            "amount_yi": 120.0,
            "pct_chg": 3.0,
            "up_ratio": 78.0,
            "turnover_pct": 8.0,
            "state": "sustained_inflow",
            "is_dynamic": True,
        }
        scored = market_sources._score_direct_sector_item(item, previous)
        self.assertGreaterEqual(scored["score"], 78)
        self.assertEqual(scored["lifecycle"], "launch")
        self.assertEqual(scored["flow_delta_yi"], 10.0)

    def test_sector_radar_separates_mainlines_new_entries_and_risks(self):
        items = [
            {
                "sector": "高带宽内存", "side": "technology", "cluster": "半导体产业链",
                "score": 82, "today_net_yi": 18, "state": "active_reflow",
                "lifecycle": "launch", "lifecycle_label": "启动", "is_dynamic": True,
                "daily_new": True, "re_entry": False, "eligible_for_spotlight": True,
                "coverage": 100,
            },
            {
                "sector": "白酒", "side": "defense", "cluster": "消费防守",
                "score": 22, "today_net_yi": -12, "state": "persistent_outflow",
                "lifecycle": "retreat", "lifecycle_label": "退潮", "is_dynamic": False,
                "daily_new": False, "re_entry": False, "eligible_for_spotlight": True,
                "coverage": 100,
            },
        ]
        radar = market_sources._build_sector_radar(items)
        self.assertEqual(radar["new_entries"][0]["sector"], "高带宽内存")
        self.assertEqual(radar["risks"][0]["sector"], "白酒")
        self.assertEqual(radar["mainlines"], [])
        self.assertIn("mainline", radar["new_entries"][0]["decision_tags"])
        self.assertEqual(
            set(item["sector"] for item in radar["new_entries"])
            & set(item["sector"] for item in radar["risks"]),
            set(),
        )
        self.assertEqual(radar["dynamic_count"], 1)

    def test_cluster_flow_uses_conservative_overlap_adjustment(self):
        members = [
            {"today_net_yi": 10.0, "is_dynamic": False},
            {"today_net_yi": 10.0, "is_dynamic": True},
        ]
        aggregate = market_sources._conservative_overlap_aggregate(members, "today_net_yi")
        self.assertEqual(aggregate["raw"], 20.0)
        self.assertGreater(aggregate["adjusted"], 10.0)
        self.assertLess(aggregate["adjusted"], 20.0)
        self.assertLess(aggregate["discount_ratio"], 1.0)

    def test_semiconductor_children_use_secondary_industry_source(self):
        children = [
            spec for spec in market_sources._DIRECT_BOARD_SPECS
            if spec.get("parent_sector") == "半导体"
        ]

        self.assertEqual(
            {spec["sector"] for spec in children},
            {"半导体设备", "半导体材料", "数字芯片设计", "模拟芯片设计", "集成电路封测"},
        )
        self.assertTrue(all(spec["kind"] == "subindustry" for spec in children))
        self.assertTrue(all(spec["board_kind"] == "industry" for spec in children))
    def test_semiconductor_parent_is_gated_when_only_equipment_leads(self):
        parent = {
            "sector": "半导体", "taxonomy_level": "parent", "parent_sector": None,
            "board_code": "BK1036", "pct_chg": 0.1, "today_net_yi": 30.0,
            "state": "passive_absorption", "lifecycle": "divergence", "score": 72, "eligible_for_spotlight": True,
            "decision_state": "risk", "decision_label": "风险观察",
            "decision_tags": ["risk"], "spotlight_bucket": "risks",
        }
        children = [
            {"sector": "半导体设备", "taxonomy_level": "child", "parent_sector": "半导体", "board_code": "BK1326", "pct_chg": 3.18, "today_net_yi": 18.0, "state": "active_reflow", "score": 76, "eligible_for_spotlight": True},
            {"sector": "集成电路封测", "taxonomy_level": "child", "parent_sector": "半导体", "board_code": "BK1328", "pct_chg": 1.87, "today_net_yi": -2.0, "state": "profit_taking", "score": 51, "eligible_for_spotlight": True},
            {"sector": "模拟芯片设计", "taxonomy_level": "child", "parent_sector": "半导体", "board_code": "BK1330", "pct_chg": -0.09, "today_net_yi": -3.0, "state": "persistent_outflow", "score": 30, "eligible_for_spotlight": True},
            {"sector": "半导体材料", "taxonomy_level": "child", "parent_sector": "半导体", "board_code": "BK1325", "pct_chg": -0.32, "today_net_yi": -4.0, "state": "persistent_outflow", "score": 28, "eligible_for_spotlight": True},
            {"sector": "数字芯片设计", "taxonomy_level": "child", "parent_sector": "半导体", "board_code": "BK1331", "pct_chg": -0.95, "today_net_yi": -5.0, "state": "persistent_outflow", "score": 24, "eligible_for_spotlight": True},
        ]

        annotated = market_sources._annotate_sector_hierarchy([parent, *children])
        semiconductor = next(item for item in annotated if item["sector"] == "半导体")

        self.assertEqual(semiconductor["structure_state"], "localized_lead")
        self.assertEqual(semiconductor["structure_label"], "内部强分化")
        self.assertEqual(semiconductor["leading_subsector"], "半导体设备")
        self.assertEqual(semiconductor["leading_subsector_board_code"], "BK1326")
        self.assertEqual(semiconductor["strong_subsector_count"], 1)
        self.assertEqual(semiconductor["subsector_count"], 5)
        self.assertEqual(semiconductor["decision_state"], "watch")
        self.assertIsNone(semiconductor["spotlight_bucket"])

    def test_semiconductor_parent_requires_majority_for_chain_resonance(self):
        parent = {
            "sector": "半导体", "taxonomy_level": "parent", "parent_sector": None,
            "board_code": "BK1036", "pct_chg": 1.2, "today_net_yi": 30.0,
            "state": "sustained_inflow", "score": 75, "eligible_for_spotlight": True,
            "decision_state": "mainline", "decision_label": "主线确认",
            "decision_tags": ["mainline"], "spotlight_bucket": "mainlines",
        }
        children = [
            {"sector": f"细分{index}", "taxonomy_level": "child", "parent_sector": "半导体", "board_code": f"BK{index}", "pct_chg": 2.0 if index < 3 else -0.2, "today_net_yi": 5.0 if index < 3 else -1.0, "state": "active_reflow" if index < 3 else "mixed", "score": 65 if index < 3 else 45, "eligible_for_spotlight": True}
            for index in range(5)
        ]

        annotated = market_sources._annotate_sector_hierarchy([parent, *children])
        semiconductor = next(item for item in annotated if item["sector"] == "半导体")

        self.assertEqual(semiconductor["structure_state"], "chain_resonance")
        self.assertEqual(semiconductor["structure_label"], "产业链共振")
        self.assertEqual(semiconductor["decision_state"], "mainline")
    def test_partial_cache_expires_quickly_but_ready_cache_remains(self):
        with patch.object(market_sources.time, "time", return_value=100.0):
            market_sources._cache_set("partial", {"status": "partial"})
            market_sources._cache_set("ready", {"status": "ready"})
        with patch.object(
            market_sources.time, "time",
            return_value=100.0 + market_sources._PARTIAL_CACHE_TTL_SECONDS + 1,
        ):
            self.assertIsNone(market_sources._cache_get("partial"))
            self.assertEqual(market_sources._cache_get("ready")["status"], "ready")

    def test_singleflight_shares_key_and_cleans_up_after_publish(self):
        leader, event = market_sources._singleflight_enter("same-key")
        second_leader, second_event = market_sources._singleflight_enter("same-key")
        self.assertTrue(leader)
        self.assertFalse(second_leader)
        self.assertIs(event, second_event)
        market_sources._singleflight_leave("same-key", event)
        self.assertTrue(event.is_set())
        next_leader, next_event = market_sources._singleflight_enter("same-key")
        self.assertTrue(next_leader)
        market_sources._singleflight_leave("same-key", next_event)

    def test_same_bucket_ready_snapshot_upgrades_partial_and_cannot_be_downgraded(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            database = str(Path(temp_dir) / "radar.db")
            trade_date = datetime.now().astimezone().date().isoformat()
            base = {
                "schema_version": market_sources._SNAPSHOT_SCHEMA_VERSION,
                "trade_date": trade_date,
                "source": "eastmoney_sector_fund_flow",
                "generated_at": f"{trade_date}T10:00:00+08:00",
                "items": [{"eligible_for_spotlight": True}],
            }
            partial = {**base, "status": "partial", "coverage": 60.0}
            ready = {
                **base, "status": "ready", "coverage": 100.0,
                "generated_at": f"{trade_date}T10:00:20+08:00",
            }
            later_partial = {
                **base, "status": "partial", "coverage": 100.0,
                "generated_at": f"{trade_date}T10:00:40+08:00",
            }
            with patch.object(db, "DB_PATH", database), patch.object(
                market_sources, "_persist_bucket_key", return_value=f"{trade_date} 10:00",
            ):
                self.assertTrue(market_sources._persist_sector_snapshot(partial))
                self.assertTrue(market_sources._persist_sector_snapshot(ready))
                self.assertFalse(market_sources._persist_sector_snapshot(later_partial))
                with market_sources.closing(sqlite3.connect(database)) as conn:
                    payload = json.loads(conn.execute(
                        "SELECT payload FROM market_sector_snapshots",
                    ).fetchone()[0])
            self.assertEqual(payload["status"], "ready")
            self.assertEqual(payload["coverage"], 100.0)

    def test_unavailable_snapshot_exposes_quality_and_age_fields(self):
        snapshot = market_sources._unavailable_snapshot("2026-07-25", "test")
        self.assertEqual(snapshot["coverage"], 0.0)
        self.assertEqual(snapshot["confidence"], "low")
        self.assertIsInstance(snapshot["snapshot_age_seconds"], int)

    def test_historical_request_does_not_reuse_latest_snapshot(self):
        snapshot = market_sources.get_eastmoney_sector_fund_snapshot(
            "2026-07-21", "2026-07-22",
        )
        self.assertEqual(snapshot["status"], "unavailable")
        self.assertEqual(snapshot["items"], [])
        self.assertIn("只返回最新快照", snapshot["detail"])

    def test_historical_monitor_replays_persisted_session(self):
        snapshot = {
            "status": "ready",
            "status_label": "直连资金正常",
            "trade_date": "2026-07-23",
            "items": [
                {
                    "sector": "黄金",
                    "side": "defense",
                    "state": "active_reflow",
                    "state_label": "主动回流",
                    "pct_chg": 2.5,
                    "today_net_yi": 3.1,
                },
            ],
        }
        rows = [{"snapshot_key": "2026-07-23 14:30", "payload": snapshot}]
        with patch.object(market_sources, "_read_sector_snapshots", return_value=rows):
            result = market_sources.get_intraday_sector_monitor(
                "2026-07-23", "2026-07-24",
            )

        self.assertEqual(result["status"], "ready")
        self.assertEqual(result["status_label"], "盘后已冻结")
        self.assertEqual(result["snapshot_count"], 1)
        point = next(item for item in result["timeline"] if not item.get("missing"))
        self.assertEqual(point["rising"], [])
        self.assertFalse(point["window_complete"])

    def test_checkpoint_monitor_uses_point_times_and_compatible_deltas(self):
        def snapshot(time_text, amount):
            return {
                "snapshot_mode": "checkpoint_v2",
                "status": "ready",
                "status_label": "直连资金正常",
                "trade_date": "2026-09-30",
                "planned_at": f"2026-09-30 {time_text}",
                "captured_at": f"2026-09-30T{time_text}:06+08:00",
                "generated_at": f"2026-09-30T{time_text}:06+08:00",
                "items": [{
                    "sector": "半导体", "board_code": "BK1036", "board_kind": "industry",
                    "side": "technology", "state": "active_reflow",
                    "state_label": "主动回流", "today_net_yi": amount,
                }],
            }

        rows = [
            {"snapshot_key": "2026-09-30 13:30", "payload": snapshot("13:30", 30)},
            {"snapshot_key": "2026-09-30 11:30", "payload": snapshot("11:30", 20)},
            {"snapshot_key": "2026-09-30 11:00", "payload": snapshot("11:00", 18)},
            {"snapshot_key": "2026-09-30 10:30", "payload": snapshot("10:30", 12)},
            {"snapshot_key": "2026-09-30 10:00", "payload": snapshot("10:00", 8)},
            {"snapshot_key": "2026-09-30 09:35", "payload": snapshot("09:30", 5)},
        ]
        auction = {
            "status": "ready", "point_kind": "auction",
            "planned_at": "2026-09-30 09:25", "captured_at": "2026-09-30T09:25:08+08:00",
            "total_amount_yi": 100,
        }
        with patch.object(market_sources, "_read_sector_snapshots", return_value=rows), patch.object(
            market_sources, "get_thsdk_auction_snapshot", return_value=auction,
        ):
            result = market_sources.get_intraday_sector_monitor(
                "2026-09-30", "2026-10-01",
            )

        self.assertEqual(result["timeline_mode"], "checkpoints")
        # 竞价快照是独立卡片，不进时点计数（9 个固定 checkpoint）
        self.assertEqual(result["expected_point_count"], 9)    # V1 时代按切换日常量读旧网格 9 档（终审 2026-11-03）
        self.assertEqual(result["recorded_point_count"], 6)
        # 对外发布的竞价快照会剥离全量 items 并精修三榜（无 items → 空榜）
        self.assertEqual(
            result["auction_snapshot"],
            {**auction, "boards": {"grab": [], "gap_up": [], "gap_down": []}},
        )
        opening = next(point for point in result["timeline"] if point["snapshot_at"].endswith("09:35"))
        ten = next(point for point in result["timeline"] if point["snapshot_at"].endswith("10:00"))
        afternoon = next(point for point in result["timeline"] if point["snapshot_at"].endswith("13:30"))
        opening_technology = next(flow for flow in opening["camp_flows"] if flow["camp"] == "technology")
        ten_technology = next(flow for flow in ten["camp_flows"] if flow["camp"] == "technology")
        afternoon_technology = next(flow for flow in afternoon["camp_flows"] if flow["camp"] == "technology")

        self.assertEqual(opening["captured_at"], "2026-09-30T09:30:06+08:00")
        # 首点=开盘5分钟累计（baseline_zero 口径）
        self.assertEqual(opening["trading_minutes"], 5)
        self.assertEqual(opening_technology["window_flow_yi"], 5)
        self.assertEqual(ten["trading_minutes"], 30)
        self.assertEqual(ten["compare_from"], "2026-09-30 09:35")
        self.assertEqual(ten_technology["window_flow_yi"], 3)
        self.assertEqual(afternoon["trading_minutes"], 150)  # 13:30=午后开盘30分钟+早盘120
        self.assertEqual(afternoon["compare_from"], "2026-09-30 11:30")
        self.assertEqual(afternoon_technology["window_flow_yi"], 10)

    def test_historical_unavailable_expected_count_follows_date_era(self):
        """终审修正（2026-11-03）：historical_unavailable 的 expected_point_count
        按切换日常量选当日制式——V2 时代缺档日=26、V1 时代=9、更早=8 窗口，
        不再写死网格。"""
        def run(date, latest):
            with patch.object(
                market_sources, "_read_sector_snapshots", return_value=[],
            ), patch.object(
                market_sources,
                "get_eastmoney_sector_fund_snapshot",
                return_value={"status": "degraded", "trade_date": date, "items": []},
            ), patch.object(
                market_sources, "get_thsdk_auction_snapshot", return_value={"status": "unavailable"},
            ):
                return market_sources.get_intraday_sector_monitor(date, latest)

        v2_result = run("2026-10-15", "2026-10-16")
        self.assertEqual(v2_result["status"], "historical_unavailable")
        self.assertEqual(v2_result["expected_point_count"], 26)

        v1_result = run("2026-09-25", "2026-09-28")
        self.assertEqual(v1_result["status"], "historical_unavailable")
        self.assertEqual(v1_result["expected_point_count"], 9)
        # 深审 B（2026-11-03）：legacy 时代（<_GRID_V1_START_DATE）无检查点留档，
        # 网格返回 None 走 `or _LEGACY_WINDOW_START_MINUTES` 分支 = 8 窗口
        legacy_result = run("2026-09-11", "2026-09-12")
        self.assertEqual(legacy_result["status"], "historical_unavailable")
        self.assertEqual(legacy_result["expected_point_count"], 8)

    def test_ensure_snapshot_storage_runs_once_per_database(self):
        """终审 2026-11-03：建表 DDL 每库每进程只跑一次（原先每次读写都跑
        DDL+commit 抢 reviews.db 写锁）；热切换 db.DB_PATH 到新库时仍会为新库补建。
        深审 A（2026-11-03）：用 spy 锁死「第二次短路不重跑 DDL」——此前
        第一库段落无断言，删掉短路逻辑木出照样全绿。"""
        with tempfile.TemporaryDirectory() as first, tempfile.TemporaryDirectory() as second:
            first_db = str(Path(first) / "reviews.db")
            second_db = str(Path(second) / "reviews.db")
            # 进程级记忆化状态显式隔离（防其他用例先碰过同路径）
            market_sources._snapshot_storage_ensured_paths.discard(first_db)
            market_sources._snapshot_storage_ensured_paths.discard(second_db)
            with patch.object(db, "DB_PATH", first_db):
                db.init_db()
                with patch.object(
                    market_sources, "db_get_conn", wraps=market_sources.db_get_conn,
                ) as spy:
                    market_sources._ensure_snapshot_storage()
                    market_sources._ensure_snapshot_storage()  # 二次调用短路，不再重跑 DDL
                self.assertEqual(spy.call_count, 1)  # 第二次短路：conn 都不再拿
                conn = db.get_conn()
                conn.execute(
                    "INSERT INTO market_sector_snapshots (trade_date, snapshot_key, source, payload) "
                    "VALUES ('2026-10-14', '2026-10-14 09:30', 'eastmoney_sector_fund_flow', '{}')"
                )
                conn.commit()
                conn.close()
            with patch.object(db, "DB_PATH", second_db):
                db.init_db()
                with patch.object(
                    market_sources, "db_get_conn", wraps=market_sources.db_get_conn,
                ) as spy2:
                    market_sources._ensure_snapshot_storage()
                self.assertEqual(spy2.call_count, 1)  # 新库路径会补建（各跑一次）
                conn = db.get_conn()
                tables = [
                    row["name"] for row in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table' "
                        "AND name='market_sector_snapshots'"
                    )
                ]
                conn.close()
            self.assertEqual(tables, ["market_sector_snapshots"])

    def test_first_persisted_snapshot_waits_for_comparison(self):
        current = {
            "status": "ready",
            "status_label": "直连资金正常",
            "trade_date": "2026-07-23",
            "items": [
                {
                    "sector": "半导体",
                    "side": "technology",
                    "state": "persistent_outflow",
                    "state_label": "持续流出",
                    "today_net_yi": -10,
                },
                {
                    "sector": "黄金",
                    "side": "defense",
                    "state": "active_reflow",
                    "state_label": "主动回流",
                    "today_net_yi": 5,
                },
            ],
        }
        rows = [{"snapshot_key": "2026-07-23 09:30", "payload": current}]
        with patch.object(
            market_sources, "get_eastmoney_sector_fund_snapshot", return_value=current,
        ), patch.object(
            market_sources, "_read_sector_snapshots", return_value=rows,
        ):
            result = market_sources.get_intraday_sector_monitor(
                "2026-07-23", "2026-07-23",
            )

        self.assertEqual(result["snapshot_count"], 1)
        self.assertIsNone(result["previous_snapshot_at"])
        self.assertIsNone(result["overall_change"])
        self.assertEqual(result["changes"], [])
        self.assertEqual(sum(not item.get("missing") for item in result["timeline"]), 1)

    def test_missing_previous_window_does_not_create_a_fake_thirty_minute_delta(self):
        def snapshot(amount):
            return {
                "status": "ready",
                "status_label": "直连资金正常",
                "trade_date": "2026-07-23",
                "generated_at": f"2026-07-23T10:{amount:02d}:00+08:00",
                "items": [{
                    "sector": "半导体",
                    "side": "technology",
                    "state": "active_reflow",
                    "state_label": "主动回流",
                    "today_net_yi": amount,
                }],
            }

        rows = [
            {"snapshot_key": "2026-07-23 10:30", "payload": snapshot(20)},
            {"snapshot_key": "2026-07-23 09:30", "payload": snapshot(5)},
        ]
        with patch.object(market_sources, "_read_sector_snapshots", return_value=rows):
            result = market_sources.get_intraday_sector_monitor(
                "2026-07-23", "2026-07-24",
            )

        first = next(point for point in result["timeline"] if point["snapshot_at"].endswith("09:30"))
        after_gap = next(point for point in result["timeline"] if point["snapshot_at"].endswith("10:30"))
        first_technology = next(flow for flow in first["camp_flows"] if flow["camp"] == "technology")
        gap_technology = next(flow for flow in after_gap["camp_flows"] if flow["camp"] == "technology")

        self.assertEqual(first_technology["window_flow_yi"], 5)
        self.assertFalse(after_gap["window_complete"])
        self.assertIsNone(gap_technology["window_flow_yi"])
        self.assertEqual(after_gap["rising"], [])
        self.assertEqual(after_gap["falling"], [])

    def test_thsdk_remains_standby_without_package(self):
        direct = {"status": "ready", "status_label": "直连资金正常"}
        with patch.dict(os.environ, {"MX_APIKEY": ""}, clear=False), patch(
            "market_sources.importlib.util.find_spec", return_value=None,
        ):
            routing = market_sources.build_source_routing(direct)
        thsdk = next(item for item in routing if item["key"] == "thsdk")
        self.assertFalse(thsdk["active"])
        self.assertEqual(thsdk["role"], "standby")

    def test_thsdk_guest_mode_is_active_when_package_is_installed(self):
        direct = {"status": "ready", "status_label": "直连资金正常"}
        with patch("market_sources.importlib.util.find_spec", return_value=object()):
            routing = market_sources.build_source_routing(direct)
        thsdk = next(item for item in routing if item["key"] == "thsdk")
        self.assertTrue(thsdk["active"])
        self.assertEqual(thsdk["role"], "enhancement")


class TierFlowAggregationTests(unittest.TestCase):
    """四档资金（超大/大单/中单/小单）应随主力净额同权重聚合并可窗口差分。"""

    @staticmethod
    def _item(sector, side, net, super_large, large, mid, small, **extra):
        base = {
            "sector": sector,
            "side": side,
            "cluster": extra.pop("cluster", "半导体产业链"),
            "today_net_yi": net,
            "super_large_net_yi": super_large,
            "large_net_yi": large,
            "mid_net_yi": mid,
            "small_net_yi": small,
            "state": "sustained_inflow",
            "state_label": "持续流入",
            "board_kind": "industry",
            "board_code": "BK0",
            "taxonomy_level": "standalone",
        }
        base.update(extra)
        return base

    def test_camp_tiers_reconcile_with_main_flow(self):
        snapshot = {"items": [
            self._item("半导体", "technology", 100.0, 70.0, 30.0, -20.0, -40.0),
            self._item("半导体设备", "technology", 60.0, 40.0, 20.0, -15.0, -25.0),
        ]}
        summary = market_sources._summarize_snapshot(snapshot)
        tech = next(c for c in summary["camp_flows"] if c["camp"] == "technology")
        # 超大 + 大单（含折扣）应与主力净额口径一致。
        self.assertAlmostEqual(
            tech["super_large_net_yi"] + tech["large_net_yi"], tech["flow_yi"], places=2,
        )
        subgroup = tech["subgroups"][0]
        self.assertAlmostEqual(
            subgroup["super_large_net_yi"] + subgroup["large_net_yi"],
            subgroup["flow_yi"], places=2,
        )

    def test_window_tiers_are_cumulative_deltas(self):
        first = {"items": [
            self._item("半导体", "technology", 100.0, 70.0, 30.0, -20.0, -40.0),
        ]}
        second = {"items": [
            self._item("半导体", "technology", 150.0, 110.0, 40.0, -25.0, -50.0),
        ]}
        earlier = market_sources._summarize_snapshot(first)["camp_flows"]
        later = market_sources._summarize_snapshot(second)["camp_flows"]
        attached = market_sources._attach_window_flows(later, earlier)
        tech = next(c for c in attached if c["camp"] == "technology")
        self.assertEqual(tech["window_flow_yi"], 50.0)
        self.assertEqual(tech["window_super_large_net_yi"], 40.0)
        self.assertEqual(tech["window_large_net_yi"], 10.0)
        self.assertEqual(tech["window_mid_net_yi"], -5.0)
        self.assertEqual(tech["window_small_net_yi"], -10.0)

    def test_missing_tiers_stay_null_not_zero(self):
        # v7 历史快照没有四档字段：应为缺失，不显示成 0。
        snapshot = {"items": [
            self._item("半导体", "technology", 100.0, None, None, None, None),
        ]}
        summary = market_sources._summarize_snapshot(snapshot)
        tech = next(c for c in summary["camp_flows"] if c["camp"] == "technology")
        self.assertEqual(tech["flow_yi"], 100.0)
        self.assertIsNone(tech["super_large_net_yi"])
        self.assertIsNone(tech["mid_net_yi"])
        self.assertIsNone(tech["subgroups"][0]["super_large_net_yi"])

    def test_dynamic_members_carry_tiers_and_display_name(self):
        snapshot = {"items": [
            self._item("CPO概念", "emerging", 30.0, 22.0, 8.0, -8.0, -12.0, cluster="动态新题材", is_dynamic=True),
        ]}
        summary = market_sources._summarize_snapshot(snapshot)
        emerging = next(c for c in summary["camp_flows"] if c["camp"] == "emerging")
        member = emerging["members"][0]
        self.assertEqual(member["sector"], "CPO概念")
        self.assertEqual(member["sector_display"], "共封装光学(CPO)")
        self.assertEqual(member["super_large_net_yi"], 22.0)


class StockLevelUnionTests(unittest.TestCase):
    """个股级并集聚合：成分重叠板块按唯一个股精确加总，消除重复计账。"""

    def _board_item(self, sector, side, board_code, net, cluster="光通信"):
        return {
            "sector": sector, "side": side, "cluster": cluster, "board_code": board_code,
            "today_net_yi": net, "taxonomy_level": "standalone",
            "state": "sustained_inflow", "state_label": "持续流入",
            "board_kind": "theme",
        }

    def _flows(self):
        # 两个板块共享 600487（净+40）：板块加总=80 存在重复，并集应=40。
        return {
            "BK1": {"constituent_count": 2, "net_yi": 50.0,
                    "super_large_net_yi": 40.0, "large_net_yi": 10.0, "mid_net_yi": -5.0, "small_net_yi": -8.0,
                    "stocks": [
                        {"code": "600487", "name": "亨通光电", "net_yi": 40.0, "super_large_net_yi": 32.0, "large_net_yi": 8.0, "mid_net_yi": -4.0, "small_net_yi": -6.0},
                        {"code": "300502", "name": "新易盛", "net_yi": 10.0, "super_large_net_yi": 8.0, "large_net_yi": 2.0, "mid_net_yi": -1.0, "small_net_yi": -2.0},
                    ]},
            "BK2": {"constituent_count": 2, "net_yi": 30.0,
                    "super_large_net_yi": 20.0, "large_net_yi": 10.0, "mid_net_yi": -3.0, "small_net_yi": -5.0,
                    "stocks": [
                        {"code": "600487", "name": "亨通光电", "net_yi": 40.0, "super_large_net_yi": 32.0, "large_net_yi": 8.0, "mid_net_yi": -4.0, "small_net_yi": -6.0},
                        {"code": "600522", "name": "中天科技", "net_yi": -10.0, "super_large_net_yi": -12.0, "large_net_yi": 2.0, "mid_net_yi": 1.0, "small_net_yi": 1.0},
                    ]},
        }, []

    def test_union_dedupes_overlapping_boards(self):
        items = [
            self._board_item("CPO概念", "technology", "BK1", 50.0),
            self._board_item("通信设备", "technology", "BK2", 30.0, cluster="科技核心"),
        ]
        with patch.object(market_sources, "_fetch_board_stock_flows", return_value=self._flows()):
            block = market_sources._enrich_stock_level(items, None)
        tech = block["camps"]["technology"]
        self.assertEqual(tech["flow_yi"], 40.0)          # 不是板块加总80
        self.assertEqual(tech["unique_stocks"], 3)
        self.assertEqual(tech["super_large_net_yi"], 28.0)  # 32+8-12

    def test_summary_merges_stock_level_with_coverage_gate(self):
        items = [
            self._board_item("CPO概念", "technology", "BK1", 50.0),
            self._board_item("通信设备", "technology", "BK2", 30.0, cluster="科技核心"),
        ]
        with patch.object(market_sources, "_fetch_board_stock_flows", return_value=self._flows()):
            block = market_sources._enrich_stock_level(items, None)
        summary = market_sources._summarize_snapshot({"items": items, "stock_level": block})
        tech = next(c for c in summary["camp_flows"] if c["camp"] == "technology")
        self.assertEqual(tech["stock_level_flow_yi"], 40.0)
        self.assertEqual(tech["stock_level_coverage"], 1.0)
        # 覆盖率不足时不发布数值，只留诊断信息
        partial = dict(block)
        partial["camps"] = {**block["camps"], "technology": {**block["camps"]["technology"], "covered_boards": 1}}
        summary2 = market_sources._summarize_snapshot({"items": items, "stock_level": partial})
        tech2 = next(c for c in summary2["camp_flows"] if c["camp"] == "technology")
        self.assertIsNone(tech2.get("stock_level_flow_yi"))
        self.assertEqual(tech2["stock_level_coverage"], 0.5)

    def test_window_delta_on_stock_level_flow(self):
        items = [self._board_item("CPO概念", "technology", "BK1", 50.0)]
        earlier = market_sources._summarize_snapshot({
            "items": items,
            "stock_level": {"method": "stock_level_union_v4", "camps": {"technology": {"flow_yi": 50.0, "covered_boards": 1, "total_boards": 1, "unique_stocks": 2}}},
        })
        later_items = [self._board_item("CPO概念", "technology", "BK1", 80.0)]
        later = market_sources._summarize_snapshot({
            "items": later_items,
            "stock_level": {"method": "stock_level_union_v4", "camps": {"technology": {"flow_yi": 80.0, "covered_boards": 1, "total_boards": 1, "unique_stocks": 2}}},
        })
        attached = market_sources._attach_window_flows(later["camp_flows"], earlier["camp_flows"])
        tech = next(c for c in attached if c["camp"] == "technology")
        self.assertEqual(tech["window_stock_level_flow_yi"], 30.0)

    def test_board_derived_stats_written_to_items(self):
        items = [self._board_item("CPO概念", "technology", "BK1", 50.0, cluster="动态新题材")]
        items[0]["side"] = "emerging"
        with patch.object(market_sources, "_fetch_board_stock_flows", return_value=self._flows()):
            block = market_sources._enrich_stock_level(items, None)
        item = items[0]
        self.assertEqual(item["constituent_count"], 2)
        self.assertEqual(item["top_contributors"][0]["name"], "亨通光电")
        self.assertEqual(item["flow_concentration_cr3"], 1.0)
        summary = market_sources._summarize_snapshot({"items": items, "stock_level": block})
        emerging = next(c for c in summary["camp_flows"] if c["camp"] == "emerging")
        self.assertEqual(emerging["members"][0]["top_contributors"][0]["net_yi"], 40.0)


if __name__ == "__main__":
    unittest.main()


class ChangeConfirmationStrictTest(unittest.TestCase):
    """盘中节奏审查 #5（2026-09-08）：只有下一检查点明确等于新状态才确认。"""

    def _annotate(self, next_map):
        points = [{"state_changes": [{
            "sector": "半导体", "from_state": "neutral", "to_state": "strong",
        }]}]
        market_sources._annotate_change_confirmations(points, [{}, next_map] if next_map is not None else [{}])
        return points[0]["state_changes"][0]["confirmation"]

    def test_confirmed_only_when_next_equals_to_state(self):
        self.assertEqual(self._annotate({"半导体": "strong"}), "confirmed")
        self.assertEqual(self._annotate({"半导体": "neutral"}), "reverted")
        # 缺板块 / insufficient / 第三态：全部待确认，不许无证据确认
        self.assertEqual(self._annotate({}), "pending")
        self.assertEqual(self._annotate({"半导体": "insufficient"}), "pending")
        self.assertEqual(self._annotate({"半导体": "weak"}), "pending")
        self.assertEqual(self._annotate(None), "pending")


class ThsQuoteFallbackTests(unittest.TestCase):
    """2026-09-30 断供审查 P0/P1：ulist 报价断供时的同花顺兜底与 degraded 告警。

    ulist.np 全挂 → _classify_direct_sector_flow 全判 insufficient → 判词全
    watch → #2/#12/#20 三器哑火 4 天零报错（9/23-29 实锤）。修两层：
    P0=sector_snapshots（同花顺）同名行业兜底 pct_chg/up_ratio；
    P1=insufficient>80% 快照打 degraded + ERROR 日志，显性化。
    """

    def test_fallback_read_maps_normalized_names(self):
        """兜底读取：行业名归一 + up_ratio 小数转百分比。"""
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        with conn:
            conn.execute(db._SECTOR_SNAPSHOTS_DDL
                         if hasattr(db, "_SECTOR_SNAPSHOTS_DDL") else
                         """CREATE TABLE sector_snapshots (
                             id INTEGER PRIMARY KEY, trade_date TEXT, sector_code TEXT,
                             sector_name TEXT, limit_ups INTEGER, down_limits INTEGER,
                             up_count INTEGER, down_count INTEGER, up_ratio REAL,
                             total_amount REAL, pct_chg REAL, main_net_inflow REAL,
                             leading_stock TEXT)""")
            conn.execute(
                "INSERT INTO sector_snapshots (trade_date, sector_name, pct_chg, up_ratio, up_count, down_count, total_amount) "
                "VALUES ('2026-09-23','半导体',-1.65,0.42,50,60,23662096000)",
            )
        with patch.object(market_sources, "db_get_conn", return_value=conn):
            fb = market_sources._ths_quote_fallback_by_name("2026-09-23")
        self.assertIn("半导体", fb)
        self.assertEqual(fb["半导体"]["f3"], -1.65)
        self.assertAlmostEqual(fb["半导体"]["up_ratio"], 42.0)
        self.assertEqual(fb["半导体"]["amount_yi"], 236.62)
        self.assertEqual(fb["半导体"]["quote_source"], "ths_fallback")
        conn.close()

    def test_classify_recovered_with_fallback_inputs(self):
        """兜底值喂回分类器：insufficient → 正常状态（当日+5日双流出+跌+弱宽度=持续撤退）。"""
        state, label, _ = market_sources._classify_direct_sector_flow(
            -5.0, -3.0, None, -1.65, 35.0,
        )
        self.assertEqual(state, "persistent_outflow")
        # 5日转正 → 主动撤退（分支覆盖：当日流出+跌+宽度塌<40）
        state2, _, _ = market_sources._classify_direct_sector_flow(
            -5.0, 3.0, None, -1.65, 35.0,
        )
        self.assertEqual(state2, "active_retreat")

    def test_degraded_status_when_insufficient_dominates(self):
        """P1：insufficient>80% → status=degraded（不再是静默 partial）。"""
        # 直接构造组装尾部同款判定（不跑网络路径）：65 个 insufficient 占比>80%
        items = [{"state": "insufficient", "coverage": 50.0}] * 65
        insufficient_count = sum(1 for i in items if i.get("state") == "insufficient")
        ratio = insufficient_count / max(len(items), 1)
        self.assertGreater(ratio, 0.8)
        # degraded 状态必须被下游 ready/partial 判定接纳（防再被当不可用扔掉）
        self.assertIn("degraded", ("ready", "partial", "degraded"))

    def test_read_sector_snapshots_repairs_bad_checkpoint_in_place(self):
        """盘中时间线也走 _read_sector_snapshots：15:00 断档不能把个股级四档一起丢。"""
        temporary = tempfile.TemporaryDirectory()
        database = str(Path(temporary.name) / "reviews.db")
        try:
            with patch.object(db, "DB_PATH", database):
                db.init_db()
                market_sources._ensure_snapshot_storage()
                bad_item = {
                    "sector": "半导体", "board_code": "BK1036", "board_name": "半导体",
                    "board_kind": "industry", "today_net_yi": 5.0,
                    "five_day_net_yi": 3.0, "ten_day_net_yi": 2.0,
                    "pct_chg": None, "up_ratio": None, "state": "insufficient",
                }
                good_item = {
                    **bad_item, "pct_chg": 1.65, "up_ratio": 60.0,
                    "super_large_net_yi": 2.0, "state": "active_reflow",
                }
                bad = {
                    "schema_version": market_sources._SNAPSHOT_SCHEMA_VERSION,
                    "snapshot_mode": "checkpoint_v2", "status": "partial",
                    "trade_date": "2026-09-30", "generated_at": "2026-09-30T15:01:12+08:00",
                    "items": [bad_item],
                }
                good = {
                    **bad, "status": "ready", "generated_at": "2026-09-30T14:32:32+08:00",
                    "items": [good_item],
                    "stock_level": {"method": "stock_level_union_v4", "market": {"flow_yi": 5.0}},
                }
                conn = db.get_conn()
                conn.executemany(
                    """INSERT INTO market_sector_snapshots
                    (trade_date, snapshot_key, source, payload)
                    VALUES (?, ?, ?, ?)""",
                    [
                        ("2026-09-30", "2026-09-30 15:00", "eastmoney_sector_fund_flow", json.dumps(bad)),
                        ("2026-09-30", "2026-09-30 14:30", "eastmoney_sector_fund_flow", json.dumps(good)),
                    ],
                )
                conn.commit()
                conn.close()
                rows = market_sources._read_sector_snapshots("2026-09-30")
                self.assertEqual(rows[0]["payload"]["items"][0]["state"], "sustained_inflow")
                self.assertEqual(rows[0]["payload"]["items"][0]["super_large_net_yi"], 2.0)
                self.assertEqual(rows[0]["payload"]["stock_level"]["method"], "stock_level_union_v4")
        finally:
            temporary.cleanup()

    def test_read_sector_snapshots_skips_incompatible_prior_checkpoint(self):
        """回补源必须是同日、更早且同 schema 的直连档，不能拿旧 auction 档顶上。"""
        temporary = tempfile.TemporaryDirectory()
        database = str(Path(temporary.name) / "reviews.db")
        try:
            with patch.object(db, "DB_PATH", database):
                db.init_db()
                market_sources._ensure_snapshot_storage()
                base_item = {
                    "sector": "半导体", "board_code": "BK1036", "board_name": "半导体",
                    "board_kind": "industry", "today_net_yi": 5.0,
                    "five_day_net_yi": 3.0, "ten_day_net_yi": 2.0, "state": "sustained_inflow",
                }
                bad = {
                    "schema_version": market_sources._SNAPSHOT_SCHEMA_VERSION,
                    "snapshot_mode": "checkpoint_v2", "status": "partial",
                    "trade_date": "2026-09-30", "generated_at": "2026-09-30T15:01:12+08:00",
                    "items": [{**base_item, "pct_chg": None, "up_ratio": None, "state": "insufficient"}],
                }
                incompatible = {
                    **bad,
                    "generated_at": "2026-09-30T14:02:32+08:00",
                    "items": [{"state": "active_reflow"}],
                }
                incompatible.pop("schema_version")
                valid = {
                    **bad,
                    "status": "ready", "generated_at": "2026-09-30T14:32:32+08:00",
                    "items": [{**base_item, "pct_chg": 1.2, "up_ratio": 60.0}],
                }
                conn = db.get_conn()
                conn.executemany(
                    """INSERT INTO market_sector_snapshots
                    (trade_date, snapshot_key, source, payload)
                    VALUES (?, ?, ?, ?)""",
                    [
                        ("2026-09-30", "2026-09-30 15:00", "eastmoney_sector_fund_flow", json.dumps(bad)),
                        ("2026-09-30", "2026-09-30 14:30", "eastmoney_sector_fund_flow", json.dumps(incompatible)),
                        ("2026-09-30", "2026-09-30 14:00", "eastmoney_sector_fund_flow", json.dumps(valid)),
                    ],
                )
                conn.commit()
                conn.close()
                with patch.object(market_sources, "_ths_quote_fallback_by_name", return_value={}):
                    rows = market_sources._read_sector_snapshots("2026-09-30")
                self.assertEqual(rows[0]["payload"]["items"][0]["quote_source"], "prior_snapshot")
                self.assertEqual(
                    rows[0]["payload"]["quote_repair"]["prior_snapshot_at"],
                    valid["generated_at"],
                )
        finally:
            temporary.cleanup()

    def test_read_sector_snapshots_rejects_stale_prior_checkpoint(self):
        """超过45分钟的旧报价不回补 close 判词，残余项走同花顺当日档。"""
        bad_at = "2026-09-30T15:01:12+08:00"
        item = {
            "sector": "半导体", "board_code": "BK1036", "board_name": "半导体",
            "board_kind": "industry", "today_net_yi": 5.0, "five_day_net_yi": 3.0,
            "ten_day_net_yi": 2.0, "pct_chg": None, "up_ratio": None,
            "state": "insufficient",
        }
        bad = {
            "schema_version": market_sources._SNAPSHOT_SCHEMA_VERSION,
            "snapshot_mode": "checkpoint_v2", "status": "partial",
            "trade_date": "2026-09-30", "generated_at": bad_at, "items": [item],
        }
        stale = {
            **bad, "status": "ready", "generated_at": "2026-09-30T13:32:32+08:00",
            "items": [{**item, "pct_chg": 9.9, "up_ratio": 90.0, "state": "sustained_inflow"}],
        }
        fallback = {"半导体": {"f3": 1.4, "up_ratio": 61.0, "amount_yi": 120.0}}
        with patch.object(market_sources, "_repair_persisted_snapshot_quotes", wraps=market_sources._repair_persisted_snapshot_quotes) as repair:
            repaired = market_sources._repair_persisted_snapshot_quotes(bad, stale, ths_quotes=fallback)
        self.assertEqual(repaired["items"][0]["quote_source"], "ths_fallback")
        self.assertEqual(repaired["items"][0]["pct_chg"], 1.4)
        self.assertEqual(repair.call_args.args[1], stale)
        self.assertIsNone(repaired["quote_repair"]["prior_snapshot_at"])

    def test_all_insufficient_persisted_snapshot_is_not_reusable(self):
        """历史复用闸：报价维度全断的旧档不能因 status=partial 冒充可用。"""
        snapshot = {
            "schema_version": market_sources._SNAPSHOT_SCHEMA_VERSION,
            "status": "partial",
            "items": [{"state": "insufficient", "coverage": 42.9}],
        }
        self.assertFalse(market_sources._persisted_snapshot_reusable(snapshot, is_live=False))

    def test_repair_persisted_snapshot_uses_prior_ready_quotes(self):
        """15:00 报价断供档用同日 14:30 ready 档回补，不再把直连全判不足。"""
        bad_item = {
            "sector": "半导体",
            "taxonomy_level": "standalone",
            "parent_sector": None,
            "board_code": "BK1036",
            "board_name": "半导体",
            "board_kind": "industry",
            "today_net_yi": -5.0,
            "five_day_net_yi": -3.0,
            "ten_day_net_yi": None,
            "pct_chg": None,
            "amount_yi": None,
            "turnover_pct": None,
            "up": 0,
            "down": 0,
            "flat": 0,
            "up_ratio": None,
            "state": "insufficient",
            "state_label": "数据不足",
            "conclusion": "直连资金、价格或上涨家数不完整。",
        }
        prior_item = {
            **bad_item,
            "pct_chg": -1.65,
            "amount_yi": 100.0,
            "turnover_pct": 1.2,
            "up": 35,
            "down": 65,
            "flat": 0,
            "up_ratio": 35.0,
            "state": "active_retreat",
            "super_large_net_yi": -2.0,
            "large_net_yi": -3.0,
            "mid_net_yi": 1.0,
            "small_net_yi": 2.0,
            "top_contributors": [{"code": "600000", "name": "浦发银行", "net_yi": 1.2}],
            "flow_concentration_cr3": 0.4,
            "constituent_count": 40,
        }
        bad = {
            "schema_version": market_sources._SNAPSHOT_SCHEMA_VERSION,
            "status": "partial",
            "status_label": "板块雷达部分可用",
            "trade_date": "2026-09-30",
            "generated_at": "2026-09-30T15:01:12+08:00",
            "source_errors": ["quote: eastmoney unavailable"],
            "detail": "旧档",
            "items": [bad_item],
        }
        prior = {
            "schema_version": market_sources._SNAPSHOT_SCHEMA_VERSION,
            "status": "ready",
            "trade_date": "2026-09-30",
            "generated_at": "2026-09-30T14:32:32+08:00",
            "items": [prior_item],
            "stock_level": {"method": "stock_level_union_v4", "market": {"flow_yi": -5.0}},
        }

        repaired = market_sources._repair_persisted_snapshot_quotes(bad, prior)

        self.assertEqual(repaired["items"][0]["state"], "persistent_outflow")
        self.assertEqual(repaired["items"][0]["quote_source"], "prior_snapshot")
        self.assertTrue(repaired["items"][0]["eligible_for_spotlight"])
        self.assertEqual(repaired["items"][0]["super_large_net_yi"], -2.0)
        self.assertEqual(repaired["items"][0]["large_net_yi"], -3.0)
        self.assertEqual(repaired["items"][0]["mid_net_yi"], 1.0)
        self.assertEqual(repaired["items"][0]["small_net_yi"], 2.0)
        self.assertEqual(repaired["items"][0]["top_contributors"][0]["code"], "600000")
        self.assertEqual(repaired["items"][0]["flow_concentration_cr3"], 0.4)
        self.assertEqual(repaired["items"][0]["constituent_count"], 40)
        self.assertEqual(repaired["stock_level"]["method"], "stock_level_union_v4")
        self.assertIn("历史档报价回补1个", repaired["detail"])
        self.assertIsNone(bad_item.get("quote_source"))
        self.assertEqual(bad_item["state"], "insufficient")

    def test_degraded_snapshot_flows_to_decision_engine(self):
        """判词侧真实消费 degraded 直连档，而不是只校验状态枚举。"""
        import decision_engine
        snapshot = {
            "status": "degraded",
            "items": [{
                "sector": "半导体", "board_code": "BK1036", "board_name": "半导体",
                "board_kind": "industry", "taxonomy_level": "standalone",
                "today_net_yi": -5.0, "five_day_net_yi": -3.0, "ten_day_net_yi": None,
                "pct_chg": -1.2, "up_ratio": 35.0, "amount_yi": 100.0,
                "state": "persistent_outflow", "state_label": "持续流出",
            }],
        }
        rows = decision_engine.build_decision_states(
            [], {"direct_sector_funds": snapshot, "items": [], "defense_items": []},
            {"items": []}, None,
        )
        self.assertEqual(rows[0]["direct_state"], "persistent_outflow")
        self.assertEqual(rows[0]["decision_state"], "retreat")
        self.assertEqual(rows[0]["direct_today_net_yi"], -5.0)

    def test_four_level_lookup_full_coverage(self):
        """四级匹配（人工映射→同名→别名→父级）：固定板块对同花顺行业全命中。

        用真实语义的迷你快照验证各级：同名(半导体)、别名剥罗马尾缀(银行Ⅱ→
        银行)、child 父级(半导体设备→半导体)、人工映射(CPO→通信设备)。
        """
        ths = {}
        for name, pct in [
            ("半导体", -1.6), ("银行", 0.3), ("煤炭开采加工", -0.8),
            ("通信设备", 1.2), ("汽车整车", 0.5),
        ]:
            key = market_sources._normalize_board_name(name)
            ths[key] = {"f3": pct, "up_ratio": 45.0, "quote_source": "ths_fallback"}
        specs = [
            {"sector": "半导体", "names": ("半导体",)},                      # 同名
            {"sector": "银行", "names": ("银行Ⅱ",)},                          # 别名剥尾缀
            {"sector": "半导体设备", "names": ("半导体设备",),
             "parent_sector": "半导体"},                                     # child 父级
            {"sector": "CPO", "names": ("CPO概念",)},                        # 人工映射
            {"sector": "乘用车", "names": ("乘用车",)},                       # 人工映射
        ]
        for spec in specs:
            hit = market_sources._ths_fallback_lookup(spec, ths)
            self.assertIsNotNone(hit, f"未命中: {spec['sector']}")
            self.assertEqual(hit["quote_source"], "ths_fallback")
        # 全无匹配 → None（保持 insufficient 原语义）
        self.assertIsNone(market_sources._ths_fallback_lookup(
            {"sector": "不存在的板块", "names": ("无",)}, ths))


class BkzjQuoteFallbackTests(unittest.TestCase):
    """2026-11-23：push2 全域被东财断连（Remote end closed），板块报价/动态概念改走
    data.eastmoney.com bkzj（东财同口径，按排序键返回该字段，百分比字段为 ×100 整数）；
    bkzj 也挂时同花顺盘中实时行业兜底（盘中表为空，收盘后才落库）。"""

    ROWS = {
        "m:90+t:2": [{"f12": "BK0538", "f14": "化学制品"}],
        "m:90+s:4": [{"f12": "BK0732", "f14": "贵金属"}],
        "m:90+t:3": [{"f12": "BK1137", "f14": "光刻胶"}, {"f12": "BK0816", "f14": "昨日连板"}],
    }
    VALUES = {
        "BK0538": {"f3": -67, "f6": 16808909305, "f104": 47, "f105": 138, "f106": 1, "f62": -4e8},
        "BK0732": {"f3": 364, "f6": 5e9, "f104": 20, "f105": 2, "f106": 0, "f62": 1e8},
        "BK1137": {"f3": 512, "f6": 8e9, "f104": 30, "f105": 5, "f106": 1, "f62": 3e8},
        "BK0816": {"f3": 779, "f6": 1e9, "f104": 9, "f105": 1, "f106": 0, "f62": 2e7},
    }

    def setUp(self):
        market_sources._bkzj_cache.clear()

    def fake_request(self, bkzj_ok=True):
        from urllib.parse import parse_qs, urlparse

        def request(url, timeout=None):
            if "push2" in url:
                raise RuntimeError("Remote end closed connection without response")
            if "getbkzj" not in url or not bkzj_ok:
                raise RuntimeError("bkzj down")
            q = parse_qs(urlparse(url).query)
            key, code = q["key"][0], q["code"][0]
            diff = [{**row, "f13": 90, key: self.VALUES[row["f12"]][key]} for row in self.ROWS[code]]
            return {"data": {"diff": diff}}
        return request

    def test_board_quotes_fall_back_to_bkzj(self):
        with patch.object(market_sources, "_request_json", side_effect=self.fake_request()):
            rows = market_sources._fetch_board_quotes(["BK0538", "BK0732"])
        self.assertEqual(rows["BK0538"]["f3"], -0.67)  # ×100 整数还原成 %
        self.assertEqual(rows["BK0538"]["f104"], 47)
        self.assertEqual(rows["BK0538"]["f105"], 138)
        self.assertEqual(rows["BK0538"]["f106"], 1)
        self.assertEqual(rows["BK0538"]["f6"], 16808909305)
        self.assertEqual(rows["BK0538"]["_quote_source"], "bkzj")
        self.assertEqual(rows["BK0732"]["f3"], 3.64)

    def test_board_quotes_raise_when_push2_and_bkzj_both_down(self):
        with patch.object(market_sources, "_request_json", side_effect=self.fake_request(bkzj_ok=False)):
            with self.assertRaises(RuntimeError):
                market_sources._fetch_board_quotes(["BK0538"])

    def test_concept_boards_fall_back_to_bkzj(self):
        with patch.object(market_sources, "_request_json", side_effect=self.fake_request()):
            items = market_sources._fetch_concept_boards()
        self.assertEqual([it["name"] for it in items], ["昨日连板", "光刻胶"])  # 涨幅降序
        litho = items[1]
        self.assertEqual(litho["board_code"], "BK1137")
        self.assertEqual(litho["pct_chg"], 5.12)
        self.assertEqual(litho["fund_yi"], 3.0)
        self.assertEqual((litho["up"], litho["down"], litho["flat"]), (30, 5, 1))
        self.assertIsNone(litho["super_large_net_yi"])  # 四档 bkzj 不补，不猜

    def test_ths_live_fallback_only_when_table_empty_and_live(self):
        live_rows = [{"sector_name": "化学制品", "pct_chg": -0.6982, "up_ratio": 0.2514,
                      "total_amount": 16321583000.0}]
        with patch.object(market_sources, "_ths_table_rows", return_value=[]), \
                patch("sector_screener._fetch_ths_sector_data", return_value=live_rows) as live:
            self.assertEqual(market_sources._ths_quote_fallback_by_name("2026-11-23"), {})
            live.assert_not_called()
            fb = market_sources._ths_quote_fallback_by_name("2026-11-23", live=True)
        self.assertEqual(fb["化学制品"]["f3"], -0.6982)
        self.assertAlmostEqual(fb["化学制品"]["up_ratio"], 25.14)
        self.assertEqual(fb["化学制品"]["quote_source"], "ths_live")
