"""盘中盯单删票 ↔ 个股复盘池/持仓清仓同步回归测试（2026-12-08）。"""
from __future__ import annotations

import os
import sqlite3
import sys
from contextlib import closing

from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import db
import reviews_api
import watchlist_api
import watchlist_monitor as wm


def _init_db(db_path) -> None:
    with closing(sqlite3.connect(db_path)) as conn:
        wm._ensure_table(conn)
        conn.execute(
            """CREATE TABLE review_pool (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                review_date TEXT NOT NULL,
                symbol TEXT NOT NULL,
                name TEXT DEFAULT '',
                priority TEXT DEFAULT 'normal',
                status TEXT DEFAULT 'pending',
                sort_order INTEGER DEFAULT 0,
                stop_order_confirmed INTEGER DEFAULT 0,
                created_at TEXT DEFAULT (datetime('now','localtime')),
                updated_at TEXT DEFAULT (datetime('now','localtime')),
                UNIQUE(review_date, symbol)
            )"""
        )
        conn.execute(
            """CREATE TABLE reviews (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                symbol TEXT NOT NULL,
                name TEXT DEFAULT '',
                review_date TEXT NOT NULL,
                position_status TEXT DEFAULT 'watch',
                next_action TEXT DEFAULT 'observe',
                holding_cost REAL,
                current_position REAL,
                holding_shares REAL,
                entry_date TEXT DEFAULT '',
                initial_stop_price REAL,
                stop_price REAL,
                sector_name TEXT DEFAULT '',
                setup_type TEXT DEFAULT '',
                thesis TEXT DEFAULT '',
                exit_date TEXT DEFAULT '',
                exit_reason TEXT DEFAULT '',
                updated_at TEXT DEFAULT (datetime('now','localtime')),
                UNIQUE(symbol, review_date)
            )"""
        )
        conn.commit()


def _wire(monkeypatch, tmp_path):
    db_path = tmp_path / "sync.db"
    _init_db(db_path)
    monkeypatch.setattr(db, "DB_PATH", str(db_path))
    monkeypatch.setattr(wm, "get_conn", lambda: db.get_conn())
    monkeypatch.setattr(wm, "_pool_trade_date", lambda: "2026-12-08")
    return db_path


def test_remove_watchlist_with_sync_cleans_pending_and_in_progress_variants(monkeypatch, tmp_path):
    """非持仓观察票删盯单 → 同步清理当日复盘池 pending/in_progress（兼容带后缀代码），保留 done。"""
    db_path = _wire(monkeypatch, tmp_path)
    with closing(sqlite3.connect(db_path)) as conn:
        conn.executemany(
            "INSERT INTO watchlist_stocks (code, name, industry, added_at) VALUES (?,?,?,?)",
            [
                ("000001", "平安银行", "银行", "2026-12-08 09:30"),
                ("600519", "贵州茅台", "白酒", "2026-12-08 09:30"),
            ],
        )
        conn.executemany(
            "INSERT INTO review_pool (review_date, symbol, name, priority, status) VALUES (?,?,?,?,?)",
            [
                ("2026-12-08", "000001.SZ", "平安银行", "watch", "in_progress"),
                ("2026-12-08", "600519", "贵州茅台", "watch", "done"),
            ],
        )
        conn.commit()

    res1 = wm.remove_watchlist_with_sync("000001", sync_pool=True)
    assert res1 is not None
    assert res1["removed_from_pool"] == 1
    assert res1["still_holding_in_reviews"] is False

    res2 = wm.remove_watchlist_with_sync("600519", sync_pool=True)
    assert res2 is not None
    assert res2["removed_from_pool"] == 0

    with closing(sqlite3.connect(db_path)) as conn:
        syms = [r[0] for r in conn.execute("SELECT symbol FROM review_pool").fetchall()]
    assert syms == ["600519"]


def test_holding_remove_prompts_and_exit_holding_prevents_resurrection(monkeypatch, tmp_path):
    """持仓票删盯单返回 still_holding_in_reviews=True；确认清仓后合规写 exited 且 _sync_holding_pool 不再回灌。"""
    db_path = _wire(monkeypatch, tmp_path)
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute(
            "INSERT INTO watchlist_stocks (code, name, industry, added_at) VALUES (?,?,?,?)",
            ("002980", "华盛昌", "仪器仪表", "2026-12-08 09:30"),
        )
        conn.execute(
            "INSERT INTO review_pool (review_date, symbol, name, priority, status) VALUES (?,?,?,?,?)",
            ("2026-12-08", "002980", "华盛昌", "holding", "pending"),
        )
        conn.execute(
            """INSERT INTO reviews (symbol, name, review_date, position_status, next_action, holding_cost, stop_price, entry_date)
               VALUES ('002980', '华盛昌', '2026-12-04', 'holding', 'hold', 72.0, 69.0, '2026-12-04')"""
        )
        conn.commit()

    # 普通删自选：不破坏持仓历史，明确回报 still_holding_in_reviews=True
    res = wm.remove_watchlist_with_sync("002980", sync_pool=True, exit_holding=False)
    assert res is not None
    assert res["still_holding_in_reviews"] is True
    assert res["exited_holding"] is False

    # 确认已清仓并移出：通过 API 路由走完整链路
    app = FastAPI()
    app.include_router(watchlist_api.router, prefix="/api/watchlist")
    client = TestClient(app, client=("127.0.0.1", 51000))
    resp = client.post(
        "/api/watchlist/exit-holding/002980",
        json={"reason": "测试已清仓"},
        headers={"Origin": "http://localhost:3000", "X-Stock-Review-Client": "decision-workbench"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["exited_holding"] is True
    assert body["removed_from_pool"] == 1

    # 校验历史 holding 行完好（宪法 §1 不删持仓史），且当日新增 exited 闭环行
    with closing(db.get_conn()) as conn:
        rows = conn.execute(
            "SELECT review_date, position_status, next_action, exit_reason FROM reviews WHERE symbol='002980' ORDER BY review_date"
        ).fetchall()
        assert [(r[0], r[1], r[2]) for r in rows] == [
            ("2026-12-04", "holding", "hold"),
            ("2026-12-08", "exited", "sell"),
        ]
        # 模拟打开个股复盘触发 _sync_holding_pool：不得再次复活进 review_pool
        reviews_api._sync_holding_pool(conn, "2026-12-08")
        pool_rows = conn.execute("SELECT symbol FROM review_pool WHERE review_date='2026-12-08'").fetchall()
        assert pool_rows == []
