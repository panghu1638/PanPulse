"""收盘档时间优先（2026-11-04）：15:00 档不得被更早但覆盖率略高的盘中桶压掉；
盘中重启不得抢写当日收盘档；启动迁移只补缺档、不改写已有历史档。"""
import json
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import db
import sector_history

SH = ZoneInfo("Asia/Shanghai")
DAY = "2026-11-03"


def _snap(hhmm: str, coverage: float, status: str = "ready") -> dict:
    return {
        "trade_date": DAY, "status": status, "coverage": coverage,
        "generated_at": f"{DAY}T{hhmm}:00+08:00", "items": [{"state": "active_reflow"}],
    }


class CloseSnapshotTimePriorityTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._patch = patch.object(db, "DB_PATH", str(Path(self._tmp.name) / "reviews.db"))
        self._patch.start()
        db.init_db()

    def tearDown(self):
        self._patch.stop()
        self._tmp.cleanup()

    def _seed_buckets(self, *snaps: dict) -> None:
        conn = db.get_conn()
        conn.execute(
            """CREATE TABLE IF NOT EXISTS market_sector_snapshots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            trade_date TEXT NOT NULL, snapshot_key TEXT NOT NULL,
            source TEXT NOT NULL, payload TEXT NOT NULL,
            created_at TEXT, UNIQUE(trade_date, snapshot_key, source))"""
        )
        conn.executemany(
            "INSERT INTO market_sector_snapshots (trade_date, snapshot_key, source, payload) VALUES (?, ?, ?, ?)",
            [(DAY, f"{DAY} {s['generated_at'][11:16]}", "eastmoney_sector_fund_flow", json.dumps(s)) for s in snaps],
        )
        conn.commit()
        conn.close()

    def _stored_generated_at(self) -> str:
        return sector_history.get_close_snapshot(DAY)["generated_at"][11:16]

    def test_persist_later_ready_replaces_earlier_higher_coverage(self):
        self.assertTrue(sector_history.persist_sector_close_snapshot(_snap("14:41", 100)))
        self.assertTrue(sector_history.persist_sector_close_snapshot(_snap("15:01", 98.2)))
        self.assertEqual(self._stored_generated_at(), "15:01")

    def test_persist_earlier_ready_never_replaces_later(self):
        self.assertTrue(sector_history.persist_sector_close_snapshot(_snap("15:01", 98.2)))
        self.assertFalse(sector_history.persist_sector_close_snapshot(_snap("14:41", 100)))
        self.assertEqual(self._stored_generated_at(), "15:01")

    def test_persist_later_partial_never_replaces_ready(self):
        self.assertTrue(sector_history.persist_sector_close_snapshot(_snap("14:41", 98)))
        self.assertFalse(sector_history.persist_sector_close_snapshot(_snap("15:01", 100, "partial")))
        self.assertEqual(self._stored_generated_at(), "14:41")

    def test_migration_picks_15_bucket_over_higher_coverage_14_40(self):
        self._seed_buckets(_snap("14:40", 98.3), _snap("15:01", 98.2))
        after_close = datetime(2026, 11, 3, 15, 30, tzinfo=SH)
        self.assertEqual(sector_history.migrate_intraday_close_snapshots(now=after_close), 1)
        self.assertEqual(self._stored_generated_at(), "15:01")

    def test_migration_skips_today_while_session_open(self):
        self._seed_buckets(_snap("14:40", 98.3))
        mid_session = datetime(2026, 11, 3, 14, 48, tzinfo=SH)
        self.assertEqual(sector_history.migrate_intraday_close_snapshots(now=mid_session), 0)
        self.assertIsNone(sector_history.get_close_snapshot(DAY))

    def test_migration_does_not_rewrite_existing_close_row(self):
        self.assertTrue(sector_history.persist_sector_close_snapshot(_snap("14:41", 98.3)))
        self._seed_buckets(_snap("15:01", 98.2))
        next_day = datetime(2026, 11, 4, 10, 0, tzinfo=SH)
        self.assertEqual(sector_history.migrate_intraday_close_snapshots(now=next_day), 0)
        self.assertEqual(self._stored_generated_at(), "14:41")


if __name__ == "__main__":
    unittest.main()
