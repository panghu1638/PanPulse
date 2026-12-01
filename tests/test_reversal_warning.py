"""盘中接力失败/冲高回落预警测试（2026-11-12）。"""
from __future__ import annotations

import json
import sqlite3
import unittest
from datetime import datetime
from unittest import mock

import reversal_warning as rw


def prev_day(**overrides):
    value = {
        "trade_date": "2026-11-11",
        "limit_up": 85,
        "up_ratio": 63.5,
        "close_width": 85,
        "is_strong": True,
    }
    value.update(overrides)
    return value


def open_reception(count=11, close_width=85):
    return {
        "first_bucket": "2026-11-12 09:25",
        "count": count,
        "ratio": round(count / close_width, 4),
    }


def index_row(name="上证指数", open_=3673.06, high=3698.98,
              last=3689.35, high_time="10:17"):
    return {
        "name": name,
        "open": open_,
        "high": high,
        "high_time": high_time,
        "last": last,
        "drawdown_pct": round((last / high - 1) * 100, 2),
        "vs_open_pct": round((last / open_ - 1) * 100, 2),
        "below_open": last < open_,
    }


def ecology(peak=47, current=46, broken=19, rate=0.292,
            at_high=0.212, new30=5):
    return {
        "peak_up": peak,
        "current_up": current,
        "current_broken": broken,
        "broken_rate": rate,
        "broken_rate_at_high": at_high,
        "broken_rate_delta_pp": round((rate - at_high) * 100, 1),
        "new_broken_30m": new30,
    }


class ClassifyStageTest(unittest.TestCase):
    def at(self, hhmm):
        hour, minute = (int(part) for part in hhmm.split(":"))
        return datetime(2026, 11, 12, hour, minute)

    def test_watch_requires_strong_prev_and_weak_open(self):
        result = rw.classify_stage(
            prev_day=prev_day(),
            open_reception=open_reception(),
            indexes=[index_row()],
            limit_ecology=ecology(),
            main_net_yi=None,
            now=self.at("09:35"),
        )
        self.assertEqual(result["stage"], "watch")

    def test_weak_open_alone_is_not_warn(self):
        result = rw.classify_stage(
            prev_day=prev_day(),
            open_reception=open_reception(),
            indexes=[index_row()],
            limit_ecology=ecology(),
            main_net_yi=None,
            now=self.at("10:45"),
        )
        self.assertEqual(result["stage"], "watch")

    def test_warn_at_1045_with_two_index_drawdowns(self):
        result = rw.classify_stage(
            prev_day=prev_day(),
            open_reception=open_reception(),
            indexes=[
                index_row("上证指数", last=3689.35),
                index_row("深证成指", open_=11361.82, high=11514.67, last=11437.41),
                index_row("创业板指", open_=2559.16, high=2619.92, last=2590.34),
            ],
            limit_ecology=ecology(),
            main_net_yi=+20.6,
            now=self.at("10:45"),
        )
        self.assertEqual(result["stage"], "warn")
        self.assertTrue(any("回撤" in reason for reason in result["reasons"]))

    def test_confirm_at_1310(self):
        result = rw.classify_stage(
            prev_day=prev_day(),
            open_reception=open_reception(),
            indexes=[
                index_row("上证指数", last=3665.0),
                index_row("深证成指", open_=11361.82, high=11514.67, last=11325.0),
                index_row("创业板指", open_=2559.16, high=2619.92, last=2549.0),
            ],
            limit_ecology=ecology(current=38, broken=30, rate=0.441, at_high=0.212, new30=8),
            main_net_yi=-203.0,
            now=self.at("13:10"),
        )
        self.assertEqual(result["stage"], "confirm")

    def test_confirm_fail_closed_without_main_net(self):
        result = rw.classify_stage(
            prev_day=prev_day(),
            open_reception=open_reception(),
            indexes=[
                index_row("上证指数", last=3665.0),
                index_row("深证成指", open_=11361.82, high=11514.67, last=11325.0),
            ],
            limit_ecology=ecology(current=38, broken=30, rate=0.441, at_high=0.212, new30=8),
            main_net_yi=None,
            now=self.at("13:10"),
        )
        self.assertNotEqual(result["stage"], "confirm")
        self.assertTrue(any("主力" in gap for gap in result["gaps"]))

    def test_confirm_fail_closed_without_ecology(self):
        result = rw.classify_stage(
            prev_day=prev_day(),
            open_reception=open_reception(),
            indexes=[
                index_row("上证指数", last=3665.0),
                index_row("深证成指", open_=11361.82, high=11514.67, last=11325.0),
            ],
            limit_ecology=None,
            main_net_yi=-203.0,
            now=self.at("13:10"),
        )
        self.assertNotEqual(result["stage"], "confirm")
        self.assertTrue(any("涨停" in gap for gap in result["gaps"]))

    def test_confirm_requires_below_open(self):
        result = rw.classify_stage(
            prev_day=prev_day(),
            open_reception=open_reception(),
            indexes=[
                index_row("上证指数", last=3675.0),
                index_row("深证成指", open_=11361.82, high=11514.67, last=11370.0),
            ],
            limit_ecology=ecology(current=38, broken=30, rate=0.441, at_high=0.212, new30=8),
            main_net_yi=-203.0,
            now=self.at("13:10"),
        )
        self.assertNotEqual(result["stage"], "confirm")


class IndexStructureTest(unittest.TestCase):
    def test_ignores_pre_945_high(self):
        payload = {
            "trade_date": "2026-11-12",
            "degraded": None,
            "indexes": [{
                "name": "上证指数",
                "points": [
                    {"t": "09:30", "price": 100.0},
                    {"t": "09:31", "price": 110.0},
                    {"t": "10:00", "price": 105.0},
                    {"t": "10:15", "price": 104.0},
                ],
            }],
        }
        rows = rw.index_structure(payload, "2026-11-12", now=datetime(2026, 11, 12, 10, 30))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["high"], 105.0)
        self.assertEqual(rows[0]["high_time"], "10:00")

    def test_missing_or_other_day_is_empty(self):
        self.assertEqual(rw.index_structure(None, "2026-11-12"), [])
        self.assertEqual(
            rw.index_structure({"trade_date": "2026-11-11", "indexes": []}, "2026-11-12"),
            [],
        )

    def test_no_post_945_points_means_no_structure(self):
        payload = {
            "trade_date": "2026-11-12",
            "indexes": [{
                "name": "上证指数",
                "points": [
                    {"t": "09:30", "price": 100.0},
                    {"t": "09:40", "price": 110.0},
                ],
            }],
        }
        self.assertEqual(
            rw.index_structure(payload, "2026-11-12", now=datetime(2026, 11, 12, 10, 30)),
            [],
        )


class LimitEcologyTest(unittest.TestCase):
    def test_missing_broken_row_is_a_gap_not_zero_rate(self):
        snapshot = {"buckets": [{
            "bucket": "2026-11-12 10:00",
            "up": 40,
            "broken": 0,
            "broken_rate": None,
            "new_broken": None,
        }]}
        self.assertIsNone(
            rw.limit_ecology(snapshot, now=datetime(2026, 11, 12, 10, 30)),
        )


class MainNetAsOfTest(unittest.TestCase):
    class _FakeConn:
        def __init__(self, payload):
            self.payload = payload
            self.query = ""
            self.params = ()

        def execute(self, query, params):
            self.query = query
            self.params = params
            return self

        def fetchone(self):
            return {"payload": json.dumps(self.payload)}

        def close(self):
            return None

    def test_live_cutoff_excludes_later_fund_snapshots(self):
        conn = self._FakeConn({
            "trade_date": "2026-11-12",
            "stock_level": {"market": {
                "tier_method": "ths_market_v1",
                "super_large_net_yi": -10.0,
                "large_net_yi": -5.0,
            }},
        })
        with mock.patch.object(rw, "get_conn", return_value=conn):
            value = rw._main_net_yi("2026-11-12", cutoff_hhmm="10:45")

        self.assertEqual(value, -15.0)
        self.assertIn("snapshot_key <= ?", conn.query)
        self.assertEqual(conn.params, ("2026-11-12", "2026-11-12 10:45"))


class BuildHistoricalTest(unittest.TestCase):
    def test_history_day_without_index_minutes_is_unavailable(self):
        case_summary = {
            "status": "insufficient", "n": 0, "negative_n": 0,
            "deep_drop_n": 0, "median_next_index_pct": None, "cases": [],
        }
        with mock.patch.object(rw, "get_conn", return_value=mock.Mock()), \
             mock.patch.object(rw, "_prev_day", return_value=prev_day()), \
             mock.patch.object(rw, "_analog_cases", return_value=case_summary), \
             mock.patch.object(rw, "_main_net_yi", return_value=None), \
             mock.patch("limit_pool_snapshots.open_reception_width", return_value=11), \
             mock.patch(
                 "limit_pool_snapshots.get_snapshot_view",
                 return_value={"buckets": [{"bucket": "2026-11-11 09:25", "up": 11,
                                            "broken": 0, "broken_rate": 0.0}]},
             ):
            payload = rw.build_reversal_warning(
                "2026-11-11", now=datetime(2026, 11, 12, 21, 0),
            )

        self.assertEqual(payload["stage"], "unavailable")
        self.assertEqual(payload["reason"], "index_history_unavailable")
        self.assertEqual(payload["open_reception"]["count"], 11)
        for key in ("prev_day", "open_reception", "index_structure",
                    "limit_ecology", "main_net_yi"):
            self.assertIn(key, payload)


class CaseSummaryTest(unittest.TestCase):
    def test_distribution_and_recent_three(self):
        rows = [
            {"trade_date": "2026-11-10", "close_width": 93,
             "next_open_reception": 9, "next_index_pct": 0.41},
            {"trade_date": "2026-11-05", "close_width": 84,
             "next_open_reception": 5, "next_index_pct": -1.44},
            {"trade_date": "2026-11-04", "close_width": 118,
             "next_open_reception": 5, "next_index_pct": 0.29},
            {"trade_date": "2026-11-02", "close_width": 125,
             "next_open_reception": 12, "next_index_pct": -0.20},
            {"trade_date": "2026-10-28", "close_width": 73,
             "next_open_reception": 5, "next_index_pct": -1.03},
            {"trade_date": "2026-10-23", "close_width": 82,
             "next_open_reception": 10, "next_index_pct": -0.04},
            {"trade_date": "2026-10-16", "close_width": 61,
             "next_open_reception": 8, "next_index_pct": 0.09},
            {"trade_date": "2026-10-13", "close_width": 67,
             "next_open_reception": 10, "next_index_pct": -1.36},
            {"trade_date": "2026-10-09", "close_width": 69,
             "next_open_reception": 8, "next_index_pct": -0.68},
            {"trade_date": "2026-09-22", "close_width": 63,
             "next_open_reception": 4, "next_index_pct": -0.60},
            {"trade_date": "2026-09-21", "close_width": 103,
             "next_open_reception": 12, "next_index_pct": 0.11},
            {"trade_date": "2026-09-16", "close_width": 87,
             "next_open_reception": 19, "next_index_pct": -0.45},
        ]
        result = rw.summarize_cases(rows)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["n"], 12)
        self.assertEqual(result["negative_n"], 8)
        self.assertEqual(result["deep_drop_n"], 3)
        self.assertAlmostEqual(result["median_next_index_pct"], -0.33)
        self.assertEqual(len(result["cases"]), 3)
        self.assertEqual(result["cases"][0]["trade_date"], "2026-11-10")

    def test_insufficient_sample(self):
        result = rw.summarize_cases([
            {"trade_date": "2026-11-05", "close_width": 84,
             "next_open_reception": 5, "next_index_pct": -1.44},
        ])
        self.assertEqual(result["status"], "insufficient")

    def test_analog_query_excludes_request_day_outcome(self):
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.executescript(
            """
            CREATE TABLE market_pulse_history (trade_date TEXT);
            INSERT INTO market_pulse_history VALUES ('2026-11-11');
            CREATE TABLE daily_regime_features (
                trade_date TEXT, close_width INTEGER,
                next_open_reception INTEGER, next_index_pct REAL
            );
            INSERT INTO daily_regime_features VALUES
                ('2026-11-11', 85, 11, -0.78),
                ('2026-11-10', 93, 9, 0.41),
                ('2026-11-05', 84, 5, -1.44);
            """
        )

        result = rw._analog_cases(conn, "2026-11-12")

        self.assertEqual(
            [case["trade_date"] for case in result["cases"]],
            ["2026-11-10", "2026-11-05"],
        )
        self.assertEqual(result["n"], 2)


class MessageAndHookTest(unittest.TestCase):
    def setUp(self):
        rw._LAST_HOOK_KEY = None

    def payload(self, stage="warn"):
        return {
            "stage": stage,
            "stage_label": "预警" if stage == "warn" else "确认",
            "trade_date": "2026-11-12",
            "is_today_live": True,
            "prev_day": prev_day(),
            "open_reception": open_reception(),
            "index_structure": [
                index_row("上证指数", last=3689.35),
                index_row("深证成指", open_=11361.82, high=11514.67, last=11437.41),
            ],
            "limit_ecology": ecology(),
            "main_net_yi": -56.0,
            "actions": ["不追高", "不补仓，等跌破开盘价确认"],
            "case_summary": {"status": "ok", "n": 12, "negative_n": 8,
                             "deep_drop_n": 3, "median_next_index_pct": -0.32},
        }

    def test_message_contains_action_and_case_disclaimer(self):
        text = rw.format_message(self.payload())
        self.assertIn("冲高回落", text)
        self.assertNotIn("接力失败确认", text)
        self.assertIn("不追高", text)
        self.assertIn("同型样本", text)
        self.assertIn("形态参考", text)
        self.assertIn("不是卖出指令", text)

    def test_confirm_message_uses_confirm_tag(self):
        text = rw.format_message(self.payload("confirm"))
        self.assertIn("接力失败确认", text)
        self.assertIn("同型样本", text)

    def test_watch_does_not_claim(self):
        with mock.patch.object(rw, "build_reversal_warning",
                               return_value=self.payload("watch")), \
             mock.patch("intraday_alerts._claim_alert") as claim:
            rw.on_market_bucket("2026-11-12", "2026-11-12 09:35")
        claim.assert_not_called()

    def test_warn_and_confirm_use_distinct_keys(self):
        claims = []

        def fake_claim(trade_date, alert_key, level, event_key, message, now=None):
            claims.append((alert_key, level))
            return {"action": "send", "message": message}

        with mock.patch.object(rw, "build_reversal_warning",
                               side_effect=[self.payload("warn"), self.payload("confirm")]), \
             mock.patch("intraday_alerts._claim_alert", side_effect=fake_claim), \
             mock.patch("intraday_alerts._handle_claim"):
            rw.on_market_bucket("2026-11-12", "2026-11-12 10:45")
            rw.on_market_bucket("2026-11-12", "2026-11-12 13:10")

        self.assertEqual(claims, [
            ("reversal_warning:warn", "hit"),
            ("reversal_warning:confirm", "severe"),
        ])

    def test_hook_error_does_not_escape(self):
        with mock.patch.object(rw, "build_reversal_warning",
                               side_effect=RuntimeError("boom")):
            rw.on_market_bucket("2026-11-12", "2026-11-12 10:45")

