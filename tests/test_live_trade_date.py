"""resolve_live_trade_date 当日直通规则单测（2026-08-17 周一午间实测教训）。

tushare 日线收盘后才发布，盘中 resolve_trade_date 会把"今天"退回上一交易日，
导致东财 live 涨跌停池与 5 分钟桶快照整个交易日失效。规则：
请求日=今天 且 今天是交易日 且 已过 09:25 → 返回今天；否则回落 resolve_trade_date。
"""
import unittest
from datetime import datetime
from unittest import mock

import tushare_client as tc


def _at(moment: str) -> datetime:
    return datetime.strptime(f"2026-08-17 {moment}", "%Y-%m-%d %H:%M")


class ResolveLiveTradeDateTests(unittest.TestCase):
    def test_intraday_today_passthrough(self):
        # 交易时段 + 今天是交易日 + 请求今天 → 直通今天
        with mock.patch.object(tc, "_is_open_trade_day", return_value=True):
            self.assertEqual(
                tc.resolve_live_trade_date("2026-08-17", now=_at("10:30")),
                "20260817",
            )

    def test_today_before_auction_falls_back(self):
        # 09:25 集合竞价前，今天仍回落到上一已发布交易日
        with (
            mock.patch.object(tc, "_is_open_trade_day", return_value=True),
            mock.patch.object(
                tc, "resolve_trade_date", return_value="20260814"
            ) as resolve,
        ):
            self.assertEqual(
                tc.resolve_live_trade_date("2026-08-17", now=_at("09:10")),
                "20260814",
            )
            resolve.assert_called_once_with("20260817", force=False)

    def test_non_trade_today_falls_back(self):
        # 周末/节假日请求"今天" → 回落（东财当日接口对非交易日无池，不能直通）
        with (
            mock.patch.object(tc, "_is_open_trade_day", return_value=False),
            mock.patch.object(tc, "resolve_trade_date", return_value="20260814"),
        ):
            self.assertEqual(
                tc.resolve_live_trade_date("2026-08-17", now=_at("10:30")),
                "20260814",
            )

    def test_historical_date_unchanged(self):
        # 历史日期走原 resolve 逻辑
        with mock.patch.object(
            tc, "resolve_trade_date", return_value="20260814"
        ) as resolve:
            self.assertEqual(
                tc.resolve_live_trade_date("2026-08-14", now=_at("10:30")),
                "20260814",
            )
            resolve.assert_called_once_with("20260814", force=False)

    def test_after_close_evening_still_today(self):
        # 收盘后晚间（tushare 日线未发布时）也应拿到今天的东财终态池
        with mock.patch.object(tc, "_is_open_trade_day", return_value=True):
            self.assertEqual(
                tc.resolve_live_trade_date("2026-08-17", now=_at("20:00")),
                "20260817",
            )


if __name__ == "__main__":
    unittest.main()
