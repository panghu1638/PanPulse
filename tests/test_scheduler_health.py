"""P0-4（2026-11-03 全局优化路线图）：调度链健康账本。

盘中链连败≥3 推飞书（复用 intraday_alerts 持久化通道，同链同日只一次）；
盘后链只记账不推（数据未发布/未提取成功属正常，2026-11-18 用户拍板）；
record_* 自身异常吞掉不炸调度循环；快照接口出 stale 名单。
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

import db
import intraday_alerts
import scheduler_health
from scheduler_health import (
    record_failure,
    record_success,
    scheduler_health_snapshot,
)


class SchedulerHealthTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self._tmp.name) / "reviews.db")
        self._db_patch = mock.patch.object(db, "DB_PATH", self.db_path)
        self._db_patch.start()
        db.init_db()
        # webhook 未配置 → claim 落 disabled（fail-closed 不推），状态行仍可断言
        self._env_patch = mock.patch.dict(
            "os.environ", {"FEISHU_WEBHOOK_URL": ""}, clear=False,
        )
        self._env_patch.start()

    def tearDown(self):
        self._env_patch.stop()
        self._db_patch.stop()
        self._tmp.cleanup()

    def _alert_rows(self):
        with sqlite3.connect(self.db_path) as conn:
            return conn.execute(
                "SELECT alert_key, status, COUNT(*) FROM intraday_alert_state "
                "GROUP BY alert_key, status",
            ).fetchall()

    # 1. 盘中链连败 3 次触发一次告警落账（webhook 未配置 → disabled 行恰一条）
    def test_three_failures_trigger_single_alert(self):
        for _ in range(2):
            record_failure("intraday_snapshot", RuntimeError("x"))
        self.assertEqual(self._alert_rows(), [])
        third = record_failure("intraday_snapshot", RuntimeError("x"))
        self.assertEqual(third, 3)
        rows = self._alert_rows()
        self.assertEqual(len(rows), 1)
        self.assertIn("scheduler_fail:intraday_snapshot", rows[0][0])

    # 2. 第 4 次失败不重复告警（同链同日幂等，仍只有一条状态行）
    def test_fourth_failure_does_not_duplicate_alert(self):
        for _ in range(4):
            record_failure("intraday_snapshot", RuntimeError("x"))
        rows = self._alert_rows()
        self.assertEqual(len(rows), 1)
        snapshot = scheduler_health_snapshot()
        chain = next(c for c in snapshot["chains"] if c["chain"] == "intraday_snapshot")
        self.assertEqual(chain["consecutive_failures"], 4)

    # 1b. 盘后链连败只记账不推（2026-11-18：收盘数据未发布/未提取属正常）
    def test_post_close_chain_never_alerts(self):
        for _ in range(5):
            failures = record_failure("limit_pool_archive", RuntimeError("x"))
        self.assertEqual(failures, 5)
        self.assertEqual(self._alert_rows(), [])
        snapshot = scheduler_health_snapshot()
        chain = next(c for c in snapshot["chains"] if c["chain"] == "limit_pool_archive")
        self.assertEqual(chain["consecutive_failures"], 5)
        self.assertNotIn("limit_pool_archive", snapshot["alert_chains"])

    # 3. 成功后连败清零；再来一次失败从 1 计
    def test_success_resets_failure_streak(self):
        record_failure("zt_tushare", RuntimeError("a"))
        record_failure("zt_tushare", RuntimeError("b"))
        record_success("zt_tushare")
        failures = record_failure("zt_tushare", RuntimeError("c"))
        self.assertEqual(failures, 1)

    # 4. record_failure 在 DB 不可写时不抛（调度循环绝不因健康账本崩溃）
    def test_record_failure_swallows_db_errors(self):
        with mock.patch.object(
            scheduler_health, "get_conn", side_effect=sqlite3.OperationalError("locked"),
        ):
            result = record_failure("decision_state", RuntimeError("x"))  # 不 raise
        self.assertIsInstance(result, int)

    # 5. 快照结构：全链上桌 + stale 判定 + 未跟踪链标注
    def test_snapshot_structure_and_stale(self):
        record_success("close_snapshot")
        snapshot = scheduler_health_snapshot()
        self.assertEqual(len(snapshot["chains"]), len(scheduler_health.EXPECTED_PERIOD_MINUTES))
        entry = next(c for c in snapshot["chains"] if c["chain"] == "close_snapshot")
        self.assertTrue(entry["tracked"])
        self.assertFalse(entry["stale"])
        untracked = next(c for c in snapshot["chains"] if c["chain"] == "dragon_tiger")
        self.assertFalse(untracked["tracked"])
        self.assertIn("alert_threshold", snapshot)

    def test_watch_outflow_alert_chain_is_exposed(self):
        record_success("watch_outflow_alert")
        snapshot = scheduler_health_snapshot()

        entry = next(c for c in snapshot["chains"] if c["chain"] == "watch_outflow_alert")
        self.assertTrue(entry["tracked"])
        self.assertEqual(entry["expected_period_minutes"], 65)

    def test_minute_archive_chain_is_exposed(self):
        record_success("minute_archive")
        snapshot = scheduler_health_snapshot()

        entry = next(c for c in snapshot["chains"] if c["chain"] == "minute_archive")
        self.assertTrue(entry["tracked"])
        self.assertEqual(entry["expected_period_minutes"], 1440)

    # 6. stale：last_ok_at 回拨到 3 小时前 → close_snapshot(35min×2) 置 stale
    def test_stale_when_last_ok_too_old(self):
        record_success("close_snapshot")
        from datetime import datetime, timedelta
        old = (datetime.now() - timedelta(hours=3)).replace(microsecond=0).isoformat()
        with db.get_conn() as conn:
            conn.execute(
                "UPDATE scheduler_runs SET last_ok_at=? WHERE chain='close_snapshot'",
                (old,),
            )
            conn.commit()
        snapshot = scheduler_health_snapshot()
        self.assertIn("close_snapshot", snapshot["stale"])

    # 7. 2026-12-09 P0-1：盘后时段盘中链正常收工置 idle（休眠），绝不误报 stale
    def test_intraday_chains_are_idle_after_close_not_stale(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo

        tz = ZoneInfo("Asia/Shanghai")
        # 2026-12-09 周三 21:00 盘后
        after_close = datetime(2026, 12, 9, 21, 0, 0, tzinfo=tz)
        with db.get_conn() as conn:
            scheduler_health._ensure_table(conn)
            for chain, ts in (
                ("intraday_snapshot", "2026-12-09T15:00:04+08:00"),
                ("limit_pool_self_capture", "2026-12-09T15:10:36+08:00"),
                ("watch_feishu_alerts", "2026-12-09T14:59:55+08:00"),
                ("smart_money_buy_watch", "2026-12-09T13:59:33+08:00"),
                ("sector_fund_lifecycle", "2026-12-09T14:57:38+08:00"),
                ("watch_outflow_alert", "2026-12-09T14:50:25+08:00"),
            ):
                conn.execute(
                    "INSERT INTO scheduler_runs VALUES (?, ?, NULL, 0, '', ?)",
                    (chain, ts, ts),
                )
            conn.commit()
        snapshot = scheduler_health_snapshot(now=after_close)
        self.assertFalse(snapshot["is_trading_window"])
        self.assertEqual(snapshot["stale"], [])
        self.assertEqual(snapshot["failing"], [])
        self.assertEqual(len(snapshot["idle"]), 6)
        by_name = {c["chain"]: c for c in snapshot["chains"]}
        self.assertEqual(by_name["smart_money_buy_watch"]["state"], "idle")
        self.assertFalse(by_name["smart_money_buy_watch"]["stale"])

    # 8. 盘中活跃时段盘中链超时仍必须判为 stale
    def test_intraday_chain_is_stale_during_trading_window(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo

        tz = ZoneInfo("Asia/Shanghai")
        # 2026-12-09 周三 11:00 盘中，watch_feishu_alerts 1 分钟周期已停 10 分钟
        intraday = datetime(2026, 12, 9, 11, 0, 0, tzinfo=tz)
        with db.get_conn() as conn:
            scheduler_health._ensure_table(conn)
            conn.execute(
                "INSERT INTO scheduler_runs VALUES (?, ?, NULL, 0, '', ?)",
                ("watch_feishu_alerts", "2026-12-09T10:50:00+08:00", "2026-12-09T10:50:00+08:00"),
            )
            conn.commit()
        snapshot = scheduler_health_snapshot(now=intraday)
        self.assertTrue(snapshot["is_trading_window"])
        self.assertIn("watch_feishu_alerts", snapshot["stale"])
        by_name = {c["chain"]: c for c in snapshot["chains"]}
        self.assertEqual(by_name["watch_feishu_alerts"]["state"], "stale")

    # 9. 盘后若盘中链连败 >0 仍必须进 failing，不被休眠掩盖
    def test_failing_intraday_chain_not_hidden_by_idle(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo

        tz = ZoneInfo("Asia/Shanghai")
        after_close = datetime(2026, 12, 9, 21, 0, 0, tzinfo=tz)
        with db.get_conn() as conn:
            scheduler_health._ensure_table(conn)
            conn.execute(
                "INSERT INTO scheduler_runs VALUES (?, ?, ?, 2, 'boom', ?)",
                (
                    "intraday_snapshot",
                    "2026-12-09T14:50:00+08:00",
                    "2026-12-09T15:00:00+08:00",
                    "2026-12-09T15:00:00+08:00",
                ),
            )
            conn.commit()
        snapshot = scheduler_health_snapshot(now=after_close)
        self.assertIn("intraday_snapshot", snapshot["failing"])
        self.assertNotIn("intraday_snapshot", snapshot["idle"])
        by_name = {c["chain"]: c for c in snapshot["chains"]}
        self.assertEqual(by_name["intraday_snapshot"]["state"], "failing")


if __name__ == "__main__":
    unittest.main()
