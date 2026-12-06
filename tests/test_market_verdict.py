import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))
sys.path.insert(0, os.path.dirname(__file__))

import market_verdict as mv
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
        with mock.patch.object(mv, "_main_fund_day", return_value=None):
            verdict = compose_verdict(
                self._metrics(amount_trend="增量", amount_percentile=65.0),
                None,
                {"phase": "修复期"},
            )

        self.assertIsNone(verdict["combined_note"])


class FundOutflowFakeRepairTests(unittest.TestCase):
    """2026-12-04 回归锁：拦截表面红盘但主力流出/跌停抬头的假修复（12-03 案例）。"""

    def _m1203(self, **overrides) -> dict:
        m = {
            "trade_date": "2026-12-03",
            "estimated": False,
            "up": 3534,
            "flat": 170,
            "down": 1866,
            "up_ratio": 63.4,
            "down_ratio": 33.5,
            "limit_up": 88,
            "limit_down": 15,
            "previous_limit_up": 85,
            "previous_limit_down": 0,
            "breadth_state": "normal",
            "premium": 1.26,
            "premium_samples": 85,
            "promotion_rate": 16.5,
            "highest_board": 6,
            "multi_board_count": 14,
            "relay_state": "repairing",
            "relay_state_label": "修复观察",
            "limit_down_state": None,
            "limit_down_continuation_rate": None,
            "limit_down_feedback": None,
            "zha_ban_count": 27,
            "zha_ban_rate": 23.5,
            "mainline_count": 0,
            "repair_count": 0,
            "amount_trend": "缩量",
            "amount_percentile": 50.0,
            "amount_reference_days": 20,
            "amount_change_pct": -10.4,
            "limit_up_counts": [65, 85, 70] * 10,
        }
        m.update(overrides)
        return m

    def test_1203_outflow_and_limit_down_demoted_to_divergence(self):
        # 2026-12-03 真实画像：主力净流出 -247.6亿（净占比 -1.51%）、跌停 0→15 → 资金流出分歧
        fund = {"main_net": -247.6, "net_ratio_pct": -1.51}
        with mock.patch.object(mv, "_main_fund_day", return_value=fund), \
             mock.patch.object(mv, "_daily_features_row", return_value=None):
            verdict = compose_verdict(self._m1203(), {"emotion_phase": "divergence"}, {"phase": "修复期"})
        self.assertEqual(verdict["phase"], "divergence")
        self.assertEqual(verdict["phase_label"], "资金流出分歧")
        self.assertEqual(verdict["title"], "资金流出 · 弱修复分歧")
        self.assertIn("资金流出拦截假修复", verdict["combined_note"] or "")

    def test_intraday_no_fund_yet_still_blocks_limit_down_surge(self):
        # 15:00-17:25 主力资金档未发布（_main_fund_day=None），跌停从 0 飙至 15 仍拦截假修复
        with mock.patch.object(mv, "_main_fund_day", return_value=None), \
             mock.patch.object(mv, "_daily_features_row", return_value=None):
            verdict = compose_verdict(self._m1203(), {"emotion_phase": "divergence"}, {"phase": "修复期"})
        self.assertEqual(verdict["phase"], "divergence")
        self.assertEqual(verdict["phase_label"], "资金流出分歧")

    def test_healthy_repair_stays_repair(self):
        # 真修复：主力净流入 +0.6%、跌停仅 2 家 → 保持 repair
        fund = {"main_net": 120.0, "net_ratio_pct": 0.6}
        with mock.patch.object(mv, "_main_fund_day", return_value=fund), \
             mock.patch.object(mv, "_daily_features_row", return_value=None):
            verdict = compose_verdict(
                self._m1203(limit_down=2, previous_limit_down=2),
                {"emotion_phase": "divergence"},
                {"phase": "修复期"},
            )
        self.assertEqual(verdict["phase"], "repair")
        self.assertEqual(verdict["phase_label"], "修复")

    def test_broad_oversold_not_blocked_by_outflow(self):
        # 冰点/退潮后的真超跌修复（repair_count>=5 & limit_up>=repair_wave）保持超跌修复
        fund = {"main_net": -260.0, "net_ratio_pct": -1.6}
        with mock.patch.object(mv, "_main_fund_day", return_value=fund), \
             mock.patch.object(mv, "_daily_features_row", return_value=None):
            verdict = compose_verdict(
                self._m1203(repair_count=6, limit_up=120, limit_down=5),
                {"emotion_phase": "ice"},
                {"phase": "修复期"},
            )
        self.assertEqual(verdict["phase"], "repair")
        self.assertEqual(verdict["phase_label"], "超跌修复")


if __name__ == "__main__":
    unittest.main()
