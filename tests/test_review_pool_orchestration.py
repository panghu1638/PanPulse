import inspect
import sqlite3
import sys
import time
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from reviews_api import _recover_stale_pool_analysis, _run_pool_tasks_with_deadline
import decision_engine


class ReviewPoolOrchestrationTests(unittest.TestCase):
    def test_slow_task_returns_timeout_without_waiting_for_executor_shutdown(self):
        started = time.monotonic()

        def slow_task(_task):
            time.sleep(0.4)
            return 1, {"auto_review_status": "ready"}, None

        outcomes = _run_pool_tasks_with_deadline(
            [(1, "000001", None)], slow_task, timeout_seconds=0.05,
        )

        # 上界 0.35（2026-10-15 flaky 根治）：原 0.2 只留 0.15s 调度余量，
        # 机器抖动下实测 0.2003s 假红。判别意图是「不等慢任务收尾」——
        # 真等 executor 关停需 ≥0.4s（slow_task 睡眠时长），0.35 仍严格区分
        self.assertLess(time.monotonic() - started, 0.35)
        self.assertEqual(outcomes, [
            (1, None, "行情抓取超时（外连卡死），请稍后重试智能复盘"),
        ])

    def test_close_scheduler_no_longer_auto_fills_review_pool(self):
        source = inspect.getsource(decision_engine.run_decision_state_scheduler)
        self.assertNotIn("auto_fill_pool_mainlines", source)

    def test_stale_analyzing_rows_are_recoverable(self):
        conn = sqlite3.connect(":memory:")
        conn.execute(
            "CREATE TABLE review_pool (review_date TEXT, auto_review_status TEXT, auto_error TEXT, updated_at TEXT)",
        )
        conn.execute(
            "INSERT INTO review_pool VALUES ('2026-08-18', 'analyzing', '', datetime('now','localtime','-3 minutes'))",
        )
        conn.execute(
            "INSERT INTO review_pool VALUES ('2026-08-18', 'analyzing', '', datetime('now','localtime'))",
        )

        _recover_stale_pool_analysis(conn, "2026-08-18")
        rows = conn.execute(
            "SELECT auto_review_status, auto_error FROM review_pool ORDER BY updated_at",
        ).fetchall()

        self.assertEqual(rows[0][0], "error")
        self.assertIn("未完成", rows[0][1])
        self.assertEqual(rows[1][0], "analyzing")


if __name__ == "__main__":
    unittest.main()
