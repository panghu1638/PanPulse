"""复盘池交易日闸测试（2026-09-18 P2-7）。

GET /api/reviews/pool/{date} 是写接口（首行同步持仓入池），非交易日原样
进库会写幽灵行——生产库 5 条周末行实锤（周末打开页面首拉自然日所致）。
锁定：①非交易日归一到上一交易日再同步/查询；②日历解析失败跳过同步
（宁可不写不写脏）；③手动入池非交易日直接 400。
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
from fastapi import HTTPException  # noqa: E402
from schemas import PoolItemCreate  # noqa: E402


class PoolTradeDateGateTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db_file = Path(self._tmp.name) / "pool-gate.db"
        self.conn = self._open()
        self.conn.execute(
            """CREATE TABLE review_pool (
                id INTEGER PRIMARY KEY AUTOINCREMENT, review_date TEXT, symbol TEXT,
                name TEXT DEFAULT '', priority TEXT DEFAULT 'focus',
                status TEXT DEFAULT 'pending', sort_order INTEGER DEFAULT 0,
                updated_at TEXT,
                UNIQUE (review_date, symbol))"""
        )
        self.conn.execute(
            """CREATE TABLE reviews (
                id INTEGER PRIMARY KEY, symbol TEXT, name TEXT,
                review_date TEXT, position_status TEXT,
                smart_risk_score INTEGER DEFAULT 0, logic_status TEXT DEFAULT '',
                stop_price REAL DEFAULT 0, initial_stop_price REAL DEFAULT 0,
                emotion_cycle TEXT DEFAULT '')"""
        )
        self.conn.commit()
        self._orig_conn = reviews_api.get_conn
        reviews_api.get_conn = self._open
        self._orig_market = reviews_api.get_market_overview_resilient

        def no_market(_date):
            raise RuntimeError("离线测试不走行情")

        reviews_api.get_market_overview_resilient = no_market

    def _open(self):
        conn = sqlite3.connect(self.db_file)
        conn.row_factory = sqlite3.Row
        return conn

    def tearDown(self):
        reviews_api.get_conn = self._orig_conn
        reviews_api.get_market_overview_resilient = self._orig_market
        self.conn.close()
        self._tmp.cleanup()

    def _patch_calendar(self, mapping_or_raise):
        import tushare_client as tc

        def fake(date_iso=None):
            if isinstance(mapping_or_raise, dict):
                if date_iso in mapping_or_raise:
                    return mapping_or_raise[date_iso]
                raise AssertionError(f"unexpected calendar query: {date_iso}")
            raise mapping_or_raise

        self._orig_calendar = tc.resolve_calendar_trade_date
        self._orig_tc = tc
        # 模块属性直接挂普通函数：staticmethod 包装只对类属性有意义，
        # 模块级挂 staticmethod 在 Python<3.10 不可调用（2026-10-17 审查
        # 修复——此前 4 例闸门测试在本机 3.9 全红，另 2 例失败路径假绿）
        tc.resolve_calendar_trade_date = fake

    def _restore_calendar(self):
        self._orig_tc.resolve_calendar_trade_date = self._orig_calendar

    def test_weekend_get_normalizes_to_friday_without_ghost_rows(self):
        """周六首拉：日期归一到周五，持仓同步写周五行，不产生周六幽灵行。"""
        import tushare_client as tc

        self._patch_calendar({"2026-09-05": "20260904"})
        try:
            self.conn.execute(
                "INSERT INTO reviews (id, symbol, name, review_date, position_status) VALUES (1, '300408', '三环集团', '2026-09-04', 'holding')"
            )
            self.conn.commit()
            result = reviews_api.list_pool("2026-09-05")

            dates = {row["review_date"] for row in result}
            self.assertEqual(dates, {"2026-09-04"})            # 周五池可见
            all_dates = {
                r["review_date"]
                for r in self.conn.execute("SELECT review_date FROM review_pool")
            }
            self.assertNotIn("2026-09-05", all_dates)          # 无周六幽灵行
        finally:
            self._restore_calendar()

    def test_calendar_failure_skips_sync_entirely(self):
        """日历解析失败：保留原日期只读，绝不带着自然日进同步。"""
        self._patch_calendar(RuntimeError("trade_cal down"))
        try:
            self.conn.execute(
                "INSERT INTO reviews (id, symbol, name, review_date, position_status) VALUES (1, '300408', '三环集团', '2026-09-04', 'holding')"
            )
            self.conn.commit()
            reviews_api.list_pool("2026-09-05")

            count = self.conn.execute("SELECT COUNT(*) FROM review_pool").fetchone()[0]
            self.assertEqual(count, 0)                          # 同步被跳过
        finally:
            self._restore_calendar()

    def test_add_pool_item_rejects_non_trading_date(self):
        self._patch_calendar({"2026-09-05": "20260904"})
        try:
            with self.assertRaises(HTTPException) as ctx:
                reviews_api.add_pool_item(PoolItemCreate(
                    review_date="2026-09-05", symbol="300408", name="三环集团", priority="focus",
                ))
            self.assertEqual(ctx.exception.status_code, 400)
            count = self.conn.execute("SELECT COUNT(*) FROM review_pool").fetchone()[0]
            self.assertEqual(count, 0)
        finally:
            self._restore_calendar()

    def test_add_pool_item_accepts_trading_date(self):
        self._patch_calendar({"2026-09-04": "20260904"})
        try:
            row = reviews_api.add_pool_item(PoolItemCreate(
                review_date="2026-09-04", symbol="300408", name="三环集团", priority="focus",
            ))
            self.assertEqual(row["review_date"], "2026-09-04")
        finally:
            self._restore_calendar()

    def test_save_review_rejects_non_trading_date(self):
        """POST /api/reviews：周六复盘直接 400（闸在任何 DB 访问之前）。"""
        from schemas import ReviewCreate

        self._patch_calendar({"2026-09-05": "20260904"})
        try:
            with self.assertRaises(HTTPException) as ctx:
                reviews_api.save_review(ReviewCreate(symbol="300408", review_date="2026-09-05"))
            self.assertEqual(ctx.exception.status_code, 400)
        finally:
            self._restore_calendar()

    def test_save_daily_memo_rejects_non_trading_date(self):
        """PUT /daily-memo：周末备忘录同样只落交易日。"""
        from schemas import DailyMemoCreate

        self._patch_calendar({"2026-09-05": "20260904"})
        try:
            with self.assertRaises(HTTPException) as ctx:
                reviews_api.save_daily_memo(
                    "2026-09-05",
                    DailyMemoCreate(review_date="2026-09-05", content="x"),
                )
            self.assertEqual(ctx.exception.status_code, 400)
        finally:
            self._restore_calendar()

    def test_save_calendar_failure_fail_open(self):
        """日历不可用：闸不拦（用户主动保存不被数据源故障堵死）。"""
        self._patch_calendar(RuntimeError("trade_cal down"))
        try:
            reviews_api._require_trade_date("2026-09-05")  # 不抛 400 即通过
        finally:
            self._restore_calendar()


if __name__ == "__main__":
    unittest.main()
