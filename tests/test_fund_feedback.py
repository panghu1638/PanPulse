"""盘中资金正向反馈测试（2026-11-12）。"""
from __future__ import annotations

import json
import unittest
from datetime import datetime
from unittest import mock

import fund_feedback as ff
import tushare_client as tc


def at(hhmm: str, day: int = 12) -> datetime:
    hour, minute = (int(part) for part in hhmm.split(":"))
    return datetime(2026, 11, day, hour, minute)


def index_row(
    name: str,
    drawdown: float,
    vs_open: float = 0.4,
) -> dict:
    return {
        "code": name,
        "name": name,
        "open": 100.0,
        "high": 101.0,
        "high_time": "10:17",
        "last": 100.0 * (1 + drawdown / 100),
        "drawdown_pct": drawdown,
        "vs_open_pct": vs_open,
        "below_open": vs_open < 0,
    }


def indexes(
    drawdowns: tuple[float, float, float] = (-0.05, -0.08, -0.10),
    vs_opens: tuple[float, float, float] = (0.4, 0.5, 0.3),
) -> list[dict]:
    names = ("上证指数", "深证成指", "创业板指")
    return [
        index_row(name, drawdown, vs_open)
        for name, drawdown, vs_open in zip(names, drawdowns, vs_opens)
    ]


SERIES_1112 = [
    ("09:30", 6.9),
    ("09:40", -14.5),
    ("09:50", -53.4),
    ("10:00", -39.5),
    ("10:10", 17.1),
    ("10:20", 85.8),
    ("10:30", 102.1),
    ("10:40", 85.5),
    ("10:50", 49.8),
    ("11:00", 20.6),
    ("11:10", 18.0),
    ("11:20", -21.0),
    ("11:30", -56.0),
    ("13:10", -203.0),
    ("15:00", -664.5),
]

BREADTH_1112_1020 = {
    "as_of": "10:20",
    "up": 41,
    "broken": 13,
    "broken_rate": 24.1,
    "up_10m_ago": 39,
    "up_30m_ago": 30,
    "broken_rate_30m_ago": 21.1,
    "peak_up": 41,
    "buckets": [
        {"bucket": "09:50", "up": 30, "broken": 8, "broken_rate": 21.1},
        {"bucket": "10:00", "up": 33, "broken": 10, "broken_rate": 23.3},
        {"bucket": "10:10", "up": 39, "broken": 10, "broken_rate": 20.4},
        {"bucket": "10:15", "up": 41, "broken": 11, "broken_rate": 21.2},
        {"bucket": "10:20", "up": 41, "broken": 13, "broken_rate": 24.1},
    ],
}

BREADTH_1112_1050 = {
    "as_of": "10:50",
    "up": 40,
    "broken": 17,
    "broken_rate": 29.8,
    "up_10m_ago": 41,
    "up_30m_ago": 39,
    "broken_rate_30m_ago": 26.8,
    "peak_up": 44,
    "buckets": [
        {"bucket": "10:30", "up": 40, "broken": 14, "broken_rate": 25.9},
        {"bucket": "10:40", "up": 41, "broken": 15, "broken_rate": 26.8},
        {"bucket": "10:50", "up": 40, "broken": 17, "broken_rate": 29.8},
    ],
}

HEALTHY_BREADTH = {
    "as_of": "10:20",
    "up": 50,
    "broken": 11,
    "broken_rate": 18.0,
    "up_10m_ago": 45,
    "up_30m_ago": 40,
    "broken_rate_30m_ago": 20.0,
    "peak_up": 50,
    "buckets": [
        {"bucket": "10:20", "up": 50, "broken": 11, "broken_rate": 18.0},
    ],
}

SECTOR_STRONG = {
    "as_of": "10:20",
    "strong_count": 27,
    "top": {
        "sector": "半导体概念",
        "net_yi": 98.81,
        "pct_chg": 2.3,
        "up_ratio": 79.8,
    },
}

HEALTHY_SERIES = [
    ("09:50", 10.0),
    ("10:00", 20.0),
    ("10:10", 35.0),
    ("10:20", 60.0),
]


class ClassifyFundFeedbackTest(unittest.TestCase):
    def test_1112_1020_is_watch_due_to_broken_rate(self):
        result = ff.classify_fund_feedback(
            SERIES_1112,
            indexes(),
            BREADTH_1112_1020,
            SECTOR_STRONG,
            now=at("10:20"),
        )
        self.assertEqual(result["stage"], "inflow_watch")
        self.assertEqual(result["rise_steps"], 3)
        self.assertTrue(any("+3.0pp" in gap for gap in result["gaps"]))
        self.assertEqual(result["actions"], [])

    def test_healthy_four_legs_confirm(self):
        result = ff.classify_fund_feedback(
            HEALTHY_SERIES,
            indexes(),
            HEALTHY_BREADTH,
            SECTOR_STRONG,
            now=at("10:20"),
        )
        self.assertEqual(result["stage"], "inflow_confirm")
        self.assertTrue(any("持有强趋" in action for action in result["actions"]))
        self.assertTrue(any("四腿共振" in reason for reason in result["reasons"]))
        self.assertFalse(result["gaps"])

    def test_missing_breadth_caps_at_watch(self):
        result = ff.classify_fund_feedback(
            HEALTHY_SERIES,
            indexes(),
            None,
            SECTOR_STRONG,
            now=at("10:20"),
        )
        self.assertEqual(result["stage"], "inflow_watch")
        self.assertTrue(any("涨停广度" in gap for gap in result["gaps"]))

    def test_missing_sector_caps_at_watch(self):
        result = ff.classify_fund_feedback(
            HEALTHY_SERIES,
            indexes(),
            HEALTHY_BREADTH,
            None,
            now=at("10:20"),
        )
        self.assertEqual(result["stage"], "inflow_watch")
        self.assertTrue(any("板块" in gap for gap in result["gaps"]))

    def test_missing_index_caps_at_watch(self):
        result = ff.classify_fund_feedback(
            HEALTHY_SERIES,
            [],
            HEALTHY_BREADTH,
            SECTOR_STRONG,
            now=at("10:20"),
        )
        self.assertEqual(result["stage"], "inflow_watch")
        self.assertTrue(any("指数分时" in gap for gap in result["gaps"]))

    def test_weak_index_caps_at_watch(self):
        result = ff.classify_fund_feedback(
            HEALTHY_SERIES,
            indexes(vs_opens=(-0.2, 0.1, -0.3)),
            HEALTHY_BREADTH,
            SECTOR_STRONG,
            now=at("10:20"),
        )
        self.assertEqual(result["stage"], "inflow_watch")
        self.assertTrue(any("2/3" in gap for gap in result["gaps"]))

    def test_1019_does_not_confirm(self):
        result = ff.classify_fund_feedback(
            HEALTHY_SERIES,
            indexes(),
            HEALTHY_BREADTH,
            SECTOR_STRONG,
            now=at("10:19"),
        )
        self.assertEqual(result["stage"], "inflow_watch")
        self.assertTrue(any("10:20 前只观察" in gap for gap in result["gaps"]))

    def test_sparse_thirty_minute_buckets_are_not_consecutive(self):
        series = [
            ("09:30", 10.0),
            ("10:00", 30.0),
            ("10:30", 50.0),
            ("11:00", 70.0),
        ]
        result = ff.classify_fund_feedback(
            series,
            indexes(),
            HEALTHY_BREADTH,
            SECTOR_STRONG,
            now=at("11:00"),
        )
        self.assertNotEqual(result["stage"], "inflow_confirm")
        self.assertFalse(result["rise_steps"])

    def test_positive_cross_with_sparse_gap_has_no_zero_step_copy(self):
        result = ff.classify_fund_feedback(
            [("09:50", -10.0), ("10:20", 30.0)],
            indexes(),
            HEALTHY_BREADTH,
            SECTOR_STRONG,
            now=at("10:20"),
        )
        self.assertEqual(result["stage"], "inflow_watch")
        self.assertIsNone(result["rise_steps"])
        self.assertEqual(result["trigger_bucket"], "09:50")
        self.assertAlmostEqual(result["trigger_yi"], -10.0)

    def test_1112_1050_is_overheat(self):
        result = ff.classify_fund_feedback(
            SERIES_1112,
            indexes(),
            BREADTH_1112_1050,
            SECTOR_STRONG,
            now=at("10:50"),
        )
        self.assertEqual(result["stage"], "overheat")
        self.assertTrue(any("停止追高" in action for action in result["actions"]))
        self.assertAlmostEqual(result["peak_net_yi"], 102.1)
        self.assertAlmostEqual(result["current_net_yi"], 49.8)
        self.assertAlmostEqual(result["giveback_pct"], 51.2, places=1)
        self.assertEqual(result["trigger_bucket"], "10:30")
        self.assertAlmostEqual(result["trigger_yi"], 102.1)

    def test_overheat_requires_above_open_index(self):
        result = ff.classify_fund_feedback(
            SERIES_1112,
            indexes(drawdowns=(-0.8, -1.1, -1.4), vs_opens=(-0.6, -0.8, 0.2)),
            BREADTH_1112_1050,
            SECTOR_STRONG,
            now=at("10:50"),
        )
        self.assertEqual(result["stage"], "none")
        self.assertEqual(result["stage_label"], "未见正反馈")
        self.assertTrue(any("指数" in gap for gap in result["gaps"]))

    def test_overheat_allows_mild_index_pullback(self):
        result = ff.classify_fund_feedback(
            SERIES_1112,
            indexes(
                drawdowns=(-0.23, -0.77, -1.30),
                vs_opens=(0.47, 0.57, 1.05),
            ),
            BREADTH_1112_1050,
            SECTOR_STRONG,
            now=at("10:50"),
        )
        self.assertEqual(result["stage"], "overheat")
        self.assertTrue(any("停止追高" in action for action in result["actions"]))
        self.assertTrue(any("回撤" in reason for reason in result["reasons"]))

    def test_1040_giveback_below_twenty_is_not_overheat(self):
        result = ff.classify_fund_feedback(
            SERIES_1112,
            indexes(),
            BREADTH_1112_1050,
            SECTOR_STRONG,
            now=at("10:40"),
        )
        self.assertEqual(result["stage"], "none")

    def test_before_ten_is_none(self):
        result = ff.classify_fund_feedback(
            [("09:30", 10.0), ("09:50", 30.0)],
            indexes(),
            HEALTHY_BREADTH,
            SECTOR_STRONG,
            now=at("09:50"),
        )
        self.assertEqual(result["stage"], "none")

    def test_empty_series_is_unavailable(self):
        result = ff.classify_fund_feedback([], indexes(), now=at("10:20"))
        self.assertEqual(result["stage"], "unavailable")
        self.assertTrue(result["gaps"])

    def test_small_peak_outflow_giveback_pct_is_none(self):
        # 2026-12-16 实盘：09:30 微脉冲 +19.31 → 10:30 -150.04 不得返回 giveback_pct=877.0
        result = ff.classify_fund_feedback(
            [("09:30", 19.31), ("09:40", -26.75), ("10:30", -150.04)],
            indexes(),
            now=at("10:30"),
        )
        self.assertEqual(result["stage"], "none")
        self.assertIsNone(result["giveback_pct"])

    def test_single_point_series_does_not_crash(self):
        result = ff.classify_fund_feedback(
            [("10:20", 80.0)],
            indexes(),
            HEALTHY_BREADTH,
            SECTOR_STRONG,
            now=at("10:20"),
        )
        self.assertEqual(result["stage"], "none")

    def test_missing_thirty_minute_breadth_caps_at_watch(self):
        breadth = {**HEALTHY_BREADTH, "up_30m_ago": None}
        result = ff.classify_fund_feedback(
            HEALTHY_SERIES,
            indexes(),
            breadth,
            SECTOR_STRONG,
            now=at("10:20"),
        )
        self.assertEqual(result["stage"], "inflow_watch")
        self.assertTrue(any("10/30 分钟前" in gap for gap in result["gaps"]))


class FirstInflowCaseTest(unittest.TestCase):
    def test_1112_case_is_fade(self):
        case = ff._first_inflow_case(SERIES_1112)
        self.assertIsNotNone(case)
        self.assertEqual(case["trigger_bucket"], "10:20")
        self.assertAlmostEqual(case["trigger_yi"], 85.8)
        self.assertEqual(case["peak_bucket"], "10:30")
        self.assertEqual(case["close_bucket"], "15:00")
        self.assertEqual(case["outcome"], "高位回落")

    def test_1104_case_continues(self):
        series = [
            ("13:10", -18.0),
            ("13:20", -16.0),
            ("13:30", 29.4),
            ("13:40", 198.5),
            ("14:00", 485.0),
            ("15:00", 950.1),
        ]
        case = ff._first_inflow_case(series)
        self.assertIsNotNone(case)
        self.assertEqual(case["trigger_bucket"], "13:40")
        self.assertEqual(case["peak_bucket"], "15:00")
        self.assertEqual(case["close_bucket"], "15:00")
        self.assertEqual(case["outcome"], "延续流入")

    def test_select_cases_prefers_similar_time_and_scale(self):
        cases = [
            {"trade_date": "2026-11-11", "trigger_bucket": "13:30",
             "trigger_yi": 190.6, "peak_yi": 459.2, "outcome": "延续流入"},
            {"trade_date": "2026-11-09", "trigger_bucket": "10:20",
             "trigger_yi": 366.2, "peak_yi": 366.2, "outcome": "高位回落"},
            {"trade_date": "2026-10-16", "trigger_bucket": "10:50",
             "trigger_yi": 94.0, "peak_yi": 173.8, "close_yi": -13.3,
             "outcome": "高位回落"},
            {"trade_date": "2026-10-20", "trigger_bucket": "11:00",
             "trigger_yi": 54.1, "peak_yi": 54.1, "close_yi": -88.0,
             "outcome": "高位回落"},
            {"trade_date": "2026-11-02", "trigger_bucket": "11:10",
             "trigger_yi": 79.8, "peak_yi": 337.4, "close_yi": 327.5,
             "outcome": "延续流入"},
        ]
        reference = {
            "ref_bucket": "10:20", "ref_value": 85.8, "ref_peak": 102.1,
            "ref_trigger": 85.8,
        }
        selected = ff._select_cases(cases, reference, "inflow_watch")
        self.assertEqual(
            [case["trade_date"] for case in selected],
            ["2026-10-16", "2026-10-20"],
        )
        self.assertTrue(all(case["match_quality"] for case in selected))

    def test_tail_does_not_force_large_positive_case(self):
        cases = [
            {"trade_date": "2026-10-20", "trigger_bucket": "11:00",
             "trigger_yi": 54.1, "peak_yi": 54.1, "close_yi": -88.0,
             "outcome": "高位回落"},
            {"trade_date": "2026-10-21", "trigger_bucket": "13:10",
             "trigger_yi": 31.3, "peak_yi": 115.2, "close_yi": -80.8,
             "outcome": "高位回落"},
            {"trade_date": "2026-11-11", "trigger_bucket": "13:30",
             "trigger_yi": 190.6, "peak_yi": 459.2, "close_yi": 459.2,
             "outcome": "延续流入"},
        ]
        reference = {
            "ref_bucket": "15:00", "ref_value": -664.5, "ref_peak": 102.1,
            "ref_trigger": 85.8,
        }
        selected = ff._select_cases(cases, reference, "none")
        self.assertEqual(
            [case["trade_date"] for case in selected],
            ["2026-10-20", "2026-10-21"],
        )
        self.assertNotIn(
            "2026-11-11", [case["trade_date"] for case in selected],
        )

    def test_sparse_series_has_no_case(self):
        series = [
            ("10:00", 10.0),
            ("10:30", 30.0),
            ("11:00", 50.0),
            ("11:30", 70.0),
            ("15:00", 90.0),
        ]
        self.assertIsNone(ff._first_inflow_case(series))


class HistoricalCasesTest(unittest.TestCase):
    class _FakeConn:
        def __init__(self, dates):
            self.dates = dates
            self.query = ""
            self.params = ()

        def execute(self, query, params):
            self.query = query
            self.params = params
            return self

        def fetchall(self):
            return [(date,) for date in self.dates]

        def close(self):
            return None

    def setUp(self):
        ff._historical_cases.cache_clear()
        with tc._cache_lock:
            tc._cache.clear()

    def test_identical_day_reuses_history_without_requerying(self):
        conn = self._FakeConn([])
        with mock.patch.object(ff, "get_conn", return_value=conn) as factory:
            ff._historical_cases("2026-11-12")
            ff._historical_cases("2026-11-12")
        self.assertEqual(factory.call_count, 1)

    def test_history_cache_survives_lru_invalidation(self):
        with mock.patch.object(ff, "get_conn", return_value=self._FakeConn([])):
            ff._historical_cases("2026-11-12")
        ff._historical_cases.cache_clear()
        with mock.patch.object(
            ff, "get_conn", side_effect=AssertionError("cache miss")
        ):
            cached = ff._historical_cases("2026-11-12")
        self.assertEqual(cached["status"], "insufficient")

    def test_counts_ten_cases_five_five_zero(self):
        dates = [f"2026-10-{day:02d}" for day in range(1, 11)]
        dates.append("2026-11-12")
        series_by_date = {}
        for index, date in enumerate(dates[:-1]):
            close = 100.0 if index < 5 else 10.0
            series_by_date[date] = [
                ("09:50", 10.0),
                ("10:00", 20.0),
                ("10:10", 30.0),
                ("10:20", 60.0),
                ("15:00", close),
            ]
        conn = self._FakeConn(dates)
        with mock.patch.object(ff, "get_conn", return_value=conn), \
             mock.patch.object(
                 ff, "_series_for_date",
                 side_effect=lambda date, cutoff_hhmm=None: series_by_date[date],
             ):
            summary = ff._historical_cases("2026-11-12")

        self.assertEqual(summary["n"], 10)
        self.assertEqual(summary["continued_n"], 5)
        self.assertEqual(summary["fade_n"], 5)
        self.assertEqual(summary["range_n"], 0)
        self.assertEqual(summary["scope"], "fund_leg")
        self.assertEqual(summary["status"], "ok")
        self.assertNotIn(
            "2026-11-12",
            [case["trade_date"] for case in summary["cases"]],
        )
        self.assertEqual(
            {case["outcome"] for case in summary["cases"]},
            {"延续流入", "高位回落"},
        )

    def test_fewer_than_eight_is_insufficient(self):
        dates = ["2026-10-01", "2026-10-02"]
        conn = self._FakeConn(dates)
        with mock.patch.object(ff, "get_conn", return_value=conn), \
             mock.patch.object(
                 ff, "_series_for_date",
                 return_value=[
                     ("09:50", 10.0),
                     ("10:00", 20.0),
                     ("10:10", 30.0),
                     ("10:20", 60.0),
                     ("15:00", 100.0),
                 ],
             ):
            summary = ff._historical_cases("2026-11-12")
        self.assertEqual(summary["n"], 2)
        self.assertEqual(summary["status"], "insufficient")


class BreadthAndSectorTest(unittest.TestCase):
    def test_breadth_aligns_ten_and_thirty_minutes(self):
        snapshot = {
            "buckets": [
                {"bucket": "2026-11-12 09:50", "up": 30, "broken": 8,
                 "broken_rate": 0.2105, "new_broken": 2},
                {"bucket": "2026-11-12 10:10", "up": 39, "broken": 10,
                 "broken_rate": 0.2041, "new_broken": 2},
                {"bucket": "2026-11-12 10:20", "up": 41, "broken": 13,
                 "broken_rate": 0.2407, "new_broken": 3},
            ],
        }
        result = ff._breadth_for(
            "2026-11-12", "10:20", at("10:20"), snapshot=snapshot,
        )
        self.assertIsNotNone(result)
        self.assertEqual(result["up"], 41)
        self.assertEqual(result["up_10m_ago"], 39)
        self.assertEqual(result["up_30m_ago"], 30)
        self.assertAlmostEqual(result["broken_rate"], 24.1, places=1)
        self.assertAlmostEqual(result["broken_rate_30m_ago"], 21.1, places=1)

    def test_breadth_stale_bucket_is_none(self):
        snapshot = {
            "buckets": [
                {"bucket": "2026-11-12 10:00", "up": 33, "broken": 10,
                 "broken_rate": 0.2326, "new_broken": 2},
            ],
        }
        self.assertIsNone(
            ff._breadth_for(
                "2026-11-12", "10:20", at("10:20"), snapshot=snapshot,
            )
        )

    def test_sector_resonance_reads_latest_aligned_snapshot(self):
        payload = {
            "status": "ready",
            "items": [
                {"sector": "半导体概念", "today_net_yi": 98.8,
                 "pct_chg": 2.3, "up_ratio": 79.8},
                {"sector": "银行", "today_net_yi": 30.0,
                 "pct_chg": 0.4, "up_ratio": 55.0},
                {"sector": "无涨幅", "today_net_yi": 20.0,
                 "pct_chg": None, "up_ratio": 70.0},
            ],
        }

        class _FakeConn:
            def execute(self, query, params):
                self.params = params
                return self

            def fetchone(self):
                return ("2026-11-12 10:20", json.dumps(payload))

            def close(self):
                return None

        with mock.patch.object(ff, "get_conn", return_value=_FakeConn()):
            result = ff._sector_for("2026-11-12", "10:20")

        self.assertEqual(result["strong_count"], 1)
        self.assertEqual(result["top"]["sector"], "半导体概念")
        self.assertEqual(result["as_of"], "10:20")


class BuildFeedbackTest(unittest.TestCase):
    def setUp(self):
        ff._historical_cases.cache_clear()

    def test_build_uses_asof_cutoff_and_attaches_block(self):
        cutoffs = []

        def series(_trade_date: str, cutoff_hhmm: str | None = None):
            cutoffs.append(cutoff_hhmm)
            return [
                (bucket, value) for bucket, value in SERIES_1112
                if cutoff_hhmm is None or bucket <= cutoff_hhmm
            ]

        with mock.patch.object(ff, "_series_for_date", side_effect=series), \
             mock.patch.object(ff, "_indexes_for", return_value=indexes()), \
             mock.patch.object(ff, "_limit_snapshot", return_value={}), \
             mock.patch.object(
                 ff, "_breadth_for", return_value=BREADTH_1112_1020,
             ), mock.patch.object(
                 ff, "_sector_for", return_value=SECTOR_STRONG,
             ), mock.patch.object(
                 ff, "_historical_cases",
                 return_value={
                     "status": "ok", "n": 10, "continued_n": 5,
                     "fade_n": 5, "range_n": 0, "scope": "fund_leg",
                     "cases": [],
                 },
             ):
            payload = ff.build_fund_feedback(
                "2026-11-12", now=at("10:20"),
            )

        self.assertEqual(cutoffs, ["10:20"])
        self.assertEqual(payload["stage"], "inflow_watch")
        self.assertEqual(payload["current_bucket"], "10:20")
        self.assertEqual(payload["case_summary"]["scope"], "fund_leg")
        self.assertEqual(payload["case_summary"]["n"], 10)

    def test_historical_day_without_index_is_unavailable(self):
        with mock.patch.object(
                 ff, "_series_for_date", return_value=SERIES_1112,
             ), mock.patch.object(ff, "_indexes_for") as index_factory, \
             mock.patch.object(
                 ff, "_historical_cases",
                 return_value={
                     "status": "insufficient", "n": 0, "continued_n": 0,
                     "fade_n": 0, "range_n": 0, "scope": "fund_leg",
                     "cases": [],
                 },
             ):
            payload = ff.build_fund_feedback(
                "2026-11-11", now=at("21:00"),
            )
        index_factory.assert_not_called()
        self.assertEqual(payload["stage"], "unavailable")
        self.assertEqual(payload["reason"], "index_history_unavailable")
        self.assertTrue(payload["cases"] == [])

    def test_build_attaches_similar_cases_with_labels(self):
        cases = [
            {"trade_date": "2026-11-09", "trigger_bucket": "10:20",
             "trigger_yi": 366.2, "peak_yi": 366.2, "close_yi": 283.8,
             "outcome": "高位回落"},
            {"trade_date": "2026-10-16", "trigger_bucket": "10:50",
             "trigger_yi": 94.0, "peak_yi": 173.8, "close_yi": -13.3,
             "outcome": "高位回落"},
            {"trade_date": "2026-10-20", "trigger_bucket": "11:00",
             "trigger_yi": 54.1, "peak_yi": 54.1, "close_yi": -88.0,
             "outcome": "高位回落"},
            {"trade_date": "2026-11-02", "trigger_bucket": "11:10",
             "trigger_yi": 79.8, "peak_yi": 337.4, "close_yi": 327.5,
             "outcome": "延续流入"},
        ]
        with mock.patch.object(
                 ff, "_series_for_date", return_value=SERIES_1112,
             ), mock.patch.object(ff, "_indexes_for", return_value=indexes()), \
             mock.patch.object(ff, "_limit_snapshot", return_value={}), \
             mock.patch.object(
                 ff, "_breadth_for", return_value=BREADTH_1112_1020,
             ), mock.patch.object(
                 ff, "_sector_for", return_value=SECTOR_STRONG,
             ), mock.patch.object(ff, "_historical_cases", return_value={
                 "status": "ok", "n": 10, "continued_n": 5,
                 "fade_n": 5, "range_n": 0, "scope": "fund_leg",
                 "cases": cases,
             }):
            payload = ff.build_fund_feedback(
                "2026-11-12", now=at("10:20"),
            )

        self.assertEqual(
            [case["trade_date"] for case in payload["cases"]],
            ["2026-10-20", "2026-10-16"],
        )
        self.assertTrue(all(
            case["match_quality"] and "match_note" in case
            for case in payload["cases"]
        ))

    def test_series_error_degrades(self):
        with mock.patch.object(
                 ff, "_series_for_date", side_effect=RuntimeError("db"),
             ):
            payload = ff.build_fund_feedback(
                "2026-11-12", now=at("10:20"),
            )
        self.assertEqual(payload["status"], "degraded")
        self.assertEqual(payload["stage"], "unavailable")

    def test_build_1050_prefers_10_20(self):
        cases = [
            {"trade_date": "2026-10-16", "trigger_bucket": "10:50",
             "trigger_yi": 94.0, "peak_yi": 173.8, "close_yi": -13.3,
             "outcome": "高位回落"},
            {"trade_date": "2026-10-20", "trigger_bucket": "11:00",
             "trigger_yi": 54.1, "peak_yi": 54.1, "close_yi": -88.0,
             "outcome": "高位回落"},
        ]
        with mock.patch.object(
                 ff, "_series_for_date", return_value=SERIES_1112,
             ), mock.patch.object(ff, "_indexes_for", return_value=indexes()), \
             mock.patch.object(ff, "_limit_snapshot", return_value={}), \
             mock.patch.object(
                 ff, "_breadth_for", return_value=BREADTH_1112_1050,
             ), mock.patch.object(
                 ff, "_sector_for", return_value=SECTOR_STRONG,
             ), mock.patch.object(ff, "_historical_cases", return_value={
                 "status": "ok", "n": 10, "continued_n": 5,
                 "fade_n": 5, "range_n": 0, "scope": "fund_leg",
                 "cases": cases,
             }):
            payload = ff.build_fund_feedback(
                "2026-11-12", now=at("10:50"),
            )

        self.assertEqual(payload["stage"], "overheat")
        self.assertEqual(
            [case["trade_date"] for case in payload["cases"]],
            ["2026-10-20", "2026-10-16"],
        )

    def test_breadth_and_sector_failure_caps_at_watch(self):
        with mock.patch.object(
                 ff, "_series_for_date", return_value=HEALTHY_SERIES,
             ), mock.patch.object(ff, "_indexes_for", return_value=indexes()), \
             mock.patch.object(ff, "_limit_snapshot", return_value={}), \
             mock.patch.object(
                 ff, "_breadth_for", side_effect=RuntimeError("breadth"),
             ), mock.patch.object(
                 ff, "_sector_for", side_effect=RuntimeError("sector"),
             ), mock.patch.object(
                 ff, "_historical_cases",
                 return_value={
                     "status": "insufficient", "n": 0, "continued_n": 0,
                     "fade_n": 0, "range_n": 0, "scope": "fund_leg",
                     "cases": [],
                 },
             ):
            payload = ff.build_fund_feedback(
                "2026-11-12", now=at("10:20"),
            )
        self.assertEqual(payload["stage"], "inflow_watch")
        self.assertTrue(any("涨停广度" in gap for gap in payload["gaps"]))
        self.assertTrue(any("板块" in gap for gap in payload["gaps"]))


if __name__ == "__main__":
    unittest.main()
