"""涨停板形态分类单测：首封时间 + 炸板次数 → 六类板。

口径：一字=9:25竞价封死未开板；T字=竞价封死后炸开回封；秒板=9:31前；
早盘=10:00前；盘中=中间；尾盘=14:30起（偷袭板）。
"""
import unittest

from tushare_client import _board_type


class BoardTypeTests(unittest.TestCase):
    def test_auction_seal_no_break_is_yizi(self):
        self.assertEqual(_board_type("09:25", 0), "一字")

    def test_auction_seal_with_break_is_tzi(self):
        self.assertEqual(_board_type("09:25", 1), "T字")
        self.assertEqual(_board_type("09:25", 9), "T字")

    def test_opening_minute_is_miao(self):
        self.assertEqual(_board_type("09:30", 0), "秒板")
        self.assertEqual(_board_type("09:31", 2), "秒板")

    def test_morning_before_ten(self):
        self.assertEqual(_board_type("09:32", 0), "早盘")
        self.assertEqual(_board_type("10:00", 0), "早盘")

    def test_midday(self):
        self.assertEqual(_board_type("10:01", 0), "盘中")
        self.assertEqual(_board_type("13:45", 3), "盘中")

    def test_late_raid(self):
        self.assertEqual(_board_type("14:30", 0), "尾盘")
        self.assertEqual(_board_type("14:55", 0), "尾盘")

    def test_missing_time_is_unknown(self):
        self.assertEqual(_board_type(None, 0), "未知")
        self.assertEqual(_board_type("", 0), "未知")


if __name__ == "__main__":
    unittest.main()
