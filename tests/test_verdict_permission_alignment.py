"""判词展示层与生效权限对齐回归：不改原始判定，不改落库。"""
import copy
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import market_verdict as mv


def verdict(**overrides):
    data = {
        "title": "接力抱团 · 只做核心",
        "action": "小范围验证主线前排，不追被动跟涨",
        "phase_label": "修复",
        "posture": "前排试错",
        "posture_class": "trial",
        "evidence": {"mainline_count": 0},
    }
    data.update(overrides)
    return data


def overview():
    return {
        "limit_up": 82,
        "limit_down": 6,
        "suggested_emotion": "修复期",
        "sh_index_risk": {"close": 3690.48, "ma20": 3803.88},
        "confirmed_mainlines": [],
        "margin_leverage_risk": {"risk_level": "defense", "risk_label": "加速去杠杆"},
    }


class AlignWithPermissionTests(unittest.TestCase):
    def test_forbidden_display_text_has_priority_and_no_mainline_words(self):
        result = mv.align_with_permission(
            verdict(), {"permission": "forbidden", "max_position_pct": 0}, overview()
        )
        self.assertEqual(result["display_title"], "风控未解除 · 只观察不开仓")
        self.assertEqual(result["display_action"], "只处理持仓，不开新仓；情绪信号仅作观察")
        for word in ("主线", "前排", "核心"):
            self.assertNotIn(word, result["display_title"])
            self.assertNotIn(word, result["display_action"])

    def test_trial_prefixes_title(self):
        result = mv.align_with_permission(
            verdict(evidence={"mainline_count": 2}),
            {"permission": "trial", "max_position_pct": 10},
            overview(),
        )
        self.assertEqual(result["display_title"], "限仓10% · 接力抱团 · 只做核心")
        self.assertEqual(result["display_action"], "小范围验证主线前排，不追被动跟涨")

    def test_trial_prefix_follows_twenty_percent_cap(self):
        """trial 也可能是 20%（指数 caution / 分数档），不能写死 10%。"""
        result = mv.align_with_permission(
            verdict(evidence={"mainline_count": 2}),
            {"permission": "trial", "max_position_pct": 20},
            overview(),
        )
        self.assertEqual(result["display_title"], "限仓20% · 接力抱团 · 只做核心")

    def test_trial_prefix_falls_back_when_cap_missing(self):
        result = mv.align_with_permission(
            verdict(evidence={"mainline_count": 2}), {"permission": "trial"}, overview()
        )
        self.assertEqual(result["display_title"], "限仓试错 · 接力抱团 · 只做核心")

    def test_normal_keeps_original_title(self):
        result = mv.align_with_permission(
            verdict(evidence={"mainline_count": 2}), {"permission": "normal"}, overview()
        )
        self.assertEqual(result["display_title"], "接力抱团 · 只做核心")

    def test_no_mainline_downgrades_non_forbidden_text(self):
        result = mv.align_with_permission(verdict(), {"permission": "observe"}, overview())
        self.assertEqual(result["display_title"], "无确认主线 · 情绪仅观察承接")
        self.assertEqual(result["display_action"], "无确认主线：只观察承接，不追高")

    def test_permission_gates_match_1023_sample(self):
        result = mv.align_with_permission(verdict(), {"permission": "forbidden"}, overview())
        gates = result["permission_gates"]
        self.assertEqual(len(gates), 6)
        self.assertEqual([gate["achieved"] for gate in gates], [False, False, True, True, True, False])
        self.assertEqual(gates[0]["current"], "3690.48 / 3803.88")
        self.assertEqual(gates[1]["current"], "0个")
        self.assertEqual(gates[5]["current"], "加速去杠杆")

    def test_missing_gate_inputs_are_unknown(self):
        result = mv.align_with_permission(verdict(), {}, {})
        self.assertEqual([gate["achieved"] for gate in result["permission_gates"]], [None, False, None, None, None, None])

    def test_real_get_market_verdict_path_adds_fields_without_mutation(self):
        import tushare_client as tc

        with mock.patch.object(mv, "_verdict_cache", {}), \
             mock.patch.object(tc, "resolve_trade_date", return_value="20261023"), \
             mock.patch.object(tc, "get_market_overview_resilient", return_value=overview()) as get_overview, \
             mock.patch.object(mv, "persist_live_verdict", return_value=verdict()), \
             mock.patch.object(mv, "_previous_verdict_review", return_value=None), \
             mock.patch.object(mv, "get_posture_stats", return_value=[]), \
             mock.patch.object(mv, "get_posture_metrics", return_value=([], {})), \
             mock.patch.object(mv, "get_phase_transition_stats", return_value=[]):
            ov = overview()
            ov["tomorrow_plan"] = {
                "permission": "forbidden", "max_position_pct": 0, "permission_reasons": []
            }
            get_overview.return_value = ov
            original = copy.deepcopy(verdict())
            result = mv.get_market_verdict("2026-10-23")
            get_overview.assert_called_once_with("2026-10-23")
        self.assertEqual(result["display_title"], "风控未解除 · 只观察不开仓")
        self.assertEqual(result["title"], original["title"])
        self.assertEqual(result["posture"], original["posture"])
        self.assertEqual(result["posture_class"], original["posture_class"])


if __name__ == "__main__":
    unittest.main()
