"""Tests for post-pick volume-price risk tags."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import pattern_exclusion as pe  # noqa: E402
import screener_base as base  # noqa: E402


def rows(volume: float, *, days_after_high=10, close_after_high=11.0):
    result = [{"close": 10.0, "vol": 100.0} for _ in range(7)]
    result.append({"close": 12.0, "vol": 100.0})
    result.extend(
        {"close": close_after_high, "vol": volume}
        for _ in range(days_after_high)
    )
    return result


class PatternExclusionTests(unittest.TestCase):
    def test_expanding_pullback_tag(self):
        self.assertEqual(
            pe.detect_pattern_tags(rows(120.0, days_after_high=9)),
            [pe.EXPANDING_PULLBACK_TAG],
        )

    def test_no_new_high_tag(self):
        self.assertEqual(pe.detect_pattern_tags(rows(50.0)), [pe.NO_NEW_HIGH_TAG])

    def test_both_tags(self):
        self.assertEqual(
            pe.detect_pattern_tags(rows(120.0)),
            [pe.EXPANDING_PULLBACK_TAG, pe.NO_NEW_HIGH_TAG],
        )

    def test_no_tag_when_pullback_is_short(self):
        self.assertEqual(pe.detect_pattern_tags(rows(120.0, days_after_high=2)), [])

    def test_missing_volume_raises_and_pick_tagging_does_not_block(self):
        with self.assertRaises(ValueError):
            pe.detect_pattern_tags([
                {"close": 10.0, "vol": 100.0} for _ in range(3)
            ] + [{"close": 11.0, "vol": None}])
        with mock.patch.object(
            pe, "_default_rows_provider", side_effect=RuntimeError("daily unavailable")
        ) as fetch:
            self.assertEqual(pe.tags_for_pick("600000", "2026-10-24"), [])
        fetch.assert_called_once()

    def test_pattern_note_prefix_is_idempotent_and_preserves_shadow(self):
        note = pe.pattern_note("原票", [pe.EXPANDING_PULLBACK_TAG])
        self.assertEqual(note, "量价·放量回调·原票")
        self.assertEqual(pe.pattern_note(note, [pe.EXPANDING_PULLBACK_TAG]), note)
        shadow = pe.pattern_note("影子·原票", [pe.EXPANDING_PULLBACK_TAG])
        self.assertEqual(shadow, "影子·量价·放量回调·原票")

    def test_default_rows_provider_requests_at_least_40_trading_days(self):
        """线上 bug 回归：start_date=end_date=当日只会返回 1 根 K 线，标签永远为空。"""
        import pandas as pd
        import tushare_client as tc

        dates = pd.bdate_range(end="2026-10-23", periods=60).strftime("%Y%m%d").tolist()
        frame = pd.DataFrame(
            {"trade_date": dates, "close": [10.0] * 60, "vol": [100.0] * 60}
        )
        with mock.patch.object(tc.pro, "daily", return_value=frame) as daily:
            out = pe._default_rows_provider("600000.SH", "2026-10-23")

        kwargs = daily.call_args.kwargs
        self.assertEqual(kwargs["end_date"], "20261023")
        self.assertLess(kwargs["start_date"], "20261023")
        span = pd.bdate_range(
            start=kwargs["start_date"], end=kwargs["end_date"]
        )
        self.assertGreaterEqual(len(span), 40)
        self.assertEqual(len(out), pe.PATTERN_WINDOW_DAYS)
        self.assertEqual(out[-1]["date"], "20261023")

    def test_replace_today_picks_precomputes_tags_before_writing(self):
        """标签必须在 DELETE 之前算完，否则写事务陪跑网络 I/O。"""
        import sqlite3

        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.executescript(
            """
            CREATE TABLE screeners(id INTEGER PRIMARY KEY, description TEXT);
            CREATE TABLE screener_picks(
              screener_id INTEGER, pick_date TEXT, symbol TEXT, name TEXT,
              entry_close REAL, entry_trade_date TEXT, note TEXT, sector TEXT,
              risk_level TEXT, day_returns TEXT, day_excess TEXT, settled INTEGER,
              updated_at TEXT, PRIMARY KEY(screener_id,pick_date,symbol));
            CREATE TABLE scan_batches(
              screener_id INTEGER, pick_date TEXT, strategy_desc TEXT,
              sample_kind TEXT, scanned_at TEXT, PRIMARY KEY(screener_id,pick_date));
            INSERT INTO screener_picks(screener_id, pick_date, symbol, note)
            VALUES(22, '2026-10-24', '600001', '旧票');
            """
        )
        seen = {}

        def fake_tags(symbol, td_iso, *, rows_provider=None):
            seen["old_row_alive"] = (
                conn.execute("SELECT COUNT(*) FROM screener_picks").fetchone()[0] == 1
            )
            return []

        try:
            with mock.patch.object(base.tc, "_is_open_trade_day", return_value=True), \
                    mock.patch.object(base, "_screener_posture", return_value="defend"), \
                    mock.patch.object(pe, "tags_for_pick", side_effect=fake_tags):
                base.replace_today_picks(
                    22, "2026-10-24", [{"symbol": "600001"}],
                    lambda p: ("600001", "候选", 10.0, "2026-10-24", "原票", "板块", "风险"),
                    conn,
                )
            self.assertTrue(seen.get("old_row_alive"))
        finally:
            conn.close()

    def test_replace_today_picks_persists_pattern_and_shadow_prefix(self):
        import sqlite3

        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.executescript(
            """
            CREATE TABLE screeners(id INTEGER PRIMARY KEY, description TEXT);
            CREATE TABLE screener_picks(
              screener_id INTEGER, pick_date TEXT, symbol TEXT, name TEXT,
              entry_close REAL, entry_trade_date TEXT, note TEXT, sector TEXT,
              risk_level TEXT, day_returns TEXT, day_excess TEXT, settled INTEGER,
              updated_at TEXT, PRIMARY KEY(screener_id,pick_date,symbol));
            CREATE TABLE scan_batches(
              screener_id INTEGER, pick_date TEXT, strategy_desc TEXT,
              sample_kind TEXT, scanned_at TEXT, PRIMARY KEY(screener_id,pick_date));
            """
        )
        synthetic = [
            {"close": 10.0, "vol": 100.0} for _ in range(7)
        ] + [{"close": 12.0, "vol": 100.0}] + [
            {"close": 11.0, "vol": 120.0} for _ in range(10)
        ]
        try:
            with mock.patch.object(base.tc, "_is_open_trade_day", return_value=True), \
                    mock.patch.object(base, "_screener_posture", return_value="defend"), \
                    mock.patch.object(pe, "tags_for_pick", return_value=[pe.EXPANDING_PULLBACK_TAG]):
                base.replace_today_picks(
                    22, "2026-10-24", [{"symbol": "600001"}],
                    lambda p: ("600001", "候选", 10.0, "2026-10-24", "原票", "板块", "风险"),
                    conn,
                )
            note = conn.execute("SELECT note FROM screener_picks").fetchone()[0]
            self.assertEqual(note, "影子·量价·放量回调·原票")
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
