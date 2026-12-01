"""历史分时 tushare stk_mins 备源测试（2026-09-30 东财掐连事故延伸）。

东财 trends2 仅保 5 日窗口且当前对 Python TLS 指纹掐连；腾讯 minute 仅当日。
历史日（东财窗口外）此前只能降级「不可回溯」。tushare stk_mins 实测有权限
（600519@2026-09-22 返回 241 根真实数据），作为历史日备源补齐。
覆盖：
1. _parse_stk_mins_df：tushare DataFrame（倒序+午休零量分钟）→ minutes 结构
   （时间升序、零量剔除、均价线累计额÷累计量(手×100)口径）
2. get_stock_intraday 历史日回退：东财挂+腾讯挂 → tushare stk_mins 补查
3. tushare 也无该日数据 → 维持「不可回溯」降级语义
"""
import unittest
from unittest import mock

import pandas as pd

import emhttp
import stock_indicators


def _mk_df_rows():
    # 模拟 tushare stk_mins 实际返回：倒序（新→旧）、含午休零量分钟
    return [
        ("600519.SH", "2026-09-22 15:00:00", 1253.80, 1253.80, 1253.80, 1253.80, 24800.0, 31094240.0),
        ("600519.SH", "2026-09-22 14:59:00", 1255.50, 1255.50, 1255.50, 1255.50, 0.0, 0.0),
        ("600519.SH", "2026-09-22 13:00:00", 1252.90, 1252.90, 1252.90, 1252.90, 3100.0, 3886251.0),
        ("600519.SH", "2026-09-22 11:30:00", 1251.00, 1251.00, 1251.00, 1251.00, 1200.0, 1501200.0),
        ("600519.SH", "2026-09-22 11:29:00", 1250.50, 1250.50, 1250.50, 1250.50, 0.0, 0.0),
        ("600519.SH", "2026-09-22 09:30:00", 1252.15, 1252.15, 1252.15, 1252.15, 23236.0, 29094956.0),
    ]


_COLS = ["ts_code", "trade_time", "close", "open", "high", "low", "vol", "amount"]


class ParseStkMinsTest(unittest.TestCase):
    def test_parse_orders_asc_and_drops_zero_vol(self):
        out = stock_indicators._parse_stk_mins_df(pd.DataFrame(_mk_df_rows(), columns=_COLS))
        # 零量分钟（11:29/14:59）剔除；时间升序
        self.assertEqual([m["time"] for m in out], ["09:30", "11:30", "13:00", "15:00"])
        first = out[0]
        self.assertEqual(first["price"], 1252.15)
        self.assertEqual(first["vol"], 232.36)  # 23236 股 → 232.36 手（东财口径）
        self.assertEqual(first["avg"], 1252.15)
        # 均价 = 累计额 ÷ 累计股数（tushare vol 原生单位股）
        total_amt = 29094956.0 + 1501200.0
        total_shares = 23236 + 1200  # 股（测试数据 vol 列即股）
        self.assertAlmostEqual(out[1]["avg"], round(total_amt / total_shares, 3))

    def test_empty_df(self):
        self.assertEqual(stock_indicators._parse_stk_mins_df(pd.DataFrame(columns=_COLS)), [])


class IntradayStkMinsFallbackTest(unittest.TestCase):
    def setUp(self):
        stock_indicators._trends_cache.clear()
        stock_indicators._stk_mins_cache.clear()

    def _run(self, date_iso, stk_rows):
        em_call = mock.Mock(side_effect=RuntimeError("Remote end closed"))
        tx_call = mock.Mock(side_effect=RuntimeError("tx down"))
        stk_call = mock.Mock(return_value=pd.DataFrame(stk_rows or [], columns=_COLS))
        with mock.patch.object(emhttp, "get_json_first_ok", em_call), \
             mock.patch.object(emhttp, "get_json", tx_call), \
             mock.patch.object(stock_indicators.tc.pro, "stk_mins", stk_call):
            result = stock_indicators.get_stock_intraday("600519", date_iso)
        return result, stk_call

    def test_history_date_falls_back_to_tushare_stk_mins(self):
        result, stk_call = self._run("2026-09-22", _mk_df_rows())
        self.assertTrue(result["available"])
        self.assertEqual(result["backup_source"], "tushare_stk_mins")
        self.assertEqual(len(result["minutes"]), 4)
        stk_call.assert_called_once()
        kwargs = stk_call.call_args.kwargs
        self.assertEqual(kwargs["ts_code"], "600519.SH")
        self.assertIn("2026-09-22", kwargs["start_date"])

    def test_stk_mins_positive_result_cached_immutable(self):
        # 历史日数据不可变：正结果进程内永久缓存（接口限频 1次/小时，重复查不能烧额度）
        result1, stk_call = self._run("2026-09-22", _mk_df_rows())
        result2, stk_call2 = self._run("2026-09-22", _mk_df_rows())
        self.assertTrue(result1["available"] and result2["available"])
        self.assertEqual(stk_call.call_count, 1)
        stk_call2.assert_not_called()

    def test_stk_mins_empty_result_negative_cached(self):
        # 空结果负缓存：tushare 无该日数据时同进程不反复打接口
        result1, _ = self._run("2026-09-22", [])
        result2, stk_call2 = self._run("2026-09-22", _mk_df_rows())
        self.assertFalse(result1["available"])
        self.assertIn(result2["reason"], ("该日分时已不可回溯（东财/腾讯源均故障且 tushare 分钟线无该日数据）",
                                          "该日分时已不可回溯（东财仅保留最近约5个交易日，可查：2026-09-22）"))
        # 第二次命中负缓存，不再调接口
        stk_call2.assert_not_called()

    def test_tushare_empty_keeps_unavailable(self):
        result, _ = self._run("2026-09-22", [])
        self.assertFalse(result["available"])
        self.assertIn("不可回溯", result["reason"])


if __name__ == "__main__":
    unittest.main()
