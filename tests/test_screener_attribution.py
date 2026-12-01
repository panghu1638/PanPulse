"""信号归因测试：跨选股器对比 + 行业/风险池归因端点。"""
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import screener_api  # noqa: E402
from screener_api import _group_attribution  # noqa: E402


def _full_db(path):
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE screeners (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            description TEXT DEFAULT '',
            hold_days INTEGER NOT NULL DEFAULT 5,
            target_pct REAL NOT NULL DEFAULT 5.0,
            benchmark TEXT DEFAULT '000300.SH',
            color TEXT DEFAULT '',
            sort_order INTEGER DEFAULT 0,
            archived INTEGER DEFAULT 0,
            created_at TEXT DEFAULT (datetime('now','localtime')),
            updated_at TEXT DEFAULT (datetime('now','localtime'))
        );
        CREATE TABLE screener_picks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            screener_id INTEGER NOT NULL,
            pick_date TEXT NOT NULL,
            symbol TEXT NOT NULL,
            name TEXT DEFAULT '',
            entry_close REAL,
            entry_trade_date TEXT DEFAULT '',
            note TEXT DEFAULT '',
            sector TEXT DEFAULT '',
            risk_level TEXT DEFAULT '',
            day_returns TEXT DEFAULT '',
            max_return_pct REAL,
            end_return_pct REAL,
            next_day_return_pct REAL,
            day_excess TEXT DEFAULT '',
            max_excess_pct REAL,
            end_excess_pct REAL,
            next_day_excess_pct REAL,
            settled INTEGER DEFAULT 0,
            evaluated_at TEXT DEFAULT '',
            created_at TEXT DEFAULT (datetime('now','localtime')),
            updated_at TEXT DEFAULT (datetime('now','localtime')),
            UNIQUE(screener_id, pick_date, symbol)
        );
        """
    )
    return conn


def _conn_factory(path):
    def connect():
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        return conn

    return connect


# ---------------- _group_attribution 纯函数 ----------------

def test_group_attribution_only_settled_and_min_sample():
    rows = [
        {"sector": "软件服务", "risk_level": "eligible", "settled": 1, "end_excess_pct": 5.0, "end_return_pct": 6.0},
        {"sector": "软件服务", "risk_level": "eligible", "settled": 1, "end_excess_pct": -1.0, "end_return_pct": 0.5},
        {"sector": "银行", "risk_level": "overheated", "settled": 1, "end_excess_pct": 3.0, "end_return_pct": 2.0},
        {"sector": "未结算", "risk_level": "eligible", "settled": 0, "end_excess_pct": 10.0, "end_return_pct": 10.0},
        {"sector": "", "risk_level": "overheated", "settled": 1, "end_excess_pct": 4.0, "end_return_pct": 5.0},
    ]
    out = _group_attribution(rows, "sector")
    assert [g["key"] for g in out] == ["软件服务"]       # 银行样本<2、未结算、空行业 都丢弃
    assert out[0]["count"] == 2
    assert out[0]["avg_end_excess"] == 2.0                # (5 + -1) / 2
    assert out[0]["win_rate_excess"] == 50.0

    risk_out = _group_attribution(rows, "risk_level")
    assert [g["key"] for g in risk_out] == ["eligible", "overheated"]  # 两池各有 2 条已结算


# ---------------- 跨选股器归因 ----------------

def test_screeners_attribution_compares_across_screeners(tmp_path, monkeypatch):
    db_path = tmp_path / "attr.db"
    conn = _full_db(db_path)
    with conn:
        conn.execute("INSERT INTO screeners (name, hold_days, target_pct) VALUES ('底部反转', 3, 8.0)")
        conn.execute("INSERT INTO screeners (name, hold_days, target_pct) VALUES ('万手大单', 3, 8.0)")
        conn.execute(
            "INSERT INTO screeners (name, hold_days, target_pct, archived) VALUES ('已归档', 3, 8.0, 1)"
        )
    conn.close()

    monkeypatch.setattr(screener_api, "get_conn", _conn_factory(db_path))
    monkeypatch.setattr(screener_api, "_benchmark_by_date", lambda *a, **k: {})
    monkeypatch.setattr(screener_api, "_ensure_in_progress_evaluated", lambda *a: None)
    monkeypatch.setattr(screener_api, "_compute_stats", lambda screener, rows, window: {
        "benchmark_name": "沪深300", "total_picks": 5, "settled_picks": 3,
        "avg_end_excess": 2.1, "win_end_excess": 60.0, "avg_max_excess": 4.0,
        "win_max_excess": 70.0, "avg_end_return": 3.5, "win_end": 55.0,
        "hit_end": 40.0, "hit_end_excess": 35.0,
    })

    result = screener_api.screeners_attribution(window="all")
    assert [s["name"] for s in result] == ["底部反转", "万手大单"]  # 归档不返回
    assert result[0]["settled_picks"] == 3
    assert result[0]["avg_end_excess"] == 2.1
    assert result[0]["hit_end"] == 40.0


# ---------------- 单选股器归因 ----------------

def test_screener_attribution_detail_groups_sector_and_risk(tmp_path, monkeypatch):
    db_path = tmp_path / "attr.db"
    conn = _full_db(db_path)
    with conn:
        conn.execute("INSERT INTO screeners (name) VALUES ('底部反转')")
        sid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        conn.executemany(
            """INSERT INTO screener_picks
               (screener_id, pick_date, symbol, name, sector, risk_level, settled, end_excess_pct, end_return_pct)
               VALUES (?, '2026-07-20', ?, ?, ?, ?, ?, ?, ?)""",
            [
                (sid, "600001", "A", "软件服务", "eligible", 1, 5.0, 6.0),
                (sid, "600002", "B", "软件服务", "eligible", 1, -1.0, 0.5),
                (sid, "600003", "C", "银行", "overheated", 1, 3.0, 2.0),
                (sid, "600004", "D", "软件服务", "eligible", 0, 10.0, 10.0),  # 未结算
            ],
        )
    conn.close()

    monkeypatch.setattr(screener_api, "get_conn", _conn_factory(db_path))
    monkeypatch.setattr(screener_api, "_benchmark_by_date", lambda *a, **k: {})
    monkeypatch.setattr(screener_api, "_ensure_in_progress_evaluated", lambda *a: None)

    result = screener_api.screener_attribution_detail(sid, window="all")
    # 行业: 软件服务 2 条已结算保留; 银行只有1条 <2 丢弃
    assert [g["key"] for g in result["sector"]] == ["软件服务"]
    assert result["sector"][0]["count"] == 2
    # 风险池: eligible 2 条已结算保留; overheated 只有 1 条 <2 丢弃
    assert [g["key"] for g in result["risk"]] == ["eligible"]


def test_screener_attribution_detail_404(tmp_path, monkeypatch):
    db_path = tmp_path / "attr.db"
    _full_db(db_path).close()
    monkeypatch.setattr(screener_api, "get_conn", _conn_factory(db_path))
    from fastapi import HTTPException

    try:
        screener_api.screener_attribution_detail(999, window="all")
    except HTTPException as exc:
        assert exc.status_code == 404
    else:
        raise AssertionError("选股器不存在时应 404")
