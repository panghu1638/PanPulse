"""Market board live-source outage fallback contract."""
import sqlite3
import sys
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import sector_alias
import tushare_client as tc


class MarketBoardArchiveFallbackTests(unittest.TestCase):
    def test_live_board_failure_returns_latest_radar_archive(self):
        tc._cache.pop("eastmoney-market-boards-v2", None)
        archive = {
            "trade_date": "2026-09-30",
            "boards": [
                {
                    "code": "BK0907",
                    "name": "转基因",
                    "kind": "concept",
                    "pct_chg": 3.42,
                    "amount_yi": 40.1,
                    "fund_yi": 2.2,
                    "turnover_pct": 2.0,
                }
            ],
        }

        with (
            patch.object(tc, "_market_boards_raw", side_effect=RuntimeError("eastmoney disconnected")),
            patch.object(tc, "_market_boards_from_radar_archive", return_value=archive),
            patch.object(tc, "_board_hot_streaks", return_value={}),
            patch.object(sector_alias, "display_names", side_effect=lambda names: dict.fromkeys(names, "")),
        ):
            result = tc.get_market_boards()

        self.assertEqual(result["source"], "sector_radar_history_fallback")
        self.assertEqual(result["source_trade_date"], "2026-09-30")
        self.assertEqual(result["boards"][0]["code"], "BK0907")
        self.assertEqual(result["boards"][0]["data_basis"], "sector_radar_history")
        self.assertNotIn("main_net_yi", result["boards"][0])

    def test_board_stock_live_failure_returns_archive_tencent_payload(self):
        tc._cache.pop("eastmoney-board-stocks-v2:BK0907:12", None)
        fallback = {
            "board_code": "BK0907",
            "total": 17,
            "source": "constituents_archive+tencent",
            "source_trade_date": "2026-09-30",
            "stocks": [{
                "symbol": "002041",
                "ts_code": "002041.SZ",
                "name": "登海种业",
                "industry": "",
                "price": 10.23,
                "pct_chg": 10.0,
                "amount_yi": 3.4,
                "turnover_pct": None,
                "vol_multiple": 1.5,
            }],
        }
        with (
            patch.object(tc, "urlopen", side_effect=RuntimeError("eastmoney disconnected")),
            patch.object(tc, "_market_board_stocks_from_archive", return_value=fallback),
        ):
            result = tc.get_market_board_stocks("BK0907", 12)
        self.assertEqual(result["source"], "constituents_archive+tencent")
        self.assertEqual(result["stocks"][0]["symbol"], "002041")

    def test_clist_cooldown_falls_back_to_archive_without_request(self):
        """东财 clist 共享熔断冷却中：下钻成分不发请求，直接走归档兜底。"""
        import market_sources as ms

        tc._cache.pop("eastmoney-board-stocks-v2:BK0907:12", None)
        fallback = {"board_code": "BK0907", "total": 0, "stocks": [], "source": "constituents_archive+tencent"}
        ms._clist_cooldown_until = float("inf")
        try:
            with (
                patch.object(tc, "urlopen", side_effect=AssertionError("no request during cooldown")),
                patch.object(tc, "_market_board_stocks_from_archive", return_value=fallback),
            ):
                result = tc.get_market_board_stocks("BK0907", 12)
        finally:
            ms._clist_cooldown_until = 0.0
            tc._cache.pop("eastmoney-board-stocks-v2:BK0907:12", None)
        self.assertEqual(result["source"], "constituents_archive+tencent")

    def test_archive_board_stocks_filter_sort_and_label_source(self):
        import watchlist_monitor as wm

        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = Path(temp_dir) / "archive.db"
            conn = sqlite3.connect(db_path)
            conn.row_factory = sqlite3.Row
            conn.execute(
                "CREATE TABLE board_constituents_archive ("
                "board_code TEXT, trade_date TEXT, codes_json TEXT, fetched_at TEXT)"
            )
            conn.execute(
                "INSERT INTO board_constituents_archive VALUES (?, ?, ?, ?)",
                ("BK0907", "20260930", '["920819", "002041", "600596"]', "2026-09-30"),
            )
            conn.commit()

            @contextmanager
            def fake_conn():
                try:
                    yield conn
                finally:
                    pass

            quotes = {
                "002041": {"f12": "002041", "f14": "登海种业", "f2": 10.23, "f3": 10.0, "f6": 3.4e8, "f10": 1.5},
                "600596": {"f12": "600596", "f14": "新安股份", "f2": 8.0, "f3": 1.2, "f6": 2.0e8, "f10": 0.8},
            }
            with (
                patch.object(tc, "db_get_conn", fake_conn),
                patch.object(wm, "_batch_quotes_tencent", return_value=quotes),
            ):
                result = tc._market_board_stocks_from_archive("BK0907", 2)
        conn.close()
        self.assertEqual(result["source"], "constituents_archive+tencent")
        self.assertEqual(result["source_trade_date"], "20260930")
        self.assertEqual(result["total"], 2)
        self.assertEqual([row["symbol"] for row in result["stocks"]], ["002041", "600596"])


if __name__ == "__main__":
    unittest.main()
