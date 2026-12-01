"""收盘调度自动智能复盘（修活「昨日操作对账」判词链，2026-10 联审拍板）。

背景：复盘池 15:10 镜像只同步股票不生成判词，auto_action 长期停更；
/pool-verdict-audit 非相邻时 adjacent=false+gap_note，前端已收卡。
根治：run_close_snapshot_scheduler 在当日收盘快照就绪后对当日池跑
reviews_api.auto_review_pool 生成判词——去重（当日跑过一次即记，池加票
才重跑）、失败只记日志不阻塞调度循环。
"""
from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import sector_history


def _state() -> dict:
    return {"date": "", "stamp": ""}


class PoolAutoReviewSchedulerTest(unittest.TestCase):
    DATE = "2026-10-12"

    def test_runs_once_then_dedups_until_pool_signature_changes(self):
        """当日同池签名只跑一次；池后来加票（签名变化）才允许重跑。"""
        stamps = iter(["3:old", "3:old", "3:old", "4:new", "4:new"])
        calls: list[str] = []

        def fake_auto(request):
            calls.append(request.review_date)
            return [{"id": 1}, {"id": 2}]

        state = _state()
        with mock.patch.object(sector_history, "has_ready_sector_close_snapshot", return_value=True), \
             mock.patch.object(sector_history, "_pool_auto_review_stamp", side_effect=lambda _: next(stamps)), \
             mock.patch("reviews_api.auto_review_pool", side_effect=fake_auto):
            first = sector_history.maintain_pool_auto_review(self.DATE, state)
            second = sector_history.maintain_pool_auto_review(self.DATE, state)
            third = sector_history.maintain_pool_auto_review(self.DATE, state)

        self.assertTrue(first["ran"])
        self.assertEqual(first["reviewed"], 2)
        self.assertFalse(second["ran"])               # 同签名：跳过
        self.assertEqual(second["reason"], "already_ran")
        self.assertTrue(third["ran"])                 # 池加票：重跑
        self.assertEqual(calls, [self.DATE, self.DATE])

    def test_close_snapshot_not_ready_blocks_trigger(self):
        """收盘快照未就绪（调用方沿用 _scheduler_may_capture 窗口）：不触发。"""
        state = _state()
        with mock.patch.object(sector_history, "has_ready_sector_close_snapshot", return_value=False), \
             mock.patch.object(sector_history, "_pool_auto_review_stamp") as stamp, \
             mock.patch("reviews_api.auto_review_pool") as auto:
            out = sector_history.maintain_pool_auto_review(self.DATE, state)

        self.assertFalse(out["ran"])
        self.assertEqual(out["reason"], "close_snapshot_not_ready")
        stamp.assert_not_called()
        auto.assert_not_called()
        self.assertEqual(state, _state())             # 状态不被污染

    def test_failure_records_state_and_never_raises(self):
        """auto_review 失败：不上抛（不炸调度循环），但当日记日期不再每分钟重试。"""
        from fastapi import HTTPException

        state = _state()
        stamps = iter(["2:x", "2:x", "2:x"])
        with mock.patch.object(sector_history, "has_ready_sector_close_snapshot", return_value=True), \
             mock.patch.object(sector_history, "_pool_auto_review_stamp", side_effect=lambda _: next(stamps)), \
             mock.patch("reviews_api.auto_review_pool",
                        side_effect=RuntimeError("接口超时")):
            out = sector_history.maintain_pool_auto_review(self.DATE, state)
            retry = sector_history.maintain_pool_auto_review(self.DATE, state)

        self.assertFalse(out["ran"])                  # 不上抛即视为通过
        self.assertEqual(state["date"], self.DATE)    # 失败也记日期
        self.assertFalse(retry["ran"])
        self.assertEqual(retry["reason"], "already_ran")

    def test_empty_pool_404_counts_as_ran_once(self):
        """池空 404：归类 skipped 且记日期——当日不再空转重试（任务书明确）。"""
        from fastapi import HTTPException

        state = _state()
        stamps = iter(["0:", "0:", "0:"])
        with mock.patch.object(sector_history, "has_ready_sector_close_snapshot", return_value=True), \
             mock.patch.object(sector_history, "_pool_auto_review_stamp", side_effect=lambda _: next(stamps)), \
             mock.patch("reviews_api.auto_review_pool",
                        side_effect=HTTPException(404, "复盘池中没有可自动复盘的股票")):
            out = sector_history.maintain_pool_auto_review(self.DATE, state)
            retry = sector_history.maintain_pool_auto_review(self.DATE, state)

        self.assertFalse(out["ran"])
        self.assertEqual(out["skipped"], "http_404")
        self.assertEqual(state["date"], self.DATE)
        self.assertEqual(retry["reason"], "already_ran")

    def test_pool_stamp_counts_rows_and_max_updated_at(self):
        """池签名 = 行数 + 最大 updated_at：加票/重跑刷新都会改变签名。"""
        import os
        import tempfile

        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            seed = sqlite3.connect(path)
            seed.execute("CREATE TABLE review_pool (id INTEGER PRIMARY KEY, review_date TEXT, updated_at TEXT)")
            seed.executemany(
                "INSERT INTO review_pool (review_date, updated_at) VALUES (?, ?)",
                [("2026-10-12", "2026-10-12 15:10:00"), ("2026-10-12", "2026-10-12 15:12:30")],
            )
            seed.commit()
            seed.close()
            # _pool_auto_review_stamp 内部 closing() 会关连接：get_conn 每次给新连接
            def fresh_conn():
                c = sqlite3.connect(path)
                c.row_factory = sqlite3.Row
                return c

            with mock.patch.object(sector_history, "get_conn", side_effect=fresh_conn):
                self.assertEqual(
                    sector_history._pool_auto_review_stamp("2026-10-12"), "2:2026-10-12 15:12:30")
                self.assertEqual(sector_history._pool_auto_review_stamp("2026-10-11"), "0:")
        finally:
            os.unlink(path)

    def test_scheduler_loop_wires_auto_review(self):
        """接线锁：调度循环持有状态字典并经 asyncio.to_thread 调用（不阻塞事件循环）。"""
        source = (BACKEND / "sector_history.py").read_text(encoding="utf-8")
        self.assertIn('pool_auto_review_state: dict = {"date": "", "stamp": ""}', source)
        self.assertIn("maintain_pool_auto_review, trade_date, pool_auto_review_state", source)


class PoolAutoReviewSchemaDriftTest(unittest.TestCase):
    """线上实测暴露（2026-10-12 22:54 调度首跑）：reviews.db 的 review_pool 缺
    auto_warnings 列（db.py 迁移字典漏登），且 draft 直接塞 Python list 会
    sqlite bind 失败——两者叠加让判词链自 09-09 起静默断裂。"""

    def test_init_db_migrates_auto_warnings_column(self):
        import db as db_mod

        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            seed = sqlite3.connect(path)
            seed.execute("CREATE TABLE review_pool (id INTEGER PRIMARY KEY, review_date TEXT)")
            seed.commit()
            seed.close()

            def fresh():
                c = sqlite3.connect(path)
                c.row_factory = sqlite3.Row
                return c

            with mock.patch.object(db_mod, "get_conn", side_effect=fresh):
                db_mod.init_db()
            cols = {row[1] for row in sqlite3.connect(path).execute("PRAGMA table_info(review_pool)")}
            self.assertIn("auto_warnings", cols)
        finally:
            os.unlink(path)

    def test_draft_warnings_are_json_string_bindable(self):
        from test_auto_review import PROFILE, SETTINGS, make_kline, market

        from auto_review import build_auto_review_draft

        draft = build_auto_review_draft(
            quote={"close": 99.5, "asset_type": "stock", "trade_date": "2026-10-12"},
            kline=make_kline(),
            market=market(),
            review={"position_status": "holding", "holding_shares": 0,
                    "holding_cost": 95, "stop_price": 98,
                    "risk_budget_pct": 0.5, "logic_status": "valid"},
            risk_settings=SETTINGS,
            profile=PROFILE,
            account_gate_closed=False,
            account_gate_reasons=[],
        )
        # 持仓未录股数 → 至少一条警告；必须是可直 bind 的 JSON 字符串而非 list
        import json

        self.assertIsInstance(draft["auto_warnings"], str)
        self.assertTrue(json.loads(draft["auto_warnings"]))


if __name__ == "__main__":
    unittest.main()
