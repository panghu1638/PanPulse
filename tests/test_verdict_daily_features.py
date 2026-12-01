"""判词日特征佐证（2026-09-27 最终方案第 1 步 B）单测。

三件：①宽表字段进 evidence；②retreat/ice 且 Tushare 全市场主力净占比
≤-2.0%（2026-11-13 由板块求和 ≤-1000 亿换源标定）时 combined_note 加资金佐证行；
③节前标签常驻+结构强豁免文案。
缺档（宽表无行）静默跳过是显式契约。
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

import market_verdict as mv  # noqa: E402


def _base_m(**over):
    m = {
        "trade_date": "2026-09-24", "up_ratio": 30.0, "down_ratio": 68.0,
        "limit_up": 52, "limit_down": 8, "previous_limit_up": 51,
        "previous_limit_down": 3, "premium": -1.2, "premium_samples": 20,
        "promotion_rate": 10.0, "multi_board_count": 9, "highest_board": 5,
        "zha_ban_rate": 25.0, "mainline_count": 2, "estimated": False,
        "repair_count": None, "limit_down_state": None, "breadth_state": None,
        "relay_state": None, "relay_state_label": "", "limit_down_continuation_rate": None,
        "limit_down_feedback": None, "amount_trend": "", "limit_up_counts": [],
    }
    m.update(over)
    return m


FEATS_HEAVY_OUTFLOW = {
    "open_reception": 5, "intraday_rally_pct": 0.01, "main_net_yi": -2268.6,
    "morning_peak_yi": -91.3, "tail_giveback_pct": 2177.3, "pre_holiday_day": 1,
}


# 9/24 真实 Tushare 档：主力净额 -636 亿、净占比 -3.83%
FUND_HEAVY = {"main_net": -636.4, "net_ratio_pct": -3.83}


class DailyFeatureEvidenceTest(unittest.TestCase):
    def setUp(self):
        # 默认 Tushare 当日无档；单测绝不触真实库
        patcher = mock.patch.object(mv, "_main_fund_day", return_value=None)
        self.fund = patcher.start()
        self.addCleanup(patcher.stop)

    def test_features_into_evidence_and_retreat_note(self):
        # 9/24 画像：retreat（跌比68%）+ Tushare 净占比 -3.83% → 佐证行
        self.fund.return_value = dict(FUND_HEAVY)
        with mock.patch.object(mv, "_daily_features_row", return_value=dict(FEATS_HEAVY_OUTFLOW)):
            v = mv.compose_verdict(_base_m(), None, {})
        self.assertEqual(v["evidence"].get("main_net_yi"), -2268.6)
        self.assertEqual(v["evidence"].get("main_net_ratio"), -3.83)
        self.assertEqual(v["evidence"].get("open_reception"), 5)
        self.assertIn("主力资金确认离场：全市场主力净流出636亿（净占比-3.83%）", v["combined_note"])
        # 节前第1日 + 结构弱（涨停52≥40 其实算强——本例 promo10 但 limit_up=52
        # 命中≥40 豁免）——检查标签与豁免文案
        self.assertIn("长假前第1个交易日", v["combined_note"])

    def test_preholiday_strong_structure_exemption(self):
        # 晋级率 55% ≥50：结构强 → 豁免文案（924 圈套铁律）
        feats = dict(FEATS_HEAVY_OUTFLOW); feats["main_net_yi"] = -400.0
        with mock.patch.object(mv, "_daily_features_row", return_value=feats):
            v = mv.compose_verdict(_base_m(promotion_rate=55.0, up_ratio=45.0), None, {})
        self.assertIn("结构偏强，节前效应豁免提示", v["combined_note"])

    def test_giveback_day_note(self):
        # 9/22 画像：早盘峰值 1037 ≥300 且回吐 1445/1037 ≥60% → 稳住跑路警示
        feats = {"open_reception": 12, "intraday_rally_pct": 0.3,
                 "main_net_yi": -408.0, "morning_peak_yi": 1037.2,
                 "tail_giveback_pct": 1445.2, "pre_holiday_day": 3}
        with mock.patch.object(mv, "_daily_features_row", return_value=feats):
            v = mv.compose_verdict(_base_m(up_ratio=48.0, down_ratio=50.0), None, {})
        self.assertIn("稳住跑路形态", v["combined_note"])

    def test_no_features_row_silent(self):
        # 宽表无行（老档/盘中等）：evidence 无新键、note 无新行——不炸不补
        with mock.patch.object(mv, "_daily_features_row", return_value=None):
            v = mv.compose_verdict(_base_m(), None, {})
        self.assertNotIn("main_net_yi", v["evidence"])
        self.assertNotIn("主力资金确认离场", v["combined_note"] or "")
        self.assertNotIn("长假前", v["combined_note"] or "")

    def test_mild_outflow_no_note(self):
        # 净占比 -1.9% 未到 -2.0% 门槛：不加佐证行（避免弱流出刷屏）
        self.fund.return_value = {"main_net": -300.0, "net_ratio_pct": -1.9}
        with mock.patch.object(mv, "_daily_features_row", return_value=None):
            v = mv.compose_verdict(_base_m(), None, {})
        self.assertNotIn("主力资金确认离场", v["combined_note"] or "")
        self.assertEqual(v["evidence"].get("main_net_ratio"), -1.9)

    def test_threshold_inclusive(self):
        self.fund.return_value = {"main_net": -400.0, "net_ratio_pct": -2.0}
        with mock.patch.object(mv, "_daily_features_row", return_value=None):
            v = mv.compose_verdict(_base_m(), None, {})
        self.assertIn("主力资金确认离场", v["combined_note"] or "")

    def test_old_board_sum_no_longer_triggers(self):
        # 旧口径 -2269 亿但 Tushare 当日未发布：不出佐证行，不回退板块求和口径
        with mock.patch.object(mv, "_daily_features_row", return_value=dict(FEATS_HEAVY_OUTFLOW)):
            v = mv.compose_verdict(_base_m(), None, {})
        self.assertNotIn("主力资金确认离场", v["combined_note"] or "")
        self.assertNotIn("main_net_ratio", v["evidence"])

    def test_non_retreat_phase_no_note(self):
        self.fund.return_value = dict(FUND_HEAVY)
        m = _base_m(up_ratio=75.0, down_ratio=22.0, limit_up=90, previous_limit_up=60,
                    limit_down=1, previous_limit_down=3, premium=3.0, promotion_rate=45.0)
        with mock.patch.object(mv, "_daily_features_row", return_value=None):
            v = mv.compose_verdict(m, None, {})
        self.assertNotIn(v["phase"], ("retreat", "ice"))
        self.assertNotIn("主力资金确认离场", v["combined_note"] or "")


if __name__ == "__main__":
    unittest.main()
