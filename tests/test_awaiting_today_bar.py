"""收盘窗口旧日守卫测试：日线未发布时不重放昨天，盘前/周末/节假日补跑不拦。"""
import os
import sys
import unittest
from datetime import datetime
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))

import tushare_client as tc


def _at(date_time: str) -> datetime:
    return datetime.strptime(date_time, "%Y-%m-%d %H:%M")


class AwaitingTodayBarTest(unittest.TestCase):
    def test_trading_day_post_close_stale_compact_waits(self):
        """交易日收盘后、日线未发布（compact 停在昨天）→ 拦下重放。"""
        with mock.patch.object(tc, "_is_open_trade_day", return_value=True):
            self.assertTrue(tc.awaiting_today_bar(_at("2026-08-21 15:45"), "20260820"))
            self.assertTrue(tc.awaiting_today_bar(_at("2026-08-21 16:29"), "20260820"))

    def test_published_bar_passes(self):
        """当日日线已发布（compact==今天）→ 放行。"""
        with mock.patch.object(tc, "_is_open_trade_day", return_value=True):
            self.assertFalse(tc.awaiting_today_bar(_at("2026-08-21 16:05"), "20260821"))

    def test_weekend_and_preopen_catchup_pass(self):
        """周末与盘前的旧日补跑合法，不拦。"""
        with mock.patch.object(tc, "_is_open_trade_day", return_value=True) as cal:
            self.assertFalse(tc.awaiting_today_bar(_at("2026-08-22 15:45"), "20260821"))
            self.assertFalse(tc.awaiting_today_bar(_at("2026-08-21 08:00"), "20260820"))
            cal.assert_not_called()  # 周末/盘前短路，不查日历

    def test_holiday_post_close_catchup_passes(self):
        """节假日收盘后补跑上一交易日，合法放行。"""
        with mock.patch.object(tc, "_is_open_trade_day", return_value=False):
            self.assertFalse(tc.awaiting_today_bar(_at("2026-10-07 15:45"), "20260930"))

    def test_calendar_failure_does_not_block(self):
        """交易日历查不到（按非交易日处理）→ 放行，宁可白跑不堵补跑。"""
        with mock.patch.object(tc, "_is_open_trade_day", return_value=False):
            self.assertFalse(tc.awaiting_today_bar(_at("2026-08-21 15:45"), "20260820"))


if __name__ == "__main__":
    unittest.main()
