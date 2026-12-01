# -*- coding: utf-8 -*-
"""#11 对照实验分轨单测（2026-09-02 重构）：五轨覆盖、两版选法、主选轨 cap。"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))

from trend_confirm_screener import assign_arms, rank_and_cap_picks, rank_by_volume


def _pick(code, above, ret5, vol):
    return {"code": code, "above_ma5": above, "ret_5d": ret5, "vol_ratio": vol}


def _candidates():
    # 6 只主线票 M1..M6 + 1 只主线未选 M7 + 6 只全市场票 X1..X6
    # 旧排序键=(强趋势加速, MA5上方天数, 5日涨幅) 降序；新排序=量比降序（仅主线池内）
    return [
        _pick("M1", 10, 12, 0.8),   # 旧排序第1（加速键命中）→ 原版主选
        _pick("X1", 10, 11, 0.9),   # 旧排序第2 → 原版主选
        _pick("X2", 9, 9, 0.7),     # 旧排序第3 → 原版主选
        _pick("M2", 8, 6, 3.0),     # 旧排序第4 + 新排序第1 → 两版共选
        _pick("X3", 7, 5, 1.2),     # 旧排序第5 → 原版主选
        _pick("M3", 6, 5, 2.8),     # 新排序第2 → 新版主选
        _pick("X4", 5, 4, 1.1),     # 未入选非主线 → 全市场观察
        _pick("M4", 4, 3, 2.5),     # 新排序第3 → 新版主选
        _pick("X5", 3, 3, 1.0),     # 全市场观察
        _pick("M5", 2, 2, 2.2),     # 新排序第4 → 新版主选
        _pick("X6", 2, 1, 0.9),     # 全市场观察
        _pick("M6", 1, 1, 2.0),     # 新排序第5 → 新版主选
        _pick("M7", 1, 0, 1.5),     # 主线内未入选 → 新版票池
    ]


def _universe():
    return {c: {"sector": "主线板块", "state": "mainline"}
            for c in ("M1", "M2", "M3", "M4", "M5", "M6", "M7")}


class AssignArmsTest(unittest.TestCase):
    def test_five_arms_all_covered(self):
        armed = assign_arms(_candidates(), _universe())
        by_code = {p["code"]: p["arm"] for p in armed}
        self.assertEqual(by_code["M2"], "两版共选")
        self.assertEqual({c for c, a in by_code.items() if a == "原版主选"},
                         {"M1", "X1", "X2", "X3"})
        self.assertEqual({c for c, a in by_code.items() if a == "新版主选"},
                         {"M3", "M4", "M5", "M6"})
        self.assertEqual(by_code["M7"], "新版票池")
        self.assertEqual({c for c, a in by_code.items() if a == "全市场观察"},
                         {"X4", "X5", "X6"})

    def test_main_track_respects_cap_of_five(self):
        armed = assign_arms(_candidates(), _universe())
        counts: dict[str, int] = {}
        for p in armed:
            counts[p["arm"]] = counts.get(p["arm"], 0) + 1
        # 两条主选轨各 ≤5：原版主选 4 + 两版共选 1 = 旧轨 5；新版主选 4 + 共选 1 = 新轨 5
        self.assertLessEqual(counts["原版主选"] + counts["两版共选"], 5)
        self.assertLessEqual(counts["新版主选"] + counts["两版共选"], 5)

    def test_new_rank_is_volume_desc_within_mainline_only(self):
        ranked = rank_by_volume([p for p in _candidates() if p["code"] in _universe()])
        self.assertEqual([p["code"] for p in ranked[:5]], ["M2", "M3", "M4", "M5", "M6"])

    def test_old_rank_keeps_acceleration_first_as_control_arm(self):
        ranked = rank_and_cap_picks(_candidates())
        # 原版对照臂选法保持历史口径：加速键命中者优先（M1/X1 在前）
        self.assertEqual({p["code"] for p in ranked[:2]}, {"M1", "X1"})
        self.assertEqual(len(ranked), 5)

    def test_empty_results_and_universe(self):
        self.assertEqual(assign_arms([], {}), [])


if __name__ == "__main__":
    unittest.main()
