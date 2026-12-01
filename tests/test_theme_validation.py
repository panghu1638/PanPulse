import sys
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import reviews_api
from tushare_client import suggest_theme_sectors


def market_snapshot(permission="normal"):
    return {
        "tomorrow_plan": {"permission": permission},
        "sh_index_risk": {"risk_level": "normal" if permission == "normal" else "defense"},
        "short_term_relay": {"state": "repairing"},
        "sector_flow_validation": [{
            "sector": "通信",
            "signal": "sustained_confirmed",
            "signal_label": "持续共振",
            "sector_pct_chg": 1.8,
            "sector_5d_pct_chg": 4.2,
            "sector_up_ratio": 68,
            "sector_amount_change_pct": 12.5,
            "etf_net_inflow_5d_yi": 8.6,
        }],
    }


class ThemeValidationTests(unittest.TestCase):
    def test_cpo_text_suggests_communication(self):
        self.assertEqual(suggest_theme_sectors("CPO光模块需求上修")[0], "通信")

    @patch.object(reviews_api, "get_market_overview_resilient", return_value=market_snapshot())
    def test_verified_source_and_flow_reach_funds_confirmation(self, _market):
        result = reviews_api._validate_theme_event("2026-07-17", "通信", "B", ["通信"])
        self.assertEqual(result["validation_status"], "funds_confirmed")
        self.assertEqual(result["risk_status"], "normal")

    @patch.object(reviews_api, "get_market_overview_resilient", return_value=market_snapshot("forbidden"))
    def test_market_gate_stays_blocked_even_when_theme_is_confirmed(self, _market):
        result = reviews_api._validate_theme_event("2026-07-17", "通信", "A", ["通信"])
        self.assertEqual(result["validation_status"], "funds_confirmed")
        self.assertEqual(result["risk_status"], "blocked")
        self.assertIn("禁止新开仓", result["validation_summary"])

    @patch.object(reviews_api, "get_market_overview_resilient", return_value=market_snapshot())
    def test_forum_source_cannot_reach_funds_confirmation(self, _market):
        result = reviews_api._validate_theme_event("2026-07-17", "通信", "C", ["通信"])
        self.assertEqual(result["validation_status"], "price_confirmed")
        self.assertIn("不能作为买入依据", result["validation_summary"])


if __name__ == "__main__":
    unittest.main()
