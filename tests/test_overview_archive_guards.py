"""P1-1 历史档案污染防线测试（2026-09-18）。

东财池对超回看窗的历史日返回 tc=0 且不抛错，历史日概览重算曾把 48 个
历史日的涨停数/评分/四档闸洗成 0 并覆盖 market_phase_history /
radar_signals。锁定三件事：
  1. 选源：历史日双零 → 日档真值（无日档走估算）；当日双零可信；
  2. 写闸：快照/脉搏/判词/相位四条漏斗仅最新可写交易日放行；
  3. 日历失败时写闸宁可不放行（漏写自愈，历史重写单向更危险）。
"""
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import market_verdict  # noqa: E402
import tushare_client as tc  # noqa: E402


# ---------------- 选源守卫 ----------------

def _patch_sources(monkeypatch, *, pool=(50, 2), latest="20260917", archive=None, estimate=(33, 1)):
    monkeypatch.setattr(tc, "_get_eastmoney_limit_count", lambda td, d: pool[0] if d == "up" else pool[1])
    monkeypatch.setattr(tc, "resolve_live_trade_date", lambda *a, **k: latest)
    monkeypatch.setattr(tc, "_archived_limit_up_count", lambda td: archive)
    monkeypatch.setattr(tc, "_estimated_limit_counts", lambda daily: estimate)


def test_historical_empty_pool_falls_back_to_archive(monkeypatch):
    """历史日东财双零（超回看窗）→ 涨停取日档真值、跌停走估算、源标签诚实。"""
    _patch_sources(monkeypatch, pool=(0, 0), latest="20260917", archive=56)
    up, down, source = tc._resolve_limit_counts("20260826", daily=object())
    assert (up, down, source) == (56, 1, "tushare_archive")


def test_historical_empty_pool_without_archive_falls_to_estimate(monkeypatch):
    """无日档的历史日（日档仅覆盖 7/01 起）→ 行情估算兜底。"""
    _patch_sources(monkeypatch, pool=(0, 0), latest="20260917", archive=None)
    up, down, source = tc._resolve_limit_counts("20260529", daily=object())
    assert (up, down, source) == (33, 1, "board_estimate")


def test_today_empty_pool_is_trusted(monkeypatch):
    """当日盘前 tc=0 属正常态：不触发守卫，照常采用东财口径。"""
    _patch_sources(monkeypatch, pool=(0, 0), latest="20260917", archive=56)
    up, down, source = tc._resolve_limit_counts("20260917", daily=object())
    assert (up, down, source) == (0, 0, "eastmoney_pool")


def test_normal_pool_unchanged(monkeypatch):
    _patch_sources(monkeypatch, pool=(50, 2), latest="20260917")
    assert tc._resolve_limit_counts("20260916", daily=object()) == (50, 2, "eastmoney_pool")


def test_archived_limit_up_count_reads_daily_rows(monkeypatch, tmp_path):
    """日档按日行数取真值；无记录返回 None（≠当日零涨停）。"""
    db_file = tmp_path / "archived.db"

    def fake_conn():
        conn = sqlite3.connect(db_file)
        conn.row_factory = sqlite3.Row
        return conn

    monkeypatch.setattr(tc, "db_get_conn", fake_conn)
    conn = fake_conn()
    conn.execute("CREATE TABLE market_limit_tushare (trade_date TEXT, ts_code TEXT)")
    conn.executemany(
        "INSERT INTO market_limit_tushare VALUES (?, ?)",
        [("20260826", f"00000{i}.SZ") for i in range(3)],
    )
    conn.commit()
    conn.close()
    assert tc._archived_limit_up_count("20260826") == 3
    assert tc._archived_limit_up_count("20260827") is None


# ---------------- 写闸 ----------------

def test_overview_may_persist_gates_history(monkeypatch):
    monkeypatch.setattr(tc, "resolve_live_trade_date", lambda *a, **k: "20260917")
    assert tc._overview_may_persist("20260917") is True
    assert tc._overview_may_persist("20260826") is False


def test_overview_may_persist_calendar_failure_blocks(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("calendar down")

    monkeypatch.setattr(tc, "resolve_live_trade_date", boom)
    assert tc._overview_may_persist("20260917") is False


def test_persist_live_verdict_skips_historical_writes(monkeypatch):
    """历史日概览：判词照常计算返回，但不落库（gate 拦截 _persist_verdict）。"""
    calls = []
    monkeypatch.setattr(
        market_verdict, "_metrics_from_overview",
        lambda overview: {"trade_date": overview["trade_date"]},
    )
    monkeypatch.setattr(market_verdict, "_read_previous_verdict_row", lambda d: None)
    monkeypatch.setattr(market_verdict, "compose_verdict", lambda m, prev, regime: {"trade_date": m["trade_date"]})
    monkeypatch.setattr(market_verdict, "_persist_verdict", lambda verdict, m, source: calls.append(source))
    monkeypatch.setattr(tc, "resolve_live_trade_date", lambda *a, **k: "20260917")

    verdict = market_verdict.persist_live_verdict({"trade_date": "2026-08-26"})
    assert verdict is not None and verdict["trade_date"] == "2026-08-26"
    assert calls == []  # 历史日不写

    market_verdict.persist_live_verdict({"trade_date": "2026-09-17"})
    assert calls == ["live"]  # 当日照写


def test_save_market_phase_state_gates_history(monkeypatch, tmp_path):
    opened = []

    def refuse_conn():
        opened.append(1)
        raise AssertionError("historical phase write must not open db")

    monkeypatch.setattr(tc, "db_get_conn", refuse_conn)
    monkeypatch.setattr(tc, "resolve_live_trade_date", lambda *a, **k: "20260917")
    tc._save_market_phase_state("2026-08-26", {"phase": "混沌期"})
    assert opened == []
