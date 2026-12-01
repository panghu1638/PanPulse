import sys
import unittest
from pathlib import Path

import pandas as pd


ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import tushare_client as tc


def margin_rows(partial_last=False):
    dates = [
        "20260709", "20260710", "20260713",
        "20260714", "20260715", "20260716",
    ]
    rows = []
    for index, trade_date in enumerate(dates):
        total_financing = 20000 - index * 100
        exchanges = ["SSE"] if partial_last and index == len(dates) - 1 else ["SSE", "SZSE"]
        for exchange in exchanges:
            financing = total_financing / 2 * 100000000
            rows.append({
                "trade_date": trade_date,
                "exchange_id": exchange,
                "rzye": financing,
                "rzmre": 250 * 100000000,
                "rzche": 300 * 100000000,
                "rqye": 10 * 100000000,
                "rzrqye": financing + 10 * 100000000,
            })
    return pd.DataFrame(rows)


class MarginLeverageRiskTests(unittest.TestCase):
    def test_sse_series_triggers_defense_with_index_break(self):
        amounts = {date: 10000 for date in margin_rows()["trade_date"].unique()}
        index_returns = {date: -1 for date in amounts}

        result = tc._build_margin_leverage_risk(
            margin_rows(), "20260716", amounts, index_returns,
            {"risk_level": "defense"},
        )

        self.assertEqual(result["status"], "ready")
        self.assertTrue(result["coverage_label"].startswith("沪市口径"))
        self.assertIn("最新截至 2026-07-16", result["coverage_label"])
        self.assertEqual(result["cumulative_financing_change_yi"], -250)
        self.assertEqual(result["relation_label"], "共振走弱")
        self.assertEqual(result["risk_level"], "defense")

    def test_missing_szse_does_not_block_sse_risk_conclusion(self):
        frame = margin_rows(partial_last=True)
        amounts = {date: 10000 for date in frame["trade_date"].unique()}
        index_returns = {date: -1 for date in amounts}

        result = tc._build_margin_leverage_risk(
            frame, "20260716", amounts, index_returns,
            {"risk_level": "defense"},
        )

        self.assertEqual(result["status"], "ready")
        self.assertTrue(result["coverage_label"].startswith("沪市口径"))
        self.assertEqual(result["missing_exchanges"], [])
        self.assertEqual(result["risk_level"], "defense")
        self.assertNotEqual(result["risk_label"], "等待两市齐备")

    def test_uses_latest_sse_date_when_request_date_has_no_margin_data(self):
        frame = margin_rows()
        amounts = {date: 10000 for date in frame["trade_date"].unique()}
        index_returns = {date: -1 for date in amounts}

        result = tc._build_margin_leverage_risk(
            frame, "20260717", amounts, index_returns,
            {"risk_level": "defense"},
        )

        self.assertEqual(result["status"], "ready")
        self.assertEqual(result["trade_date"], "2026-07-17")
        self.assertEqual(result["latest_complete_trade_date"], "2026-07-16")
        self.assertIn("最新截至 2026-07-16", result["coverage_label"])
        self.assertEqual(result["items"][-1]["trade_date"], "2026-07-16")


if __name__ == "__main__":
    unittest.main()
