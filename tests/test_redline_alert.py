import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))

from redline_alert import compound_pct, pick_badge


class CompoundPctTest(unittest.TestCase):
    def test_compound(self):
        """逐日复利：+10% 再 +10% = +21%，不是简单相加 20%。"""
        self.assertAlmostEqual(compound_pct([10.0, 10.0]), 21.0)
        self.assertAlmostEqual(compound_pct([]), 0.0)

    def test_compound_mixed(self):
        """-10% 再 +25%：0.9×1.25=1.125 → +12.5%。"""
        self.assertAlmostEqual(compound_pct([-10.0, 25.0]), 12.5)


class PickBadgeTest(unittest.TestCase):
    def test_ten_day_alert(self):
        """10日累计92%（红线的92%）→ 10日标注。"""
        self.assertEqual(pick_badge(92.0, 150.0), "·红线10日92%⚠")

    def test_thirty_day_alert(self):
        """10日未触线、30日180%（红线的90%）→ 30日标注。"""
        self.assertEqual(pick_badge(50.0, 180.0), "·红线30日180%⚠")

    def test_closer_window_wins(self):
        """两窗口都触警时取距红线比例更近者（10日95% vs 30日178%→0.893）。"""
        self.assertEqual(pick_badge(95.0, 178.0), "·红线10日95%⚠")

    def test_below_threshold_no_badge(self):
        """均不足85%（80%/80%）不标注。"""
        self.assertIsNone(pick_badge(80.0, 160.0))

    def test_partial_window(self):
        """次新缺10日窗口：只用30日判；两者都缺不标注。"""
        self.assertEqual(pick_badge(None, 175.0), "·红线30日175%⚠")
        self.assertIsNone(pick_badge(None, 100.0))
        self.assertIsNone(pick_badge(None, None))


if __name__ == "__main__":
    unittest.main()
