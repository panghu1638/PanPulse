"""今日备忘录沿用穿透测试（2026-10-14）。

用户教训备忘（9-22 写）在 10-09/10-12/10-13 存过空备忘的日期上"消失"、
无行日期又"回来"，体感时有时无被当成被删。锁定：当日空行不算数，读取
穿透到沿用分支取最近一条非空历史备忘；当日非空行照常直返。
"""
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import reviews_api  # noqa: E402


class DailyMemoCarryTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db_file = Path(self._tmp.name) / "memo.db"
        self.conn = self._open()
        self.conn.execute(
            """CREATE TABLE daily_memos (
                id INTEGER PRIMARY KEY AUTOINCREMENT, review_date TEXT,
                content TEXT DEFAULT '', created_at TEXT, updated_at TEXT,
                UNIQUE (review_date))"""
        )
        self.conn.commit()
        self._orig_conn = reviews_api.get_conn
        reviews_api.get_conn = self._open

    def _open(self):
        conn = sqlite3.connect(self.db_file)
        conn.row_factory = sqlite3.Row
        return conn

    def tearDown(self):
        reviews_api.get_conn = self._orig_conn
        self.conn.close()
        self._tmp.cleanup()

    def _seed(self, review_date, content):
        self.conn.execute(
            "INSERT INTO daily_memos (review_date, content) VALUES (?, ?)",
            (review_date, content),
        )
        self.conn.commit()

    def test_same_day_non_empty_row_returns_directly(self):
        self._seed("2026-10-14", "今天的心得")
        result = reviews_api.get_daily_memo("2026-10-14")
        self.assertEqual(result["content"], "今天的心得")
        self.assertFalse(result["is_carried"])

    def test_same_day_empty_row_falls_through_to_carry(self):
        # 实锤场景：10-13 存了空备忘，9-22 的教训必须照样沿用回来
        self._seed("2026-09-22", "为什么不能成功，为什么开盘冲高不卖")
        self._seed("2026-10-09", "")
        self._seed("2026-10-12", "   ")
        self._seed("2026-10-13", "")
        result = reviews_api.get_daily_memo("2026-10-13")
        self.assertEqual(result["content"], "为什么不能成功，为什么开盘冲高不卖")
        self.assertTrue(result["is_carried"])
        self.assertEqual(result["source_date"], "2026-09-22")
        self.assertEqual(result["review_date"], "2026-10-13")

    def test_no_rows_at_all_returns_empty_not_carried(self):
        result = reviews_api.get_daily_memo("2026-10-14")
        self.assertEqual(result["content"], "")
        self.assertFalse(result["is_carried"])
        self.assertIsNone(result["source_date"])

    def test_carry_picks_most_recent_non_empty(self):
        self._seed("2026-09-22", "旧教训")
        self._seed("2026-10-11", "较近教训")
        result = reviews_api.get_daily_memo("2026-10-14")
        self.assertEqual(result["content"], "较近教训")
        self.assertEqual(result["source_date"], "2026-10-11")


if __name__ == "__main__":
    unittest.main()
