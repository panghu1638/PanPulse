import sys
import unittest
from pathlib import Path

import pandas as pd


ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import tushare_client as tc


class MarketBreadthTests(unittest.TestCase):
    def test_extreme_decline_is_labeled_extremely_weak(self):
        pct = pd.Series([1.0] * 555 + [0.0] * 31 + [-2.0] * 4940)

        metrics = tc._build_market_breadth_metrics(555, 31, 4940, pct)

        self.assertEqual(metrics["stock_count"], 5526)
        self.assertEqual(metrics["up_ratio"], 10.0)
        self.assertEqual(metrics["down_ratio"], 89.4)
        self.assertEqual(metrics["breadth_state"], "extremely_weak")
        self.assertEqual(metrics["breadth_state_label"], "极弱")
        self.assertEqual(metrics["breadth_verdict"], "全市场亏钱效应极强")

    def test_extreme_decline_caps_operation_score(self):
        score, components = tc._calculate_operation_score(
            up=555,
            flat=31,
            down=4940,
            limit_up=40,
            median_pct_chg=-2.0,
            gain_2_count=0,
            loss_2_count=4940,
            previous_limit_up_count=116,
            promotion_rate=14.7,
            next_day_premium_pct=-0.09,
            amount_percentile=20,
        )

        self.assertLessEqual(score, 20)
        self.assertEqual(components["risk_cap"], 20)
        self.assertGreater(components["breadth"], 0)

    def test_promotion_rate_uses_previous_limit_pool_as_denominator(self):
        self.assertEqual(tc._calculate_promotion_rate(17, 116), 14.7)


if __name__ == "__main__":
    unittest.main()
