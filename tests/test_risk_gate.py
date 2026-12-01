import os
import sqlite3
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))

from reviews_api import _account_gate_state

# _account_gate_state 只按列名取值，最小 DDL 即可驱动
_DDL = """
CREATE TABLE reviews (
    id INTEGER PRIMARY KEY,
    symbol TEXT,
    review_date TEXT,
    position_status TEXT,
    position_unit_amount REAL,
    current_position REAL,
    holding_cost REAL,
    stop_price REAL,
    initial_stop_price REAL
)
"""


def make_conn(rows: list[tuple]) -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(_DDL)
    conn.executemany(
        "INSERT INTO reviews (symbol, review_date, position_status, position_unit_amount,"
        " current_position, holding_cost, stop_price, initial_stop_price)"
        " VALUES (?,?,?,?,?,?,?,?)",
        rows,
    )
    return conn


HOLDING = ("600519.SH", "2026-08-12", "holding", 100000, 30, 100.0, 95.0, None)


class RiskGateTests(unittest.TestCase):
    def test_no_equity_no_longer_closes_gate(self):
        """单股上限模式：总资产留空不关闸门（历史行为是直接 forbidden）。"""
        conn = make_conn([])
        closed, reasons = _account_gate_state(
            conn, "2026-08-14", {"account_equity_yuan": 0}, {"suggested_emotion": "混沌期"},
        )
        self.assertFalse(closed)
        self.assertEqual(reasons, [])

    def test_position_pct_exposure_blocks_without_equity(self):
        """没有总资产也能拦住超仓位：按各持仓 current_position% 加总对情绪上限。"""
        rows = [
            ("600519.SH", "2026-08-12", "holding", 100000, 30, 100.0, 95.0, None),
            ("300750.SZ", "2026-08-12", "holding", 100000, 25, 50.0, 48.0, None),
        ]
        conn = make_conn(rows)
        closed, reasons = _account_gate_state(
            conn, "2026-08-14", {"account_equity_yuan": 0}, {"suggested_emotion": "混沌期"},
        )
        self.assertTrue(closed)
        self.assertTrue(any("总仓位55%超过混沌期40%上限" in reason for reason in reasons))

    def test_missing_stop_still_blocks(self):
        conn = make_conn([("600519.SH", "2026-08-12", "holding", 100000, 30, 100.0, 0, 0)])
        closed, reasons = _account_gate_state(
            conn, "2026-08-14", {"account_equity_yuan": 0}, {"suggested_emotion": "主升期"},
        )
        self.assertTrue(closed)
        self.assertTrue(any("缺少防守价" in reason for reason in reasons))


if __name__ == "__main__":
    unittest.main()
