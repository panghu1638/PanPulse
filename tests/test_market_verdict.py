import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))

from market_verdict import compose_verdict


class MarketVerdictVolumeNoteTests(unittest.TestCase):
    def _metrics(self, **overrides) -> dict:
        metrics = {
            "trade_date": "2026-08-25",
            "estimated": False,
            "up": 4234,
            "flat": 66,
            "down": 1246,
            "up_ratio": 76.3,
            "down_ratio": 22.5,
            "limit_up": 65,
            "limit_down": 2,
            "previous_limit_up": 46,
            "previous_limit_down": 2,
            "breadth_state": "strong",
            "premium": 1.03,
            "premium_samples": 46,
            "promotion_rate": 17.4,
            "highest_board": 5,
            "multi_board_count": 9,
            "relay_state": "repairing",
            "relay_state_label": "修复观察",
            "limit_down_state": None,
            "limit_down_continuation_rate": None,
            "limit_down_feedback": 1.17,
            "zha_ban_count": 22,
            "zha_ban_rate": 25.3,
            "mainline_count": 0,
            "repair_count": 5,
            "amount_trend": "缩量",
            "amount_percentile": 0.0,
            "amount_reference_days": 20,
            "amount_change_pct": -8.8,
            "limit_up_counts": [46, 30, 20],
        }
        metrics.update(overrides)
        return metrics

    def test_low_volume_strong_repair_gets_explicit_note(self):
        verdict = compose_verdict(self._metrics(), None, {"phase": "修复期"})

        self.assertIn("缩量强修复", verdict["combined_note"])
        self.assertIn("20日0%分位", verdict["combined_note"])
        self.assertEqual(verdict["evidence"]["amount_percentile"], 0.0)
        self.assertEqual(verdict["evidence"]["amount_change_pct"], -8.8)

    def test_no_note_when_volume_is_normal(self):
        verdict = compose_verdict(
            self._metrics(amount_trend="增量", amount_percentile=65.0),
            None,
            {"phase": "修复期"},
        )

        self.assertIsNone(verdict["combined_note"])


if __name__ == "__main__":
    unittest.main()
