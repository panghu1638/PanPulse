"""判词标题宽度/主线门（2026-09-27 用户实报判词打架案）单测。

9/24 实证：relay=strengthening（晋级 25.5%+溢价 +0.55%+连板 13 家）但
上涨占比 20.2%、主线 0、主力净流出 2269 亿——「赚钱扩散·聚焦主线」在
普跌日失真，与 ice 相位/防守姿态/禁止开仓预案全线打架。
修复=strengthening 标题加宽度门（up_ratio≥45）与主线门（mainline≥1），
不够格降级「接力抱团 · 只做核心」（与 scope 局部抱团同语义）。
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

import market_verdict as mv  # noqa: E402


def _m(**over):
    m = {
        "up_ratio": 55.0, "down_ratio": 40.0, "limit_up": 80, "limit_down": 5,
        "mainline_count": 3, "breadth_state": None, "relay_state": "strengthening",
        "relay_state_label": "接力增强", "amount_trend": "放量",
    }
    m.update(over)
    return m


class StrengtheningTitleGateTest(unittest.TestCase):
    def _title(self, **over):
        title, _scope = mv._verdict_title_scope(_m(**over), {}, "ferment")
        return title

    def test_healthy_strengthening_keeps_title(self):
        # 真扩散：上涨 55%≥45 且主线 3≥1 → 原标题保留
        self.assertEqual(self._title(), "赚钱扩散 · 聚焦主线")

    def test_924_case_downgraded(self):
        # 9/24 实证画像：宽度 20.2% + 主线 0 → 降级「接力抱团」
        self.assertEqual(
            self._title(up_ratio=20.2, down_ratio=77.5, mainline_count=0),
            "接力抱团 · 只做核心",
        )

    def test_breadth_ok_but_no_mainline_downgrades(self):
        # 宽度够但无主线：「聚焦主线」无从聚焦 → 降级
        self.assertEqual(
            self._title(up_ratio=50.0, mainline_count=0),
            "接力抱团 · 只做核心",
        )

    def test_mainline_ok_but_narrow_breadth_downgrades(self):
        # 有主线但宽度 30%：赚钱没在扩散 → 降级
        self.assertEqual(
            self._title(up_ratio=30.0, mainline_count=2),
            "接力抱团 · 只做核心",
        )

    def test_mainline_none_treated_as_zero(self):
        # 历史档 mainline_count=None：按 0 处理 → 降级（保守）
        self.assertEqual(self._title(mainline_count=None), "接力抱团 · 只做核心")


if __name__ == "__main__":
    unittest.main()
