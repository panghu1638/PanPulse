"""「历史日 GET 写库」全局闸行为锁定（2026-09-18 二轮审查）。

生产实锤：9/17 判词 67 行被 9/18 09:26 开机预热整批重写、周日浏览重写
9/2-9/3 档案、9/13 周日重启把 9/11 六器批次全部 rebuilt。锁定四件事：
  1. may_persist_trade_date 归一 ISO/compact，历史/日历失败不放行；
  2. 判词档案写闸：backfill 豁免、非最新只算不写、最新日跨日重写封锁；
  3. compute_and_persist 接线：闸关时判词与账本双写都不发生；
  4. reseed 按目标交易日回填（周末重启不再重放上一交易日批次）；
  5. 脉搏回填走选源守卫 + 仅最新日落库；代表 ETF 粘性映射同闸。
"""
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import decision_engine  # noqa: E402
import market_pulse  # noqa: E402
import scan_state_store  # noqa: E402
import tushare_client as tc  # noqa: E402


# ---------------- 全局闸归一 ----------------

def test_may_persist_trade_date_normalizes_and_gates(monkeypatch):
    monkeypatch.setattr(tc, "resolve_live_trade_date", lambda *a, **k: "20260918")
    assert tc.may_persist_trade_date("2026-09-18") is True
    assert tc.may_persist_trade_date("20260918") is True
    assert tc.may_persist_trade_date("2026-09-17") is False

    def boom(*a, **k):
        raise RuntimeError("calendar down")

    monkeypatch.setattr(tc, "resolve_live_trade_date", boom)
    assert tc.may_persist_trade_date("2026-09-18") is False


# ---------------- 判词档案写闸 ----------------

def _gate_db(tmp_path, last_write=None):
    db_file = tmp_path / "decision.db"

    def connect():
        conn = sqlite3.connect(db_file)
        conn.row_factory = sqlite3.Row
        return conn

    conn = connect()
    conn.execute(
        "CREATE TABLE sector_decision_history(trade_date TEXT, updated_at TEXT)"
    )
    if last_write:
        conn.execute(
            "INSERT INTO sector_decision_history VALUES('2026-09-18', ?)",
            (last_write,),
        )
    conn.commit()
    conn.close()
    return connect


def test_decision_gate_backfill_bypasses(monkeypatch, tmp_path):
    monkeypatch.setattr(decision_engine, "db_get_conn", _gate_db(tmp_path))
    assert decision_engine.may_write_decision_archive("2020-01-01", backfill=True) is True


def test_decision_gate_blocks_non_latest(monkeypatch, tmp_path):
    monkeypatch.setattr(tc, "may_persist_trade_date", lambda d: False)
    monkeypatch.setattr(decision_engine, "db_get_conn", _gate_db(tmp_path))
    assert decision_engine.may_write_decision_archive("2026-09-17") is False


def test_decision_gate_allows_latest_missing_archive(monkeypatch, tmp_path):
    """最新交易日且尚无档案：当晚调度/深夜补跑照常写入。"""
    monkeypatch.setattr(tc, "may_persist_trade_date", lambda d: True)
    monkeypatch.setattr(decision_engine, "db_get_conn", _gate_db(tmp_path, last_write=None))
    assert decision_engine.may_write_decision_archive("2026-09-18") is True


def test_decision_gate_blocks_cross_day_rewrite(monkeypatch, tmp_path):
    """盘前(<09:25)解析仍指上一交易日：昨夜写好的档案今晨不得重写。"""
    monkeypatch.setattr(tc, "may_persist_trade_date", lambda d: True)
    monkeypatch.setattr(
        decision_engine, "db_get_conn",
        _gate_db(tmp_path, last_write="2026-09-17 17:40:00"),
    )
    assert decision_engine.may_write_decision_archive("2026-09-18") is False


def test_decision_gate_allows_same_day_rewrite(monkeypatch, tmp_path):
    """当晚重试/手动刷新：当日写入的档案当日可重写。"""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    monkeypatch.setattr(tc, "may_persist_trade_date", lambda d: True)
    now_text = datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d %H:%M:%S")
    monkeypatch.setattr(
        decision_engine, "db_get_conn", _gate_db(tmp_path, last_write=now_text),
    )
    assert decision_engine.may_write_decision_archive("2026-09-18") is True


def test_compute_and_persist_skips_writes_when_gated(monkeypatch):
    """闸关（历史日/跨日）时判词档案与账本双写都不发生，计算照常返回。"""
    import market_verdict

    states = [{"sector": "PCB", "decision_state": "mainline"}]
    persisted, recorded = [], []
    monkeypatch.setattr(market_verdict, "get_market_verdict", lambda d: {})
    monkeypatch.setattr(decision_engine, "_gather_inputs", lambda d, b: (None, None, None, None))
    monkeypatch.setattr(
        decision_engine, "build_decision_states",
        lambda *a, **k: states,
    )
    monkeypatch.setattr(decision_engine, "enrich_states", lambda d, s: s)
    monkeypatch.setattr(decision_engine, "_is_intraday_now", lambda d: False)
    monkeypatch.setattr(
        decision_engine, "persist_decision_states",
        lambda d, s, source="live": persisted.append((d, source)),
    )
    monkeypatch.setattr(
        decision_engine, "record_verdict_signals",
        lambda d, s: recorded.append(d),
    )

    monkeypatch.setattr(decision_engine, "may_write_decision_archive", lambda d, backfill=False: False)
    result = decision_engine.compute_and_persist("2026-09-17")
    assert result == states and persisted == [] and recorded == []

    monkeypatch.setattr(decision_engine, "may_write_decision_archive", lambda d, backfill=False: True)
    decision_engine.compute_and_persist("2026-09-17")
    assert persisted == [("2026-09-17", "live")] and recorded == ["2026-09-17"]


# ---------------- reseed 按目标交易日 ----------------

def _snapshot(today, runs):
    return {"today": today, "last_runs": runs, "updated_at": "x"}


def test_reseed_restores_weekend_snapshot_for_target_date(monkeypatch):
    """周日重启：快照记账日=上周五=现在会扫的目标日 → 账有效，不重放。"""
    monkeypatch.setattr(scan_state_store, "load_chain_state", lambda chain: _snapshot(
        "2026-09-11", {"board_anomaly": "2026-09-11", "v_rebound": "2026-09-11"},
    ))
    seeded = scan_state_store.reseed_runs_from_snapshot(
        "signal_chain", "2026-09-13", scan_target_iso="2026-09-11",
    )
    assert seeded == {"board_anomaly": "2026-09-11", "v_rebound": "2026-09-11"}


def test_reseed_restores_premorning_snapshot_for_target_date(monkeypatch):
    """交易日盘前重启（日线未发布，resolve 指昨日）：昨夜账有效。"""
    monkeypatch.setattr(scan_state_store, "load_chain_state", lambda chain: _snapshot(
        "2026-09-17", {"offense": "2026-09-17"},
    ))
    seeded = scan_state_store.reseed_runs_from_snapshot(
        "decision_chain", "2026-09-18", scan_target_iso="2026-09-17",
    )
    assert seeded == {"offense": "2026-09-17"}


def test_reseed_rejects_stale_snapshot(monkeypatch):
    """快照记账日既非今天也非目标日（旧账）：不回填。"""
    monkeypatch.setattr(scan_state_store, "load_chain_state", lambda chain: _snapshot(
        "2026-09-11", {"board_anomaly": "2026-09-11"},
    ))
    assert scan_state_store.reseed_runs_from_snapshot(
        "signal_chain", "2026-09-16", scan_target_iso="2026-09-16",
    ) == {}


def test_reseed_filters_only_target_entries(monkeypatch):
    """只回填值恰为目标日的记账，更早记账不混入。"""
    monkeypatch.setattr(scan_state_store, "load_chain_state", lambda chain: _snapshot(
        "2026-09-11", {"a": "2026-09-11", "b": "2026-09-10"},
    ))
    seeded = scan_state_store.reseed_runs_from_snapshot(
        "signal_chain", "2026-09-13", scan_target_iso="2026-09-11",
    )
    assert seeded == {"a": "2026-09-11"}


# ---------------- 脉搏回填 ----------------

def _patch_pulse_sources(monkeypatch, *, resolved=(7, 2, "tushare_archive")):
    daily = pd.DataFrame({
        "pct_chg": [1.0, -2.0, 0.0, 3.0],
        "amount": [1000.0, 2000.0, 3000.0, 4000.0],
    })
    monkeypatch.setattr(tc, "_get_stock_daily_frame", lambda td: daily)
    monkeypatch.setattr(tc, "_resolve_limit_counts", lambda td, d: resolved)
    monkeypatch.setattr(tc, "_build_market_breadth_metrics", lambda u, f, d, p: {})
    monkeypatch.setattr(tc, "_calculate_operation_score", lambda **k: (50, "ok"))
    monkeypatch.setattr(tc, "_build_tomorrow_plan", lambda data: {})
    monkeypatch.setattr(market_pulse, "_read_recorded_phase", lambda iso: "")


def test_pulse_backfill_uses_resolve_limit_counts(monkeypatch):
    """回填行涨跌停一律来自选源守卫（历史空池不再直采东财双零）。"""
    calls = {}

    def spy(td, daily):
        calls["td"] = td
        return 7, 2, "tushare_archive"

    _patch_pulse_sources(monkeypatch)
    monkeypatch.setattr(tc, "_resolve_limit_counts", spy)
    monkeypatch.setattr(tc, "_get_short_term_relay", lambda *a: None)
    row = market_pulse._compute_backfill_row("20260826", None, [])
    assert calls["td"] == "20260826"
    assert row["limit_up"] == 7 and row["limit_down"] == 2


def test_pulse_get_gates_backfill_persist(monkeypatch, tmp_path):
    """GET 触发的缺失日回填：最新交易日落库，历史日只现算不写。"""
    _patch_pulse_sources(monkeypatch)
    monkeypatch.setattr(tc, "_get_short_term_relay", lambda *a: None)
    monkeypatch.setattr(tc, "resolve_trade_date", lambda *a, **k: "20260918")
    monkeypatch.setattr(
        tc, "_get_recent_trade_dates",
        lambda end, days: ["20260826", "20260918"],
    )
    monkeypatch.setattr(tc, "_format_date", lambda td: f"{td[:4]}-{td[4:6]}-{td[6:8]}")
    monkeypatch.setattr(market_pulse, "_read_rows", lambda isos: {})
    upserts = []
    monkeypatch.setattr(market_pulse, "_upsert_row", lambda row: upserts.append(row["trade_date"]))

    monkeypatch.setattr(tc, "may_persist_trade_date", lambda d: d.replace("-", "") == "20260918")
    result = market_pulse.get_market_pulse("2026-09-18", days=5)
    assert upserts == ["2026-09-18"]  # 历史缺失日 8/26 现算不落库
    assert [d["trade_date"] for d in result["days"]] == ["2026-08-26", "2026-09-18"]


# ---------------- 代表 ETF 粘性映射 ----------------

def test_sticky_representatives_gate_history(monkeypatch):
    latest = pd.DataFrame({
        "sector": ["半导体", "半导体"],
        "ts_code": ["512480.SH", "159995.SZ"],
        "amount": [90000.0, 50000.0],
    })
    saved = []
    monkeypatch.setattr(tc, "_load_etf_representatives", lambda: {})
    monkeypatch.setattr(tc, "_save_etf_representatives", lambda chosen: saved.append(chosen))

    monkeypatch.setattr(tc, "may_persist_trade_date", lambda d: False)
    tc._select_sticky_representatives(latest, "20260826")
    assert saved == []  # 历史日浏览不改写粘性映射

    monkeypatch.setattr(tc, "may_persist_trade_date", lambda d: True)
    tc._select_sticky_representatives(latest, "20260918")
    assert saved and "半导体" in saved[0]


# ---------------- 雷达快照不再实时冒充历史日 ----------------

def test_radar_snapshot_passes_latest_as_second_arg(monkeypatch):
    """历史日无存档时的兜底请求带真实 latest，让 market_sources 守卫拦截。"""
    import market_sources

    captured = {}
    monkeypatch.setattr(market_sources, "_read_sector_snapshots", lambda td: [])
    monkeypatch.setattr(
        market_sources, "get_eastmoney_sector_fund_snapshot",
        lambda requested, latest: captured.update(requested=requested, latest=latest)
        or {"status": "unavailable"},
    )
    monkeypatch.setattr(tc, "resolve_live_trade_date", lambda *a, **k: "20260918")
    snapshot, source = tc._load_radar_snapshot("20260901")
    assert captured == {"requested": "20260901", "latest": "20260918"}
    assert snapshot is None and source == "unavailable"
