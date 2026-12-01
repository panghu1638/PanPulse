# -*- coding: utf-8 -*-
"""#19 hold_days=1 must settle and report from the first daily point."""
import os
import sqlite3
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from screener_api import _compute_stats


class HoldOneStatsTest(unittest.TestCase):
    def test_first_day_is_terminal(self):
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.execute(
            """CREATE TABLE screener_picks (
                id INTEGER PRIMARY KEY, pick_date TEXT, note TEXT DEFAULT '',
                day_returns TEXT DEFAULT '', day_excess TEXT DEFAULT '',
                settled INTEGER DEFAULT 0, unbuyable INTEGER DEFAULT 0,
                max_return_pct REAL, end_return_pct REAL,
                next_day_return_pct REAL, max_excess_pct REAL,
                end_excess_pct REAL, next_day_excess_pct REAL)"""
        )
        conn.execute(
            """INSERT INTO screener_picks (
                pick_date, day_returns, day_excess, settled,
                max_return_pct, end_return_pct, max_excess_pct,
                end_excess_pct, next_day_excess_pct
            ) VALUES ('2026-10-23', '[1,2]', '[3,4]', 1, 1, 1, 3, 3, 3)"""
        )
        screener = {"id": 19, "name": "一进二", "hold_days": 1, "target_pct": 10,
                    "benchmark": "000300.SH"}
        stats = _compute_stats(screener, conn.execute(
            "SELECT * FROM screener_picks").fetchall(), "all")
        self.assertEqual(stats["settled_picks"], 1)
        self.assertEqual(stats["avg_end_excess"], 3.0)
        self.assertEqual(stats["curve_excess"][0]["avg_ret"], 3.0)
        conn.close()


if __name__ == "__main__":
    unittest.main()
