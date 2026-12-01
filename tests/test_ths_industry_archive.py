# -*- coding: utf-8 -*-
"""ths 行业日档独立归档器契约（2026-11-03 终审拍板：归档与选股器解耦）。

- 归档不读写 screeners/screener_picks，与 archived 状态彻底无关；
- 同表同构幂等（当日 DELETE+INSERT）；
- thsdk 快照无日期参数：只允许归快照归属最新交易日，禁补历史；
- 错峰链 15:50 槽位已由退役选股器换成本归档器（夜跑空跑止血）。
"""
import sqlite3
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

import sector_screener
import signal_screener
import ths_industry_archive as tia

_MEM_URI = "file:ths_archive_test?mode=memory&cache=shared"
_KEEPER = None  # 共享内存库生命周期锁：≥1 连接存活库才在，测试期间不关


def _seed_db():
    global _KEEPER
    _KEEPER = sqlite3.connect(_MEM_URI, uri=True)
    _KEEPER.row_factory = sqlite3.Row
    sector_screener._ensure_snapshots_table(_KEEPER)


def _drop_db():
    global _KEEPER
    if _KEEPER is not None:
        _KEEPER.close()
        _KEEPER = None


def _new_conn():
    conn = sqlite3.connect(_MEM_URI, uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _sector(name: str, code: str = "901001") -> dict:
    return {
        "sector_code": code, "sector_name": name, "limit_ups": 3,
        "down_limits": 0, "up_count": 60, "down_count": 40, "up_ratio": 0.6,
        "total_amount": 1.2e10, "pct_chg": 2.5, "main_net_inflow": 5e8,
        "leading_stock": "600001",
    }


def test_archive_writes_rows_without_touching_screeners():
    _seed_db()
    try:
        with patch.object(tia, "get_conn", _new_conn), \
             patch.object(sector_screener, "_resolve_snapshot_trade_day", return_value="20261102"), \
             patch.object(sector_screener, "_fetch_ths_sector_data",
                          return_value=[_sector("半导体"), _sector("白酒", "901002")]):
            result = tia.archive_ths_industry_daily("20261102")
        assert result == {"date": "2026-11-02", "added": 2, "total": 2}
        assert "screener_id" not in result  # 不写 scan_gate_blocks 的前提
        conn = _new_conn()
        try:
            rows = conn.execute(
                "SELECT sector_name, limit_ups FROM sector_snapshots "
                "WHERE trade_date='2026-11-02' ORDER BY sector_name"
            ).fetchall()
            assert [r["sector_name"] for r in rows] == ["半导体", "白酒"]
            # 假库没有 screeners/screener_picks 表：归档器若碰它们早炸了（隐式断言）
            tables = {r["name"] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            assert "screeners" not in tables and "screener_picks" not in tables
        finally:
            conn.close()
    finally:
        _drop_db()


def test_archive_idempotent_same_day():
    _seed_db()
    try:
        with patch.object(tia, "get_conn", _new_conn), \
             patch.object(sector_screener, "_resolve_snapshot_trade_day", return_value="20261102"), \
             patch.object(sector_screener, "_fetch_ths_sector_data",
                          return_value=[_sector("半导体"), _sector("白酒", "901002")]):
            tia.archive_ths_industry_daily("20261102")
            tia.archive_ths_industry_daily("20261102")
        conn = _new_conn()
        try:
            count = conn.execute(
                "SELECT COUNT(*) AS n FROM sector_snapshots WHERE trade_date='2026-11-02'"
            ).fetchone()["n"]
            assert count == 2  # DELETE+INSERT 幂等，不翻倍
        finally:
            conn.close()
    finally:
        _drop_db()


def test_archive_rejects_backfill_of_older_date():
    with patch.object(sector_screener, "_resolve_snapshot_trade_day", return_value="20261102"):
        try:
            tia.archive_ths_industry_daily("20261101")
        except sector_screener.ScanDataUnavailable as exc:
            assert "不支持补档" in str(exc)
        else:
            raise AssertionError("补历史日期必须被拒绝（防污染 avg5 链）")


def test_archive_defaults_to_snapshot_trade_day():
    _seed_db()
    try:
        with patch.object(tia, "get_conn", _new_conn), \
             patch.object(sector_screener, "_resolve_snapshot_trade_day", return_value="20261102"), \
             patch.object(sector_screener, "_fetch_ths_sector_data", return_value=[_sector("半导体")]):
            result = tia.archive_ths_industry_daily(None)
        assert result["date"] == "2026-11-02"
    finally:
        _drop_db()


def test_scheduler_slot_now_uses_independent_archive():
    """错峰链 15:50 槽位 = 独立归档器（不再是退役选股器的 sync_sector_today）。"""
    schedule = signal_screener._get_scan_schedule()
    by_key = {key: fn for key, _label, fn, _start, _idx in schedule}
    assert "sector" in by_key
    fn = by_key["sector"]
    assert getattr(fn, "__module__", "") == "ths_industry_archive"
    assert fn is tia.archive_ths_industry_daily
    assert fn is not sector_screener.sync_sector_today
