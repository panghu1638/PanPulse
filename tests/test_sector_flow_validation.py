import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import tushare_client as tc


class SectorFlowValidationTests(unittest.TestCase):
    def test_flow_trend_detects_acceleration(self):
        trend, label, momentum = tc._classify_flow_trend([1, 1, 1, 2, 2])
        self.assertEqual(trend, "accelerating")
        self.assertEqual(label, "正在加速")
        self.assertEqual(momentum, 1.0)

    def test_flow_trend_detects_weakening(self):
        trend, _, momentum = tc._classify_flow_trend([3, 3, 3, -1, -1])
        self.assertEqual(trend, "weakening")
        self.assertLess(momentum, 0)

    def test_sector_position_marks_high_end_of_range(self):
        history = [{"sector_pct_chg": 1.0} for _ in range(20)]
        position, label = tc._sector_position_20d(history)
        self.assertEqual(position, 100.0)
        self.assertEqual(label, "高位")

    def test_funds_and_price_require_relative_strength_for_confirmation(self):
        latest = {
            "sector_pct_chg": 1.2,
            "sector_amount_change_pct": 20,
            "sector_up_ratio": 65,
        }
        signal = tc._classify_sector_flow(
            True, 2, 8, 4, 1, 5, -0.5, 50, "stable", latest,
        )
        self.assertEqual(signal, "funds_leading")

    def test_high_position_and_fast_gain_are_overheated(self):
        latest = {
            "sector_pct_chg": 2,
            "sector_amount_change_pct": 30,
            "sector_up_ratio": 70,
        }
        signal = tc._classify_sector_flow(
            True, 2, 10, 4, 1, 9, 4, 90, "accelerating", latest,
        )
        self.assertEqual(signal, "overheated")


if __name__ == "__main__":
    unittest.main()
