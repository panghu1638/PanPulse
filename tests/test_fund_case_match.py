"""Shared historical-case similarity tests (2026-11-13)."""
from __future__ import annotations

import unittest

import fund_case_match as fcm


CASES = [
    {
        "trade_date": "2026-10-20", "trigger_bucket": "11:00",
        "trigger_yi": 54.1, "peak_yi": 54.1, "close_yi": -88.0,
        "outcome": "高位回落",
    },
    {
        "trade_date": "2026-10-21", "trigger_bucket": "13:10",
        "trigger_yi": 31.3, "peak_yi": 115.2, "close_yi": -80.8,
        "outcome": "高位回落",
    },
    {
        "trade_date": "2026-10-16", "trigger_bucket": "10:50",
        "trigger_yi": 94.0, "peak_yi": 173.8, "close_yi": -13.3,
        "outcome": "高位回落",
    },
    {
        "trade_date": "2026-11-11", "trigger_bucket": "13:30",
        "trigger_yi": 190.6, "peak_yi": 459.2, "close_yi": 459.2,
        "outcome": "延续流入",
    },
    {
        "trade_date": "2026-11-02", "trigger_bucket": "11:10",
        "trigger_yi": 79.8, "peak_yi": 337.4, "close_yi": 327.5,
        "outcome": "延续流入",
    },
]


def ref(bucket: str, value: float, peak: float, trigger: float) -> dict:
    return {
        "ref_bucket": bucket,
        "ref_value": value,
        "ref_peak": peak,
        "ref_trigger": trigger,
    }


class SelectCasesTest(unittest.TestCase):
    def test_1020_prefers_small_capacity_then_same_direction(self):
        selected = fcm.select_cases(
            CASES, ref("10:20", 85.8, 102.1, 85.8),
            "高位回落", "延续流入",
        )
        self.assertEqual(
            [case["trade_date"] for case in selected],
            ["2026-10-16", "2026-10-20"],
        )
        self.assertEqual(selected[0]["match_quality"], fcm.SAME_SHAPE)
        self.assertEqual(selected[1]["match_quality"], fcm.SAME_SHAPE)
        self.assertEqual(selected[0]["match_note"], "同型")
        self.assertEqual(selected[1]["match_note"], "同型")

    def test_1050_prefers_small_peak_over_large_peak(self):
        selected = fcm.select_cases(
            CASES, ref("10:50", 49.8, 102.1, 85.8),
            "高位回落", "延续流入",
        )
        self.assertEqual(
            [case["trade_date"] for case in selected],
            ["2026-10-20", "2026-10-16"],
        )

    def test_1500_uses_negative_close_cases_not_large_positive_case(self):
        selected = fcm.select_cases(
            CASES, ref("15:00", -664.5, 102.1, 85.8),
            "高位回落", "延续流入",
        )
        self.assertEqual(
            [case["trade_date"] for case in selected],
            ["2026-10-20", "2026-10-21"],
        )
        self.assertNotIn(
            "2026-11-11", [case["trade_date"] for case in selected],
        )

    def test_1111_is_reference_only_with_mismatch_note(self):
        case = next(item for item in CASES if item["trade_date"] == "2026-11-11")
        quality, note = fcm.match_quality(
            case, ref("15:00", -664.5, 102.1, -664.5),
        )
        self.assertEqual(quality, fcm.REFERENCE_ONLY)
        self.assertIn("峰值容量约 4.5 倍", note)
        self.assertIn("收盘方向相反", note)

    def test_opposite_outcome_is_not_forced_when_reference_only(self):
        cases = [
            CASES[2],
            CASES[4],
        ]
        selected = fcm.select_cases(
            cases, ref("10:20", 85.8, 102.1, 85.8),
            "高位回落", "延续流入",
        )
        self.assertEqual(
            [case["trade_date"] for case in selected], ["2026-10-16"],
        )

    def test_matching_case_fields_are_exposed(self):
        selected = fcm.select_cases(
            CASES, ref("10:20", 85.8, 102.1, 85.8),
            "高位回落", "延续流入",
        )
        self.assertIn("match_quality", selected[0])
        self.assertIn("match_note", selected[0])
        self.assertIn("match_score", selected[0])


if __name__ == "__main__":
    unittest.main()
