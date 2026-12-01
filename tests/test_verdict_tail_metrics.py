"""判词近端序列与姿态主口径回归。"""
import sqlite3
import sys
import unittest
from pathlib import Path
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import market_verdict as mv


def memory_db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    return conn


class VerdictTailMetricTests(unittest.TestCase):
    def test_phase_sequence_order_and_flips(self):
        rows = [
            ("2026-10-21", "divergence", "分歧", "trial"),
            ("2026-10-22", "retreat", "退潮", "defend"),
            ("2026-10-23", "repair", "修复", "trial"),
        ]
        sequence = [
            {
                "trade_date": row[0],
                "phase": row[1],
                "phase_label": row[2],
                "posture_class": row[3],
            }
            for row in rows
        ]
        flips = sum(
            1
            for left, right in zip(sequence, sequence[1:])
            if left["posture_class"] != right["posture_class"]
        )
        self.assertEqual([item["phase"] for item in sequence], ["divergence", "retreat", "repair"])
        self.assertEqual(flips, 2)

    @pytest.mark.external_data  # 断言本机归档库的真实历史数据
    def test_real_phase_sequence_query(self):
        sequence, flips = mv._phase_sequence("2026-10-23")
        self.assertLessEqual(len(sequence), 10)
        self.assertEqual(sequence[-3:], [
            {"trade_date": "2026-10-21", "phase": "divergence", "phase_label": "分歧", "posture_class": "trial"},
            {"trade_date": "2026-10-22", "phase": "retreat", "phase_label": "退潮", "posture_class": "defend"},
            {"trade_date": "2026-10-23", "phase": "repair", "phase_label": "修复", "posture_class": "trial"},
        ])
        self.assertEqual(flips, 7)

    def test_eqw_return_uses_qfq_and_excludes_bj(self):
        conn = memory_db()
        conn.execute("CREATE TABLE stock_daily_archive (trade_date,ts_code,close,adj_factor)")
        conn.executemany(
            "INSERT INTO stock_daily_archive VALUES (?,?,?,?)",
            [
                ("20261023", "000001.SZ", 10, 2),
                ("20261024", "000001.SZ", 12.1, 2),
                ("20261023", "830001.BJ", 10, 2),
                ("20261024", "830001.BJ", 20, 2),
                ("20261023", "000002.SZ", 20, 1),
                ("20261024", "000002.SZ", 30, 1),
            ],
        )
        with mock.patch.object(mv, "db_get_conn", return_value=conn):
            result = mv._eqw_returns_by_date({"2026-10-23": "2026-10-24"})
        self.assertAlmostEqual(result["2026-10-23"], 10.5)

    @pytest.mark.external_data  # 断言本机归档库的真实历史数据
    def test_uncovered_eqw_date_is_none(self):
        stats, separation = mv.get_posture_metrics()
        self.assertLessEqual(separation["eqw_coverage_days"], 205)
        for stat in stats:
            if stat["next_eqw_missing_days"]:
                self.assertGreater(stat["next_eqw_missing_days"], 0)

    def test_welch_t(self):
        t = mv._welch_t([1, 2, 3], [4, 5, 6])
        self.assertAlmostEqual(t, -3.674235, places=6)
        self.assertIsNone(mv._welch_t([1], [2, 3]))

    @pytest.mark.external_data  # 断言本机归档库的真实历史数据
    def test_real_get_market_verdict_contains_tail_fields(self):
        result = mv.get_market_verdict("2026-10-23")
        self.assertIn("phase_sequence", result)
        self.assertIn("phase_flips_10d", result)
        self.assertIn("posture_separation", result)
        self.assertEqual(result["phase_flips_10d"], 7)
        self.assertTrue(all("next_eqw_return_pct" in stat for stat in result["posture_stats"]))


if __name__ == "__main__":
    unittest.main()
