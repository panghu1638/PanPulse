"""动态板「今日净额保送」测试：多日加权口径不追单日脉冲是设计取向，
但今日主力净额全市场前N的板（判例 8/25 液冷服务器 +86.5亿全场第1、
5日-235亿被压到正面第120名）不该在雷达宇宙里查无此人。

保送只解决「进宇宙」，判词引擎照常定性——大概率只拿主动回流/轮动强势，
不会因为单日净额大就冒充主线。
"""
from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))

import market_sources as ms


_YI = 100_000_000


def _board(code: str, name: str, today: float, five: float, ten: float) -> dict:
    return {
        "f12": code,
        "f14": name,
        "f62": today * _YI,
        "f164": five * _YI,
        "f174": ten * _YI,
    }


def _matrix(theme_boards: list[dict]) -> dict[tuple[str, str], dict[str, dict]]:
    matrix: dict[tuple[str, str], dict[str, dict]] = {}
    for key in ("f62", "f164", "f174"):
        matrix[(key, "theme")] = {row["f14"]: row for row in theme_boards}
    matrix[("f62", "industry")] = {}
    matrix[("f164", "industry")] = {}
    matrix[("f174", "industry")] = {}
    return matrix


def _stable_fillers(count: int = 60) -> list[dict]:
    """三窗全正的梯度板池：模拟真实候选池规模(数百块)，
    让多日加权分真正把「今日爆量+多日巨额流出」的板压出前18。"""
    return [
        _board(f"BK9{i:02d}", f"稳定流入{i:02d}", 1.0 + 0.1 * i, 1.0 + 0.1 * i, 1.0 + 0.1 * i)
        for i in range(count)
    ]


class DynamicFastTrackTests(unittest.TestCase):
    def test_today_top_inflow_boards_enter_universe(self):
        boards = _stable_fillers() + [
            _board("BK01", "液冷服务器", 86.5, -235.3, -168.7),
            _board("BK02", "华为概念", 77.8, -725.6, -799.1),
        ]
        specs = ms._pick_dynamic_board_specs(_matrix(boards), set(), set())
        names = {spec["sector"] for spec, _ in specs}
        self.assertIn("液冷服务器", names)
        self.assertIn("华为概念", names)
        flagged = {spec["sector"] for spec, _ in specs if spec.get("today_fast_track")}
        self.assertIn("液冷服务器", flagged)
        self.assertIn("华为概念", flagged)

    def test_fast_track_strictly_top5_no_eviction_of_score_picks(self):
        # 今日净额绝对榜前5全进（含5/10日巨额流出的单日回流板），第6名进不了；
        # 多日加权口径选出的原18席一个不挤占。
        boards = _stable_fillers() + [
            _board("BK01", "液冷服务器", 86.5, -235.0, -160.0),
            _board("BK02", "华为概念", 77.8, -725.0, -790.0),
            _board("BK03", "单日大回流三", 70.0, -100.0, -90.0),
            _board("BK04", "单日大回流四", 60.0, -90.0, -80.0),
            _board("BK05", "单日大回流五", 50.0, -80.0, -70.0),
            _board("BK06", "单日大回流六", 45.0, -70.0, -60.0),
        ]
        specs = ms._pick_dynamic_board_specs(_matrix(boards), set(), set())
        names = [spec["sector"] for spec, _ in specs]
        flagged = {spec["sector"] for spec, _ in specs if spec.get("today_fast_track")}
        self.assertEqual(
            flagged,
            {"液冷服务器", "华为概念", "单日大回流三", "单日大回流四", "单日大回流五"},
        )
        self.assertNotIn("单日大回流六", names)
        self.assertEqual(sum(1 for name in names if name.startswith("稳定流入")), 18)
        self.assertEqual(len(names), 23)

    def test_excluded_keywords_still_blocked_in_fast_track(self):
        # 融资融券这类排除词板常霸今日净额绝对榜（8/25 排第8），保送不得绕过噪声过滤。
        boards = _stable_fillers() + [
            _board("BK00", "融资融券", 120.0, 50.0, 50.0),
            _board("BK01", "液冷服务器", 86.5, -235.0, -160.0),
        ]
        specs = ms._pick_dynamic_board_specs(_matrix(boards), set(), set())
        names = {spec["sector"] for spec, _ in specs}
        self.assertNotIn("融资融券", names)
        self.assertIn("液冷服务器", names)

    def test_fixed_board_names_not_duplicated(self):
        # 固定板名单（如机器人概念）已在宇宙，保送不得重复携带。
        boards = _stable_fillers() + [
            _board("BK01", "机器人概念", 81.4, -30.0, -20.0),
        ]
        specs = ms._pick_dynamic_board_specs(
            _matrix(boards), set(), {"机器人概念"},
        )
        names = [spec["sector"] for spec, _ in specs]
        self.assertEqual(names.count("机器人概念"), 0)


if __name__ == "__main__":
    unittest.main()
