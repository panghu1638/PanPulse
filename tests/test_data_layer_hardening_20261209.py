"""2026-12-09 L2 深度进化审回归守卫（P0-2 + P1-1）：
1. market_sources._fetch_board_quotes 遇 EastmoneyCircuitOpen 短路直走 bkzj（只打 1 次，不遍历 4 域×N 分块）；
2. market_sources._fetch_market_amount_minutes 遇 EastmoneyCircuitOpen 立即短路切腾讯分时；
3. market_sources.get_board_pct_by_code 进程内缓存避免盘后重复外调；
4. concept_overlay.get_board_constituents 当日命中 board_constituents_archive 零外网 + 熔断降级无全量 Traceback；
5. tushare_client._live_quote_map 遇 EastmoneyCircuitOpen 短路不 sleep(1) 并走腾讯 qt.gtimg.cn 保住 open_pct；
6. tushare_client._get_fund_share_frame 优先命中本地 SQLite etf_share_daily（status='ready'）零网络。
"""
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import concept_overlay
import db
import emhttp
import etf_share_review
import market_sources
import tushare_client as tc


class DataLayerHardening20261209Tests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self._tmp.name) / "reviews.db")
        self._db_patch = mock.patch.object(db, "DB_PATH", self.db_path)
        self._db_patch.start()
        db.init_db()
        market_sources._BOARD_PCT_CACHE.clear()
        concept_overlay._constituents_cache.clear()
        tc._cache.clear()

    def tearDown(self):
        self._db_patch.stop()
        self._tmp.cleanup()

    def test_fetch_board_quotes_short_circuits_on_circuit_open(self):
        calls = []

        def fake_req(url, timeout=8):
            calls.append(url)
            raise emhttp.EastmoneyCircuitOpen("push2 open")

        with (
            mock.patch.object(market_sources, "_request_json", side_effect=fake_req),
            mock.patch.object(
                market_sources,
                "_bkzj_board_table",
                return_value={"BK0001": {"f12": "BK0001", "f3": 1.25}, "BK0002": {"f12": "BK0002", "f3": -0.5}},
            ) as bkzj_mock,
        ):
            # 传入 50 个板块（跨 2 个 45-chunk），遇熔断只能调 1 次 ulist 而非 4域×2分块=8次
            codes = [f"BK{i:04d}" for i in range(1, 51)]
            out = market_sources._fetch_board_quotes(codes)
        self.assertEqual(len(calls), 1)
        self.assertEqual(bkzj_mock.call_count, 1)
        self.assertEqual(out["BK0001"]["f3"], 1.25)

    def test_get_board_pct_by_code_caches_non_empty_results(self):
        with mock.patch.object(
            market_sources,
            "_fetch_board_quotes",
            return_value={"BK0710": {"f3": 2.34}},
        ) as fetch_mock:
            first = market_sources.get_board_pct_by_code(["BK0710"])
            second = market_sources.get_board_pct_by_code(["BK0710"])
        self.assertEqual(first, {"BK0710": 2.34})
        self.assertEqual(second, {"BK0710": 2.34})
        self.assertEqual(fetch_mock.call_count, 1)

    def test_market_amount_minutes_short_circuits_to_tencent_on_circuit_open(self):
        em_calls = []

        def fake_req(url, timeout=8):
            em_calls.append(url)
            raise emhttp.EastmoneyCircuitOpen("push2 open")

        with (
            mock.patch.object(market_sources, "_request_json", side_effect=fake_req),
            mock.patch.object(
                market_sources,
                "_tencent_amount_minutes",
                side_effect=[("2026-12-09", {"09:30": 100.0}), ("2026-12-09", {"09:30": 150.0})],
            ),
        ):
            session_date, amounts = market_sources._fetch_market_amount_minutes("2026-12-09")
        # 沪深两市各触发 1 次熔断即跳出（总共 2 次而非 4域×2市=8次）
        self.assertEqual(len(em_calls), 2)
        self.assertEqual(session_date, "2026-12-09")
        self.assertEqual(amounts["09:30"], 250.0)

    def test_concept_overlay_uses_same_day_archive_without_network(self):
        concept_overlay._archive_constituents("BK0710", "20261209", ["600519", "000001"])
        with (
            mock.patch.object(tc, "resolve_calendar_trade_date", return_value="20261209"),
            mock.patch.object(concept_overlay, "_clist", side_effect=AssertionError("should not call _clist")),
        ):
            codes = concept_overlay.get_board_constituents("BK0710", "2026-12-09")
        self.assertEqual(codes, ["600519", "000001"])

    def test_concept_overlay_circuit_open_falls_back_to_recent_archive(self):
        concept_overlay._archive_constituents("BK0710", "20261208", ["600519"])
        with (
            mock.patch.object(tc, "resolve_calendar_trade_date", return_value="20261209"),
            mock.patch.object(concept_overlay, "_clist", side_effect=emhttp.EastmoneyCircuitOpen("open")),
        ):
            codes = concept_overlay.get_board_constituents("BK0710", "2026-12-09")
        self.assertEqual(codes, ["600519"])

    def test_live_quote_map_short_circuits_and_falls_back_to_tencent(self):
        stocks = [
            {"symbol": "600519", "ts_code": "600519.SH"},
            {"symbol": "000001", "ts_code": "000001.SZ"},
        ]
        with (
            mock.patch.object(emhttp, "get_json_first_ok", side_effect=emhttp.EastmoneyCircuitOpen("open")) as em_mock,
            mock.patch.object(tc.time, "sleep", side_effect=AssertionError("should not sleep on circuit open")),
            mock.patch.object(
                tc,
                "_fetch_tx_live_quotes",
                return_value={
                    "600519": {"open_pct": 1.5, "main_net_yi": None},
                    "000001": {"open_pct": -0.8, "main_net_yi": None},
                },
            ) as tx_mock,
        ):
            quotes = tc._live_quote_map("20261209", "up", stocks)
        self.assertEqual(em_mock.call_count, 1)
        self.assertEqual(tx_mock.call_count, 1)
        self.assertEqual(quotes["600519"]["open_pct"], 1.5)
        self.assertIsNone(quotes["600519"]["main_net_yi"])

    def test_get_fund_share_frame_reads_local_sqlite_before_tushare(self):
        with sqlite3.connect(self.db_path) as conn:
            etf_share_review.ensure_tables(conn)
            rows = [
                ("20261208", f"51{i:04d}.SH", 1000.0 + i, 1.0, 100.0)
                for i in range(520)
            ]
            conn.executemany("INSERT INTO etf_share_daily VALUES (?,?,?,?,?)", rows)
            conn.execute(
                "INSERT INTO etf_share_days VALUES (?,?,?,?,?)",
                ("20261208", "ready", 520, None, "2026-12-09T01:20:00+08:00"),
            )
            conn.commit()
        with mock.patch.object(tc.pro, "fund_share", side_effect=AssertionError("should read local sqlite")):
            frame = tc._get_fund_share_frame("20261208")
        self.assertEqual(len(frame), 520)
        self.assertEqual(list(frame.columns), ["ts_code", "trade_date", "fd_share"])


if __name__ == "__main__":
    unittest.main()
