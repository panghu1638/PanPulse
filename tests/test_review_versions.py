import sys
import json
import sqlite3
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from reviews_api import REVIEW_FIELDS, _changed_review_fields, _ensure_review_baseline, _record_review_version


class ReviewVersionHelperTests(unittest.TestCase):
    def test_review_fields_include_plan_check_columns(self):
        self.assertTrue({"plan_triggered", "execution_status", "deviation_reason", "plan_checked_at"}.issubset(REVIEW_FIELDS))

    def test_new_review_only_snapshots_non_empty_values(self):
        changed = _changed_review_fields(None, {
            "symbol": "600000",
            "review_date": "2026-07-25",
            "next_action": "observe",
            "trigger_price": None,
            "quick_summary": "",
        })
        self.assertEqual(changed, ["symbol", "review_date", "next_action"])

    def test_existing_review_reports_changed_fields(self):
        previous = {"next_action": "observe", "execution_plan": "等待确认", "plan_triggered": ""}
        current = {"next_action": "buy", "execution_plan": "等待确认", "plan_triggered": "yes"}
        self.assertEqual(_changed_review_fields(previous, current), ["next_action", "plan_triggered"])

    def test_version_rows_are_numbered_and_baseline_is_not_duplicated(self):
        conn = sqlite3.connect(":memory:")
        conn.execute(
            """CREATE TABLE review_versions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                review_id INTEGER NOT NULL,
                symbol TEXT NOT NULL,
                review_date TEXT NOT NULL,
                version_no INTEGER NOT NULL,
                reason TEXT DEFAULT '',
                changed_fields TEXT DEFAULT '[]',
                snapshot_json TEXT NOT NULL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(review_id, version_no)
            )"""
        )
        row = {
            "id": 7,
            "symbol": "600000",
            "review_date": "2026-07-25",
            "next_action": "observe",
        }
        _ensure_review_baseline(conn, row)
        _ensure_review_baseline(conn, row)
        _record_review_version(conn, {**row, "next_action": "buy"}, "条件确认", ["next_action"])
        versions = conn.execute(
            "SELECT version_no, reason, changed_fields FROM review_versions ORDER BY version_no"
        ).fetchall()
        self.assertEqual([item[0] for item in versions], [1, 2])
        self.assertEqual(versions[0][1], "历史基线")
        self.assertEqual(json.loads(versions[1][2]), ["next_action"])
        conn.close()


if __name__ == "__main__":
    unittest.main()

