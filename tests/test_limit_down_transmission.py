import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import tushare_client as tc


class LimitDownTransmissionTests(unittest.TestCase):
    def test_halved_count_with_negative_feedback_is_converging_negative(self):
        self.assertEqual(
            tc._classify_limit_down_transmission(
                highest_streak=2,
                multi_count=2,
                continuation_rate=4.1,
                continuation_sample=49,
                next_day_feedback_pct=-2.5,
                feedback_sample=49,
                current_count=6,
                previous_count=49,
            ),
            ("converging_negative", "数量收敛·反馈未修复"),
        )

    def test_negative_feedback_without_halving_stays_spreading(self):
        self.assertEqual(
            tc._classify_limit_down_transmission(
                highest_streak=2,
                multi_count=2,
                continuation_rate=4.1,
                continuation_sample=49,
                next_day_feedback_pct=-3.0,
                feedback_sample=49,
                current_count=14,
                previous_count=20,
            ),
            ("spreading", "持续扩散"),
        )

    def test_positive_feedback_halving_stays_converging(self):
        self.assertEqual(
            tc._classify_limit_down_transmission(
                highest_streak=2,
                multi_count=2,
                continuation_rate=4.1,
                continuation_sample=49,
                next_day_feedback_pct=1.2,
                feedback_sample=49,
                current_count=6,
                previous_count=49,
            ),
            ("converging", "风险收敛"),
        )

    def test_count_over_fifty_stays_extreme_spread(self):
        self.assertEqual(
            tc._classify_limit_down_transmission(
                highest_streak=2,
                multi_count=2,
                continuation_rate=4.1,
                continuation_sample=49,
                next_day_feedback_pct=-2.5,
                feedback_sample=49,
                current_count=60,
                previous_count=20,
            )[0],
            "extreme_spread",
        )


if __name__ == "__main__":
    unittest.main()
