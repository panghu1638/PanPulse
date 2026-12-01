"""出票入场价与信号日对齐（2026-09-09 混合日期事故修复）。

事故：降级窗（个股日线 15:50 已发布、指数 16:03 才发布）内 #2/#12 信号按
日历/备源判定为今日，get_quote 内部 resolve_trade_date 绑 tushare 指数发布
被钳到昨日 → entry_trade_date=9/8、pick_date=9/9，评估链立即把信号当天涨幅
当「T+1」填出（云煤能源 +7.89% 等 5 行未来函数样本）。

覆盖：resolve_pick_entry 主源命中不打备源 / 被钳昨日必走备源对齐 / 备源缺
也不落更早日期；fetch_stock_daily_backup_bar 东财主源 secid、腾讯兜底、无该日 None。
"""
import unittest
from unittest import mock

import screener_base
import tushare_client as tc


def _em_payload(dates_closes: list[tuple[str, str, str]]) -> dict:
    lines = [f"{d},{o},{c},9.98,4.30" for d, o, c in dates_closes]
    return {"data": {"klines": lines}}


def _tx_payload(symbol: str, dates_closes: list[tuple[str, str, str]]) -> dict:
    return {"data": {symbol: {"day": [[d, o, c, "9.98", "4.30", "300000"] for d, o, c in dates_closes]}}}


class ResolvePickEntryTests(unittest.TestCase):
    """入场价解析：主源日期==信号日直接用；不符/无价走当日 bar 备源对齐。"""

    def tearDown(self):
        mock.patch.stopall()

    def test_quote_exact_day_skips_backup(self):
        quote = mock.patch.object(
            tc, "get_quote",
            return_value={"close": 4.92, "trade_date": "2026-09-09"},
        ).start()
        backup = mock.patch.object(tc, "fetch_stock_daily_backup_bar").start()
        close, td = screener_base.resolve_pick_entry("600792", "2026-09-09")
        self.assertEqual((close, td), (4.92, "2026-09-09"))
        quote.assert_called_once()
        backup.assert_not_called()

    def test_quote_clamped_to_previous_day_falls_back(self):
        # 9/9 事故签名：请求 9/9，主源被指数发布闸钳回 9/8（昨日收盘价）
        mock.patch.object(
            tc, "get_quote",
            return_value={"close": 4.56, "trade_date": "2026-09-08"},
        ).start()
        mock.patch.object(
            tc, "fetch_stock_daily_backup_bar",
            return_value={"date": "2026-09-09", "open": 4.56, "close": 4.92},
        ).start()
        close, td = screener_base.resolve_pick_entry("600792", "2026-09-09")
        self.assertEqual((close, td), (4.92, "2026-09-09"))

    def test_quote_error_falls_back_to_backup(self):
        mock.patch.object(tc, "get_quote", side_effect=RuntimeError("tushare 抖动")).start()
        mock.patch.object(
            tc, "fetch_stock_daily_backup_bar",
            return_value={"date": "2026-09-09", "open": 8.9, "close": 9.98},
        ).start()
        close, td = screener_base.resolve_pick_entry("002040", "2026-09-09")
        self.assertEqual((close, td), (9.98, "2026-09-09"))

    def test_backup_missing_keeps_empty_never_earlier_day(self):
        # 备源也没有：宁可留空（评估链按 pick_date 补回），绝不写昨日日期
        mock.patch.object(
            tc, "get_quote",
            return_value={"close": 4.56, "trade_date": "2026-09-08"},
        ).start()
        mock.patch.object(tc, "fetch_stock_daily_backup_bar", return_value=None).start()
        close, td = screener_base.resolve_pick_entry("600792", "2026-09-09")
        self.assertEqual((close, td), (None, ""))

    def test_quote_close_none_triggers_backup(self):
        mock.patch.object(
            tc, "get_quote",
            return_value={"close": None, "trade_date": "2026-09-09"},
        ).start()
        mock.patch.object(
            tc, "fetch_stock_daily_backup_bar",
            return_value={"date": "2026-09-09", "open": 6.2, "close": 6.41},
        ).start()
        close, td = screener_base.resolve_pick_entry("000930", "2026-09-09")
        self.assertEqual((close, td), (6.41, "2026-09-09"))


class FetchStockBackupBarTests(unittest.TestCase):
    """个股当日 bar 备源：东财主源（secid 沪 1./深 0.）、腾讯兜底、无该日 None。"""

    def setUp(self):
        tc._STOCK_BACKUP_BAR_CACHE.clear()

    def tearDown(self):
        tc._STOCK_BACKUP_BAR_CACHE.clear()
        mock.patch.stopall()

    def test_em_primary_hit_with_sh_secid(self):
        first_ok = mock.patch.object(
            tc.emhttp, "get_json_first_ok",
            return_value=_em_payload([("2026-09-08", "4.40", "4.56"),
                                      ("2026-09-09", "4.56", "4.92")]),
        ).start()
        tx = mock.patch.object(tc.emhttp, "get_json").start()
        bar = tc.fetch_stock_daily_backup_bar("600792", "20260909")
        self.assertEqual(bar, {"date": "2026-09-09", "open": 4.56, "close": 4.92})
        self.assertEqual(first_ok.call_args.kwargs["params"]["secid"], "1.600792")
        tx.assert_not_called()

    def test_sz_symbol_gets_0_prefix_secid(self):
        first_ok = mock.patch.object(
            tc.emhttp, "get_json_first_ok",
            return_value=_em_payload([("2026-09-09", "9.00", "9.98")]),
        ).start()
        tc.fetch_stock_daily_backup_bar("002040", "20260909")
        self.assertEqual(first_ok.call_args.kwargs["params"]["secid"], "0.002040")

    def test_ts_code_pass_through_accepted(self):
        first_ok = mock.patch.object(
            tc.emhttp, "get_json_first_ok",
            return_value=_em_payload([("2026-09-09", "6.20", "6.41")]),
        ).start()
        tc.fetch_stock_daily_backup_bar("000930.SZ", "20260909")
        self.assertEqual(first_ok.call_args.kwargs["params"]["secid"], "0.000930")

    def test_em_down_falls_back_to_tencent(self):
        mock.patch.object(
            tc.emhttp, "get_json_first_ok", side_effect=RuntimeError("TLS 掐连"),
        ).start()
        mock.patch.object(
            tc.emhttp, "get_json",
            return_value=_tx_payload("sz002040", [("2026-09-09", "9.00", "9.98")]),
        ).start()
        bar = tc.fetch_stock_daily_backup_bar("002040", "20260909")
        self.assertEqual(bar, {"date": "2026-09-09", "open": 9.00, "close": 9.98})

    def test_date_absent_returns_none(self):
        mock.patch.object(
            tc.emhttp, "get_json_first_ok",
            return_value=_em_payload([("2026-09-08", "4.40", "4.56")]),
        ).start()
        mock.patch.object(
            tc.emhttp, "get_json",
            return_value=_tx_payload("sh600792", [("2026-09-08", "4.40", "4.56")]),
        ).start()
        self.assertIsNone(tc.fetch_stock_daily_backup_bar("600792", "20260909"))


if __name__ == "__main__":
    unittest.main()
