import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))

from zt_archive_tushare import (
    is_limit_close,
    streak_from_history,
)


class IsLimitCloseTest(unittest.TestCase):
    def test_exact_match(self):
        """收盘价 == 涨停价（交易所口径精确到分）。"""
        self.assertTrue(is_limit_close(11.0, 11.0))
        self.assertTrue(is_limit_close(10.53, 10.53))

    def test_not_limit(self):
        self.assertFalse(is_limit_close(10.9, 11.0))

    def test_no_limit_price_excluded(self):
        """无涨跌幅限制日（新股首日等）up_limit 为空/0 → 排除。"""
        self.assertFalse(is_limit_close(12.0, None))
        self.assertFalse(is_limit_close(12.0, 0))

    def test_tolerance(self):
        """浮点误差 0.001 内视为涨停。"""
        self.assertTrue(is_limit_close(11.0000009, 11.0))
        self.assertFalse(is_limit_close(11.01, 11.0))

    def test_zero_close_excluded(self):
        self.assertFalse(is_limit_close(0, 11.0))


class StreakFromHistoryTest(unittest.TestCase):
    def test_first_day(self):
        """此前无档 → 1 板。"""
        self.assertEqual(streak_from_history("000001.SZ", [], {}), 1)

    def test_consecutive_days(self):
        """前两日连续在档 → 3 板。"""
        codes = {"20260701": {"000001.SZ"}, "20260702": {"000001.SZ"}}
        self.assertEqual(
            streak_from_history("000001.SZ", ["20260702", "20260701"], codes), 3,
        )

    def test_gap_resets(self):
        """前日在档、再前日不在 → 2 板（断板重新计数）。"""
        codes = {"20260701": set(), "20260702": {"000001.SZ"}}
        self.assertEqual(
            streak_from_history("000001.SZ", ["20260702", "20260701"], codes), 2,
        )

    def test_desc_order_matters(self):
        """prior_days_desc 必须按降序：中间断档即停。"""
        codes = {
            "20260628": {"000001.SZ"},
            "20260629": set(),                      # 断
            "20260630": {"000001.SZ"},
        }
        self.assertEqual(
            streak_from_history(
                "000001.SZ", ["20260630", "20260629", "20260628"], codes,
            ),
            2,
        )


if __name__ == "__main__":
    unittest.main()
