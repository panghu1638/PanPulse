"""End-to-end regressions for the September all-screener audit."""
import asyncio
import sqlite3
from contextlib import closing
from unittest.mock import Mock

import pandas as pd
import pytest

import board_strongest_screener as strongest
import dxc_screener as dxc
import eval_engine
import first_board_liquid_screener as first
import fund_accumulation_screener as fund
import laggard_rotation_screener as laggard
import left_consolidation_screener as left
import limit_ladder_screener as ladder
import limit_pool_details
import mainline_pullback_screener as pullback
import screener_api
import screener_base as base
import signal_screener
import trend_confirm_screener as trend
import v_rebound_screener as v


DATE = "2026-09-08"
COMPACT = "20260908"
BARS = [
    {"date": "2026-09-07", "open": 100, "high": 102, "low": 99, "close": 100},
    {"date": DATE, "open": 100, "high": 111, "low": 99, "close": 110},
    {"date": "2026-09-09", "open": 110, "high": 113, "low": 109, "close": 112},
]


@pytest.mark.parametrize("missing", [DATE, "2026-09-09", "both"])
def test_missing_benchmark_date_never_uses_a_previous_bar(missing):
    bench = {bar["date"]: {"open": 200, "close": 200} for bar in BARS}
    for date in ([DATE, "2026-09-09"] if missing == "both" else [missing]):
        bench.pop(date)
    result = eval_engine.evaluate_forward(
        BARS, "2026-09-07", 2, bench, baseline="t1_open",
        trade_dates_after=["2026-09-08", "2026-09-09"], elapsed_through="2026-09-09",
    )
    assert result.day_returns == [10.0, 12.0]
    assert result.settled
    assert result.day_excess == []
    assert result.end_exc is None


@pytest.mark.parametrize("backup", [None, {"date": DATE, "close": 110}])
def test_entry_backfill_keeps_the_signal_date(monkeypatch, backup):
    monkeypatch.setattr(screener_api.tc, "get_quote", lambda *_: {"trade_date": "2026-09-07", "close": 100})
    monkeypatch.setattr(screener_api.tc, "fetch_stock_daily_backup_bar", lambda *_: backup)
    evaluate = Mock(return_value=([], None, None, None, [], None, None, None, False, None, False))
    monkeypatch.setattr(screener_api, "_evaluate_pick", evaluate)
    row = {"id": 1, "symbol": "000001", "pick_date": DATE, "entry_trade_date": "", "entry_close": None}
    update = screener_api._compute_pick_update(row, 2, DATE, {})
    expected = DATE if backup else ""
    assert update[11] == expected
    assert evaluate.call_args.args[1] == expected


@pytest.mark.parametrize("one_price,unbuyable", [(90, False), (100, False), (110, True)])
def test_only_upside_one_price_bars_are_unbuyable(monkeypatch, one_price, unbuyable):
    bars = [BARS[0], {"date": DATE, **dict.fromkeys(("open", "high", "low", "close"), one_price)},
            {"date": "2026-09-09", "open": 88, "high": 89, "low": 80, "close": 81}]
    monkeypatch.setattr(screener_api.tc, "get_kline", lambda *a, **k: bars)
    monkeypatch.setattr(eval_engine, "kline_days_needed", lambda *_: 40)
    # 10-05 口径：一字判断/评估均按日历 T+1（09-08）当日bar，不走K线邻位
    monkeypatch.setattr(eval_engine, "market_trade_dates_after",
                        lambda after, count: ["2026-09-08", "2026-09-09"][:count])
    monkeypatch.setattr(eval_engine, "latest_elapsed_trade_date_iso", lambda: "2026-09-09")
    result = screener_api._evaluate_pick("000001", "2026-09-07", 2, {})
    assert result[-1] is unbuyable
    if not unbuyable:
        assert result[2] == round((81 / one_price - 1) * 100, 2)


@pytest.mark.parametrize("returned_date", ["2026-09-07", None])
def test_scheduler_does_not_mark_a_wrong_or_missing_completion_date(monkeypatch, returned_date):
    sync = Mock(return_value={"date": returned_date, "added": 0})
    monkeypatch.setattr(signal_screener, "_get_scan_schedule", lambda: [("test", "test", sync, 0, False)])
    runs = asyncio.run(signal_screener._run_due_scans(1100, COMPACT, DATE, {}, True))
    assert runs == {}
    sync.return_value = {"date": DATE, "added": 0}
    runs = asyncio.run(signal_screener._run_due_scans(1100, COMPACT, DATE, runs, True))
    assert runs == {"test": DATE}
    assert sync.call_count == 2


def test_dxc_explicit_date_does_not_depend_on_index_publication(monkeypatch, tmp_path):
    path = tmp_path / "dxc_explicit.db"
    def connect():
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        return conn
    monkeypatch.setattr(dxc, "get_conn", connect)
    monkeypatch.setattr(dxc.tc, "resolve_trade_date", lambda *a, **k: "20260907")
    fetch = Mock(return_value=([], 10.0, 2.0))
    monkeypatch.setattr(dxc, "fetch_market_rows", fetch)
    monkeypatch.setattr(dxc, "ensure_bond_yield", lambda *_: (None, None, True))
    monkeypatch.setattr(dxc, "_enrich_with_dividends", lambda rows, **kw: (rows, 0))
    monkeypatch.setattr(dxc, "_first_trade_date_on_or_after", lambda d: d.isoformat())
    monkeypatch.setattr(dxc, "_store_metrics", Mock())
    monkeypatch.setattr(dxc, "_fetch_history", Mock(side_effect=RuntimeError("history unavailable")))
    result = dxc.sync_dxc(COMPACT)
    assert result["date"] == DATE
    fetch.assert_called_once_with(COMPACT)
    assert result["total"] == 0


def test_v_rebound_explicit_date_does_not_depend_on_index_publication(monkeypatch):
    monkeypatch.setattr(v.tc, "resolve_trade_date", lambda *a, **k: "20260907")
    monkeypatch.setattr(v, "_ensure_screener", lambda: 23)
    # #23 已于 2026-11-03 退役；本用例锁扫描链路，隔离生产库 archived 状态
    monkeypatch.setattr(v, "is_screener_retired", lambda _sid: False)
    scan = Mock(side_effect=base.ScanDataUnavailable("not ready"))
    monkeypatch.setattr(v, "scan_v_rebound", scan)
    with pytest.raises(base.ScanDataUnavailable):
        v.sync_v_rebound_today(COMPACT)
    scan.assert_called_once_with(COMPACT)


@pytest.fixture
def scan_env(monkeypatch):
    pro = Mock()
    pro.trade_cal.return_value = pd.DataFrame([
        {"cal_date": d, "is_open": 1} for d in pd.bdate_range(end=DATE, periods=45).strftime("%Y%m%d")
    ])
    monkeypatch.setattr(base.tc, "pro", pro)
    for module in (left, laggard, pullback):
        monkeypatch.setattr(module, "_universe_boards", lambda *a: [{"sector": "test"}])
    monkeypatch.setattr(left, "_universe_symbols", lambda *a: {"000001": {"sector": "test"}})
    for module in (laggard, pullback):
        monkeypatch.setattr(module, "board_full_members", lambda *a: {
            "test": {"members": {"000001"}, "state": "mainline", "rank": 0}})
    monkeypatch.setattr(fund.tc, "get_moneyflow_by_date", lambda *_: dict.fromkeys(range(4000), {}))
    for module in (left, laggard, pullback, fund):
        monkeypatch.setattr(module, "_base_bulk_daily_panel", lambda *a, **k: pd.DataFrame())
    monkeypatch.setattr(trend, "_bulk_daily_panel", lambda *_: pd.DataFrame())
    return pro


@pytest.mark.parametrize("scan", [left.scan_left_consolidation, laggard.scan_laggard_rotation,
                                 pullback.scan_mainline_pullback, fund.scan_fund_accumulation,
                                 trend.scan_trend_confirm])
def test_empty_panel_is_retryable(scan_env, scan):
    with pytest.raises(base.ScanDataUnavailable):
        scan(COMPACT)


def test_empty_panel_preserves_stored_picks(scan_env, monkeypatch, tmp_path):
    path = tmp_path / "picks.db"
    def connect():
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        return conn
    with closing(connect()) as conn:
        conn.executescript("CREATE TABLE screeners(id INTEGER, description TEXT);"
                           "INSERT INTO screeners VALUES(13,'test');"
                           "CREATE TABLE screener_picks(screener_id INTEGER,pick_date TEXT,symbol TEXT);"
                           "INSERT INTO screener_picks VALUES(13,'2026-09-08','000001');")
    monkeypatch.setattr(left, "get_conn", connect)
    monkeypatch.setattr(left, "_ensure_screener", lambda: 13)
    # 2026-09-18：is_screener_retired 走 screener_base.get_conn 读真实库，
    # #13 已归档(archived=1)会先于空面板检查早退返回 skipped——本测试要
    # 锁的是「空面板不抹已存票」，须当作未归档跑全链
    monkeypatch.setattr(left, "is_screener_retired", lambda _: False)
    monkeypatch.setattr(left.tc, "resolve_trade_date", lambda *a, **k: COMPACT)
    monkeypatch.setattr(left, "sentiment_gate_retryable", lambda *_: {"ok": True})
    monkeypatch.setattr(left, "evaluate_in_progress", lambda *a: None)
    with pytest.raises(base.ScanDataUnavailable):
        left.sync_left_consolidation_today(COMPACT)
    with closing(connect()) as conn:
        assert conn.execute("SELECT symbol FROM screener_picks").fetchone()[0] == "000001"


def test_empty_index_regime_remains_retryable(monkeypatch):
    monkeypatch.setattr(trend.tc.pro, "index_daily", Mock(return_value=pd.DataFrame()))
    monkeypatch.setattr(trend.tc, "resolve_trade_date", lambda *a, **k: COMPACT)
    monkeypatch.setattr(trend, "_ensure_screener", lambda: 11)
    with pytest.raises(base.ScanDataUnavailable):
        trend.sync_trend_confirm_today(COMPACT)


def test_bulk_panel_rejects_missing_days(monkeypatch):
    row = {"ts_code": "000001.SZ", "trade_date": "20260907", "open": 10, "high": 10,
           "low": 10, "close": 10, "vol": 100, "amount": 1000}
    monkeypatch.setattr(base, "MIN_MARKET_ROWS", 1, raising=False)
    monkeypatch.setattr(base.tc.pro, "daily", Mock(side_effect=[pd.DataFrame([row]), pd.DataFrame()]))
    with pytest.raises(base.ScanDataUnavailable):
        base.bulk_daily_panel(["20260907", COMPACT])


@pytest.mark.parametrize("factor", [None, 0, -1, float("nan"), float("inf")])
def test_invalid_adjustment_factor_is_retryable(monkeypatch, factor):
    panel = pd.DataFrame([{"ts_code": "000001.SZ", "trade_date": COMPACT, "close": 10}])
    frame = pd.DataFrame() if factor is None else pd.DataFrame([{"ts_code": "000001.SZ", "adj_factor": factor}])
    monkeypatch.setattr(base.tc.pro, "adj_factor", Mock(return_value=frame))
    with pytest.raises(base.ScanDataUnavailable):
        base._apply_adj_factor(panel, [COMPACT])


def test_empty_market_caps_are_retryable(monkeypatch):
    monkeypatch.setattr(base.tc.pro, "daily_basic", Mock(return_value=pd.DataFrame()))
    monkeypatch.setattr(base.tc, "_get_stock_list", lambda: pd.DataFrame())
    with pytest.raises(base.ScanDataUnavailable):
        base.bulk_mv_and_names(COMPACT)


def test_metadata_must_cover_the_scan_day_stocks(monkeypatch):
    monkeypatch.setattr(base, "MIN_MARKET_ROWS", 1)
    frame = pd.DataFrame([{"ts_code": "000001.SZ", "circ_mv": 100000}])
    with pytest.raises(base.ScanDataUnavailable):
        base.require_market_frame(frame, "caps", positive=("circ_mv",),
                                  expected_codes=["000001.SZ", "000002.SZ"])


def test_valid_market_metadata_preserves_values(monkeypatch):
    monkeypatch.setattr(base, "MIN_MARKET_ROWS", 1)
    caps = pd.DataFrame([{"ts_code": "000001.SZ", "circ_mv": 100000}])
    names = pd.DataFrame([{"ts_code": "000001.SZ", "name": "test", "industry": "bank"}])
    monkeypatch.setattr(base.tc.pro, "daily_basic", Mock(return_value=caps))
    monkeypatch.setattr(base.tc, "_get_stock_list", lambda: names)
    assert base.bulk_mv_and_names(COMPACT, expected_codes=["000001.SZ"]) == {
        "000001.SZ": {"circ_mv": 10, "name": "test", "industry": "bank"}}


@pytest.mark.parametrize("bad", ["partial", "duplicate", "date", "price", "volume"])
def test_market_daily_validation_rejects_bad_frames(monkeypatch, bad):
    row = {"ts_code": "000001.SZ", "trade_date": COMPACT, "open": 10, "high": 10,
           "low": 10, "close": 10, "vol": 100, "amount": 1000}
    monkeypatch.setattr(base, "MIN_MARKET_ROWS", 2 if bad == "partial" else 1)
    if bad == "date":
        row["trade_date"] = "20260907"
    if bad == "price":
        row["close"] = float("nan")
    if bad == "volume":
        row["vol"] = -1
    frame = pd.DataFrame([row, row] if bad == "duplicate" else [row])
    monkeypatch.setattr(base.tc.pro, "daily", Mock(return_value=frame))
    with pytest.raises(base.ScanDataUnavailable):
        base.bulk_daily_panel([COMPACT])


def test_dxc_empty_market_snapshot_is_retryable(monkeypatch):
    monkeypatch.setattr(dxc, "fetch_market_rows", Mock(side_effect=base.ScanDataUnavailable("DXC market unavailable")))
    with pytest.raises(base.ScanDataUnavailable):
        dxc.sync_dxc(COMPACT)


def test_fund_missing_calendar_is_retryable(scan_env):
    scan_env.trade_cal.return_value = pd.DataFrame(columns=["cal_date", "is_open"])
    with pytest.raises(base.ScanDataUnavailable):
        fund.scan_fund_accumulation(COMPACT)


@pytest.mark.parametrize("load", [base.sentiment_gate_retryable, ladder._load_up_pool, first._load_up_pool])
def test_missing_limit_pool_after_sync_is_retryable(monkeypatch, load):
    for module in (limit_pool_details, ladder, first):
        monkeypatch.setattr(module, "load_pool", lambda *a: None)
        monkeypatch.setattr(module, "sync_archive_day", lambda *a: {"up": 0})
    with pytest.raises(base.ScanDataUnavailable):
        load(DATE)


def test_confirmed_empty_limit_pool_is_a_normal_gate(monkeypatch):
    monkeypatch.setattr(limit_pool_details, "load_pool", lambda *a: [])
    gate = base.sentiment_gate_retryable(DATE)
    assert not gate["ok"]
    assert not gate.get("unavailable")


def test_board_dedup_does_not_promote_outside_top_n():
    def candidate(symbol, pct, amount=1):
        return {"symbol": symbol, "pct5": pct, "pct_today": 1, "amount": amount}
    boards = [{"board": "A", "limit_count": 4}, {"board": "B", "limit_count": 3}]
    candidates = {
        "A": [candidate("000001", 50, 100)],
        "B": [candidate("000001", 50), candidate("000002", 40),
              candidate("000003", 30, 2), candidate("000004", 20, 100)],
    }
    picks = strongest.select_board_strongest(boards, candidates, {}, top_n=3, picks_per_board=1)
    assert [p["symbol"] for p in picks] == ["000001", "000003"]


def test_dxc_rebuild_removes_obsolete_daily_differences(monkeypatch, tmp_path):
    path = tmp_path / "dxc.db"
    def connect():
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        return conn
    monkeypatch.setattr(dxc, "get_conn", connect)
    old_stock = {"symbol": "000001", "name": "旧票", "industry": "银行",
                 "ts_code": "000001.SZ", "tier": "broad"}
    new_stock = {"symbol": "600001", "name": "新票", "industry": "银行",
                 "ts_code": "600001.SH", "tier": "core"}
    # 2026-12-09 修复空测试：真实落库旧池 + 当日指标，再切换新池并同日覆写指标，
    # 断言 get_dxc_overview 不泄漏旧池股票与旧指标行。
    dxc._store_pool([old_stock], __import__("datetime").date(2026, 9, 7), "p1")
    dxc._store_metrics(DATE, [
        (DATE, "000001", 5.0, 0.8, 5.0, 200.0, 10.0, 10.0, 80.0, 3.0, "buy", 0, None, None, 5),
    ])
    dxc._store_pool([new_stock], __import__("datetime").date.fromisoformat(DATE), "p2")
    dxc._store_metrics(DATE, [
        (DATE, "600001", 6.0, 0.9, 5.5, 1200.0, 15.0, 12.0, 85.0, 3.5, "buy", 0, None, None, 5),
    ])
    overview = dxc.get_dxc_overview()
    assert [r["symbol"] for r in overview["pool"]] == ["600001"]
    assert overview["pool"][0]["pe"] == 6.0
