"""资金动能衰减预警测试（2026-11-12）。"""
from __future__ import annotations

import unittest
from datetime import datetime
from unittest import mock

import fund_momentum as fm
import intraday_alerts as ia


def at(hhmm: str, day: int = 12) -> datetime:
    hour, minute = (int(part) for part in hhmm.split(":"))
    return datetime(2026, 11, day, hour, minute)


def index_row(name: str, drawdown: float, high_time: str = "10:17") -> dict:
    return {
        "code": name,
        "name": name,
        "open": 100.0,
        "high": 101.0,
        "high_time": high_time,
        "last": 100.0 * (1 + drawdown / 100),
        "drawdown_pct": drawdown,
        "vs_open_pct": 0.0,
        "below_open": False,
    }


def indexes(*drawdowns: float) -> list[dict]:
    names = ("上证指数", "深证成指", "创业板指")
    return [index_row(name, drawdown) for name, drawdown in zip(names, drawdowns)]


# 2026-11-12 实际快照（主力=超大单+大单，单位亿）。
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
]

WEAK_1100 = indexes(-0.17, -0.77, -1.33)
WEAK_1120 = indexes(-0.33, -1.06, -1.78)
STRONG = indexes(-0.05, -0.12, -0.20)


class ClassifyFundMomentumTest(unittest.TestCase):
    def test_1050_has_only_two_down_steps(self):
        result = fm.classify_fund_momentum(
            SERIES_1112, WEAK_1100, now=at("10:50"),
        )
        self.assertEqual(result["stage"], "none")

    def test_1100_is_decay_with_three_down_steps(self):
        result = fm.classify_fund_momentum(
            SERIES_1112, WEAK_1100, now=at("11:00"),
        )
        self.assertEqual(result["stage"], "decay")
        self.assertAlmostEqual(result["peak_net_yi"], 102.1)
        self.assertAlmostEqual(result["current_net_yi"], 20.6)
        self.assertEqual(result["peak_bucket"], "10:30")
        self.assertEqual(result["current_bucket"], "11:00")
        self.assertEqual(result["trigger_bucket"], "11:00")
        self.assertAlmostEqual(result["trigger_yi"], 20.6)
        self.assertEqual(result["consecutive_down"], 3)
        self.assertAlmostEqual(result["giveback_pct"], 79.8, places=1)
        self.assertEqual(result["weak_index_count"], 2)
        self.assertTrue(any("停止加仓" in action for action in result["actions"]))

    def test_1110_keeps_decay_trigger_at_1100(self):
        result = fm.classify_fund_momentum(
            SERIES_1112, WEAK_1100, now=at("11:10"),
        )
        self.assertEqual(result["stage"], "decay")
        self.assertEqual(result["trigger_bucket"], "11:00")
        self.assertEqual(result["current_bucket"], "11:10")

    def test_1120_is_outflow_with_cross_bucket(self):
        result = fm.classify_fund_momentum(
            SERIES_1112, WEAK_1120, now=at("11:20"),
        )
        self.assertEqual(result["stage"], "outflow")
        self.assertEqual(result["trigger_bucket"], "11:20")
        self.assertEqual(result["current_bucket"], "11:20")
        self.assertLess(result["current_net_yi"], 0)
        self.assertTrue(any("减至防守仓" in action for action in result["actions"]))

    def test_0950_negative_without_positive_peak_is_none(self):
        result = fm.classify_fund_momentum(
            SERIES_1112, WEAK_1100, now=at("09:50"),
        )
        self.assertEqual(result["stage"], "none")

    def test_before_1015_is_watch_only(self):
        series = [
            ("09:30", 50.0),
            ("09:40", 40.0),
            ("09:50", 30.0),
            ("10:00", 10.0),
        ]
        result = fm.classify_fund_momentum(series, WEAK_1100, now=at("10:00"))
        self.assertEqual(result["stage"], "watch")
        self.assertTrue(any("10:15" in gap for gap in result["gaps"]))

    def test_peak_below_30_is_none(self):
        series = [
            ("10:00", 20.0),
            ("10:10", 10.0),
            ("10:20", 5.0),
            ("10:30", 2.0),
        ]
        result = fm.classify_fund_momentum(series, WEAK_1100, now=at("10:30"))
        self.assertEqual(result["stage"], "none")

    def test_giveback_below_70pct_is_none(self):
        series = [
            ("10:00", 100.0),
            ("10:10", 90.0),
            ("10:20", 80.0),
            ("10:30", 70.0),
        ]
        result = fm.classify_fund_momentum(series, WEAK_1100, now=at("10:30"))
        self.assertEqual(result["stage"], "none")

    def test_giveback_below_30yi_is_none(self):
        series = [
            ("10:00", 35.0),
            ("10:10", 30.0),
            ("10:20", 25.0),
            ("10:30", 10.0),
        ]
        result = fm.classify_fund_momentum(series, WEAK_1100, now=at("10:30"))
        self.assertEqual(result["stage"], "none")

    def test_strong_indexes_only_watch(self):
        result = fm.classify_fund_momentum(
            SERIES_1112, STRONG, now=at("11:00"),
        )
        self.assertEqual(result["stage"], "watch")
        self.assertTrue(any("回撤" in gap for gap in result["gaps"]))

    def test_one_index_only_watch(self):
        result = fm.classify_fund_momentum(
            SERIES_1112, WEAK_1100[:1], now=at("11:00"),
        )
        self.assertEqual(result["stage"], "watch")
        self.assertTrue(any("不足 2 个" in gap for gap in result["gaps"]))

    def test_missing_indexes_only_watch(self):
        result = fm.classify_fund_momentum(
            SERIES_1112, [], now=at("11:00"),
        )
        self.assertEqual(result["stage"], "watch")
        self.assertTrue(result["gaps"])

    def test_missing_series_is_unavailable(self):
        result = fm.classify_fund_momentum([], WEAK_1100, now=at("11:00"))
        self.assertEqual(result["stage"], "unavailable")
        self.assertTrue(result["gaps"])

    def test_sudden_negative_cross_triggers_outflow(self):
        series = [
            ("09:40", 5.0),
            ("10:00", 50.0),
            ("10:10", 30.0),
            ("10:20", -10.0),
        ]
        result = fm.classify_fund_momentum(series, WEAK_1100, now=at("10:20"))
        self.assertEqual(result["stage"], "outflow")
        # 2026-12-16 回归：由正转负不再输出 >100% 畸变回吐百分比，改报回落亿元（与飞书/前端一致）
        self.assertIsNone(result["giveback_pct"])
        self.assertTrue(any("峰值至今回落 60.0亿" in r for r in result["reasons"]))
        self.assertFalse(any("自峰值回吐" in r for r in result["reasons"]))
        self.assertEqual(result["trigger_bucket"], "10:20")

    def test_asof_excludes_future_buckets(self):
        # 同一条完整序列，在 11:00 评估时不能看到 11:20 的负值。
        result = fm.classify_fund_momentum(
            SERIES_1112, WEAK_1100, now=at("11:00"),
        )
        self.assertEqual(result["current_bucket"], "11:00")
        self.assertEqual(result["stage"], "decay")


class FormatMessageTest(unittest.TestCase):
    def payload(self, stage: str = "decay") -> dict:
        result = fm.classify_fund_momentum(
            SERIES_1112, WEAK_1120 if stage == "outflow" else WEAK_1100,
            now=at("11:20") if stage == "outflow" else at("11:00"),
        )
        result.update({
            "trade_date": "2026-11-12",
            "is_today_live": True,
            "case_summary": {
                "status": "insufficient",
                "n": 1,
                "continued_n": 0,
                "recovered_n": 1,
            },
            "cases": [{
                "trade_date": "2026-11-04",
                "peak_bucket": "10:20",
                "trigger_bucket": "10:50",
                "peak_yi": 66.9,
                "trigger_yi": 3.6,
                "close_bucket": "15:00",
                "close_yi": 950.1,
                "outcome": "午后回流",
            }],
        })
        return result

    def test_decay_message_contains_evidence_and_disclaimer(self):
        text = fm.format_message(self.payload("decay"))
        self.assertIn("资金动能衰减", text)
        self.assertIn("10:30 峰值 +102.1亿 → 11:00 +20.6亿", text)
        self.assertIn("连续 3 档下降，回吐 79.8%", text)
        self.assertIn("指数自高点", text)
        self.assertIn("停止加仓", text)
        self.assertIn("历史样本 1 例", text)
        self.assertIn("样本不足", text)
        self.assertIn("风险提示", text)

    def test_decay_message_includes_concrete_1104_case(self):
        text = fm.format_message(self.payload("decay"))
        self.assertIn(
            "案例：2026-11-04 10:20 峰值 +66.9亿 → 10:50 触发 +3.6亿 → 15:00 收盘 +950.1亿，午后回流",
            text,
        )

    def test_case_line_renders_match_note(self):
        payload = self.payload("decay")
        payload["cases"][0]["match_quality"] = "reference_only"
        payload["cases"][0]["match_note"] = (
            "方向对照，非同型：峰值容量约 2.0 倍；收盘方向相反"
        )
        text = fm.format_message(payload)
        self.assertIn(
            "（方向对照，非同型：峰值容量约 2.0 倍；收盘方向相反）",
            text,
        )

    def test_message_caps_concrete_cases_at_two(self):
        payload = self.payload("decay")
        payload["cases"] = [
            payload["cases"][0],
            {
                "trade_date": "2026-10-31",
                "peak_bucket": "10:00",
                "trigger_bucket": "10:40",
                "peak_yi": 60.0,
                "trigger_yi": -30.0,
                "close_yi": -80.0,
                "outcome": "继续流出",
            },
            {
                "trade_date": "2026-10-24",
                "peak_bucket": "10:10",
                "trigger_bucket": "10:50",
                "peak_yi": 55.0,
                "trigger_yi": 2.0,
                "close_yi": 1.0,
                "outcome": "震荡",
            },
        ]
        text = fm.format_message(payload)
        self.assertEqual(text.count("案例："), 2)
        self.assertIn("2026-11-04", text)
        self.assertIn("2026-10-31", text)
        self.assertNotIn("2026-10-24", text)

    def test_no_cases_has_no_empty_case_line(self):
        payload = self.payload("decay")
        payload["cases"] = []
        payload["case_summary"] = {
            "status": "insufficient",
            "n": 0,
            "continued_n": 0,
            "recovered_n": 0,
        }
        text = fm.format_message(payload)
        self.assertIn("历史样本不足（仅形态参考）", text)
        self.assertNotIn("案例：", text)

    def test_future_case_is_not_shown(self):
        payload = self.payload("decay")
        payload["cases"] = [{
            **payload["cases"][0],
            "trade_date": "2026-11-13",
        }]
        text = fm.format_message(payload)
        self.assertNotIn("2026-11-13", text)
        self.assertNotIn("案例：", text)

    def test_outflow_message_uses_neutral_wording(self):
        text = fm.format_message(self.payload("outflow"))
        self.assertIn("流入转流出", text)
        self.assertIn("主力净额由正转负", text)
        self.assertIn("减至防守仓", text)
        for forbidden in ("骗散户", "骗线", "出货", "砸盘"):
            self.assertNotIn(forbidden, text)

    def test_confirm_is_not_reimplemented_here(self):
        text = fm.format_message(self.payload("decay"))
        self.assertNotIn("接力失败确认", text)


class HookTest(unittest.TestCase):
    def setUp(self):
        fm._LAST_HOOK_KEY = None
        fm._historical_cases.cache_clear()

    def _series(self, _trade_date: str, cutoff_hhmm: str | None = None):
        if cutoff_hhmm is None:
            return list(SERIES_1112)
        return [(bucket, value) for bucket, value in SERIES_1112
                if bucket <= cutoff_hhmm]

    def test_1100_and_1120_use_distinct_keys(self):
        claims = []

        def fake_claim(trade_date, alert_key, level, event_key, message, now=None):
            claims.append((trade_date, alert_key, level, event_key))
            return {"action": "send", "message": message}

        with mock.patch.object(fm, "_series_for_date", side_effect=self._series), \
             mock.patch.object(
                 fm, "_indexes_for",
                 side_effect=lambda _td, now: (
                     WEAK_1100 if now.strftime("%H:%M") == "11:00" else WEAK_1120
                 ),
             ), mock.patch.object(ia, "_claim_alert", side_effect=fake_claim), \
             mock.patch.object(ia, "_handle_claim"):
            fm.on_tier_captured("2026-11-12", "11:00", now=at("11:00"))
            fm.on_tier_captured("2026-11-12", "11:20", now=at("11:20"))

        self.assertEqual(
            [(key, level) for _, key, level, _ in claims],
            [("fund_momentum:decay", "hit"), ("fund_momentum:outflow", "severe")],
        )
        self.assertEqual([event for *_, event in claims], ["11:00", "11:20"])

    def test_1050_does_not_claim(self):
        with mock.patch.object(fm, "_series_for_date", side_effect=self._series), \
             mock.patch.object(fm, "_indexes_for", return_value=WEAK_1100), \
             mock.patch.object(ia, "_claim_alert") as claim, \
             mock.patch.object(ia, "_handle_claim"):
            fm.on_tier_captured("2026-11-12", "10:50", now=at("10:50"))
        claim.assert_not_called()

    def test_same_bucket_is_memoized(self):
        with mock.patch.object(fm, "_series_for_date", side_effect=self._series), \
             mock.patch.object(fm, "_indexes_for", return_value=WEAK_1100), \
             mock.patch.object(
                 ia, "_claim_alert",
                 return_value={"action": "send", "message": "m"},
             ) as claim, mock.patch.object(ia, "_handle_claim"):
            fm.on_tier_captured("2026-11-12", "11:00", now=at("11:00"))
            fm.on_tier_captured("2026-11-12", "11:00", now=at("11:00"))
        claim.assert_called_once()

    def test_stale_latest_bucket_does_not_claim(self):
        stale = [(bucket, value) for bucket, value in SERIES_1112 if bucket <= "11:00"]
        with mock.patch.object(fm, "_series_for_date", return_value=stale), \
             mock.patch.object(fm, "_indexes_for", return_value=WEAK_1100), \
             mock.patch.object(ia, "_claim_alert") as claim, \
             mock.patch.object(ia, "_handle_claim"):
            fm.on_tier_captured("2026-11-12", "11:10", now=at("11:10"))
        claim.assert_not_called()

    def test_hook_error_does_not_escape(self):
        with mock.patch.object(fm, "_series_for_date", side_effect=RuntimeError("boom")):
            fm.on_tier_captured("2026-11-12", "11:00", now=at("11:00"))


class BuildWarningTest(unittest.TestCase):
    def setUp(self):
        fm._historical_cases.cache_clear()

    def test_build_uses_asof_cutoff(self):
        cutoffs = []

        def series(_trade_date: str, cutoff_hhmm: str | None = None):
            cutoffs.append(cutoff_hhmm)
            return [(bucket, value) for bucket, value in SERIES_1112
                    if cutoff_hhmm is None or bucket <= cutoff_hhmm]

        with mock.patch.object(fm, "_series_for_date", side_effect=series), \
             mock.patch.object(fm, "_indexes_for", return_value=WEAK_1100), \
             mock.patch.object(fm, "_historical_cases", return_value={
                 "status": "insufficient", "n": 0,
                 "continued_n": 0, "recovered_n": 0, "cases": [],
             }):
            payload = fm.build_fund_momentum_warning(
                "2026-11-12", now=at("11:00"),
            )

        self.assertEqual(cutoffs, ["11:00"])
        self.assertEqual(payload["stage"], "decay")
        self.assertEqual(payload["current_bucket"], "11:00")
        self.assertEqual(payload["series_tail"][-1]["bucket"], "11:00")

    def test_historical_day_without_index_is_unavailable(self):
        with mock.patch.object(fm, "_series_for_date", return_value=SERIES_1112), \
             mock.patch.object(fm, "_indexes_for") as index_factory, \
             mock.patch.object(fm, "_historical_cases", return_value={
                 "status": "insufficient", "n": 0,
                 "continued_n": 0, "recovered_n": 0, "cases": [],
             }):
            payload = fm.build_fund_momentum_warning(
                "2026-11-11", now=at("21:00"),
            )
        index_factory.assert_not_called()
        self.assertEqual(payload["stage"], "unavailable")
        self.assertEqual(payload["reason"], "index_history_unavailable")

    def test_build_degrades_on_series_error(self):
        with mock.patch.object(fm, "_series_for_date", side_effect=RuntimeError("db")):
            payload = fm.build_fund_momentum_warning(
                "2026-11-12", now=at("11:00"),
            )
        self.assertEqual(payload["status"], "degraded")
        self.assertEqual(payload["stage"], "unavailable")

    def test_build_selects_negative_cases_at_tail(self):
        series = SERIES_1112 + [("13:10", -203.0), ("15:00", -664.5)]
        cases = [
            {
                "trade_date": "2026-10-20", "trigger_bucket": "11:00",
                "trigger_yi": 54.1, "peak_yi": 54.1, "close_yi": -88.0,
                "outcome": "继续流出",
            },
            {
                "trade_date": "2026-10-21", "trigger_bucket": "13:10",
                "trigger_yi": 31.3, "peak_yi": 115.2, "close_yi": -80.8,
                "outcome": "继续流出",
            },
            {
                "trade_date": "2026-11-11", "trigger_bucket": "13:30",
                "trigger_yi": 190.6, "peak_yi": 459.2, "close_yi": 459.2,
                "outcome": "午后回流",
            },
        ]
        with mock.patch.object(fm, "_series_for_date", return_value=series), \
             mock.patch.object(fm, "_indexes_for", return_value=WEAK_1120), \
             mock.patch.object(fm, "_historical_cases", return_value={
                 "status": "insufficient", "n": 3,
                 "continued_n": 2, "recovered_n": 1, "cases": cases,
             }):
            payload = fm.build_fund_momentum_warning(
                "2026-11-12", now=at("15:00"),
            )
        self.assertEqual(payload["stage"], "outflow")
        self.assertEqual(
            [case["trade_date"] for case in payload["cases"]],
            ["2026-10-20", "2026-10-21"],
        )
        self.assertNotIn(
            "2026-11-11", [case["trade_date"] for case in payload["cases"]],
        )


class HistoricalCasesTest(unittest.TestCase):
    class _FakeConn:
        def __init__(self, dates):
            self.dates = dates
            self.query = ""

        def execute(self, query, params):
            self.query = query
            self.params = params
            return self

        def fetchall(self):
            return [(date,) for date in self.dates]

        def close(self):
            return None

    def setUp(self):
        fm._historical_cases.cache_clear()

    def test_excludes_request_day_and_labels_outcomes(self):
        series_by_date = {
            "2026-11-12": SERIES_1112,
            "2026-11-04": [
                ("10:00", 48.1),
                ("10:10", 50.2),
                ("10:20", 66.9),
                ("10:30", 46.5),
                ("10:40", 25.2),
                ("10:50", 3.6),
                ("11:00", -21.4),
                ("13:30", 29.4),
                ("14:50", 950.1),
            ],
            "2026-10-20": [
                ("10:00", 60.0),
                ("10:10", 40.0),
                ("10:20", 20.0),
                ("10:30", 0.0),
                ("10:40", -30.0),
                ("11:00", -70.0),
                ("15:00", -80.0),
            ],
        }
        conn = self._FakeConn(list(series_by_date))
        with mock.patch.object(fm, "get_conn", return_value=conn), \
             mock.patch.object(
                 fm, "_series_for_date",
                 side_effect=lambda date, cutoff_hhmm=None: series_by_date[date],
             ):
            summary = fm._historical_cases("2026-11-12")

        self.assertNotIn(
            "2026-11-12", [case["trade_date"] for case in summary["cases"]],
        )
        by_date = {case["trade_date"]: case for case in summary["cases"]}
        self.assertEqual(by_date["2026-11-04"]["outcome"], "午后回流")
        self.assertEqual(by_date["2026-10-20"]["outcome"], "继续流出")
        self.assertEqual(summary["n"], 2)
        self.assertEqual(summary["recovered_n"], 1)
        self.assertEqual(summary["continued_n"], 1)
        self.assertEqual(summary["status"], "insufficient")


class TierSeriesAsOfTest(unittest.TestCase):
    class _FakeConn:
        def __init__(self):
            self.query = ""
            self.params = ()

        def execute(self, query, params):
            self.query = query
            self.params = params
            return self

        def fetchall(self):
            return []

        def close(self):
            return None

    def test_cutoff_adds_snapshot_key_ceiling(self):
        conn = self._FakeConn()
        with mock.patch.object(ia, "get_conn", return_value=conn):
            ia._tier_series_from_db("2026-11-12", cutoff_hhmm="11:00")
        self.assertIn("snapshot_key <= ?", conn.query)
        self.assertEqual(conn.params, ("2026-11-12", "2026-11-12 11:00"))
