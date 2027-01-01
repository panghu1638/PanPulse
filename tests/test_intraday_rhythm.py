
# PEP 604 注解惰性化（系统 python3.9 定义期求值兼容，CI 3.12 零影响）2026-10-17
from __future__ import annotations

import os
import sys
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Event
from unittest import mock
import asyncio

sys.path.insert(0, os.path.dirname(__file__))

import intraday_alerts
import fund_momentum
import market_sources


TZ = timezone(timedelta(hours=8))
_THS_MIN_FILL = market_sources._THS_TIER_MIN_ROWS  # ths 行门槛填充基数


class IntradayCaptureWindowTest(unittest.TestCase):
    def test_checkpoint_still_due_during_catchup_window(self):
        now = datetime(2026, 8, 13, 10, 5, tzinfo=TZ)

        self.assertEqual(
            market_sources._intraday_capture_due(now),
            "2026-08-13 10:00",   # V2 网格：10:05 的 catchup 最近档=09:55
        )

    def test_opening_five_minute_checkpoint_is_due_during_catchup(self):
        now = datetime(2026, 8, 13, 9, 37, tzinfo=TZ)

        self.assertEqual(
            market_sources._intraday_capture_due(now),
            "2026-08-13 09:30",  # 开盘首档（570），catchup 420s<600s
        )

    def test_captured_opening_checkpoint_is_not_redue(self):
        now = datetime(2026, 8, 13, 9, 37, tzinfo=TZ)

        self.assertIsNone(
            market_sources._intraday_capture_due(
                now, captured={"2026-08-13 09:30", "2026-08-13 09:35"},
            ),
        )

    def test_checkpoint_trading_minutes(self):
        self.assertEqual(
            market_sources._checkpoint_trading_minutes("2026-08-13 09:30"),
            0,   # 开盘即采（2026-10-13 用户拍板）
        )
        self.assertEqual(
            market_sources._checkpoint_trading_minutes("2026-08-13 09:35"),
            5,
        )
        # V2 网格：09:45 → 10 分钟（09:35→09:45）；V1 兼容 10:00→25
        self.assertEqual(
            market_sources._checkpoint_trading_minutes("2026-08-13 09:40"),
            10,
        )

    def test_checkpoint_no_longer_due_after_catchup_window(self):
        # V2 10 分钟制 catchup=600s=一档距，交易时段内连续覆盖；
        # 午休 12:00 是天然无档窗口（早盘末档 690 已超窗、午后首档 810 未到）
        now = datetime(2026, 8, 13, 12, 0, tzinfo=TZ)

        self.assertIsNone(market_sources._intraday_capture_due(now))

    def test_afternoon_open_checkpoint_is_due(self):
        # 13:05 → 780(13:00) 在 catchup 窗内 → due（2026-10-14 午后 13:00 开盘修正）
        now = datetime(2026, 8, 13, 13, 5, tzinfo=TZ)

        self.assertEqual(
            market_sources._intraday_capture_due(now),
            "2026-08-13 13:00",
        )

    def test_afternoon_resume_checkpoint_is_due_during_catchup(self):
        now = datetime(2026, 8, 13, 13, 35, tzinfo=TZ)

        self.assertEqual(
            market_sources._intraday_capture_due(now),
            "2026-08-13 13:30",
        )

    def test_expected_bucket_stays_pending_during_catchup(self):
        now = datetime(2026, 8, 13, 10, 5, tzinfo=TZ)
        buckets = market_sources._expected_intraday_buckets(
            "2026-08-13",
            now=now,
            mode="checkpoints",
        )

        self.assertIn(("2026-08-13 10:00", "pending"), buckets)

    def test_expected_bucket_becomes_gap_after_catchup(self):
        # 10:26 时刻：V2 档 10:15 已过 catchup → gap；最后档 10:25 仍 pending
        now = datetime(2026, 8, 13, 10, 26, tzinfo=TZ)
        buckets = market_sources._expected_intraday_buckets(
            "2026-08-13",
            now=now,
            mode="checkpoints",
        )

        self.assertIn(("2026-08-13 10:10", "gap"), buckets)
        self.assertIn(("2026-08-13 10:20", "pending"), buckets)


class LateCaptureFlagTest(unittest.TestCase):
    def test_capture_after_grace_is_backfilled(self):
        captured_at = "2026-08-13T10:02:30.123456+08:00"

        self.assertTrue(
            market_sources._is_late_capture(captured_at, "2026-08-13 10:00"),
        )

    def test_prompt_capture_is_not_backfilled(self):
        captured_at = "2026-08-13T10:00:20.123456+08:00"

        self.assertFalse(
            market_sources._is_late_capture(captured_at, "2026-08-13 10:00"),
        )


class RhythmSummaryTest(unittest.TestCase):
    @staticmethod
    def _point(hm, state, label, leaders=None, laggards=None, missing=False):
        return {
            "snapshot_at": f"2026-08-17 {hm}",
            "missing": missing,
            "market_state": state,
            "market_state_label": label,
            "leader_camps": leaders or [],
            "laggard_camps": laggards or [],
        }

    def test_rotation_and_divergence_vocabulary_merge_into_one_run(self):
        # 同一行情：11:00 是轮动词汇、11:30/13:30 是分歧词汇，但领涨/承压
        # 集合一致 → 必须合并成一段，不得全文复述两遍。
        points = [
            self._point("11:00", "technology_rotation", "防守退潮 · 科技回流",
                        ["科技", "动态新方向"], ["防守", "金融"]),
            self._point("11:30", "structured_divergence", "科技、动态新方向 领涨 · 防守、金融 承压",
                        ["科技", "动态新方向"], ["防守", "金融"]),
            self._point("13:30", "structured_divergence", "科技、动态新方向 领涨 · 防守、金融 承压",
                        ["动态新方向", "科技"], ["金融", "防守"]),
        ]

        self.assertEqual(
            market_sources._build_intraday_rhythm_summary(points),
            "11:00 防守退潮 · 科技回流；（11:00起连续3个时点格局未变）",
        )

    def test_set_change_reports_diff_phrase_not_full_restatement(self):
        points = [
            self._point("11:30", "structured_divergence", "科技、动态新方向、周期 领涨 · 防守、金融、军工 承压",
                        ["科技", "动态新方向", "周期"], ["防守", "金融", "军工"]),
            self._point("14:00", "structured_divergence", "科技、动态新方向、军工 领涨 · 防守、金融 承压",
                        ["科技", "动态新方向", "军工"], ["防守", "金融"]),
        ]

        self.assertEqual(
            market_sources._build_intraday_rhythm_summary(points),
            "11:30 科技、动态新方向、周期 领涨 · 防守、金融、军工 承压；"
            "14:00 军工由承压转入领涨；周期退出领涨",
        )

    def test_disjoint_leader_change_reports_full_label(self):
        points = [
            self._point("10:00", "structured_divergence", "科技、周期 领涨 · 防守 承压",
                        ["科技", "周期"], ["防守"]),
            self._point("10:30", "structured_divergence", "医药、消费 领涨 · 科技 承压",
                        ["医药", "消费"], ["科技"]),
        ]

        self.assertEqual(
            market_sources._build_intraday_rhythm_summary(points),
            "10:00 科技、周期 领涨 · 防守 承压；10:30 转为 医药、消费 领涨 · 科技 承压",
        )

    def test_kind_change_reports_label_with_turn(self):
        points = [
            self._point("09:35", "structured_divergence", "科技 领涨 · 防守 承压",
                        ["科技"], ["防守"]),
            self._point("10:00", "broad_advance", "多板块共振走强"),
        ]

        self.assertEqual(
            market_sources._build_intraday_rhythm_summary(points),
            "09:35 科技 领涨 · 防守 承压；10:00 转为 多板块共振走强",
        )

    def test_trailing_stable_run_appends_stability_note(self):
        points = [
            self._point("11:30", "structured_divergence", "科技 领涨 · 防守 承压",
                        ["科技"], ["防守"]),
            self._point("13:30", "structured_divergence", "科技 领涨 · 防守 承压",
                        ["科技"], ["防守"]),
            self._point("14:00", "structured_divergence", "科技 领涨 · 防守 承压",
                        ["科技"], ["防守"]),
        ]

        self.assertEqual(
            market_sources._build_intraday_rhythm_summary(points),
            "11:30 科技 领涨 · 防守 承压；（11:30起连续3个时点格局未变）",
        )

    def test_legacy_points_without_sets_fall_back_to_text_identity(self):
        # 旧数据没有 leader/laggard 集合：按判词文本识别，文本相同合并、
        # 不同则报"转为"，不崩不误并。
        points = [
            self._point("10:00", "structured_divergence", "科技 领涨 · 防守 承压"),
            self._point("10:30", "structured_divergence", "科技 领涨 · 防守 承压"),
            self._point("11:00", "structured_divergence", "医药 领涨 · 科技 承压"),
        ]

        self.assertEqual(
            market_sources._build_intraday_rhythm_summary(points),
            "10:00 科技 领涨 · 防守 承压；11:00 转为 医药 领涨 · 科技 承压",
        )

    def test_ignores_missing_points(self):
        points = [
            self._point("09:30", "mixed", "未采集", missing=True),
            self._point("10:00", "structured_divergence", "科技 领涨",
                        ["科技"], []),
        ]

        self.assertEqual(
            market_sources._build_intraday_rhythm_summary(points),
            "10:00 科技 领涨",
        )

    def test_empty_timeline_returns_empty_summary(self):
        self.assertEqual(
            market_sources._build_intraday_rhythm_summary([]),
            "",
        )


class IntradayVerdictTest(unittest.TestCase):
    @staticmethod
    def _point(hm, leaders, window_flow_by_label=None):
        return {
            "snapshot_at": f"2026-08-17 {hm}",
            "leader_camps": leaders,
            "camp_flows": [
                {"camp_label": label, "window_flow_yi": value}
                for label, value in (window_flow_by_label or {}).items()
            ],
        }

    def test_divergence_gets_dominant_verdict_with_streak(self):
        summary = {
            "market_state": "structured_divergence",
            "market_state_label": "科技、动态新方向、军工 领涨 · 防守、金融 承压",
            "leader_camps": ["科技", "动态新方向", "军工"],
            "laggard_camps": ["防守", "金融"],
        }
        points = [
            self._point("11:00", ["科技", "周期"]),
            self._point("11:30", ["科技", "动态新方向"]),
            self._point("14:00", ["科技", "动态新方向", "军工"]),
        ]

        label, conclusion, streak = market_sources._build_intraday_verdict(summary, points)

        self.assertEqual(label, "科技主导 · 结构分化（连续3时点）")
        self.assertEqual(streak, 3)
        self.assertEqual(
            conclusion,
            "资金主线：科技、动态新方向、军工（连续3个时点居前）；承压端：防守、金融。",
        )

    def test_streak_stops_when_dominant_drops_out(self):
        summary = {
            "market_state": "structured_divergence",
            "market_state_label": "科技 领涨",
            "leader_camps": ["科技"],
            "laggard_camps": ["防守"],
        }
        points = [
            self._point("09:35", ["科技"]),
            self._point("10:00", ["周期", "科技"]),
            self._point("10:30", ["周期", "动态新方向"]),
            self._point("11:00", ["科技"]),
        ]

        _, _, streak = market_sources._build_intraday_verdict(summary, points)

        self.assertEqual(streak, 1)

    def test_direction_note_compares_latest_two_windows(self):
        summary = {
            "market_state": "structured_divergence",
            "market_state_label": "科技 领涨",
            "leader_camps": ["科技"],
            "laggard_camps": [],
        }
        points = [
            self._point("11:00", ["科技"], {"科技": 12.5}),
            self._point("11:30", ["科技"], {"科技": 8.0}),
        ]

        label, conclusion, streak = market_sources._build_intraday_verdict(summary, points)

        self.assertEqual(streak, 2)
        self.assertIn("最近一段资金有所衰减", conclusion)

        points_accel = [
            self._point("11:00", ["科技"], {"科技": 5.0}),
            self._point("11:30", ["科技"], {"科技": 9.0}),
        ]
        _, conclusion_accel, _ = market_sources._build_intraday_verdict(summary, points_accel)
        self.assertIn("最近一段资金仍在加速", conclusion_accel)

    def test_rotation_state_keeps_crisp_label_and_uses_rotation_winner(self):
        summary = {
            "market_state": "technology_rotation",
            "market_state_label": "防守退潮 · 科技回流",
            "leader_camps": ["周期", "科技"],
            "laggard_camps": ["防守"],
        }
        # 轮动赢家是科技（即便周期资金排第一）；streak 按科技在领涨集合计。
        points = [
            self._point("10:30", ["周期", "科技"]),
            self._point("11:00", ["科技", "周期"]),
        ]

        label, conclusion, streak = market_sources._build_intraday_verdict(summary, points)

        self.assertEqual(label, "防守退潮 · 科技回流")
        self.assertEqual(streak, 2)
        self.assertIn("资金主线：周期、科技（连续2个时点居前）", conclusion)

    def test_no_points_gives_plain_conclusion(self):
        summary = {
            "market_state": "structured_divergence",
            "market_state_label": "科技 领涨",
            "leader_camps": ["科技"],
            "laggard_camps": ["防守"],
        }

        label, conclusion, streak = market_sources._build_intraday_verdict(summary, [])

        self.assertEqual(label, "科技主导 · 结构分化")
        self.assertEqual(streak, 0)
        self.assertEqual(conclusion, "资金主线：科技；承压端：防守。")


class MarketTierTotalsTest(unittest.TestCase):
    def _market_block(self, tiers: dict, covered: int = 10, total: int = 10) -> dict:
        block = {
            "covered_boards": covered,
            "total_boards": total,
            "unique_stocks": 4200,
        }
        block.update(tiers)
        return {"market": block}

    def test_market_union_passes_through(self):
        totals = market_sources._market_tier_totals(
            self._market_block({
                "super_large_net_yi": 435.79, "large_net_yi": 46.81,
                "mid_net_yi": -305.24, "small_net_yi": -173.43,
            })
        )

        self.assertEqual(totals, {
            "super_large_net_yi": 435.79, "large_net_yi": 46.81,
            "mid_net_yi": -305.24, "small_net_yi": -173.43,
        })

    def test_low_coverage_returns_none(self):
        totals = market_sources._market_tier_totals(
            self._market_block({
                "super_large_net_yi": 400.0, "large_net_yi": 50.0,
                "mid_net_yi": -300.0, "small_net_yi": -150.0,
            }, covered=70, total=100)
        )

        self.assertIsNone(totals)

    def test_missing_market_block_returns_none(self):
        self.assertIsNone(market_sources._market_tier_totals({"stock_level": {"camps": {}}}))
        self.assertIsNone(market_sources._market_tier_totals(None))

    def test_zero_total_boards_returns_none(self):
        self.assertIsNone(
            market_sources._market_tier_totals(self._market_block({}, total=0))
        )

    def test_all_none_tiers_returns_none(self):
        self.assertIsNone(
            market_sources._market_tier_totals(self._market_block({}))
        )


class IndustryPartitionFallbackTest(unittest.TestCase):
    """替补源：clist 个股级断供时按申万二级叶子行业分区求和（bkzj 数据域）。

    叶子集互斥是红线——分区求和不得触碰 514fd95 的跨板双计禁令；替补值
    只补 tier_totals 并以 tier_source 逐点披露，主源可用时绝不覆盖。
    """

    @staticmethod
    def _rows(field: str, values: dict[str, float]) -> dict[str, dict]:
        return {name: {"f14": name, field: value} for name, value in values.items()}

    def _mock_rows(self, boards: list[str], drop: str | None = None):
        base = {name: 1.0e8 for name in boards}
        by_field = {
            "f66": self._rows("f66", base),
            "f72": self._rows("f72", {k: v * 2 for k, v in base.items()}),
            "f78": self._rows("f78", {k: -v for k, v in base.items()}),
            "f84": self._rows("f84", {k: v * 4 for k, v in base.items()}),
        }
        if drop:
            by_field["f78"] = {
                name: row for name, row in by_field["f78"].items() if name != drop
            }
        return lambda key, kind, deadline=None: by_field[key]

    def test_partition_sums_four_tiers_across_leaf_boards(self):
        boards = [f"行业{i}" for i in range(120)]
        with mock.patch.object(
            market_sources, "_fetch_category_rows", side_effect=self._mock_rows(boards),
        ):
            block = market_sources._industry_partition_tier_totals()
        self.assertEqual(block["method"], "industry_partition_v1")
        self.assertEqual(block["boards"], 120)
        self.assertEqual(block["total_boards"], 120)
        self.assertEqual(block["super_large_net_yi"], 120.0)
        self.assertEqual(block["large_net_yi"], 240.0)
        self.assertEqual(block["mid_net_yi"], -120.0)
        self.assertEqual(block["small_net_yi"], 480.0)

    def test_partition_board_set_mismatch_below_threshold_returns_none(self):
        boards = [f"行业{i}" for i in range(100)]
        with mock.patch.object(
            market_sources, "_fetch_category_rows",
            side_effect=self._mock_rows(boards, drop="行业0"),
        ):
            block = market_sources._industry_partition_tier_totals()
        self.assertIsNone(block)

    def test_partition_fetch_failure_returns_none(self):
        def down(key, kind, deadline=None):
            raise ConnectionError("Remote end closed connection without response")

        with mock.patch.object(market_sources, "_fetch_category_rows", side_effect=down):
            self.assertIsNone(market_sources._industry_partition_tier_totals())

    def test_fallback_budget_independent_of_exhausted_shared_deadline(self):
        """2026-10-20 09:40 断线回归：共享 deadline 耗尽后替补仍须能起跑。

        当早 push2delay 脉冲封锁，主源 clist 贴满 14s 预算、覆盖率 74%<85%
        触发替补，但替补继承共享 deadline → 0 预算起步必挂 → 点位全空断线。
        锁两条：①采集点铸币函数不继承已耗尽预算；②耗尽预算下替补仍能成活。
        """
        exhausted = time.monotonic() - 1.0
        # 旧实现语义复现：继承耗尽预算 → _remaining_request_timeout 必抛
        with self.assertRaises(TimeoutError):
            market_sources._remaining_request_timeout(exhausted)

        # 新实现：铸币函数给的是未来的独立预算，而非继承的过去时刻
        fresh = market_sources._tier_fallback_deadline(exhausted)
        self.assertIsNotNone(fresh)
        self.assertGreater(fresh, time.monotonic() + 5)
        # 手动路径（无共享 deadline）维持旧语义：None=逐请求默认超时
        self.assertIsNone(market_sources._tier_fallback_deadline(None))

        # 替补在新预算下完整成活（模拟 _remaining_request_timeout 的死法）
        boards = [f"行业{i}" for i in range(120)]
        seen_deadlines = []

        def guarded_rows(key, kind, deadline=None):
            seen_deadlines.append(deadline)
            if deadline is not None and deadline - time.monotonic() <= 0:
                raise TimeoutError("sector radar global deadline exceeded")
            return self._mock_rows(boards)(key, kind, deadline)

        with mock.patch.object(
            market_sources, "_fetch_category_rows", side_effect=guarded_rows,
        ):
            block = market_sources._industry_partition_tier_totals(fresh)
        self.assertIsNotNone(block)
        self.assertEqual(block["method"], "industry_partition_v1")
        self.assertTrue(all(d > time.monotonic() for d in seen_deadlines))

    def test_follower_wait_covers_fallback_budget(self):
        """singleflight 跟随方等待须覆盖新最坏采集时长（14+8+12+10+2），防早退拿旧档。"""
        worst = (
            market_sources._SOURCE_GLOBAL_TIMEOUT_SECONDS
            + market_sources._TIER_FALLBACK_TIMEOUT_SECONDS
            + market_sources._TIER_THS_TIMEOUT_SECONDS
            + market_sources._TIER_SINA_TIMEOUT_SECONDS
        )
        source = Path(market_sources.__file__).read_text(encoding="utf-8")
        self.assertIn(
            "_SOURCE_GLOBAL_TIMEOUT_SECONDS\n            + _TIER_FALLBACK_TIMEOUT_SECONDS\n            + _TIER_THS_TIMEOUT_SECONDS\n            + _TIER_SINA_TIMEOUT_SECONDS\n            + 2",
            source,
        )
        self.assertGreaterEqual(worst, 40)


class ThsMarketTierFallbackTest(unittest.TestCase):
    """第三兜底：同花顺 wencai 全市场逐股四档（2026-10-20 拍板双替补链）。

    每股一行天然去重（无跨板双计红线问题）；仅 .SH/.SZ 剧北交所；
    任一档列缺失行整体跳过；有效行 < 门槛 fail-closed；优先级
    stock_level > bkzj > ths，tier_source 逐点披露。
    """

    @staticmethod
    def _row(code: str, sl: float, lg: float, md: float, sm: float) -> dict:
        return {
            "股票代码": code,
            "特大单净额[20261020]": sl,
            "dde大单净额[20261020]": lg,
            "中单净额[20261020]": md,
            "小单净额[20261020]": sm,
        }

    def test_ths_rows_sum_and_beijing_exclusion(self):
        rows = [
            self._row("600519.SH", 1e8, 2e8, -0.5e8, -2.5e8),
            self._row("000001.SZ", -1e8, 1e8, 1e8, -1e8),
            # 北交所剔（f7dc489 口径）：巨大值混入验证不污染合计
            self._row("430047.BJ", 99e8, 99e8, 99e8, 99e8),
        ]
        rows += [self._row(f"30{i:04d}.SZ", 0.0, 0.0, 0.0, 0.0) for i in range(_THS_MIN_FILL)]
        block = market_sources._summarize_ths_tier_rows(rows, "2026-10-20", "t")
        self.assertIsNotNone(block)
        self.assertEqual(block["method"], "ths_market_v1")
        self.assertEqual(block["rows"], 2 + _THS_MIN_FILL)
        self.assertEqual(block["super_large_net_yi"], 0.0)
        self.assertEqual(block["large_net_yi"], 3.0)
        self.assertEqual(block["mid_net_yi"], 0.5)
        self.assertEqual(block["small_net_yi"], -3.5)

    def test_ths_missing_column_row_skipped_and_gate_fail_closed(self):
        bad = {"股票代码": "600519.SH", "特大单净额[20261020]": 1e8}  # 缺三档
        good = [self._row(f"60{i:04d}.SH", 0, 0, 0, 0) for i in range(_THS_MIN_FILL)]
        # 差一行即 fail-closed
        self.assertIsNone(
            market_sources._summarize_ths_tier_rows(good[:-1], "2026-10-20", "t")
        )
        # 好行恰达门槛、坏行不计但不妨碍：valid=_THS_MIN_FILL 照常合计
        block = market_sources._summarize_ths_tier_rows(
            [bad] + good, "2026-10-20", "t",
        )
        self.assertIsNotNone(block)
        self.assertEqual(block["rows"], _THS_MIN_FILL)
        self.assertEqual(block["super_large_net_yi"], 0.0)  # 坏行的 1 亿未被计入

    def test_ths_fetcher_fail_closed_paths(self):
        """thsdk 未装/预算耗尽 → None 不抛；预算铸币不继承共享 deadline。"""
        exhausted = time.monotonic() - 1.0
        with mock.patch.object(market_sources.importlib.util, "find_spec", return_value=None):
            self.assertIsNone(market_sources._ths_market_tier_totals())
        fresh = market_sources._tier_fallback_deadline(exhausted, market_sources._TIER_THS_TIMEOUT_SECONDS)
        self.assertGreater(fresh, time.monotonic() + 10)

    def test_summarize_prefers_bkzj_over_ths(self):
        snapshot = {
            "items": [],
            "stock_level": {
                "method": "stock_level_union_v4",
                "market": {"covered_boards": 63, "total_boards": 80},
            },
            "stock_level_fallback": {
                "method": "industry_partition_v1",
                "super_large_net_yi": -54.9, "large_net_yi": -69.5,
                "mid_net_yi": -35.7, "small_net_yi": 155.4,
            },
            "stock_level_fallback_ths": {
                "method": "ths_market_v1",
                "super_large_net_yi": -999.0, "large_net_yi": -999.0,
                "mid_net_yi": -999.0, "small_net_yi": -999.0,
            },
        }
        summary = market_sources._summarize_snapshot(snapshot)
        self.assertEqual(summary["tier_source"], "industry_partition_v1")
        self.assertEqual(summary["tier_totals"]["super_large_net_yi"], -54.9)

    def test_summarize_falls_to_ths_when_bkzj_absent(self):
        snapshot = {
            "items": [],
            "stock_level": {
                "method": "stock_level_union_v4",
                "market": {"covered_boards": 63, "total_boards": 80},
            },
            "stock_level_fallback_ths": {
                "method": "ths_market_v1",
                "super_large_net_yi": 3.67, "large_net_yi": -26.54,
                "mid_net_yi": 2.18, "small_net_yi": 24.31,
            },
        }
        summary = market_sources._summarize_snapshot(snapshot)
        self.assertEqual(summary["tier_source"], "ths_market_v1")
        self.assertEqual(summary["tier_totals"]["large_net_yi"], -26.54)
        self.assertEqual(summary["tier_totals"]["small_net_yi"], 24.31)

    def test_summarize_wrong_method_ths_block_ignored(self):
        snapshot = {
            "items": [],
            "stock_level": {
                "method": "stock_level_union_v4",
                "market": {"covered_boards": 63, "total_boards": 80},
            },
            "stock_level_fallback_ths": {"method": "unknown", "super_large_net_yi": 1.0},
        }
        summary = market_sources._summarize_snapshot(snapshot)
        self.assertIsNone(summary["tier_totals"])
        self.assertIsNone(summary["tier_source"])

    def test_summarize_falls_back_and_discloses_source(self):
        snapshot = {
            "items": [],
            "stock_level": {
                "method": "stock_level_union_v4",
                "market": {"covered_boards": 63, "total_boards": 80},
            },
            "stock_level_fallback": {
                "method": "industry_partition_v1",
                "boards": 128, "total_boards": 128,
                "super_large_net_yi": -54.9, "large_net_yi": -69.5,
                "mid_net_yi": -35.7, "small_net_yi": 155.4,
            },
        }
        summary = market_sources._summarize_snapshot(snapshot)
        self.assertEqual(summary["tier_source"], "industry_partition_v1")
        self.assertEqual(summary["tier_totals"]["super_large_net_yi"], -54.9)
        self.assertEqual(summary["tier_totals"]["small_net_yi"], 155.4)

    def test_summarize_prefers_primary_over_fallback(self):
        snapshot = {
            "items": [],
            "stock_level": {
                "method": "stock_level_union_v4",
                "market": {
                    "covered_boards": 78, "total_boards": 80,
                    "super_large_net_yi": 435.79, "large_net_yi": 46.81,
                    "mid_net_yi": -305.24, "small_net_yi": -173.43,
                },
            },
            "stock_level_fallback": {
                "method": "industry_partition_v1",
                "super_large_net_yi": -999.0, "large_net_yi": -999.0,
                "mid_net_yi": -999.0, "small_net_yi": -999.0,
            },
        }
        summary = market_sources._summarize_snapshot(snapshot)
        self.assertEqual(summary["tier_source"], "stock_level_union_v4")
        self.assertEqual(summary["tier_totals"]["super_large_net_yi"], 435.79)

    def test_summarize_without_either_source_stays_fail_closed(self):
        summary = market_sources._summarize_snapshot({
            "items": [],
            "stock_level": {
                "method": "stock_level_union_v4",
                "market": {"covered_boards": 63, "total_boards": 80},
            },
        })
        self.assertIsNone(summary["tier_totals"])
        self.assertIsNone(summary["tier_source"])


class BeijingExchangeExclusionTest(unittest.TestCase):
    """全局/阵营个股口径收紧为沪深A股：北交所成分（43/83/87/88/92 开头）不进聚合。

    锚点（2026-08-17 用户在板块决策视图发现 920181 赛英电子）：北交所个股
    常挂在沪深行业/概念板块名下，单日实测 270 只混入全局并集。
    """

    def test_prefix_predicate(self):
        for code in ("920181", "430047", "830799", "871981", "889178"):
            self.assertTrue(market_sources._is_beijing_exchange_code(code), code)
        for code in ("600519", "000001", "300750", "688981", "900901", "002594"):
            self.assertFalse(market_sources._is_beijing_exchange_code(code), code)

    def test_fetch_skips_beijing_rows(self):
        rows = [
            {"f12": "920181", "f14": "赛英电子", "f62": 1.8e8, "f66": 0.0, "f72": 1.8e8, "f78": 1.2e7, "f84": -1.2e7},
            {"f12": "600519", "f14": "贵州茅台", "f62": 5.0e8, "f66": 3.0e8, "f72": 2.0e8, "f78": -1.0e8, "f84": -2.0e8},
            {"f12": "830799", "f14": "艾融软件", "f62": 0.5e8, "f66": 0.0, "f72": 0.5e8, "f78": 0.0, "f84": 0.0},
        ]
        with mock.patch.object(
            market_sources, "_request_json", return_value={"data": {"diff": rows}},
        ):
            flows, failed = market_sources._fetch_board_stock_flows(["BK0917"])
        self.assertEqual(failed, [])
        stocks = flows["BK0917"]["stocks"]
        self.assertEqual([s["code"] for s in stocks], ["600519"])
        self.assertEqual(flows["BK0917"]["super_large_net_yi"], 3.0)
        self.assertEqual(flows["BK0917"]["large_net_yi"], 2.0)
        self.assertEqual(flows["BK0917"]["mid_net_yi"], -1.0)
        self.assertEqual(flows["BK0917"]["small_net_yi"], -2.0)


class MarketAmountPulseTest(unittest.TestCase):
    """盘中量能：当日累计两市成交额 vs 昨日同期（分钟对齐），±1% 内记平量。

    历史分时东财拿不到，靠本地按日留档——首个留档日无对比属预期（诚实降级）。
    """

    HISTORY = {
        "2026-08-14": [["09:30", 900.0], ["09:31", 800.0], ["11:30", 5000.0], ["15:00", 12000.0]],
    }

    def test_unavailable_without_minutes(self):
        self.assertEqual(
            market_sources.compute_amount_pulse({}, self.HISTORY, "2026-08-17"),
            {"status": "unavailable"},
        )

    def test_no_history_degrades_to_cumulative_only(self):
        pulse = market_sources.compute_amount_pulse(
            {"09:30": 950.0, "09:31": 850.0}, {}, "2026-08-17",
        )
        self.assertEqual(pulse["status"], "ready")
        self.assertEqual(pulse["cumulative_yi"], 1800.0)
        self.assertIsNone(pulse["previous_date"])
        self.assertIsNone(pulse["change_pct"])
        self.assertIsNone(pulse["trend"])

    def test_same_minute_compare(self):
        pulse = market_sources.compute_amount_pulse(
            {"09:30": 950.0, "09:31": 850.0}, self.HISTORY, "2026-08-17",
        )
        self.assertEqual(pulse["previous_date"], "2026-08-14")
        self.assertEqual(pulse["previous_minute"], "09:31")
        self.assertEqual(pulse["previous_yi"], 1700.0)
        self.assertAlmostEqual(pulse["change_pct"], 5.9)
        self.assertEqual(pulse["trend"], "增量")

    def test_lunch_aligns_to_last_closed_minute(self):
        pulse = market_sources.compute_amount_pulse(
            {"09:30": 950.0, "11:30": 4000.0, "13:05": 300.0}, self.HISTORY, "2026-08-17",
        )
        self.assertEqual(pulse["as_of_minute"], "13:05")
        self.assertEqual(pulse["previous_minute"], "11:30")
        self.assertEqual(pulse["previous_yi"], 6700.0)

    def test_trend_bands(self):
        base = dict(self.HISTORY)
        base["2026-08-14"] = [["09:31", 1000.0]]
        flat = market_sources.compute_amount_pulse({"09:31": 1005.0}, base, "2026-08-17")
        self.assertEqual(flat["trend"], "平量")
        shrink = market_sources.compute_amount_pulse({"09:31": 980.0}, base, "2026-08-17")
        self.assertEqual(shrink["trend"], "缩量")

    def test_full_day_flag_at_close(self):
        history = {"2026-08-14": [["09:30", 5000.0], ["11:30", 3000.0], ["15:00", 4000.0]]}
        pulse = market_sources.compute_amount_pulse(
            {"15:00": 13000.0}, history, "2026-08-17",
        )
        self.assertTrue(pulse["is_full_day"])
        self.assertEqual(pulse["previous_minute"], "15:00")
        self.assertEqual(pulse["previous_yi"], 12000.0)
        self.assertAlmostEqual(pulse["change_pct"], 8.3, places=1)


if __name__ == "__main__":
    unittest.main()


class MarketAmountPulseGateTest(unittest.TestCase):
    """量能对比口径闸（2026-08-29 实证修复）：基准日断档不得硬比。

    8/26 后端 13:11 断档、8/27 整日无档，看 8/28 全天 21017亿 时旧逻辑
    拿 8/26 截至 13:11 的半日量硬算出 +62.8% 假增量。
    """

    def test_baseline_cutoff_disables_compare(self):
        history = {"2026-08-26": [["09:30", 800.0], ["13:11", 12900.0]]}
        pulse = market_sources.compute_amount_pulse(
            {"15:00": 21017.0}, history, "2026-08-28",
        )
        self.assertTrue(pulse["is_full_day"])
        self.assertEqual(pulse["previous_date"], "2026-08-26")
        self.assertEqual(pulse["previous_minute"], "13:11")
        self.assertTrue(pulse["previous_incomplete"])
        self.assertIsNone(pulse["change_pct"])
        self.assertIsNone(pulse["trend"])

    def test_baseline_reaching_minute_compares_normally(self):
        history = {"2026-08-27": [["09:30", 800.0], ["15:00", 18000.0]]}
        pulse = market_sources.compute_amount_pulse(
            {"15:00": 21017.0}, history, "2026-08-28",
        )
        self.assertFalse(pulse["previous_incomplete"])
        self.assertAlmostEqual(pulse["change_pct"], 11.8, places=1)
        self.assertEqual(pulse["trend"], "增量")

    def test_small_grid_gap_within_tolerance(self):
        """分钟网格抖动 ±3 分钟内仍可比（如基准只录到 14:58 vs 当日 15:00）。"""
        history = {"2026-08-27": [["09:30", 800.0], ["14:58", 18500.0]]}
        pulse = market_sources.compute_amount_pulse(
            {"15:00": 21017.0}, history, "2026-08-28",
        )
        self.assertFalse(pulse["previous_incomplete"])
        self.assertIsNotNone(pulse["change_pct"])

    def test_intraday_cutoff_also_disables(self):
        """盘中看 13:30，基准只到 11:35（午前断档）→ 不可比。"""
        history = {"2026-08-27": [["09:30", 800.0], ["11:35", 12000.0]]}
        pulse = market_sources.compute_amount_pulse(
            {"09:30": 900.0, "13:30": 4000.0}, history, "2026-08-28",
        )
        self.assertTrue(pulse["previous_incomplete"])
        self.assertIsNone(pulse["change_pct"])


def _dense_point(key: str, tech_window: float | None, missing: bool = False) -> dict:
    return {
        "snapshot_at": key,
        "planned_at": key,
        "captured_at": f"{key}:08",
        "point_kind": "checkpoint",
        "trading_minutes": 0,
        "missing": missing,
        "gap_kind": None if not missing else "gap",
        "market_state": "mixed",
        "market_state_label": "平衡",
        "leader_camps": [],
        "laggard_camps": [],
        "camp_flows": [{"camp": "technology", "window_flow_yi": tech_window}],
        "window_complete": not missing,
        "previous_snapshot_at": None,
        "cue_basis": "window",
        "rising": [],
        "falling": [],
        "rising_total": 0,
        "falling_total": 0,
        "state_changes": [],
        "state_changes_total": 0,
    }


def _payload_row(key: str, cum_by_sector: dict[str, float]) -> dict:
    return {
        "snapshot_key": key,
        "payload": {
            "items": [
                {"sector": name, "today_net_yi": value, "pct_chg": 1.0}
                for name, value in cum_by_sector.items()
            ],
        },
    }


class BandTimelineTest(unittest.TestCase):
    """节奏带聚合（2026-10-15 联审修复：开盘锚独立 + 整带差分口径）。"""

    DATE = "2026-10-15"

    def _v2_fixture(self):
        """9:30/9:40/9:50/10:00 密档；白酒整带走强、电池整带走强但收尾10分钟回落。"""
        keys = ["09:30", "09:40", "09:50", "10:00"]
        cum = {
            "09:30": {"白酒": 5.0, "电池": 0.5},
            "09:40": {"白酒": 6.0, "电池": 2.0},
            "09:50": {"白酒": 7.5, "电池": 5.5},
            "10:00": {"白酒": 8.0, "电池": 3.5},
        }
        tech_windows = {"09:30": -10.0, "09:40": -20.0, "09:50": -5.0, "10:00": -3.0}
        timeline = [_dense_point(f"{self.DATE} {k}", tech_windows[k]) for k in keys]
        rows_by_key = {f"{self.DATE} {k}": _payload_row(f"{self.DATE} {k}", cum[k]) for k in keys}
        return timeline, rows_by_key

    def test_band_starts_with_opening_anchor(self):
        timeline, rows = self._v2_fixture()
        band = market_sources._build_band_timeline(
            timeline, market_sources._CHECKPOINT_MODE,
            rows_by_key=rows, grid=market_sources._INTRADAY_CHECKPOINT_MINUTES,
        )
        self.assertTrue(band[0]["snapshot_at"].endswith("09:30"))
        self.assertFalse(band[0]["missing"])
        self.assertTrue(band[0]["window_complete"])
        # 开盘锚基线为零：白酒开盘累计 5.0 直接进 rising
        rising = [c["sector"] for c in band[0]["rising"]]
        self.assertIn("白酒", rising)
        self.assertEqual(band[1]["snapshot_at"].endswith("10:00"), True)
        self.assertEqual(band[1]["previous_snapshot_at"], f"{self.DATE} 09:30")

    def test_band_rising_uses_whole_band_window_not_last_dense_slice(self):
        timeline, rows = self._v2_fixture()
        band = market_sources._build_band_timeline(
            timeline, market_sources._CHECKPOINT_MODE,
            rows_by_key=rows, grid=market_sources._INTRADAY_CHECKPOINT_MINUTES,
        )
        anchor = next(p for p in band if p["snapshot_at"].endswith("10:00"))
        by_sector = {c["sector"]: c["window_net_yi"] for c in anchor["rising"]}
        # 电池整带 +3.0（9:30 0.5 → 10:00 3.5），收尾10分钟 -2.0 不改整带方向
        self.assertAlmostEqual(by_sector["电池"], 3.0, places=2)
        self.assertAlmostEqual(by_sector["白酒"], 3.0, places=2)
        # 收尾回落不进 falling（旧口径会把 -2.0 误报为走弱）
        falling = [c["sector"] for c in anchor["falling"]]
        self.assertNotIn("电池", falling)

    def test_band_camp_flows_sum_disjoint_dense_windows(self):
        timeline, rows = self._v2_fixture()
        band = market_sources._build_band_timeline(
            timeline, market_sources._CHECKPOINT_MODE,
            rows_by_key=rows, grid=market_sources._INTRADAY_CHECKPOINT_MINUTES,
        )
        opening = band[0]["camp_flows"][0]["window_flow_yi"]
        first_saw = next(p for p in band if p["snapshot_at"].endswith("10:00"))["camp_flows"][0]["window_flow_yi"]
        # 开盘锚只含 9:30 档；10:00 锚 = 9:40+9:50+10:00（互斥不重叠）
        self.assertAlmostEqual(opening, -10.0, places=2)
        self.assertAlmostEqual(first_saw, -28.0, places=2)

    def test_band_start_anchor_missing_degrades_window(self):
        timeline, rows = self._v2_fixture()
        timeline = [p for p in timeline if not p["snapshot_at"].endswith("09:30")]
        rows = {k: v for k, v in rows.items() if not k.endswith("09:30")}
        band = market_sources._build_band_timeline(
            timeline, market_sources._CHECKPOINT_MODE,
            rows_by_key=rows, grid=market_sources._INTRADAY_CHECKPOINT_MINUTES,
        )
        self.assertTrue(band[0]["missing"])          # 开盘锚缺档
        anchor = next(p for p in band if p["snapshot_at"].endswith("10:00"))
        self.assertFalse(anchor["missing"])
        # 带首锚行缺失 → 无法诚实差分：cue 置空、窗口不完整
        self.assertFalse(anchor["window_complete"])
        self.assertEqual(anchor["rising"], [])
        self.assertEqual(anchor["rising_total"], 0)

    def test_v1_grid_day_gets_v1_opening_anchor(self):
        key_935, key_1000 = f"{self.DATE} 09:35", f"{self.DATE} 10:00"
        timeline = [_dense_point(key_935, -8.0), _dense_point(key_1000, -12.0)]
        rows = {
            key_935: _payload_row(key_935, {"白酒": 1.0}),
            key_1000: _payload_row(key_1000, {"白酒": 6.0}),
        }
        band = market_sources._build_band_timeline(
            timeline, market_sources._CHECKPOINT_MODE,
            rows_by_key=rows, grid=market_sources._INTRADAY_CHECKPOINT_MINUTES_V1,
        )
        self.assertTrue(band[0]["snapshot_at"].endswith("09:35"))
        anchor = next(p for p in band if p["snapshot_at"].endswith("10:00"))
        by_sector = {c["sector"]: c["window_net_yi"] for c in anchor["rising"]}
        # V1 历史日：10:00 锚差分基准 = 9:35 档（整窗 5.0）
        self.assertAlmostEqual(by_sector["白酒"], 5.0, places=2)

    def test_legacy_mode_passes_timeline_through(self):
        timeline = [_dense_point(f"{self.DATE} 09:30", -1.0)]
        self.assertIs(
            market_sources._build_band_timeline(timeline, market_sources._LEGACY_MODE),
            timeline,
        )


def _flow_row(key: str, items: list[dict], **extra) -> dict:
    """留档行最小壳：snapshot_key + payload.items（全板块窗口资金单源的输入）。"""
    return {"snapshot_key": key, "payload": {"items": items, **extra}}


def _flow_item(sector: str, net, **extra) -> dict:
    return {"sector": sector, "today_net_yi": net, **extra}


class BoardWindowFlowsTest(unittest.TestCase):
    """全板块窗口资金单源（2026-12-11 方案 A 配套，P0-2 同族盲区）：
    camp_flows.members 只含 emerging 动态概念，核心行业板块无窗口差分 →
    定格组头资金窗与三源串联闸静默拦截。新单源按最新留档行全板块输出，
    fail-closed：缺口不差分、新入选不补零、parent 不剔除、不手填显示名。"""

    DATE = "2026-10-12"  # V1 网格日（9 档：09:35/10:00/10:30/…）

    def setUp(self):
        # 进程 memo 跨用例共享：本类夹具行不带版本字段，同 key 不同载荷会互相命中，
        # 逐例清掉本单源的缓存条目（只清 bwf: 前缀，不动其他摘要缓存）
        with market_sources._summary_memo_lock:
            for key in [k for k in market_sources._summary_memo if k.startswith("bwf:")]:
                market_sources._summary_memo.pop(key, None)

    def test_waiting_without_latest_row(self):
        self.assertEqual(
            market_sources._build_board_window_flows(None, None, baseline_zero=False),
            {"status": "waiting", "from": None, "to": None, "items": []},
        )

    def test_baseline_zero_uses_cumulative_and_keeps_parents(self):
        latest = _flow_row(f"{self.DATE} 09:35", [
            _flow_item("半导体", 5.0, state_label="主动回流", taxonomy_level="standalone"),
            # parent 板（带细分）不剔除：定格组头按东财原名精确查
            _flow_item("通信设备", 2.0, state_label="持续流入", taxonomy_level="parent",
                       parent_sector=None, subsector_count=3),
            _flow_item("银行Ⅱ", -1.2345, state_label="", taxonomy_level="child",
                       parent_sector="银行"),
        ])
        with mock.patch.object(
            market_sources, "_drop_redundant_parents",
            side_effect=AssertionError("全板块单源不得剔除 parent 板块"),
        ):
            result = market_sources._build_board_window_flows(latest, None, baseline_zero=True)
        self.assertEqual(
            result,
            {
                "status": "baseline_zero", "from": None, "to": f"{self.DATE} 09:35",
                "items": [
                    {"sector": "半导体", "today_net_yi": 5.0, "window_net_yi": 5.0,
                     "state_label": "主动回流", "taxonomy_level": "standalone", "parent_sector": None},
                    {"sector": "通信设备", "today_net_yi": 2.0, "window_net_yi": 2.0,
                     "state_label": "持续流入", "taxonomy_level": "parent", "parent_sector": None},
                    {"sector": "银行Ⅱ", "today_net_yi": -1.23, "window_net_yi": -1.23,
                     "state_label": None, "taxonomy_level": "child", "parent_sector": "银行"},
                ],
            },
        )
        for item in result["items"]:
            self.assertNotIn("sector_display", item)  # 显示名由 sector_alias.decorate_response 统一装饰

    def test_gap_without_previous_row_never_diffs_across_gap(self):
        latest = _flow_row(f"{self.DATE} 10:30", [_flow_item("半导体", 20.0), _flow_item("白酒", 6.0)])
        result = market_sources._build_board_window_flows(latest, None, baseline_zero=False)
        self.assertEqual(result["status"], "gap")
        self.assertIsNone(result["from"])
        self.assertEqual(result["to"], f"{self.DATE} 10:30")
        # 上一档（10:00）缺失：只给当日累计，窗口一律 None——绝不跨缺口差分、绝不补零
        self.assertEqual(
            [(i["sector"], i["today_net_yi"], i["window_net_yi"]) for i in result["items"]],
            [("半导体", 20.0, None), ("白酒", 6.0, None)],
        )

    def test_ready_diffs_same_name_and_leaves_new_sector_null(self):
        previous = _flow_row(f"{self.DATE} 10:00", [_flow_item("半导体", 18.0), _flow_item("电池", 4.0)])
        latest = _flow_row(f"{self.DATE} 10:30", [
            _flow_item("半导体", 20.0),
            _flow_item("电池", 1.5),      # 回落：差分为负
            _flow_item("白酒", 6.0),      # 盘中新入选：上档无同名 → None
        ])
        result = market_sources._build_board_window_flows(latest, previous, baseline_zero=False)
        self.assertEqual(result["status"], "ready")
        self.assertEqual(result["from"], f"{self.DATE} 10:00")
        self.assertEqual(result["to"], f"{self.DATE} 10:30")
        self.assertEqual(
            {i["sector"]: (i["today_net_yi"], i["window_net_yi"]) for i in result["items"]},
            {"半导体": (20.0, 2.0), "电池": (1.5, -2.5), "白酒": (6.0, None)},
        )

    def test_skips_items_without_sector_or_numeric_net(self):
        latest = _flow_row(f"{self.DATE} 09:35", [
            _flow_item("", 1.0),
            {"today_net_yi": 2.0},
            _flow_item("缺净额", None),
            _flow_item("非数值", "--"),
            _flow_item("非有限", float("nan")),
            "not-a-dict",
            _flow_item("有效板", 3.0),
        ])
        result = market_sources._build_board_window_flows(latest, None, baseline_zero=True)
        self.assertEqual([i["sector"] for i in result["items"]], ["有效板"])
        # 上档同名但净额非数值：视同无值 → 窗口 None（不伪造差分）
        previous = _flow_row(f"{self.DATE} 10:00", [{"sector": "有效板", "today_net_yi": "n/a"}])
        later = _flow_row(f"{self.DATE} 10:30", [_flow_item("有效板", 5.0)])
        ready = market_sources._build_board_window_flows(later, previous)
        self.assertEqual(ready["items"][0]["window_net_yi"], None)

    def test_memo_isolated_by_row_version_and_baseline_flag(self):
        previous = _flow_row(f"{self.DATE} 10:00", [_flow_item("半导体", 18.0)])
        latest = _flow_row(f"{self.DATE} 10:30", [_flow_item("半导体", 20.0)],
                           generated_at=f"{self.DATE}T10:30:06+08:00")
        first = market_sources._build_board_window_flows(latest, previous)
        self.assertIs(market_sources._build_board_window_flows(latest, previous), first)  # 同版本命中 memo
        self.assertIsNot(market_sources._build_board_window_flows(latest, previous, baseline_zero=True), first)
        # 行版本变化（同桶重采：generated_at/created_at 变）→ 换键重算，不服务旧差分
        refreshed = _flow_row(f"{self.DATE} 10:30", [_flow_item("半导体", 21.0)],
                              generated_at=f"{self.DATE}T10:30:08+08:00")
        refreshed["created_at"] = "2026-10-12 10:30:09"
        self.assertEqual(
            market_sources._build_board_window_flows(refreshed, previous)["items"][0]["today_net_yi"], 21.0,
        )
        # 旧版本未被原地改写（memo 值跨请求共享，调用方只读）
        self.assertEqual(first["items"][0]["today_net_yi"], 20.0)

    def _v1_rows(self, keys_and_cum):
        rows = []
        for key, cum in keys_and_cum:
            rows.append(_flow_row(
                f"{self.DATE} {key}",
                [{"sector": name, "today_net_yi": value, "side": "technology",
                  "state": "active_reflow", "state_label": "主动回流", "board_code": f"BK{i:04d}",
                  "board_kind": "industry"}
                 for i, (name, value) in enumerate(cum.items())],
                snapshot_mode="checkpoint_v2", status="ready", status_label="直连资金正常",
                trade_date=self.DATE, planned_at=f"{self.DATE} {key}",
                generated_at=f"{self.DATE}T{key}:06+08:00",
            ))
        return rows  # 最新在前（_read_sector_snapshots 语义）

    def _monitor(self, rows, **kwargs):
        with mock.patch.object(market_sources, "_read_sector_snapshots", return_value=rows), mock.patch.object(
            market_sources, "get_thsdk_auction_snapshot", return_value={"status": "unavailable"},
        ):
            return market_sources.get_intraday_sector_monitor(self.DATE, "2026-10-13", **kwargs)

    def test_monitor_default_omits_band_timeline_and_ships_board_window_flows(self):
        rows = self._v1_rows([("10:00", {"半导体": 8.0, "白酒": 6.0}), ("09:35", {"半导体": 5.0})])
        result = self._monitor(rows)
        # 方案 A：默认不算不回 band_timeline（省 ~112KB/分钟），rhythm_summary 照常保留
        self.assertNotIn("band_timeline", result)
        self.assertTrue(result["rhythm_summary"])
        flows = result["board_window_flows"]
        self.assertEqual(flows["status"], "ready")
        self.assertEqual(flows["from"], f"{self.DATE} 09:35")
        self.assertEqual(flows["to"], f"{self.DATE} 10:00")
        self.assertEqual(
            {i["sector"]: (i["today_net_yi"], i["window_net_yi"]) for i in flows["items"]},
            {"半导体": (8.0, 3.0), "白酒": (6.0, None)},  # 白酒盘中新入选：窗口 None 不补零
        )
        self.assertEqual(flows["items"][0]["state_label"], "主动回流")
        # 与 latest_camp_flows 同判定：非开盘首档，两者都是「最新 − 上一档」差分
        # （阵营口径按排名折扣压重叠，板块单源不折扣——只比差分形态不比数值）
        tech = next(f for f in result["camp_flows"] if f["camp"] == "technology")
        prev_tech = next(
            f for f in market_sources._row_summary(rows[1])["camp_flows"] if f["camp"] == "technology"
        )
        self.assertIsNotNone(tech["window_flow_yi"])
        self.assertEqual(tech["window_flow_yi"], round(tech["flow_yi"] - prev_tech["flow_yi"], 2))

    def test_monitor_opt_in_band_timeline(self):
        rows = self._v1_rows([("10:00", {"半导体": 8.0}), ("09:35", {"半导体": 5.0})])
        result = self._monitor(rows, include_band_timeline=True)
        self.assertIn("band_timeline", result)
        # 节奏带 = 开盘首档 + 30 分钟锯：已采两锚在前，其余锚为缺档
        band = result["band_timeline"]
        self.assertEqual([p["snapshot_at"][-5:] for p in band[:2]], ["09:35", "10:00"])
        self.assertFalse(band[0]["missing"])
        self.assertFalse(band[1]["missing"])
        self.assertTrue(all(p["missing"] for p in band[2:]))
        self.assertIn("board_window_flows", result)

    def test_monitor_opening_anchor_is_baseline_zero(self):
        result = self._monitor(self._v1_rows([("09:35", {"半导体": 5.0})]))
        flows = result["board_window_flows"]
        self.assertEqual(flows["status"], "baseline_zero")
        self.assertIsNone(flows["from"])
        self.assertEqual(flows["to"], f"{self.DATE} 09:35")
        self.assertEqual(flows["items"][0]["window_net_yi"], 5.0)
        tech = next(f for f in result["camp_flows"] if f["camp"] == "technology")
        self.assertEqual(tech["window_flow_yi"], tech["flow_yi"])  # 开盘首档基线为零：两者都等于当日累计

    def test_monitor_gap_when_previous_bucket_row_missing(self):
        # V1 网格：10:30 的邻档是 10:00；10:00 行缺失 → gap，全部窗口 None
        rows = self._v1_rows([("10:30", {"半导体": 20.0}), ("09:35", {"半导体": 5.0})])
        result = self._monitor(rows)
        flows = result["board_window_flows"]
        self.assertEqual(flows["status"], "gap")
        self.assertIsNone(flows["from"])
        self.assertEqual(flows["to"], f"{self.DATE} 10:30")
        self.assertEqual([(i["sector"], i["today_net_yi"], i["window_net_yi"]) for i in flows["items"]],
                         [("半导体", 20.0, None)])
        tech = next(f for f in result["camp_flows"] if f["camp"] == "technology")
        self.assertIsNone(tech["window_flow_yi"])  # 阵营窗口同样断档（同口径）

    def test_historical_unavailable_ships_waiting_without_band_timeline(self):
        with mock.patch.object(market_sources, "_read_sector_snapshots", return_value=[]), mock.patch.object(
            market_sources, "get_eastmoney_sector_fund_snapshot",
            return_value={"status": "degraded", "trade_date": self.DATE, "items": []},
        ), mock.patch.object(
            market_sources, "get_thsdk_auction_snapshot", return_value={"status": "unavailable"},
        ):
            result = market_sources.get_intraday_sector_monitor(
                self.DATE, "2026-10-13", include_band_timeline=True,
            )
        self.assertEqual(result["status"], "historical_unavailable")
        self.assertEqual(
            result["board_window_flows"], {"status": "waiting", "from": None, "to": None, "items": []},
        )
        self.assertNotIn("band_timeline", result)

    def test_decorate_response_adds_display_name_without_touching_cache(self):
        import sector_alias

        rows = self._v1_rows([("10:00", {"银行Ⅱ": 8.0, "CPO概念": 6.0}), ("09:35", {"银行Ⅱ": 5.0})])
        result = self._monitor(rows)
        cached_items = result["board_window_flows"]["items"]
        self.assertTrue(all("sector_display" not in i for i in cached_items))
        decorated = sector_alias.decorate_response({"board_window_flows": result["board_window_flows"]})
        shown = {i["sector"]: i.get("sector_display") for i in decorated["board_window_flows"]["items"]}
        self.assertEqual(shown, {"银行Ⅱ": "银行", "CPO概念": "共封装光学(CPO)"})
        # 装饰逐层新建 dict：memo 里的共享结构不被原地修改
        self.assertTrue(all("sector_display" not in i for i in cached_items))
        self.assertIs(self._monitor(rows)["board_window_flows"]["items"], cached_items)


class IntradayStateRouteBandOptInTest(unittest.TestCase):
    """路由层：/market/intraday-state 默认省略 band_timeline，include_band_timeline
    显式透传给 get_intraday_sector_monitor；board_window_flows 经 sector_alias 统一装饰。"""

    def test_route_default_and_passthrough(self):
        import inspect
        import stocks_api
        from fastapi import params

        # FastAPI 声明默认 False：未传参即省略节奏带序列（省 ~112KB/分钟）
        default = inspect.signature(stocks_api.market_intraday_state).parameters["include_band_timeline"].default
        self.assertIsInstance(default, params.Query)
        self.assertIs(default.default, False)

        monitor_stub = {
            "status": "ready", "trade_date": "2026-10-12",
            "current_snapshot": {"status_label": "正常", "items": []},
            "board_window_flows": {
                "status": "ready", "from": "2026-10-12 09:35", "to": "2026-10-12 10:00",
                "items": [{"sector": "银行Ⅱ", "today_net_yi": 8.0, "window_net_yi": 3.0}],
            },
        }
        calls = []

        def fake_monitor(trade_date, latest_trade_date, *, include_band_timeline=False):
            calls.append((trade_date, latest_trade_date, include_band_timeline))
            return dict(monitor_stub)

        with mock.patch.object(
            stocks_api.tc, "resolve_calendar_trade_date",
            side_effect=lambda date_iso=None: (date_iso or "2026-10-13").replace("-", ""),
        ), mock.patch.object(
            stocks_api.tc.market_sources, "get_intraday_sector_monitor", side_effect=fake_monitor,
        ), mock.patch("radar_ledger.get_sector_mainline_stats", return_value={}):
            # 直调路由函数时 FastAPI 不会注入 Query 默认值（默认 False 由上面的签名断言锁定），显式传参
            implicit = stocks_api.market_intraday_state(date="2026-10-12", include_band_timeline=False)
            explicit = stocks_api.market_intraday_state(date="2026-10-12", include_band_timeline=True)

        self.assertEqual(calls, [("2026-10-12", "2026-10-13", False), ("2026-10-12", "2026-10-13", True)])
        self.assertNotIn("band_timeline", implicit)
        # board_window_flows 由路由统一按列表撞名规则装饰显示名（单源不手填）
        item = explicit["board_window_flows"]["items"][0]
        self.assertEqual(item["sector_display"], "银行")
        self.assertEqual(item["sector"], "银行Ⅱ")
        # 装饰不回写监控载荷（memo 共享结构只读）
        self.assertNotIn("sector_display", monitor_stub["board_window_flows"]["items"][0])


class SnapshotTierMissingTest(unittest.TestCase):
    """tier 断供检测+拒收重试（2026-10-20 14:00 断点：三道防线同刻全穿，
    ready 收货无重试 → 点位永久空洞；14:10 主源已恢复，差的就是一次重试）。

    检测=收货瞬间（采集完成即知）；补采=60s 退避重试重铸三源预算（主源
    14s/bkzj 8s/ths 12s），落库质量更高自动覆盖旧坏行（14:30 attempt=2
    先例）；窗口=bucket+9 分钟，超窗照常收货防尾盘活锁。
    """

    def test_tier_missing_only_when_all_three_sources_empty(self):
        """换源后新语义（2026-10-22 ths 单源主采）：只认 ths 注入主块。"""
        # ths 注入（market.tier_method 标注+四档有值）→ 不算断供
        self.assertFalse(market_sources._snapshot_tier_missing({
            "stock_level": {"market": {"tier_method": "ths_market_v1",
                                       "total_boards": 1, "covered_boards": 1,
                                       "super_large_net_yi": 1.0, "large_net_yi": -2.0,
                                       "mid_net_yi": 0.5, "small_net_yi": 1.5}},
        }))
        # 东财 union 有值但无 tier_method（换源后形态）→ 算断供：
        # 东财踢出曲线链，拒收重试重拉 ths
        self.assertTrue(market_sources._snapshot_tier_missing({
            "stock_level": {"method": "stock_level_union_v4",
                            "market": {"covered_boards": 70, "total_boards": 80,
                                       "super_large_net_yi": 1.0, "large_net_yi": -2.0,
                                       "mid_net_yi": 0.5, "small_net_yi": 1.5}},
        }))
        # ths 采集失败（market 空）→ 断供
        self.assertTrue(market_sources._snapshot_tier_missing({
            "stock_level": {"market": {"covered_boards": 5, "total_boards": 82}},
            "stock_level_fallback": {"method": "industry_partition_v1",
                                     "super_large_net_yi": -22.49},
        }))
        # tier_method 在但四档全 None → 断供（fail-closed 不虚报）
        self.assertTrue(market_sources._snapshot_tier_missing({
            "stock_level": {"market": {"tier_method": "ths_market_v1"}},
        }))
        # 2026-11-12 episode 重武装：degraded 只放宽报价状态，不放宽 THS 四档完整性。
        self.assertTrue(market_sources._snapshot_tier_missing({
            "stock_level": {"market": {"tier_method": "ths_market_v1",
                                       "super_large_net_yi": None,
                                       "large_net_yi": -20.0,
                                       "mid_net_yi": 0.5,
                                       "small_net_yi": 1.5}},
        }))

    def test_scheduler_rejects_ready_capture_when_tier_missing_in_window(self):
        """ready+三源全空+窗口内 → 拒收（captured 不加），退避后重试。"""
        # 墙钟无关修复（2026-10-20）：盘后跑测试时 due=None（网格 checkpoint
        # 已过+catch-up 窗关闭），调度器不进采集循环直接什么都不干——把 due
        # 锁到当前分钟附近，generated_at 同源对齐，任何时候跑都走拒收分支
        #
        # monotonic 基准修复（2026-10-22 双解释器现场）：系统 CLT python3.9
        # 的 time.monotonic 每进程从~0起算（子进程实测 0.004s，退化进程内
        # 时钟），调度器退避闸 monotonic()-last_failure_at(0.0)<25s 把第一
        # tick 挡在 due 块外，采集循环零执行、断言空转；venv py3.12 正常
        # （开机累计）。抬高基准值（真实速率+固定偏移）让恒过退避闸，两种
        # 解释器都稳；速率不变所以 asyncio sleep/wait_for 时序语义完好。
        import time as time_mod
        real_monotonic = time_mod.monotonic
        from datetime import datetime as dt_cls
        now_dt = dt_cls.now().astimezone()
        fake_due = now_dt.replace(second=0, microsecond=0).strftime("%Y-%m-%d %H:%M")
        gen_at = now_dt.isoformat(timespec="seconds")
        bad = {"status": "ready", "generated_at": gen_at,
               "coverage": 97.4, "detail": "",
               "stock_level": {"method": "stock_level_union_v4",
                               "market": {"covered_boards": 5, "total_boards": 82}}}
        with mock.patch.object(market_sources, "get_eastmoney_sector_fund_snapshot", return_value=bad), \
             mock.patch.object(market_sources, "get_thsdk_auction_snapshot", return_value={"status": "unavailable"}), \
             mock.patch.object(market_sources, "_is_calendar_trading_day", return_value=True), \
             mock.patch.object(market_sources, "_intraday_capture_due", return_value=fake_due), \
             mock.patch.object(intraday_alerts, "retry_pending", return_value=0), \
             mock.patch.object(intraday_alerts, "post_close_tier_audit"), \
             mock.patch.object(intraday_alerts, "on_tier_missing"), \
             mock.patch.object(intraday_alerts, "on_tier_healthy"), \
             mock.patch.object(intraday_alerts, "on_source_outage"), \
             mock.patch.object(market_sources.time, "monotonic",
                               side_effect=lambda: real_monotonic() + 10_000.0), \
             mock.patch.object(market_sources, "logger") as log:
            async def run():
                stop = asyncio.Event()
                task = asyncio.create_task(
                    market_sources.run_intraday_snapshot_scheduler(stop))
                await asyncio.sleep(0.3)
                stop.set()
                await asyncio.wait_for(task, timeout=5)
            asyncio.run(run())
            self.assertTrue(any(
                "intraday_snapshot_tier_missing" in str(call.args[0]) + str(call.args)
                for call in log.warning.call_args_list
            ))
            # 拒收证据：无 intraday_snapshot_captured（老 ready 收货会打；
            # auction_snapshot_captured 是竞价快照另一条链，不算）
            self.assertFalse(any(
                "intraday_snapshot_captured" in str(call.args[0])
                for call in log.info.call_args_list
            ))

    def test_retry_window_expires_then_capture_accepted(self):
        """超窗（bucket 后 9 分钟以上）→ 照常收货防尾盘活锁。"""
        from datetime import datetime as dt_cls
        # 窗口判定独立验证：14:00 点在 14:09:01 已超 9 分钟 → within=False
        now_late = dt_cls(2026, 10, 20, 14, 9, 30)
        due_at = dt_cls(2026, 10, 20, 14, 0)
        self.assertGreater(
            (now_late - due_at),
            timedelta(minutes=market_sources._INTRADAY_TIER_RETRY_WINDOW_MINUTES),
        )
        # 好档（ths 恢复，重试后的真实形态：注入四档+tier_method）不算断供
        self.assertFalse(market_sources._snapshot_tier_missing({
            "stock_level": {"market": {"tier_method": "ths_market_v1",
                                       "total_boards": 1, "covered_boards": 1,
                                       "super_large_net_yi": -59.66, "large_net_yi": -85.51,
                                       "mid_net_yi": 30.0, "small_net_yi": 20.0}},
        }))


class SourceFamilyOutageTest(unittest.TestCase):
    """P0-4：仅东财、同花顺、腾讯三族同刻全败才放行。"""

    def setUp(self):
        market_sources._source_outage_probe_cache.clear()
        self.addCleanup(market_sources._source_outage_probe_cache.clear)

    def test_health_matrix_only_all_three_down(self):
        for em_down in (False, True):
            for ths_down in (False, True):
                for tencent_down in (False, True):
                    health = market_sources._classify_source_family_health(
                        True, em_down, ths_down, tencent_down,
                    )
                    self.assertEqual(
                        health["all_down"],
                        em_down and ths_down and tencent_down,
                        msg=(em_down, ths_down, tencent_down),
                    )

    def test_stale_snapshot_never_counts_as_all_down(self):
        health = market_sources._classify_source_family_health(
            False, True, True, True,
        )
        self.assertFalse(health["all_down"])

    def test_tencent_probe_cached_per_bucket(self):
        with mock.patch.object(
            market_sources, "_tencent_amount_minutes",
            return_value=("2026-10-26", {"09:30": 100.0}),
        ) as probe:
            first = market_sources._probe_tencent_family("2026-10-26", "10:10")
            second = market_sources._probe_tencent_family("2026-10-26", "10:10")
            third = market_sources._probe_tencent_family("2026-10-26", "10:20")
        self.assertTrue(first["available"])
        self.assertTrue(second["available"])
        self.assertTrue(third["available"])
        self.assertEqual(probe.call_count, 2)

    def test_tencent_probe_wrong_date_or_error_is_unavailable(self):
        with mock.patch.object(
            market_sources, "_tencent_amount_minutes",
            return_value=("2026-10-25", {"09:30": 100.0}),
        ):
            wrong_date = market_sources._probe_tencent_family("2026-10-26", "10:10")
        self.assertFalse(wrong_date["available"])
        with mock.patch.object(
            market_sources, "_tencent_amount_minutes",
            side_effect=TimeoutError("probe down"),
        ):
            failed = market_sources._probe_tencent_family("2026-10-26", "10:20")
        self.assertFalse(failed["available"])

    def test_scheduler_does_not_probe_tencent_when_only_ths_is_down(self):
        import time as time_mod
        from datetime import datetime as dt_cls
        real_monotonic = time_mod.monotonic
        now_dt = dt_cls.now().astimezone()
        fake_due = now_dt.replace(second=0, microsecond=0).strftime("%Y-%m-%d %H:%M")
        snapshot = {
            "status": "ready",
            "generated_at": now_dt.isoformat(timespec="seconds"),
            "coverage": 97.0,
            "items": [{"name": "x"}],
            "stock_level": {"market": {}},
        }
        with mock.patch.object(
            market_sources, "get_eastmoney_sector_fund_snapshot", return_value=snapshot,
        ), mock.patch.object(
            market_sources, "get_thsdk_auction_snapshot", return_value={"status": "unavailable"},
        ), mock.patch.object(
            market_sources, "_is_calendar_trading_day", return_value=True,
        ), mock.patch.object(
            market_sources, "_intraday_capture_due", return_value=fake_due,
        ), mock.patch.object(
            market_sources, "_tencent_amount_minutes",
        ) as tencent_probe, mock.patch.object(
            intraday_alerts, "retry_pending", return_value=0,
        ), mock.patch.object(
            intraday_alerts, "post_close_tier_audit",
        ), mock.patch.object(
            intraday_alerts, "on_tier_missing",
        ) as tier_missing, mock.patch.object(
            intraday_alerts, "on_tier_healthy",
        ), mock.patch.object(
            intraday_alerts, "on_source_outage",
        ) as outage, mock.patch.object(
            market_sources.time, "monotonic",
            side_effect=lambda: real_monotonic() + 10_000.0,
        ):
            async def run():
                stop = asyncio.Event()
                task = asyncio.create_task(
                    market_sources.run_intraday_snapshot_scheduler(stop))
                await asyncio.sleep(0.3)
                stop.set()
                await asyncio.wait_for(task, timeout=5)
            asyncio.run(run())
        tencent_probe.assert_not_called()
        outage.assert_not_called()
        tier_missing.assert_called_once()

    def test_scheduler_triggers_source_outage_even_when_not_acceptable(self):
        import time as time_mod
        from datetime import datetime as dt_cls
        real_monotonic = time_mod.monotonic
        now_dt = dt_cls.now().astimezone()
        fake_due = now_dt.replace(second=0, microsecond=0).strftime("%Y-%m-%d %H:%M")
        unavailable = {
            "status": "unavailable",
            "generated_at": now_dt.isoformat(timespec="seconds"),
            "coverage": 0,
            "detail": "三族全断",
            "items": [],
            "stock_level": {"market": {}},
        }
        with mock.patch.object(
            market_sources, "get_eastmoney_sector_fund_snapshot", return_value=unavailable,
        ), mock.patch.object(
            market_sources, "get_thsdk_auction_snapshot", return_value={"status": "unavailable"},
        ), mock.patch.object(
            market_sources, "_is_calendar_trading_day", return_value=True,
        ), mock.patch.object(
            market_sources, "_intraday_capture_due", return_value=fake_due,
        ), mock.patch.object(
            market_sources, "_tencent_amount_minutes", side_effect=TimeoutError,
        ), mock.patch.object(
            intraday_alerts, "retry_pending", return_value=0,
        ), mock.patch.object(
            intraday_alerts, "post_close_tier_audit",
        ), mock.patch.object(
            intraday_alerts, "on_tier_missing",
        ), mock.patch.object(
            intraday_alerts, "on_tier_healthy",
        ), mock.patch.object(
            intraday_alerts, "on_source_outage",
        ) as outage, mock.patch.object(
            market_sources.time, "monotonic",
            side_effect=lambda: real_monotonic() + 10_000.0,
        ):
            async def run():
                stop = asyncio.Event()
                task = asyncio.create_task(
                    market_sources.run_intraday_snapshot_scheduler(stop))
                await asyncio.sleep(0.3)
                stop.set()
                await asyncio.wait_for(task, timeout=5)
            asyncio.run(run())
        outage.assert_called_once()
        evidence = outage.call_args.args[2]
        self.assertIn("eastmoney", evidence)
        self.assertIn("ths", evidence)
        self.assertIn("tencent", evidence)

    def test_scheduler_skips_source_outage_when_tencent_is_healthy(self):
        import time as time_mod
        from datetime import datetime as dt_cls
        real_monotonic = time_mod.monotonic
        now_dt = dt_cls.now().astimezone()
        fake_due = now_dt.replace(second=0, microsecond=0).strftime("%Y-%m-%d %H:%M")
        unavailable = {
            "status": "unavailable",
            "generated_at": now_dt.isoformat(timespec="seconds"),
            "coverage": 0,
            "items": [],
            "stock_level": {"market": {}},
        }
        with mock.patch.object(
            market_sources, "get_eastmoney_sector_fund_snapshot", return_value=unavailable,
        ), mock.patch.object(
            market_sources, "get_thsdk_auction_snapshot", return_value={"status": "unavailable"},
        ), mock.patch.object(
            market_sources, "_is_calendar_trading_day", return_value=True,
        ), mock.patch.object(
            market_sources, "_intraday_capture_due", return_value=fake_due,
        ), mock.patch.object(
            market_sources, "_tencent_amount_minutes",
            return_value=(now_dt.date().isoformat(), {"09:30": 100.0}),
        ), mock.patch.object(
            intraday_alerts, "retry_pending", return_value=0,
        ), mock.patch.object(
            intraday_alerts, "post_close_tier_audit",
        ), mock.patch.object(
            intraday_alerts, "on_tier_missing",
        ), mock.patch.object(
            intraday_alerts, "on_tier_healthy",
        ), mock.patch.object(
            intraday_alerts, "on_source_outage",
        ) as outage, mock.patch.object(
            market_sources.time, "monotonic",
            side_effect=lambda: real_monotonic() + 10_000.0,
        ):
            async def run():
                stop = asyncio.Event()
                task = asyncio.create_task(
                    market_sources.run_intraday_snapshot_scheduler(stop))
                await asyncio.sleep(0.2)
                stop.set()
                await asyncio.wait_for(task, timeout=5)
            asyncio.run(run())
        outage.assert_not_called()

    def test_scheduler_accepts_degraded_snapshot_with_complete_ths_tier(self):
        import time as time_mod
        from datetime import datetime as dt_cls
        real_monotonic = time_mod.monotonic
        now_dt = dt_cls.now().astimezone()
        fake_due = now_dt.replace(second=0, microsecond=0).strftime("%Y-%m-%d %H:%M")
        snapshot = {
            "status": "degraded",
            "generated_at": now_dt.isoformat(timespec="seconds"),
            "coverage": 80.0,
            "items": [{"name": "x"}],
            "stock_level": {"market": {
                "tier_method": "ths_market_v1",
                "super_large_net_yi": -40.0,
                "large_net_yi": -20.0,
                "mid_net_yi": 5.0,
                "small_net_yi": 8.0,
            }},
        }
        with mock.patch(
            "tgb_intraday_distiller.is_intraday_window", return_value=False,
        ), mock.patch.object(
            market_sources, "_run_tgb_intraday_sync",
        ), mock.patch.object(
            market_sources, "get_eastmoney_sector_fund_snapshot", return_value=snapshot,
        ), mock.patch.object(
            market_sources, "get_thsdk_auction_snapshot", return_value={"status": "unavailable"},
        ), mock.patch.object(
            market_sources, "_is_calendar_trading_day", return_value=True,
        ), mock.patch.object(
            market_sources, "_intraday_capture_due", return_value=fake_due,
        ), mock.patch.object(
            intraday_alerts, "retry_pending", return_value=0,
        ), mock.patch.object(
            intraday_alerts, "post_close_tier_audit",
        ), mock.patch.object(
            intraday_alerts, "on_tier_missing",
        ), mock.patch.object(
            intraday_alerts, "on_tier_healthy",
        ), mock.patch.object(
            intraday_alerts, "on_source_outage",
        ), mock.patch.object(
            intraday_alerts, "on_tier_captured",
        ) as tier_captured, mock.patch.object(
            fund_momentum, "on_tier_captured",
        ), mock.patch.object(
            market_sources.time, "monotonic",
            side_effect=lambda: real_monotonic() + 10_000.0,
        ):
            async def run():
                stop = asyncio.Event()
                task = asyncio.create_task(
                    market_sources.run_intraday_snapshot_scheduler(stop))
                await asyncio.sleep(0.3)
                stop.set()
                await asyncio.wait_for(task, timeout=5)
            asyncio.run(run())
        tier_captured.assert_called_once_with(
            now_dt.date().isoformat(), fake_due.split()[-1],
        )

    def test_retry_scan_does_not_delay_snapshot_capture(self):
        import time as time_mod
        from datetime import datetime as dt_cls
        real_monotonic = time_mod.monotonic
        now_dt = dt_cls.now().astimezone()
        fake_due = now_dt.replace(second=0, microsecond=0).strftime("%Y-%m-%d %H:%M")
        snapshot = {
            "status": "ready",
            "generated_at": now_dt.isoformat(timespec="seconds"),
            "coverage": 97.0,
            "items": [{"name": "x"}],
            "stock_level": {"market": {
                "tier_method": "ths_market_v1",
                "super_large_net_yi": 1.0,
                "large_net_yi": 2.0,
                "mid_net_yi": 3.0,
                "small_net_yi": 4.0,
            }},
        }
        retry_started = Event()
        release_retry = Event()
        snapshot_called = Event()

        def blocking_retry(_trade_date):
            retry_started.set()
            release_retry.wait(timeout=1)
            return 0

        def capture(*_args, **_kwargs):
            snapshot_called.set()
            return snapshot

        with mock.patch.object(
            market_sources, "get_eastmoney_sector_fund_snapshot", side_effect=capture,
        ), mock.patch.object(
            market_sources, "get_thsdk_auction_snapshot", return_value={"status": "unavailable"},
        ), mock.patch.object(
            market_sources, "_is_calendar_trading_day", return_value=True,
        ), mock.patch.object(
            market_sources, "_intraday_capture_due", return_value=fake_due,
        ), mock.patch.object(
            intraday_alerts, "retry_pending", side_effect=blocking_retry,
        ), mock.patch.object(
            intraday_alerts, "post_close_tier_audit",
        ), mock.patch.object(
            intraday_alerts, "on_tier_missing",
        ), mock.patch.object(
            intraday_alerts, "on_tier_healthy",
        ), mock.patch.object(
            intraday_alerts, "on_source_outage",
        ), mock.patch.object(
            intraday_alerts, "on_tier_captured",
        ), mock.patch.object(
            fund_momentum, "on_tier_captured",
        ), mock.patch.object(
            market_sources.time, "monotonic",
            side_effect=lambda: real_monotonic() + 10_000.0,
        ):
            async def run():
                stop = asyncio.Event()
                task = asyncio.create_task(
                    market_sources.run_intraday_snapshot_scheduler(stop))
                self.assertTrue(await asyncio.to_thread(retry_started.wait, 1))
                self.assertTrue(await asyncio.to_thread(snapshot_called.wait, 1))
                release_retry.set()
                stop.set()
                await asyncio.wait_for(task, timeout=5)

            try:
                asyncio.run(run())
            finally:
                release_retry.set()


class PostCloseSchedulerTest(unittest.TestCase):
    def test_audit_is_invoked_once_per_process_day_after_close(self):
        import time as time_mod
        from datetime import datetime as dt_cls

        fixed_now = dt_cls(2026, 10, 26, 16, 10).astimezone()

        class FixedDateTime(dt_cls):
            @classmethod
            def now(cls, tz=None):
                return fixed_now if tz is None else fixed_now.astimezone(tz)

        real_monotonic = time_mod.monotonic
        with mock.patch.object(market_sources, "datetime", FixedDateTime), \
                mock.patch.object(
                    market_sources, "_intraday_capture_due", return_value=None,
                ), mock.patch.object(
                    market_sources, "_is_calendar_trading_day", return_value=True,
                ), mock.patch.object(
                    market_sources,
                    "get_thsdk_auction_snapshot",
                    return_value={"status": "ready", "row_count": 1, "coverage": 100},
                ), mock.patch.object(
                    market_sources, "_INTRADAY_SCHEDULER_TICK_SECONDS", 0.01,
                ), mock.patch.object(
                    market_sources, "_INTRADAY_ALERT_RETRY_INTERVAL_SECONDS", 999,
                ), mock.patch.object(
                    intraday_alerts, "post_close_tier_audit",
                    return_value=True,
                ) as audit, mock.patch.object(
                    market_sources.time, "monotonic",
                    side_effect=lambda: real_monotonic() + 10_000.0,
                ):
            async def run():
                stop = asyncio.Event()
                task = asyncio.create_task(
                    market_sources.run_intraday_snapshot_scheduler(stop))
                await asyncio.sleep(0.1)
                stop.set()
                await asyncio.wait_for(task, timeout=5)

            asyncio.run(run())
        audit.assert_called_once_with("2026-10-26")


class EastmoneyClistHostRotationTest(unittest.TestCase):
    """东财 clist 域名轮换链（niuone 仓库引路，2026-10-20 实测 9 编号域活）。

    防单域名脉冲封锁（14:00 Remote end closed：同域重试全废换域即活）；
    族级封锁仍归 bkzj/ths 替补管（坑 #8），本链只做主源内加固。
    """

    DATE = "2026-10-20"

    def test_clist_hosts_chain_defined_with_delay_primary(self):
        hosts = market_sources._EASTMONEY_CLIST_HOSTS
        # 主域打头（延时报价但字段稳），编号域做轮换梯队，全部 https
        self.assertEqual(hosts[0], "https://push2delay.eastmoney.com")
        self.assertGreaterEqual(len(hosts), 3)
        self.assertTrue(all(h.startswith("https://") for h in hosts))

    def test_stock_level_retries_rotate_hosts(self):
        """板块成分股拉取：每次 attempt 换下一个域，而非同域死磕。"""
        from unittest.mock import patch

        calls: list[str] = []

        def fake_request_json(url, timeout=None, **kwargs):
            calls.append(url.split("/api")[0])
            if len(calls) < 3:  # 前两次（push2delay/1.push2）模拟瞬断
                raise ConnectionError("Remote end closed connection without response")
            return {"data": {"diff": [
                {"f12": "600001", "f14": "票A", "f62": 1e8,
                 "f66": 0.6e8, "f72": 0.4e8, "f78": -0.2e8, "f84": -0.8e8},
            ], "total": 1}}

        with patch.object(market_sources, "_request_json", side_effect=fake_request_json), \
             patch.object(market_sources, "_remaining_request_timeout", return_value=8), \
             patch.object(market_sources, "_unservable_boards", set()):
            result = market_sources._fetch_board_stock_flows(
                ["BK0475"], deadline=time.monotonic() + 10,
            )
        # 三次尝试落在三个不同域名，第三次成功
        self.assertEqual(calls, [
            "https://push2delay.eastmoney.com",
            "https://1.push2.eastmoney.com",
            "https://12.push2.eastmoney.com",
        ])
        self.assertIn("BK0475", result[0])

    def test_market_amount_minutes_fail_closed_when_one_market_all_hosts_down(self):
        """审查 #4 红线：单市全域名失败（含腾讯兑底也挂）必须上抛。"""
        from unittest.mock import patch

        def fake_request_json(url, timeout=None, **kwargs):
            if "0.399106" in url:  # 深市全域名失败
                raise ConnectionError("Remote end closed")
            return {"data": {"trends": ["2026-10-20 09:31,3300,3301,100000,100,1"]}}

        with patch.object(market_sources, "_request_json", side_effect=fake_request_json), \
                patch.object(market_sources, "_tencent_amount_minutes",
                             side_effect=ConnectionError("腾讯也挂")):
            with self.assertRaises(ValueError):
                market_sources._fetch_market_amount_minutes(self.DATE)

    @staticmethod
    def _tencent_payload(code: str, date_compact: str = "20261022"):
        return {
            "data": {
                code: {
                    "qt": ["市场", None, code, "3679.86"] + [None] * 26 + [f"{date_compact}113000"],
                    "data": {"date": "20261022", "data": [
                        "0930 3650.00 1000000 200000000000",
                        "0931 3651.00 1200000 250000000000",  # 当分钟 +500 亿
                    ]},
                },
            },
        }

    def test_market_amount_minutes_tencent_fallback(self):
        """东财全域名挂 → 腾讯分时兑底（2026-10-22 接入）：累计额差分转
        当分钟额，分钟键 HH:mm 口径与东财一致，两市校验逻辑沿用。"""
        from unittest.mock import patch

        def fake_request_json(url, timeout=None, **kwargs):
            raise ConnectionError("东财全挂")

        def fake_tencent(code):
            return ("2026-10-22", {"09:30": 2000.0, "09:31": 500.0})

        with patch.object(market_sources, "_request_json", side_effect=fake_request_json), \
                patch.object(market_sources, "_tencent_amount_minutes", side_effect=fake_tencent):
            session_date, minutes = market_sources._fetch_market_amount_minutes("2026-10-22")
        self.assertEqual(session_date, "2026-10-22")
        self.assertEqual(minutes, {"09:30": 4000.0, "09:31": 1000.0})  # 两市各翻倍

    def test_market_amount_minutes_tencent_wrong_date_rejected(self):
        """腾讯兑底非请求日（节假日返回最近交易日）同样被两市日期校验拦截。"""
        from unittest.mock import patch

        def fake_request_json(url, timeout=None, **kwargs):
            raise ConnectionError("东财全挂")

        def fake_tencent(code):
            return ("2026-10-21", {"09:30": 2000.0})

        with patch.object(market_sources, "_request_json", side_effect=fake_request_json), \
                patch.object(market_sources, "_tencent_amount_minutes", side_effect=fake_tencent):
            with self.assertRaises(ValueError):
                market_sources._fetch_market_amount_minutes("2026-10-22")

    def test_tencent_amount_minutes_diffing(self):
        """腾讯原始解析：累计额差分 + 交易日截取 + 行格式异常跳过（走 emhttp 单源多域）。"""
        from unittest.mock import patch
        import emhttp

        payload = self._tencent_payload("sh000001")
        with patch.object(emhttp, "get_tx_minute_json", return_value=payload) as fake_tx:
            date, minutes = market_sources._tencent_amount_minutes("sh000001")
        fake_tx.assert_called_once_with("sh000001", timeout=8)
        self.assertEqual(date, "2026-10-22")
        self.assertEqual(minutes, {"09:30": 2000.0, "09:31": 500.0})


class TierThsCutoverGateTest(unittest.TestCase):
    """换源日期闸（2026-10-22 拍板：ths 单源主采，东财踢出曲线链）。

    新档（>=2026-10-22）：只认 market.tier_method=ths_market_v1 注入四档；
    东财 union 残值/bkzj/ths fallback 块都不再作为曲线源（断线披露）。
    历史档（<2026-10-22）：沿用旧三级优先级兼容读取（不造假回填）。
    """

    def _snapshot(self, trade_date, market=None, fallback=None, ths=None):
        return {
            "trade_date": trade_date,
            "items": [],
            "stock_level": {"method": "stock_level_union_v4", "market": market or {}},
            **({"stock_level_fallback": fallback} if fallback else {}),
            **({"stock_level_fallback_ths": ths} if ths else {}),
        }

    def test_post_cutover_ths_injection_wins(self):
        snap = self._snapshot(
            "2026-10-22",
            market={"tier_method": "ths_market_v1", "total_boards": 1,
                    "covered_boards": 1, "super_large_net_yi": -55.16,
                    "large_net_yi": -60.0, "mid_net_yi": 30.0, "small_net_yi": 80.0},
        )
        summary = market_sources._summarize_snapshot(snap)
        self.assertEqual(summary["tier_source"], "ths_market_v1")
        self.assertEqual(summary["tier_totals"]["super_large_net_yi"], -55.16)

    def test_post_cutover_union_values_rejected(self):
        """换源后东财 union 四档（无 tier_method）不入曲线——宁可缺档披露。"""
        snap = self._snapshot(
            "2026-10-23",
            market={"covered_boards": 78, "total_boards": 80,
                    "super_large_net_yi": -59.66, "large_net_yi": -85.51,
                    "mid_net_yi": 30.0, "small_net_yi": 20.0},
            fallback={"method": "industry_partition_v1",
                      "super_large_net_yi": -54.9},
        )
        summary = market_sources._summarize_snapshot(snap)
        self.assertIsNone(summary["tier_source"])
        self.assertIsNone(summary["tier_totals"])

    def test_pre_cutover_legacy_priority_preserved(self):
        """历史档（换源前）旧三级优先级不变：bkzj 优先于 ths。"""
        snap = self._snapshot(
            "2026-10-21",
            market={"covered_boards": 63, "total_boards": 80},
            fallback={"method": "industry_partition_v1",
                      "super_large_net_yi": -54.9, "large_net_yi": -69.5,
                      "mid_net_yi": -35.7, "small_net_yi": 155.4},
            ths={"method": "ths_market_v1", "super_large_net_yi": -999.0},
        )
        summary = market_sources._summarize_snapshot(snap)
        self.assertEqual(summary["tier_source"], "industry_partition_v1")
        self.assertEqual(summary["tier_totals"]["super_large_net_yi"], -54.9)

    def test_cutover_day_boundary_inclusive(self):
        """换源日当天档即受闸门约束（>=2026-10-22 含当日）。"""
        snap = self._snapshot("2026-10-22", market={"covered_boards": 70, "total_boards": 80,
                                                    "super_large_net_yi": 1.0})
        summary = market_sources._summarize_snapshot(snap)
        self.assertIsNone(summary["tier_source"])

    def test_cutover_day_legacy_ths_block_unifies_curve(self):
        """换源日当天档（注入上线前落的）读 fallback_ths 块——全天 THS 口径，
        消除同日东财残值/THS 混画 400 亿台阶（2026-10-22 实测现场）。"""
        snap = self._snapshot(
            "2026-10-22",
            market={"covered_boards": 63, "total_boards": 80,
                    "super_large_net_yi": -174.2},  # 东财残值
            ths={"method": "ths_market_v1",
                 "super_large_net_yi": -428.9, "large_net_yi": -300.0,
                 "mid_net_yi": 50.0, "small_net_yi": 250.0},
        )
        summary = market_sources._summarize_snapshot(snap)
        self.assertEqual(summary["tier_source"], "ths_market_v1")
        self.assertEqual(summary["tier_totals"]["super_large_net_yi"], -428.9)
