# -*- coding: utf-8 -*-
"""Regression locks for the 2026-10-24 screener pruning task."""
import os
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import screener_base as base
import screener_metrics as metrics


class ShadowPickTest(unittest.TestCase):
    def test_always_shadow_ids(self):
        self.assertIn(20, base.ALWAYS_SHADOW_SCREENER_IDS)
        for sid in (12, 17, 20, 22, 23):
            note = base.shadow_note_for_screener(sid, "2026-10-23", "候选")
            self.assertTrue(note.startswith("影子·"))
            self.assertEqual(metrics.exclusion_reason({"note": note}), "shadow")

    def test_defensive_only_screener(self):
        with mock.patch.object(base, "_screener_posture", return_value="defend"):
            note = base.shadow_note_for_screener(19, "2026-10-23", "防守票")
        self.assertEqual(note, "防守票")
        with mock.patch.object(base, "_screener_posture", return_value="trial"):
            note = base.shadow_note_for_screener(19, "2026-10-23", "试错票")
        self.assertEqual(note, "影子·试错票")

    def test_pick_params_note_position(self):
        params = ("600000", "浦发银行", 10.0, "2026-10-23", "原票", "银行", "风险")
        with mock.patch.object(base, "_screener_posture", return_value="defend"):
            out = base._shadow_pick_params(19, "2026-10-23", params)
        self.assertEqual(out[4], "原票")


class HoldOneBackfillTest(unittest.TestCase):
    def test_first_cumulative_value(self):
        from backfill_screener_19_hold1 import _first_value

        self.assertEqual(_first_value("[1.2, 3.4]"), 1.2)
        self.assertIsNone(_first_value("[null, 1.2]"))
        self.assertIsNone(_first_value(""))

    def test_shadow_backfill_is_posture_scoped_and_idempotent(self):
        from backfill_screener_19_hold1 import (
            apply_shadow_changes,
            load_shadow_changes,
        )

        with tempfile.TemporaryDirectory() as temp:
            db_path = os.path.join(temp, "reviews.db")
            conn = sqlite3.connect(db_path)
            conn.row_factory = sqlite3.Row
            conn.execute(
                """CREATE TABLE screener_picks (
                    id INTEGER PRIMARY KEY, screener_id INTEGER,
                    pick_date TEXT, symbol TEXT, note TEXT)"""
            )
            conn.executemany(
                """INSERT INTO screener_picks(
                    screener_id, pick_date, symbol, note) VALUES(?,?,?,?)""",
                [
                    (19, "2026-10-01", "600001", "试错票"),
                    (19, "2026-10-02", "600002", "防守票"),
                    (19, "2026-10-03", "600003", "影子·已标记"),
                    (20, "2026-10-01", "600004", "非本器"),
                ],
            )
            postures = {"2026-10-01": "trial", "2026-10-02": "defend"}
            with mock.patch.object(
                base, "_screener_posture", side_effect=lambda date: postures[date]
            ):
                changes = load_shadow_changes(conn)
                self.assertEqual([item["symbol"] for item in changes], ["600001"])
                apply_shadow_changes(conn, changes)

                # Second load is empty: the prefix cannot stack.
                self.assertEqual(load_shadow_changes(conn), [])

            rows = conn.execute(
                "SELECT symbol, note FROM screener_picks ORDER BY id"
            ).fetchall()
            self.assertEqual(
                [(row["symbol"], row["note"]) for row in rows],
                [
                    ("600001", "影子·试错票"),
                    ("600002", "防守票"),
                    ("600003", "影子·已标记"),
                    ("600004", "非本器"),
                ],
            )
            conn.close()


class ShadowWriteTest(unittest.TestCase):
    def _connect(self):
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.executescript(
            """
            CREATE TABLE screeners(id INTEGER PRIMARY KEY, description TEXT);
            CREATE TABLE screener_picks(
                screener_id INTEGER, pick_date TEXT, symbol TEXT, name TEXT,
                entry_close REAL, entry_trade_date TEXT, note TEXT, sector TEXT,
                risk_level TEXT, day_returns TEXT, day_excess TEXT,
                settled INTEGER, updated_at TEXT,
                PRIMARY KEY(screener_id, pick_date, symbol));
            CREATE TABLE scan_batches(
                screener_id INTEGER, pick_date TEXT, strategy_desc TEXT,
                sample_kind TEXT, scanned_at TEXT,
                PRIMARY KEY(screener_id, pick_date));
            """
        )
        return conn

    def test_replace_today_picks_persists_shadow_note(self):
        with mock.patch.object(base.tc, "_is_open_trade_day", return_value=True), \
                mock.patch.object(base, "_screener_posture", return_value="defend"):
            conn = self._connect()
            try:
                base.replace_today_picks(
                    22, "2026-10-24", [{"symbol": "600001"}],
                    lambda p: ("600001", "候选", 10.0, "2026-10-24", "原票", "板块", "风险"),
                    conn,
                )
                note = conn.execute(
                    "SELECT note FROM screener_picks WHERE screener_id=22"
                ).fetchone()[0]
                self.assertEqual(note, "影子·原票")
            finally:
                conn.close()

    def test_direct_offense_write_does_not_stack_shadow_prefix(self):
        # #12 has a direct write path; an existing prefix must stay single.
        with mock.patch.object(base, "_screener_posture", return_value="trial"):
            note = base.shadow_note_for_screener(12, "2026-10-24", "影子·候选")
        self.assertEqual(note, "影子·候选")

    def test_screener_20_backfill_settles_d1_and_shadows_idempotently(self):
        from backfill_screener_20_hold1 import (
            apply_settlement_changes,
            apply_shadow_changes,
            load_settlement_changes,
            load_shadow_changes,
        )

        with tempfile.TemporaryDirectory() as temp:
            conn = sqlite3.connect(os.path.join(temp, "reviews.db"))
            conn.row_factory = sqlite3.Row
            conn.execute(
                """CREATE TABLE screener_picks (
                    id INTEGER PRIMARY KEY, screener_id INTEGER, pick_date TEXT,
                    symbol TEXT, note TEXT, settled INTEGER, unbuyable INTEGER,
                    day_returns TEXT, day_excess TEXT, end_return_pct REAL,
                    max_return_pct REAL, end_excess_pct REAL,
                    max_excess_pct REAL)"""
            )
            conn.execute("CREATE TABLE screeners (id INTEGER PRIMARY KEY, hold_days INTEGER)")
            conn.execute("INSERT INTO screeners(id, hold_days) VALUES(20, 3)")
            conn.execute(
                """INSERT INTO screener_picks(
                    screener_id, pick_date, symbol, note, settled, unbuyable,
                    day_returns, day_excess, end_return_pct,
                    max_return_pct, end_excess_pct, max_excess_pct)
                VALUES(20,'2026-10-23','600001','核心低吸',1,0,
                       '[1.5,3.0]','[2.0,4.0]',3.0,3.0,4.0,4.0)"""
            )

            settlement = load_settlement_changes(conn)
            self.assertEqual(settlement[0]["new_end_return"], 1.5)
            self.assertEqual(settlement[0]["new_end_excess"], 2.0)
            apply_settlement_changes(conn, settlement)

            shadows = load_shadow_changes(conn)
            self.assertEqual(shadows[0]["new_note"], "影子·核心低吸")
            apply_shadow_changes(conn, shadows)
            self.assertEqual(load_shadow_changes(conn), [])

            row = conn.execute("SELECT * FROM screener_picks").fetchone()
            self.assertEqual(row["end_return_pct"], 1.5)
            self.assertEqual(row["end_excess_pct"], 2.0)
            self.assertEqual(row["max_excess_pct"], 2.0)
            self.assertEqual(row["note"], "影子·核心低吸")
            conn.close()


if __name__ == "__main__":
    unittest.main()
