# -*- coding: utf-8 -*-
"""F2 统计分轨：「旧规·」前缀票不计入现行口径战绩（#11/#12/#13），
批次/归因明细仍全量可见。"""
import unittest
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from screener_api import _compute_stats


def _conn():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        """CREATE TABLE screener_picks (
            id INTEGER PRIMARY KEY, screener_id INTEGER, note TEXT DEFAULT '',
            day_returns TEXT DEFAULT '', day_excess TEXT DEFAULT '',
            settled INTEGER DEFAULT 0, unbuyable INTEGER DEFAULT 0,
            max_return_pct REAL, end_return_pct REAL, next_day_return_pct REAL,
            max_excess_pct REAL, end_excess_pct REAL, next_day_excess_pct REAL
        )"""
    )
    conn.execute(
        "CREATE TABLE screeners (id INTEGER PRIMARY KEY, name TEXT, hold_days INTEGER,"
        " target_pct REAL, benchmark TEXT)"
    )
    return conn


def _pick(note, end, settled=1, unbuyable=0):
    return (note, "[1.0, 2.0, 3.0]", "[0.5, 1.0, 1.5]", settled, unbuyable,
            end + 1, end, 0.5, end + 1, end, 0.5)


def test_legacy_rows_excluded_from_stats():
    conn = _conn()
    conn.executemany(
        "INSERT INTO screener_picks (note, day_returns, day_excess, settled, unbuyable,"
        " max_return_pct, end_return_pct, next_day_return_pct, max_excess_pct,"
        " end_excess_pct, next_day_excess_pct) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        [
            _pick("旧规·支撑10.23", -50.0),   # 旧参数巨亏票：不得拖累现行口径
            _pick("支撑8.80", 2.0),           # 现行票
            _pick("旧规·xxx·一字未买", -99.0, unbuyable=1),  # 旧规+一字：按一字先跳过
        ],
    )
    conn.execute("INSERT INTO screeners VALUES (13, '左侧企稳', 3, 10.0, '000300.SH')")
    screener = conn.execute("SELECT * FROM screeners WHERE id=13").fetchone()
    rows = conn.execute("SELECT * FROM screener_picks").fetchall()

    stats = _compute_stats(screener, rows, "all")
    assert stats["legacy_excluded"] == 2          # 旧规票全剔除（含旧规一字）
    assert stats["settled_picks"] == 1
    assert stats["total_picks"] == 1              # len(rows) - legacy_excluded
    assert stats["win_end"] == 100.0              # 旧规 -50% 不再拉低胜率
    assert stats["avg_end_return"] == 2.0


def test_no_legacy_rows_keeps_old_behavior():
    conn = _conn()
    conn.execute(
        "INSERT INTO screener_picks (note, day_returns, day_excess, settled, unbuyable,"
        " max_return_pct, end_return_pct, next_day_return_pct, max_excess_pct,"
        " end_excess_pct, next_day_excess_pct) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        _pick("支撑8.80", 2.0),
    )
    conn.execute("INSERT INTO screeners VALUES (13, '左侧企稳', 3, 10.0, '000300.SH')")
    screener = conn.execute("SELECT * FROM screeners WHERE id=13").fetchone()
    rows = conn.execute("SELECT * FROM screener_picks").fetchall()

    stats = _compute_stats(screener, rows, "all")
    assert stats["legacy_excluded"] == 0
    assert stats["settled_picks"] == 1
    assert stats["win_end"] == 100.0

class ScanBatchSnapshotTest(unittest.TestCase):
    """块1a/1b（2026-09-08）：replace_today_picks 落批次快照，live/rebuilt 判定。"""

    def _conn(self):
        import sqlite3
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.execute(
            """CREATE TABLE screener_picks (
                id INTEGER PRIMARY KEY, screener_id INTEGER, pick_date TEXT,
                symbol TEXT, name TEXT DEFAULT '', entry_close REAL,
                entry_trade_date TEXT DEFAULT '', note TEXT DEFAULT '',
                sector TEXT DEFAULT '', risk_level TEXT DEFAULT '')"""
        )
        conn.execute(
            "CREATE TABLE screeners (id INTEGER PRIMARY KEY, description TEXT DEFAULT '')")
        conn.execute("INSERT INTO screeners VALUES (13, 'v1参数')")
        return conn

    def test_batch_snapshot_live_and_rebuilt(self):
        from datetime import date as _date, datetime as _dtm, timedelta as _td
        from zoneinfo import ZoneInfo as _ZI
        from screener_base import PICK_UPSERT_SQL, replace_today_picks
        import tushare_client as _tc

        conn = self._conn()
        # replace_today_picks 带 9/12 三道闸的交易日历校验：硬编码日期会随时间漂移
        # （9/15 写的 live 到 9/16 就成 rebuilt），按真实日历动态取——非交易日跳过
        # live 样本（闸拒绝周末写入是设计行为）。
        # 深审修复（2026-11-03）：本机时区（PST）与被测方 screener_base 的
        # Asia/Shanghai 跨日错位时段（北京时间已过零点、本机还是昨天）会误判
        # rebuilt——today/past 一律改用上海时区取，与判定方同源。
        today_cn = _dtm.now(_ZI("Asia/Shanghai")).date()
        today = today_cn.isoformat()
        if not _tc._is_open_trade_day(today.replace("-", "")):
            self.skipTest("非交易日：live 样本无法落库（三道闸设计行为）")
        past = None
        for i in range(1, 15):
            d = (today_cn - _td(days=i)).isoformat()
            if _tc._is_open_trade_day(d.replace("-", "")):
                past = d
                break
        self.assertIsNotNone(past, "近15天内找不到历史交易日")
        replace_today_picks(13, today, [], lambda p: (), conn)
        replace_today_picks(13, past, [], lambda p: (), conn)
        kinds = dict(conn.execute("SELECT pick_date, sample_kind FROM scan_batches").fetchall())
        self.assertEqual(kinds[today], "live")
        self.assertEqual(kinds[past], "rebuilt")
        desc = conn.execute("SELECT strategy_desc FROM scan_batches WHERE pick_date=?", (today,)).fetchone()[0]
        self.assertEqual(desc, "v1参数")  # desc 全文快照，不随后续 ensure 改写丢失


class DrawdownStatTest(unittest.TestCase):
    """块1c（2026-09-08）：期间平均最大回撤=逐日累计最低点，读时计算。"""

    def test_avg_max_drawdown_from_cumulative_returns(self):
        import json as _json
        import sqlite3
        from screener_api import _compute_stats

        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.execute(
            """CREATE TABLE screener_picks (
                id INTEGER PRIMARY KEY, note TEXT DEFAULT '',
                day_returns TEXT DEFAULT '', day_excess TEXT DEFAULT '',
                settled INTEGER DEFAULT 0, unbuyable INTEGER DEFAULT 0,
                max_return_pct REAL, end_return_pct REAL, next_day_return_pct REAL,
                max_excess_pct REAL, end_excess_pct REAL, next_day_excess_pct REAL)"""
        )
        conn.execute(
            "CREATE TABLE screeners (id INTEGER PRIMARY KEY, name TEXT,"
            " hold_days INTEGER, target_pct REAL, benchmark TEXT)")
        # 峰-谷回撤口径（eval_engine.max_drawdown_from_returns）：
        # [5,-3,2]：峰1.05→谷0.97 = -7.62%；[1,2,3]：单调上行 = 0（先跌后涨才计回撤）
        conn.execute(
            "INSERT INTO screener_picks (note, day_returns, day_excess, settled, end_return_pct, max_return_pct) "
            "VALUES ('a', ?, ?, 1, 2.0, 5.0)",
            (_json.dumps([5.0, -3.0, 2.0]), _json.dumps([5.0, -3.0, 2.0])))
        conn.execute(
            "INSERT INTO screener_picks (note, day_returns, day_excess, settled, end_return_pct, max_return_pct) "
            "VALUES ('b', ?, ?, 1, 3.0, 3.0)",
            (_json.dumps([1.0, 2.0, 3.0]), _json.dumps([1.0, 2.0, 3.0])))
        conn.execute("INSERT INTO screeners VALUES (13, 'x', 3, 10.0, '000300.SH')")
        screener = conn.execute("SELECT * FROM screeners WHERE id=13").fetchone()
        rows = conn.execute("SELECT * FROM screener_picks").fetchall()
        stats = _compute_stats(screener, rows, "all")
        self.assertEqual(stats["avg_max_drawdown"], -3.81)  # (-7.62 + 0) / 2
