"""Wave 4 基础设施、安全与判词一致性回归测试（2026-12-08）。"""
from __future__ import annotations

import os
import sqlite3
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import date, timedelta
from unittest import mock

import pandas as pd
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import db
import local_security
import main as app_main
import maintenance
import market_gps
import market_main_fund
import market_verdict as mv


def _sample_metrics(**overrides) -> dict:
    m = {
        "trade_date": "2026-12-08",
        "estimated": False,
        "up": 3600,
        "flat": 120,
        "down": 1800,
        "up_ratio": 65.0,
        "down_ratio": 32.0,
        "limit_up": 120,
        "limit_down": 8,
        "previous_limit_up": 85,
        "previous_limit_down": 2,
        "breadth_state": "normal",
        "premium": 1.2,
        "premium_samples": 85,
        "promotion_rate": 16.0,
        "highest_board": 6,
        "multi_board_count": 12,
        "relay_state": "repairing",
        "relay_state_label": "修复观察",
        "limit_down_state": None,
        "limit_down_continuation_rate": None,
        "limit_down_feedback": None,
        "zha_ban_count": 20,
        "zha_ban_rate": 20.0,
        "mainline_count": 0,
        "repair_count": 6,
        "amount_trend": "缩量",
        "amount_percentile": 45.0,
        "amount_reference_days": 20,
        "amount_change_pct": -5.0,
        "limit_up_counts": [65, 85, 70] * 10,
    }
    m.update(overrides)
    return m


def test_broad_oversold_blocked_by_outflow_outside_ice_or_retreat():
    """非冰点/退潮阶段即使 repair_count>=5，遭遇主力大额流出分歧仍拦截假修复。"""
    fund = {"main_net": -260.0, "net_ratio_pct": -1.6}
    with mock.patch.object(mv, "_main_fund_day", return_value=fund), \
         mock.patch.object(mv, "_daily_features_row", return_value=None):
        verdict = mv.compose_verdict(
            _sample_metrics(repair_count=6, limit_up=120, limit_down=8),
            {"emotion_phase": "divergence"},
            {"phase": "修复期"},
        )
    assert verdict["phase"] == "divergence"
    assert verdict["phase_label"] == "资金流出分歧"


def test_main_fund_archive_invalidates_verdict_and_gps_caches(tmp_path, monkeypatch):
    """17:25 主力资金落库后自动清理 market_verdict 与 market_gps 内存缓存。"""
    db_path = tmp_path / "fund_cache.db"
    monkeypatch.setattr(db, "DB_PATH", str(db_path))

    # 预填缓存
    with mv._verdict_cache_lock:
        mv._verdict_cache["2026-12-08"] = (time.monotonic(), {"phase": "repair"})
    with market_gps._gps_cache_lock:
        market_gps._gps_cache["2026-12-08"] = (time.monotonic(), {"status": "ok"})

    rows = market_main_fund.MIN_DAY_ROWS
    frame = pd.DataFrame({
        "buy_elg_amount": [10.0] * rows,
        "sell_elg_amount": [12.0] * rows,
        "buy_lg_amount": [10.0] * rows,
        "sell_lg_amount": [12.0] * rows,
        "buy_md_amount": [5.0] * rows,
        "sell_md_amount": [4.0] * rows,
        "buy_sm_amount": [5.0] * rows,
        "sell_sm_amount": [4.0] * rows,
    })
    with mock.patch.object(market_main_fund, "_fetch_moneyflow", return_value=frame):
        res = market_main_fund.archive_day("20261208")

    assert res == {"trade_date": "20261208", "rows": rows}
    with mv._verdict_cache_lock:
        assert "2026-12-08" not in mv._verdict_cache
    with market_gps._gps_cache_lock:
        assert "2026-12-08" not in market_gps._gps_cache


def test_remote_readonly_guard_blocks_cross_origin_with_spoofed_local_referer():
    """跨站 Origin 配伪造本地 Referer（或反向组合）必须返回 HTTP 403。"""
    app = FastAPI()
    app.middleware("http")(local_security.remote_readonly_guard)

    @app.post("/api/reviews/pool")
    def _dummy_write():
        return {"ok": True}

    client = TestClient(app, client=("127.0.0.1", 50000))

    r1 = client.post(
        "/api/reviews/pool",
        headers={"Origin": "https://evil.example", "Referer": "http://localhost:3000/"},
    )
    assert r1.status_code == 403

    r2 = client.post(
        "/api/reviews/pool",
        headers={"Origin": "http://localhost:3000", "Referer": "https://evil.example/page"},
    )
    assert r2.status_code == 403

    r3 = client.post(
        "/api/reviews/pool",
        headers={"Origin": "http://localhost:3000", "Referer": "http://localhost:3000/"},
    )
    assert r3.status_code == 200


def test_beacon_rate_limited_is_thread_safe():
    """并发写入 _beacon_rate_limited 严格按限额放行，无竞态超放。"""
    ip = "198.51.100.42"
    with app_main._beacon_lock:
        app_main._beacon_hits.pop(ip, None)

    barrier = threading.Barrier(10)

    def worker() -> list[bool]:
        barrier.wait()
        return [app_main._beacon_rate_limited(ip) for _ in range(5)]

    with ThreadPoolExecutor(max_workers=10) as ex:
        results = [flag for batch in ex.map(lambda _: worker(), range(10)) for flag in batch]

    allowed = sum(1 for limited in results if not limited)
    blocked = sum(1 for limited in results if limited)
    assert allowed == app_main._BEACON_RATE_LIMIT
    assert blocked == 50 - app_main._BEACON_RATE_LIMIT

    with app_main._beacon_lock:
        app_main._beacon_hits.pop(ip, None)


def test_retention_cleanup_skips_missing_tables_and_prunes_tgb_intraday(tmp_path, monkeypatch):
    """缺表不崩溃；tgb_intraday_themes 按 30 自然日裁剪旧数据并保留近期数据。"""
    db_path = tmp_path / "maint.db"
    monkeypatch.setattr(maintenance, "DB_PATH", str(db_path))

    old_day = (date.today() - timedelta(days=45)).isoformat()
    recent_day = (date.today() - timedelta(days=5)).isoformat()

    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute(
            "CREATE TABLE tgb_intraday_themes (trade_date TEXT NOT NULL, theme TEXT NOT NULL)"
        )
        conn.executemany(
            "INSERT INTO tgb_intraday_themes (trade_date, theme) VALUES (?, ?)",
            [(old_day, "旧题材A"), (old_day, "旧题材B"), (recent_day, "新题材C")],
        )
        conn.commit()

    deleted = maintenance.run_retention_cleanup()
    assert deleted.get("tgb_intraday_themes") == 2

    with closing(sqlite3.connect(db_path)) as conn:
        remaining = conn.execute("SELECT trade_date, theme FROM tgb_intraday_themes").fetchall()
    assert remaining == [(recent_day, "新题材C")]


def test_db_get_conn_enables_synchronous_normal(tmp_path, monkeypatch):
    """每条连接均应显式启用 PRAGMA synchronous=NORMAL (1)。"""
    db_path = tmp_path / "sync_check.db"
    monkeypatch.setattr(db, "DB_PATH", str(db_path))

    with closing(db.get_conn()) as conn:
        val = conn.execute("PRAGMA synchronous").fetchone()[0]
    assert val == 1
