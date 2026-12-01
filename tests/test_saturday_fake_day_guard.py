"""2026-09-12 周六假行事故三道闸的回归测试。

tushare index_daily 在非交易日（周六）持续吐脏行 20260912，resolve_trade_date
无条件信 max() 把「最新交易日」翻成非交易日，盘后链用周五数据记了周六的账
（判词 65 行 / 池档案 79 行 / 出票 10 只 / 雷达 19+1 / tgb 5 / thesis 5）。
三道闸：①resolve_trade_date 交易日历交叉校验钳脏行 ②pick_date 落库闸
（交易日历开市日才可写）③大盘概览快照降级必须同日。
"""
import json
import sqlite3
import sys
from contextlib import closing
from unittest.mock import Mock

import pandas as pd
import pytest

sys.path.insert(0, ".")
sys.path.insert(0, "backend")

import tushare_client as tc  # noqa: E402


# ---------------- ① resolve_trade_date 脏行钳制 ----------------

def _index_daily_returning(dates: list[str]):
    return Mock(return_value=pd.DataFrame({"trade_date": dates}))


def test_dirty_non_trade_row_clipped(monkeypatch):
    """指数吐出非交易日脏行（9/12 周六）→ 钳回日历最新开市日 9/11。"""
    monkeypatch.setattr(tc.pro, "index_daily", _index_daily_returning(
        ["20260910", "20260911", "20260912"]))
    monkeypatch.setattr(tc, "resolve_calendar_trade_date", lambda *_: "20260911")
    assert tc.resolve_trade_date("20260912", force=True) == "20260911"


def test_all_dirty_rows_fall_back_to_calendar(monkeypatch):
    """返回行全部超过日历最新开市日（极端全脏）→ 回落日历日，绝不返回脏日。"""
    monkeypatch.setattr(tc.pro, "index_daily", _index_daily_returning(
        ["20260912", "20260913"]))
    monkeypatch.setattr(tc, "resolve_calendar_trade_date", lambda *_: "20260911")
    assert tc.resolve_trade_date("20260913", force=True) == "20260911"


def test_calendar_failure_keeps_legacy_behavior(monkeypatch):
    """交易日历查询失败 → 不钳（保持旧口径），避免日历故障误杀正常发布日。"""

    def _raise(*_):
        raise ValueError("trade_cal down")

    monkeypatch.setattr(tc.pro, "index_daily", _index_daily_returning(
        ["20260911", "20260912"]))
    monkeypatch.setattr(tc, "resolve_calendar_trade_date", _raise)
    assert tc.resolve_trade_date("20260912", force=True) == "20260912"


def test_clean_max_untouched(monkeypatch):
    """正常发布日（actual==日历最新开市日）不受校验影响。"""
    monkeypatch.setattr(tc.pro, "index_daily", _index_daily_returning(
        ["20260910", "20260911", "20260914"]))
    monkeypatch.setattr(tc, "resolve_calendar_trade_date", lambda *_: "20260914")
    assert tc.resolve_trade_date("20260914", force=True) == "20260914"


# ---------------- ② pick_date 落库闸 ----------------

def test_ensure_writable_pick_date_rejects_non_open_day(monkeypatch):
    import screener_base as base

    monkeypatch.setattr(tc, "_is_open_trade_day", Mock(return_value=False))
    with pytest.raises(base.ScanDataUnavailable):
        base.ensure_writable_pick_date("2026-09-12")


def test_ensure_writable_pick_date_allows_open_day(monkeypatch):
    import screener_base as base

    monkeypatch.setattr(tc, "_is_open_trade_day", Mock(return_value=True))
    base.ensure_writable_pick_date("2026-09-14")  # 不抛即过


def test_ensure_writable_pick_date_rejects_malformed():
    import screener_base as base

    with pytest.raises(base.ScanDataUnavailable):
        base.ensure_writable_pick_date("20260912x")


def test_replace_today_picks_preserves_rows_on_non_open_day(monkeypatch, tmp_path):
    """非交易日重写当日票 → 闸先抛，DELETE 不得执行（存量票保留）。"""
    import screener_base as base

    path = tmp_path / "picks.db"

    def connect():
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        return conn

    with closing(connect()) as conn:
        conn.executescript(
            "CREATE TABLE screeners(id INTEGER, description TEXT);"
            "INSERT INTO screeners VALUES(18,'test');"
            "CREATE TABLE scan_batches(screener_id INTEGER, pick_date TEXT,"
            " strategy_desc TEXT, sample_kind TEXT, scanned_at TEXT);"
            "CREATE TABLE screener_picks(screener_id INTEGER, pick_date TEXT,"
            " symbol TEXT, name TEXT, entry_close REAL, entry_trade_date TEXT,"
            " note TEXT, sector TEXT, risk_level TEXT, PRIMARY KEY(screener_id,pick_date,symbol));"
            "INSERT INTO screener_picks VALUES(18,'2026-09-11','600876','凯盛新能',"
            "9.24,'2026-09-11','存量票','','');"
        )
    monkeypatch.setattr(tc, "_is_open_trade_day", Mock(return_value=False))
    with pytest.raises(base.ScanDataUnavailable):
        base.replace_today_picks(18, "2026-09-12", [], lambda p: (), connect())
    with closing(connect()) as conn:
        assert conn.execute(
            "SELECT pick_date FROM screener_picks").fetchone()[0] == "2026-09-11"


def test_replace_today_picks_writes_on_open_day(monkeypatch, tmp_path):
    """开市日照常写入（先行窗 15:50-16:10 合法扫今天的语义不受影响）。"""
    import screener_base as base

    path = tmp_path / "picks.db"

    def connect():
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        return conn

    with closing(connect()) as conn:
        conn.executescript(
            "CREATE TABLE screeners(id INTEGER, description TEXT);"
            "INSERT INTO screeners VALUES(18,'test');"
            "CREATE TABLE scan_batches(screener_id INTEGER, pick_date TEXT,"
            " strategy_desc TEXT, sample_kind TEXT, scanned_at TEXT);"
            "CREATE TABLE screener_picks(screener_id INTEGER, pick_date TEXT,"
            " symbol TEXT, name TEXT, entry_close REAL, entry_trade_date TEXT,"
            " note TEXT, sector TEXT, risk_level TEXT, day_returns TEXT,"
            " day_excess TEXT, settled INTEGER, updated_at TEXT,"
            " PRIMARY KEY(screener_id,pick_date,symbol));"
        )
    monkeypatch.setattr(tc, "_is_open_trade_day", Mock(return_value=True))
    base.replace_today_picks(
        18, "2026-09-14", [{"symbol": "600876"}],
        lambda p: ("600876", "凯盛新能", 9.5, "2026-09-14", "n", "s", "r"),
        connect(),
    )
    with closing(connect()) as conn:
        assert conn.execute(
            "SELECT symbol FROM screener_picks WHERE pick_date='2026-09-14'"
        ).fetchone()[0] == "600876"


# ---------------- ③ 概览快照降级同日校验 ----------------

def _write_snapshot(tmp_path, trade_date: str):
    path = tmp_path / "market_snapshot.json"
    path.write_text(json.dumps({
        "trade_date": trade_date, "limit_up": 40, "limit_down": 5,
    }), encoding="utf-8")
    return path


def test_stale_snapshot_rejected_for_newer_date(monkeypatch, tmp_path):
    """旧快照（9/11）冒充新请求日（9/12）→ 拒，不再产出旧数据记新账。"""
    monkeypatch.setattr(tc, "_market_snapshot_path", _write_snapshot(tmp_path, "2026-09-11"))
    assert tc._load_market_snapshot("2026-09-12") is None


def test_same_date_snapshot_passes(monkeypatch, tmp_path):
    monkeypatch.setattr(tc, "_market_snapshot_path", _write_snapshot(tmp_path, "2026-09-11"))
    assert (tc._load_market_snapshot("2026-09-11") or {}).get("limit_up") == 40


def test_no_date_still_returns_latest(monkeypatch, tmp_path):
    """不指定日（最新概览语义）→ 行为不变，返回快照。"""
    monkeypatch.setattr(tc, "_market_snapshot_path", _write_snapshot(tmp_path, "2026-09-11"))
    assert tc._load_market_snapshot(None) is not None
