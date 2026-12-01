"""limit_pool_details 单测：存档替换语义、读取排序、回填 sync 与接口兜底。"""
from __future__ import annotations

import sqlite3
import tempfile
import unittest
from os import path
from unittest import mock

import limit_pool_details as lpd


def _stock(ts_code: str, streak: int = 1, amount: float = 10.0, **extra) -> dict:
    return {"ts_code": ts_code, "symbol": ts_code[:6], "name": ts_code, "streak": streak,
            "amount_yi": amount, **extra}


class LimitPoolDetailsTests(unittest.TestCase):
    def setUp(self):
        # 模块用 closing(get_conn()) 每次调用开关一次连接：临时文件库
        # 才能在多次连接间共享状态，与生产 sqlite 文件行为一致。
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = path.join(self._tmp.name, "details.db")
        self.conn = sqlite3.connect(self.db_path, timeout=10)
        self.conn.row_factory = sqlite3.Row
        lpd._ensure_table(self.conn)
        patcher = mock.patch.object(lpd, "get_conn", side_effect=lambda: sqlite3.connect(self.db_path, timeout=10))
        self.mocked_get_conn = patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self._tmp.cleanup)
        self.addCleanup(self.conn.close)

    def test_archive_and_load_roundtrip_keeps_fields(self):
        stocks = [
            _stock("000936.SZ", streak=3, amount=5.5, float_mv_yi=23.4,
                   board_display="电池", concept="电池", concept_count=4, first_limit_time="09:25"),
            _stock("605179.SH", streak=1, amount=8.8, sealed_amount_yi=1.2),
        ]
        count = lpd.archive_pool("2026-08-20", "up", stocks)
        self.assertEqual(count, 2)
        loaded = lpd.load_pool("2026-08-20", "up")
        self.assertEqual([s["ts_code"] for s in loaded], ["000936.SZ", "605179.SH"])
        self.assertEqual(loaded[0]["float_mv_yi"], 23.4)
        self.assertEqual(loaded[0]["concept_count"], 4)
        self.assertEqual(loaded[0]["first_limit_time"], "09:25")

    def test_load_sorts_by_streak_then_amount(self):
        stocks = [
            _stock("A.SZ", streak=2, amount=30.0),
            _stock("B.SZ", streak=5, amount=1.0),
            _stock("C.SZ", streak=2, amount=50.0),
        ]
        lpd.archive_pool("2026-08-20", "up", stocks)
        loaded = lpd.load_pool("2026-08-20", "up")
        self.assertEqual([s["ts_code"] for s in loaded], ["B.SZ", "C.SZ", "A.SZ"])

    def test_rearchive_replaces_stale_rows(self):
        lpd.archive_pool("2026-08-20", "broken", [_stock("X.SZ"), _stock("Y.SZ")])
        # 收盘终态：X 回封离开炸板池，只剩 Y
        lpd.archive_pool("2026-08-20", "broken", [_stock("Y.SZ")])
        loaded = lpd.load_pool("2026-08-20", "broken")
        self.assertEqual([s["ts_code"] for s in loaded], ["Y.SZ"])

    def test_empty_rearchive_clears_then_load_returns_none(self):
        lpd.archive_pool("2026-08-20", "down", [_stock("X.SZ")])
        lpd.archive_pool("2026-08-20", "down", [])
        self.assertIsNone(lpd.load_pool("2026-08-20", "down"))

    def test_load_missing_date_returns_none(self):
        lpd.archive_pool("2026-08-20", "up", [_stock("X.SZ")])
        self.assertIsNone(lpd.load_pool("2026-08-19", "up"))
        self.assertIsNone(lpd.load_pool("2026-08-20", "broken"))

    def test_archive_rejects_unknown_direction(self):
        self.assertEqual(lpd.archive_pool("2026-08-20", "sideways", [_stock("X.SZ")]), 0)

    def test_sync_archive_day_pulls_three_directions_and_overlays_up(self):
        pools = {
            ("2026-08-20", "up"): {"trade_date": "2026-08-20", "total": 1, "stocks": [_stock("U.SZ", streak=2)]},
            ("2026-08-20", "down"): {"trade_date": "2026-08-20", "total": 1, "stocks": [_stock("D.SZ")]},
            ("2026-08-20", "broken"): {"trade_date": "2026-08-20", "total": 1, "stocks": [_stock("B.SZ")]},
        }
        overlay_seen = []

        def fake_pool(td_iso, direction, limit):
            return pools[(td_iso, direction)]

        def fake_overlay(pool):
            overlay_seen.append(pool["trade_date"])

        with mock.patch("tushare_client.get_market_limit_pool", side_effect=fake_pool), \
             mock.patch("stocks_api._overlay_limit_pool_boards", side_effect=fake_overlay):
            counts = lpd.sync_archive_day("20260820")
        self.assertEqual(counts, {"up": 1, "down": 1, "broken": 1})
        self.assertEqual(overlay_seen, ["2026-08-20"])  # 仅 up 池富化
        self.assertIsNotNone(lpd.load_pool("2026-08-20", "up"))


class LimitPoolFallbackTests(unittest.TestCase):
    """接口层兜底：东财断供/空池时显式历史日期回退本地存档。"""

    def test_exception_falls_back_to_archive(self):
        import stocks_api

        archived = [_stock("000936.SZ", streak=3)]
        with mock.patch.object(stocks_api.tc, "get_market_limit_pool", side_effect=ValueError("真实涨跌停池暂不可用")), \
             mock.patch("limit_pool_details.load_pool", return_value=archived):
            pool = stocks_api.market_limit_pool(date="2026-08-14", direction="up", limit=100)
        self.assertEqual(pool["source"], "local_archive")
        self.assertEqual(pool["total"], 1)
        self.assertEqual(pool["stocks"][0]["ts_code"], "000936.SZ")

    def test_empty_pool_falls_back_to_archive(self):
        import stocks_api

        empty = {"trade_date": "2026-08-14", "direction": "up", "total": 0, "stocks": [], "source": "eastmoney_limit_pool"}
        archived = [_stock("000936.SZ", streak=3)]
        with mock.patch.object(stocks_api.tc, "get_market_limit_pool", return_value=empty), \
             mock.patch("limit_pool_details.load_pool", return_value=archived):
            pool = stocks_api.market_limit_pool(date="2026-08-14", direction="up", limit=100)
        self.assertEqual(pool["source"], "local_archive")

    def test_exception_without_archive_raises_500(self):
        from fastapi import HTTPException
        import stocks_api

        with mock.patch.object(stocks_api.tc, "get_market_limit_pool", side_effect=ValueError("真实涨跌停池暂不可用")), \
             mock.patch("limit_pool_details.load_pool", return_value=None):
            with self.assertRaises(HTTPException):
                stocks_api.market_limit_pool(date="2020-01-01", direction="up", limit=100)

    def test_live_default_date_never_falls_back(self):
        from fastapi import HTTPException
        import stocks_api

        # date 缺省（当日 live）时东财失败必须原样抛错，不用存档冒充实时
        with mock.patch.object(stocks_api.tc, "get_market_limit_pool", side_effect=ValueError("真实涨跌停池暂不可用")):
            with self.assertRaises(HTTPException):
                stocks_api.market_limit_pool(date=None, direction="up", limit=100)

    def test_live_success_with_zero_keeps_live_empty(self):
        import stocks_api

        empty = {"trade_date": "2026-08-21", "direction": "broken", "total": 0, "stocks": [], "source": "eastmoney_limit_pool"}
        with mock.patch.object(stocks_api.tc, "get_market_limit_pool", return_value=empty), \
             mock.patch("limit_pool_details.load_pool", return_value=None) as mocked_load:
            pool = stocks_api.market_limit_pool(date="2026-08-21", direction="broken", limit=100)
        self.assertEqual(pool["total"], 0)
        mocked_load.assert_called_once()  # 试过兜底但存档为空


if __name__ == "__main__":
    unittest.main()
