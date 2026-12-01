"""指数日线备源测试（2026-09-08 拍板：东财 push2his 主 / 腾讯次）。

覆盖：备源解析与跨厂回退、当日bar追加的时间窗与显式历史日期不追、
判词链备源先行的收盘核对三态。
"""
import unittest
from datetime import datetime
from unittest import mock

import pandas as pd

import decision_engine
import tushare_client as tc


def _at(date_time: str) -> datetime:
    return datetime.strptime(date_time, "%Y-%m-%d %H:%M")


def _em_payload(dates_closes: list[tuple[str, str, str]]) -> dict:
    lines = [f"{d},{o},{c},3980.00,3910.00" for d, o, c in dates_closes]
    return {"data": {"klines": lines}}


def _tx_payload(dates_closes: list[tuple[str, str, str]]) -> dict:
    return {"data": {"sh000001": {"day": [[d, o, c, "3980.00", "3910.00", "300000"] for d, o, c in dates_closes]}}}


class FetchBackupBarTest(unittest.TestCase):
    """备源抓取：东财主源命中不走腾讯；东财挂腾讯兜底；无该日返回 None；正结果缓存。"""

    def setUp(self):
        tc._INDEX_BACKUP_BAR_CACHE.clear()

    def tearDown(self):
        tc._INDEX_BACKUP_BAR_CACHE.clear()
        mock.patch.stopall()

    def test_em_primary_hit_skips_tencent(self):
        first_ok = mock.patch.object(
            tc.emhttp, "get_json_first_ok",
            return_value=_em_payload([("2026-09-04", "3955.55", "3930.12"),
                                      ("2026-09-08", "3935.55", "3940.55")]),
        ).start()
        tx = mock.patch.object(tc.emhttp, "get_json").start()
        bar = tc.fetch_index_daily_backup_bar("000001.SH", "20260908")
        self.assertEqual(bar, {"date": "2026-09-08", "open": 3935.55, "close": 3940.55})
        tx.assert_not_called()
        # 正结果进程内缓存：第二次不再打源
        bar2 = tc.fetch_index_daily_backup_bar("000001.SH", "20260908")
        self.assertEqual(bar2, bar)
        self.assertEqual(first_ok.call_count, 1)

    def test_em_down_falls_back_to_tencent(self):
        mock.patch.object(
            tc.emhttp, "get_json_first_ok", side_effect=RuntimeError("TLS 掐连"),
        ).start()
        mock.patch.object(
            tc.emhttp, "get_json",
            return_value=_tx_payload([("2026-09-07", "3942.51", "3932.70"),
                                      ("2026-09-08", "3935.55", "3940.55")]),
        ).start()
        bar = tc.fetch_index_daily_backup_bar("000001.SH", "20260908")
        self.assertEqual(bar, {"date": "2026-09-08", "open": 3935.55, "close": 3940.55})

    def test_date_missing_returns_none(self):
        mock.patch.object(
            tc.emhttp, "get_json_first_ok", return_value=_em_payload([("2026-09-07", "3942.51", "3932.70")]),
        ).start()
        mock.patch.object(
            tc.emhttp, "get_json", return_value=_tx_payload([("2026-09-07", "3942.51", "3932.70")]),
        ).start()
        self.assertIsNone(tc.fetch_index_daily_backup_bar("000001.SH", "20260908"))

    def test_secid_and_symbol_conversion(self):
        self.assertEqual(tc._index_to_secid("000300.SH"), "1.000300")
        self.assertEqual(tc._index_to_secid("399006.SZ"), "0.399006")
        self.assertEqual(tc._index_to_tx_symbol("000300.SH"), "sh000300")
        self.assertEqual(tc._index_to_tx_symbol("399006.SZ"), "sz399006")


class MayAppendWindowTest(unittest.TestCase):
    """追加时间窗与 awaiting_today_bar 同款：收盘后交易日才允许，盘前/周末/节假日拦。"""

    def test_post_close_open_day_with_stale_end_allows(self):
        with mock.patch.object(tc, "_is_open_trade_day", return_value=True):
            self.assertTrue(tc._may_append_backup_today_bar(_at("2026-09-08 15:05"), "20260907"))
            self.assertTrue(tc._may_append_backup_today_bar(_at("2026-09-08 16:30"), "20260907"))

    def test_published_or_preopen_or_weekend_blocks(self):
        with mock.patch.object(tc, "_is_open_trade_day", return_value=True):
            self.assertFalse(tc._may_append_backup_today_bar(_at("2026-09-08 16:30"), "20260908"))
            self.assertFalse(tc._may_append_backup_today_bar(_at("2026-09-08 14:59"), "20260907"))
        self.assertFalse(tc._may_append_backup_today_bar(_at("2026-09-12 15:30"), "20260911"))

    def test_holiday_blocks(self):
        with mock.patch.object(tc, "_is_open_trade_day", return_value=False):
            self.assertFalse(tc._may_append_backup_today_bar(_at("2026-10-01 15:30"), "20260930"))


def _index_df(rows: list[tuple[str, float, float]]) -> pd.DataFrame:
    return pd.DataFrame(
        [{"ts_code": "000300.SH", "trade_date": d, "open": o, "close": c} for d, o, c in rows]
    )


class GetIndexDailyAppendTest(unittest.TestCase):
    """tushare 未发布当日时：请求目标含今日则追加备源当日bar；显式历史日期绝不追。"""

    def setUp(self):
        tc._cache.clear()
        tc._INDEX_BACKUP_BAR_CACHE.clear()
        mock.patch.object(tc, "resolve_trade_date", return_value="20260907").start()
        mock.patch.object(tc, "_is_open_trade_day", return_value=True).start()
        mock.patch.object(
            tc, "pro",
            type("P", (), {"index_daily": staticmethod(lambda **kw: _index_df(
                [("20260904", 4575.32, 4548.05), ("20260907", 4567.89, 4575.02)]
            ))})(),
        ).start()

    def tearDown(self):
        tc._cache.clear()
        tc._INDEX_BACKUP_BAR_CACHE.clear()
        mock.patch.stopall()

    def test_appends_today_bar_when_tushare_lags(self):
        mock.patch.object(tc, "_may_append_backup_today_bar", return_value=True).start()
        mock.patch.object(
            tc, "fetch_index_daily_backup_bar",
            return_value={"date": "2026-09-08", "open": 4575.99, "close": 4558.74},
        ).start()
        records = tc.get_index_daily("000300.SH", days=10)
        self.assertEqual([r["date"] for r in records], ["2026-09-04", "2026-09-07", "2026-09-08"])
        self.assertEqual(records[-1]["close"], 4558.74)

    def test_explicit_history_date_never_appends(self):
        fetch = mock.patch.object(tc, "fetch_index_daily_backup_bar").start()
        records = tc.get_index_daily("000300.SH", days=10, date_iso="2026-09-04")
        self.assertEqual([r["date"] for r in records], ["2026-09-04", "2026-09-07"])
        fetch.assert_not_called()

    def test_backup_missing_bar_no_append(self):
        mock.patch.object(tc, "_may_append_backup_today_bar", return_value=True).start()
        mock.patch.object(tc, "fetch_index_daily_backup_bar", return_value=None).start()
        records = tc.get_index_daily("000300.SH", days=10)
        self.assertEqual([r["date"] for r in records], ["2026-09-04", "2026-09-07"])


class IndexClosePublishedTest(unittest.TestCase):
    """核对探针：tushare 已发布返回收盘，未发布/异常返回 None。"""

    def tearDown(self):
        mock.patch.stopall()

    def test_published_close(self):
        mock.patch.object(
            tc.pro, "index_daily",
            side_effect=lambda **kw: _index_df([("20260908", 0, 3940.55)]),
        ).start()
        self.assertEqual(tc.index_close_published("000001.SH", "20260908"), 3940.55)

    def test_empty_and_error_return_none(self):
        mock.patch.object(tc.pro, "index_daily", side_effect=lambda **kw: _index_df([])).start()
        self.assertIsNone(tc.index_close_published("000001.SH", "20260908"))
        mock.patch.object(tc.pro, "index_daily", side_effect=RuntimeError("闪断")).start()
        self.assertIsNone(tc.index_close_published("000001.SH", "20260908"))


class CompareBackupCloseTest(unittest.TestCase):
    """收盘核对三态：一致/超阈漂移/缺数据不比（阈值 0.05%）。"""

    def test_tri_state(self):
        self.assertEqual(decision_engine._compare_backup_close(3940.55, 3940.55), "verified")
        self.assertEqual(decision_engine._compare_backup_close(None, 3940.55), "unavailable")
        self.assertEqual(decision_engine._compare_backup_close(3940.55, None), "unavailable")
        # tushare=100.04：偏差 0.04% ≤ 0.05% 阈 → 一致
        self.assertEqual(decision_engine._compare_backup_close(100.0, 100.04), "verified")
        # tushare=100.06：偏差 0.06% > 阈 → 漂移
        self.assertEqual(decision_engine._compare_backup_close(100.0, 100.06), "drift")


class GetJsonFirstOkRetriesTest(unittest.TestCase):
    """retries 参数回归：2026-09-08 前传该参直接 TypeError（东财资金流历史路径被静默遮住）。"""

    def test_retries_kwarg_forwarded_to_get_json(self):
        import emhttp

        with mock.patch.object(
            emhttp, "get_json", return_value={"ok": 1},
        ) as gj, mock.patch.object(emhttp.time, "sleep") as _sleep:
            payload = emhttp.get_json_first_ok(
                ["https://a.example/x"], retries=2, timeout=5,
            )
        self.assertEqual(payload, {"ok": 1})
        gj.assert_called_once_with(
            "https://a.example/x", params=None, timeout=5, headers=None, retries=2,
        )
        _sleep.assert_not_called()  # 首次成功不进入重试退避


class PlanBackupDegradeTest(unittest.TestCase):
    """降级规划三态：全新日重算 / 当日已算过只翻口径 / 收盘价缺失不降级（9/8 复审修复）。"""

    BAR = {"date": "2026-09-08", "open": 3935.55, "close": 3940.55}

    def test_fresh_day_good_bar_recomputes(self):
        recompute, compact, trade_date = decision_engine._plan_backup_degrade(
            _at("2026-09-08 15:20"), self.BAR, "2026-09-07",
        )
        self.assertTrue(recompute)
        self.assertEqual(compact, "20260908")
        self.assertEqual(trade_date, "2026-09-08")

    def test_already_computed_today_flips_scope_without_recompute(self):
        """外层判重基于 tushare 口径（昨日≠今日恒真），当日已按备源算过须在此拦重算。"""
        recompute, compact, trade_date = decision_engine._plan_backup_degrade(
            _at("2026-09-08 15:25"), self.BAR, "2026-09-08",
        )
        self.assertFalse(recompute)
        # 口径仍翻到今日：任务/done 块照常走，链状态不再回 waiting_bar
        self.assertEqual(compact, "20260908")
        self.assertEqual(trade_date, "2026-09-08")

    def test_missing_close_never_degrades(self):
        """备源 bar 收盘价缺失（解析边角）→ 不降级：判词拿不到当日bar等于错日判段。"""
        bad_bar = {"date": "2026-09-08", "open": 3935.55, "close": None}
        recompute, _, _ = decision_engine._plan_backup_degrade(
            _at("2026-09-08 15:20"), bad_bar, "2026-09-07",
        )
        self.assertFalse(recompute)
        recompute_none, _, _ = decision_engine._plan_backup_degrade(
            _at("2026-09-08 15:20"), None, "2026-09-07",
        )
        self.assertFalse(recompute_none)


class EastmoneyFlowHistoryGuardTest(unittest.TestCase):
    """东财全市场资金流历史防空列表回归：端点仅回当日一行时，过去日期必须抛错走 tushare 兜底。

    emhttp retries 修复（通电）前该函数恒 TypeError 从未真正跑过；通电后若空列表
    静默返回，_get_market_fund_behavior 会跳过 except 兜底直达「暂不可用」降级，
    历史回填判词丢市场资金行为数据（2026-09-08 复审修复）。
    """

    def tearDown(self):
        mock.patch.stopall()

    @staticmethod
    def _kline_payload(dates: list[str]) -> dict:
        return {"data": {"klines": [
            f"{d},-8198545408.0,14817296384.0,-6618750976.0,-11163140096.0,"
            f"2964594688.0,-0.42,0.76,-0.34,-0.57,0.15,3940.55,0.2,11800.11,0.3"
            for d in dates
        ]}}

    def test_rows_after_trade_date_raise_for_fallback(self):
        mock.patch.object(
            tc.emhttp, "get_json_first_ok",
            return_value=self._kline_payload(["2026-09-08"]),
        ).start()
        with self.assertRaises(ValueError):
            tc._get_eastmoney_all_a_flow_history("20260907", 5)

    def test_usable_rows_returned_sorted_and_tailed(self):
        mock.patch.object(
            tc.emhttp, "get_json_first_ok",
            return_value=self._kline_payload(["2026-09-08", "2026-09-07", "2026-09-04"]),
        ).start()
        rows = tc._get_eastmoney_all_a_flow_history("20260907", 5)
        self.assertEqual([r["trade_date"] for r in rows], ["20260904", "20260907"])
        self.assertAlmostEqual(rows[-1]["main_net_yi"], -81.99, places=2)


if __name__ == "__main__":
    unittest.main()
