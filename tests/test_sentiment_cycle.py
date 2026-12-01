import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

from sentiment_cycle import (
    build_daily_stats,
    build_high_risk,
    build_rotation,
    rotation_tag,
    turnover_threshold,
)


class BuildDailyStatsTest(unittest.TestCase):
    def test_broken_rate(self):
        """炸板率 = broken/(up+broken)，东财口径。"""
        days = build_daily_stats(
            [{"date": "2026-08-28", "pool": 83, "top_streak": 7, "lianban": 18}],
            {"2026-08-28": {"up": 82, "broken": 16}},
        )
        self.assertEqual(days[0]["broken"], 16)
        self.assertAlmostEqual(days[0]["broken_rate"], 16.3, places=1)

    def test_missing_pool_details_leaves_none(self):
        """东财缺档日炸板率 None，不臆造 0。"""
        days = build_daily_stats(
            [{"date": "2026-07-02", "pool": 60, "top_streak": 5, "lianban": 12}],
            {},
        )
        self.assertIsNone(days[0]["broken"])
        self.assertIsNone(days[0]["broken_rate"])

    def test_zero_up_guard(self):
        """up=0 时除零保护 → None。"""
        days = build_daily_stats(
            [{"date": "2026-08-01", "pool": 1, "top_streak": 1, "lianban": 0}],
            {"2026-08-01": {"up": 0, "broken": 3}},
        )
        self.assertIsNone(days[0]["broken_rate"])


class RotationTagTest(unittest.TestCase):
    def test_sustained(self):
        self.assertEqual(rotation_tag(5, 4), "sustained")

    def test_emerging(self):
        self.assertEqual(rotation_tag(4, 1), "emerging")

    def test_fading(self):
        self.assertEqual(rotation_tag(1, 6), "fading")

    def test_no_signal(self):
        """两日都没到 3 家聚集 → 空串。"""
        self.assertEqual(rotation_tag(2, 2), "")

    def test_none_treated_as_zero(self):
        self.assertEqual(rotation_tag(None, 3), "fading")
        self.assertEqual(rotation_tag(3, None), "emerging")


class BuildRotationTest(unittest.TestCase):
    def test_rows_tags_and_sort(self):
        """今日聚集降序排前；从未≥2家的行业不入表。"""
        dates = ["2026-08-26", "2026-08-27", "2026-08-28"]
        rotation = build_rotation({
            "农药化肥": {"2026-08-26": 1, "2026-08-27": 1, "2026-08-28": 5},
            "元器件": {"2026-08-26": 3, "2026-08-27": 6, "2026-08-28": 3},
            "半导体": {"2026-08-26": 4, "2026-08-27": 5, "2026-08-28": 1},
            "杂音": {"2026-08-28": 1},
        }, dates)
        industries = [r["industry"] for r in rotation["rows"]]
        self.assertEqual(industries, ["农药化肥", "元器件", "半导体"])
        tags = {r["industry"]: r["tag"] for r in rotation["rows"]}
        self.assertEqual(tags["农药化肥"], "emerging")
        self.assertEqual(tags["元器件"], "sustained")
        self.assertEqual(tags["半导体"], "fading")
        self.assertNotIn("杂音", tags)
        # counts 按窗口日期对齐，缺日为 None
        counts = {r["industry"]: r["counts"] for r in rotation["rows"]}["农药化肥"]
        self.assertEqual(counts, [1, 1, 5])

    def test_max_rows_cap(self):
        dates = ["2026-08-27", "2026-08-28"]
        rotation = build_rotation(
            {f"行业{i}": {"2026-08-28": i} for i in range(1, 20)}, dates, max_rows=5,
        )
        self.assertEqual(len(rotation["rows"]), 5)
        # 截断的是排序后的前 5（今日聚集最大）
        self.assertEqual(rotation["rows"][0]["industry"], "行业19")


class TurnoverThresholdTest(unittest.TestCase):
    def test_size_scaling(self):
        """60亿+ 盘阈值降到 15%，小盘 20%。"""
        self.assertEqual(turnover_threshold(30.0), 20.0)
        self.assertEqual(turnover_threshold(59.9), 20.0)
        self.assertEqual(turnover_threshold(60.0), 15.0)
        self.assertEqual(turnover_threshold(277.9), 15.0)
        self.assertEqual(turnover_threshold(None), 20.0)


class BuildHighRiskTest(unittest.TestCase):
    def test_small_cap_turnover_break(self):
        """30亿盘 25% 换手 > 20% 阈值 → 高危。"""
        rows = build_high_risk(
            [{"ts_code": "000017.SZ", "name": "深中华A", "industry": "服饰",
              "streak": 7, "turnover_rate": 25.08, "circ_mv_yi": 50.5}],
            {"000017.SZ": {"open_count": 14, "first_limit_time": "09:33"}},
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["streak"], 7)
        self.assertEqual(rows[0]["open_count"], 14)
        self.assertTrue(any("换手" in r for r in rows[0]["reasons"]))
        self.assertTrue(any("开板" in r for r in rows[0]["reasons"]))

    def test_large_cap_lower_bar(self):
        """136亿盘 16.6% 换手：按 20% 不算、按 15% 算——大盘用低阈值。"""
        row = {"ts_code": "603011.SH", "name": "合锻智能", "industry": "专用机械",
               "streak": 2, "turnover_rate": 16.59, "circ_mv_yi": 136.7}
        self.assertEqual(build_high_risk([row], {})[0]["reasons"], ["换手17%>15%"])

    def test_open_count_alone_triggers(self):
        """换手不高但开板≥5 → 仅开板理由。"""
        rows = build_high_risk(
            [{"ts_code": "600479.SH", "name": "千金药业", "industry": "中成药",
              "streak": 3, "turnover_rate": 5.0, "circ_mv_yi": 55.8}],
            {"600479.SH": {"open_count": 5, "first_limit_time": "09:34"}},
        )
        self.assertEqual(rows[0]["reasons"], ["开板5次"])

    def test_healthy_stock_excluded(self):
        """无超标信号的健康连板票不入名单。"""
        rows = build_high_risk(
            [{"ts_code": "002709.SZ", "name": "海鸥住工", "industry": "家居用品",
              "streak": 5, "turnover_rate": 1.04, "circ_mv_yi": 37.4}],
            {"002709.SZ": {"open_count": 0, "first_limit_time": "09:25"}},
        )
        self.assertEqual(rows, [])

    def test_no_detail_no_false_open_count(self):
        """东财缺该票明细：开板理由不成立，只看换手。"""
        rows = build_high_risk(
            [{"ts_code": "000001.SZ", "name": "甲", "industry": "x",
              "streak": 2, "turnover_rate": 30.0, "circ_mv_yi": 30.0}],
            {},
        )
        self.assertEqual(rows[0]["reasons"], ["换手30%>20%"])

    def test_sort_by_streak_desc(self):
        """高度降序排前，同高度换手大者排前——竞价先盯最高板。"""
        rows = build_high_risk([
            {"ts_code": "000002.SZ", "name": "低板高换手", "industry": "a",
             "streak": 2, "turnover_rate": 50.0, "circ_mv_yi": 30.0},
            {"ts_code": "000003.SZ", "name": "高板", "industry": "b",
             "streak": 6, "turnover_rate": 25.0, "circ_mv_yi": 40.0},
        ], {})
        self.assertEqual([r["name"] for r in rows], ["高板", "低板高换手"])


if __name__ == "__main__":
    unittest.main()
