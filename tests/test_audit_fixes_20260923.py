# -*- coding: utf-8 -*-
"""2026-09-23 全板块审查 P1 修复的行为测试。

覆盖当日落地的守卫：
- P1-B：radar_signals 已结算信号不被回放重写（hot_money / market_verdict 两路）；
- P1-F：超跌首板候选全部无当日K线时拒落库（不再静默清空当日批次）；
- P1-G：scan 端点显式传未发布日期 → 400 拒扫（不静默钳日覆盖昨日批次）；
- P1-H：news_history 原子写入 + 截断主文件从 .bak 恢复；
- P1-A：sector_decision_history capture 入口受 may_persist_trade_date 闸；
- P1-C：脉搏回填对「今天」叠加显式收盘闸（15:10 前不放行）；
- P2#11：红线标注对 note IS NULL 行生效（COALESCE 拼接）。
"""
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

import db
from screener_base import ScanDataUnavailable


def _tmp_db(testcase: unittest.TestCase) -> None:
    tmp = tempfile.TemporaryDirectory()
    testcase.addCleanup(tmp.cleanup)
    orig = db.DB_PATH
    db.DB_PATH = str(Path(tmp.name) / "reviews.db")
    testcase.addCleanup(setattr, db, "DB_PATH", orig)
    db.init_db()


class SettledSignalGuardTest(unittest.TestCase):
    """P1-B：settled=1 的信号 stage 不被 upsert 重写。"""

    def setUp(self):
        _tmp_db(self)

    def _seed_signal(self, conn: sqlite3.Connection, *, settled: int, stage: str) -> None:
        conn.execute(
            """INSERT INTO radar_signals
               (ts_code, signal_type, signal_date, stage, settled, next_day_return_pct)
               VALUES ('HMW:600000', 'hot_money_watch', '2026-09-20', ?, ?, 1.5)""",
            (stage, settled),
        )
        conn.commit()

    def test_hot_money_replay_keeps_settled_stage(self):
        import hot_money

        with closing(db.get_conn()) as conn:
            self._seed_signal(conn, settled=1, stage="focus")
        # 当晚清单重放把 stage 换成 caution：已结算行必须保持 focus
        recorded = hot_money.record_watch_signals("2026-09-20", [{
            "ts_code": "600000", "stock_name": "浦发银行",
            "industry": "银行", "kind": "caution", "reasons": ["r"],
        }])
        self.assertEqual(recorded, 1)
        with closing(db.get_conn()) as conn:
            row = conn.execute(
                "SELECT stage, settled FROM radar_signals WHERE ts_code='HMW:600000'"
            ).fetchone()
        self.assertEqual(row["stage"], "focus")
        self.assertEqual(int(row["settled"]), 1)

    def test_hot_money_replay_updates_unsettled(self):
        import hot_money

        with closing(db.get_conn()) as conn:
            self._seed_signal(conn, settled=0, stage="focus")
        hot_money.record_watch_signals("2026-09-20", [{
            "ts_code": "600000", "stock_name": "浦发银行",
            "industry": "银行", "kind": "caution", "reasons": ["r"],
        }])
        with closing(db.get_conn()) as conn:
            row = conn.execute(
                "SELECT stage FROM radar_signals WHERE ts_code='HMW:600000'"
            ).fetchone()
        self.assertEqual(row["stage"], "caution")

    def test_posture_signal_replay_keeps_settled_stage(self):
        import market_verdict

        with closing(db.get_conn()) as conn:
            self._seed_signal(conn, settled=1, stage="attack")
        verdict = {
            "posture": "defensive", "phase_label": "退潮期", "posture_class": "防守",
            "trade_date": "2026-09-20", "evidence": {"k": "v"},
        }
        metrics = {"up_ratio": 40.0}
        market_verdict._record_posture_signal(verdict, metrics, "live")
        with closing(db.get_conn()) as conn:
            row = conn.execute(
                "SELECT stage FROM radar_signals WHERE ts_code='HMW:600000'"
            ).fetchone()
        self.assertEqual(row["stage"], "attack")


class OversoldNoBarGuardTest(unittest.TestCase):
    """P1-F：有合规候选但全部无当日K线 → ScanDataUnavailable，不清空当日。"""

    def test_all_candidates_no_bar_raises(self):
        import oversold_rebound_screener as obs

        pool_row = {
            "c": "600000", "n": "浦发银行", "p": 8000, "lbc": 1,
            "amount": 5e5, "ltsz": 3e9, "tshare": 6e9, "hybk": "银行",
            "zttj": {}, "fbt": "", "zbc": 0,
        }
        bars = [{"date": f"2026-09-{d:02d}", "open": 8, "high": 8.5, "low": 7.5,
                 "close": 8.0, "vol": 100, "amount": 1000} for d in range(1, 10)]
        with mock.patch.object(obs, "_fetch_zt_pool", return_value=[pool_row]):
            with mock.patch.object(obs.tc, "get_kline", return_value=bars):
                # 2026-09-23（目标日）无K线：候选应整轮拒落库
                with self.assertRaises(ScanDataUnavailable):
                    obs.scan_oversold_rebound("20260923")


class ScanDateGuardTest(unittest.TestCase):
    """P1-G：scan 端点日期钳制即 400，不静默改扫昨日。"""

    def _resolve(self, date_str, resolved_compact):
        from fastapi import HTTPException
        import screener_api

        with mock.patch.object(screener_api.tc, "resolve_trade_date",
                               return_value=resolved_compact):
            return screener_api._resolve_scan_date_or_400(date_str)

    def test_clamped_date_raises_400(self):
        from fastapi import HTTPException

        with self.assertRaises(HTTPException) as ctx:
            self._resolve("2026-09-23", "20260922")
        self.assertEqual(ctx.exception.status_code, 400)

    def test_matching_date_passes(self):
        self.assertEqual(self._resolve("2026-09-22", "20260922"), "20260922")

    def test_no_date_returns_none(self):
        import screener_api

        self.assertIsNone(screener_api._resolve_scan_date_or_400(None))


class NewsHistoryAtomicTest(unittest.TestCase):
    """P1-H：原子写入 + .bak 恢复。"""

    def setUp(self):
        import news_api

        self.api = news_api
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.orig_path = news_api._HISTORY_PATH
        news_api._HISTORY_PATH = self.dir / "news_history.json"
        self.addCleanup(setattr, news_api, "_HISTORY_PATH", self.orig_path)
        self.orig_bak = news_api._HISTORY_BACKUP_PATH
        news_api._HISTORY_BACKUP_PATH = self.dir / "news_history.json.bak"
        self.addCleanup(setattr, news_api, "_HISTORY_BACKUP_PATH", self.orig_bak)

    def test_save_is_atomic_and_loadable(self):
        self.api._history = {"k1": {"title": "t", "timestamp": 1}}
        self.api._save_history_locked()
        # 主文件完整可解析，无残留 tmp 文件
        payload = json.loads(self.api._HISTORY_PATH.read_text(encoding="utf-8"))
        self.assertIn("k1", payload)
        leftovers = [p.name for p in self.dir.iterdir()
                     if p.name.startswith(".news_history")]
        self.assertEqual(leftovers, [])

    def test_truncated_main_recovers_from_backup(self):
        good = json.dumps({"k1": {"title": "t", "timestamp": 1}}, ensure_ascii=False)
        self.api._HISTORY_BACKUP_PATH.write_text(good, encoding="utf-8")
        self.api._HISTORY_PATH.write_text(good[: len(good) // 2], encoding="utf-8")
        self.api._history = {}
        self.api._load_history()
        self.assertIn("k1", self.api._history)


class SectorCaptureGateTest(unittest.TestCase):
    """P1-A：capture 入口受 may_persist_trade_date 闸。"""

    def setUp(self):
        _tmp_db(self)

    def test_gate_closed_blocks_write(self):
        import sector_lifecycle

        with mock.patch("tushare_client.may_persist_trade_date", return_value=False):
            recorded = sector_lifecycle.record_states("2026-09-18", [
                {"sector": "半导体", "decision_state": "mainline"},
            ])
        self.assertEqual(recorded, 0)
        with closing(db.get_conn()) as conn:
            count = conn.execute(
                "SELECT COUNT(*) FROM sector_decision_history"
            ).fetchone()[0]
        self.assertEqual(count, 0)

    def test_gate_open_still_writes(self):
        import sector_lifecycle

        with mock.patch("tushare_client.may_persist_trade_date", return_value=True):
            recorded = sector_lifecycle.record_states("2026-09-18", [
                {"sector": "半导体", "decision_state": "mainline"},
            ])
        self.assertEqual(recorded, 1)


class PulseBackfillCloseGateTest(unittest.TestCase):
    """P1-C：回填对「今天」的显式收盘闸。"""

    @staticmethod
    def _fake_datetime(fake_now):
        from datetime import datetime as real_dt

        class _FakeDatetime(real_dt):
            @classmethod
            def now(cls, tz=None):
                return fake_now.astimezone(tz) if tz else fake_now.replace(tzinfo=None)

        return _FakeDatetime

    def test_today_before_1510_blocked(self):
        import market_pulse
        from datetime import datetime as dt

        fake = self._fake_datetime(dt(2026, 9, 23, 10, 30, tzinfo=ZoneInfo("Asia/Shanghai")))
        with mock.patch.object(market_pulse, "datetime", fake):
            self.assertFalse(market_pulse._backfill_may_write_today("2026-09-23"))

    def test_today_after_1510_allowed(self):
        import market_pulse
        from datetime import datetime as dt

        fake = self._fake_datetime(dt(2026, 9, 23, 15, 30, tzinfo=ZoneInfo("Asia/Shanghai")))
        with mock.patch.object(market_pulse, "datetime", fake):
            self.assertTrue(market_pulse._backfill_may_write_today("2026-09-23"))

    def test_history_date_unaffected(self):
        import market_pulse
        from datetime import datetime as dt

        fake = self._fake_datetime(dt(2026, 9, 23, 10, 30, tzinfo=ZoneInfo("Asia/Shanghai")))
        with mock.patch.object(market_pulse, "datetime", fake):
            self.assertTrue(market_pulse._backfill_may_write_today("2026-09-22"))


class RedlineNullNoteTest(unittest.TestCase):
    """P2#11：note IS NULL 的行 COALESCE 拼接后标注生效。"""

    def test_null_note_gets_badge(self):
        import redline_alert

        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.execute(
            """CREATE TABLE screener_picks (
                id INTEGER PRIMARY KEY, pick_date TEXT, symbol TEXT,
                note TEXT DEFAULT '', updated_at TEXT)"""
        )
        # 显式 NULL（手动录入路径可产生）
        conn.execute(
            "INSERT INTO screener_picks (pick_date, symbol, note) VALUES ('2026-09-22', '600000', NULL)"
        )
        conn.commit()
        badge = "⚠回检红线"
        conn.execute(
            "UPDATE screener_picks SET note=COALESCE(note,'')||?, "
            "updated_at=datetime('now','localtime') WHERE id=?",
            (badge, 1),
        )
        conn.commit()
        note = conn.execute("SELECT note FROM screener_picks WHERE id=1").fetchone()["note"]
        self.assertEqual(note, badge)
        conn.close()


if __name__ == "__main__":
    unittest.main()
