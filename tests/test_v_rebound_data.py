"""Archive and scan regressions: date isolation, data readiness, and retries."""
import asyncio
import sqlite3
from contextlib import closing
from unittest.mock import Mock

import pandas as pd
import pytest

import screener_base
import signal_screener
import stock_daily_archive as archive
import v_rebound_screener as v
from screener_base import ScanDataUnavailable
from v_rebound_calib_002980 import CLOSES, DATES, HIGHS, LOWS


@pytest.fixture
def archive_db(tmp_path, monkeypatch):
    path = tmp_path / "archive.db"

    def connect():
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        return conn

    monkeypatch.setattr(archive, "get_conn", connect)
    monkeypatch.setattr(v, "get_conn", connect)
    with closing(connect()) as conn:
        archive._ensure_table(conn)
    return connect


@pytest.fixture
def daily_source(archive_db, monkeypatch):
    pro = Mock()
    pro.trade_cal.return_value = pd.DataFrame([
        {"cal_date": "20260909", "is_open": 1},
    ])
    pro.daily.return_value = pd.DataFrame([
        {"ts_code": code, "trade_date": "20260909", "high": 11, "low": 9, "close": 10}
        for code in ("000001.SZ", "000002.SZ")
    ])
    pro.adj_factor.return_value = pd.DataFrame([
        {"ts_code": code, "adj_factor": 2.0}
        for code in ("000001.SZ", "000002.SZ")
    ])
    monkeypatch.setattr(archive.tc, "pro", pro)
    monkeypatch.setattr(archive, "MIN_DAY_ROWS", 2)
    return pro


def test_panel_date_bound_applies_before_last_n_dates(archive_db):
    with closing(archive_db()) as conn:
        conn.executemany(
            "INSERT INTO stock_daily_archive VALUES (?, '000001.SZ', 11, 9, 10, 1)",
            [(d,) for d in ("20260907", "20260908", "20260909", "20260910")],
        )
        conn.commit()
    panel = archive.load_panel(2, end_date="20260908")
    assert panel.trade_date.tolist() == ["20260907", "20260908"]
    assert archive.load_panel(2).trade_date.tolist() == ["20260909", "20260910"]


def test_factor_api_failure_is_not_cached_and_retry_recovers(archive_db, daily_source):
    daily_source.adj_factor.side_effect = RuntimeError("temporary factor outage")
    with pytest.raises(RuntimeError):
        archive.sync_archive_through("20260909", full_backfill_days=1)
    assert archive.archived_dates() == []

    daily_source.adj_factor.side_effect = None
    assert archive.sync_archive_through("20260909", full_backfill_days=1)["rows"] == 2
    assert archive.load_panel().adj_factor.tolist() == [2.0, 2.0]
    assert daily_source.adj_factor.call_count == 2
    assert archive.sync_archive_through("20260909", full_backfill_days=1)["rows"] == 0
    assert daily_source.daily.call_count == 2


@pytest.mark.parametrize("bad_factor", [None, float("nan"), 0, -1, float("inf")])
def test_existing_invalid_factor_day_is_repaired(archive_db, daily_source, bad_factor):
    with closing(archive_db()) as conn:
        conn.executemany(
            "INSERT INTO stock_daily_archive VALUES ('20260909', ?, 11, 9, 10, ?)",
            [("000001.SZ", bad_factor), ("000002.SZ", 2.0)],
        )
        conn.commit()
    assert archive.sync_archive_through("20260909", full_backfill_days=1)["rows"] == 2
    assert archive.load_panel().adj_factor.tolist() == [2.0, 2.0]


def test_existing_short_day_is_refetched(archive_db, daily_source):
    with closing(archive_db()) as conn:
        conn.execute("INSERT INTO stock_daily_archive VALUES ('20260909', '000001.SZ', 11, 9, 10, 2)")
        conn.commit()
    assert archive.sync_archive_through("20260909", full_backfill_days=1)["rows"] == 2
    assert len(archive.load_panel()) == 2


@pytest.mark.parametrize("fault", ["empty", "partial", "zero", "nan", "inf", "duplicate"])
def test_invalid_factor_response_is_not_persisted(archive_db, daily_source, fault):
    adj = daily_source.adj_factor.return_value.copy()
    if fault == "empty":
        adj = adj.iloc[:0]
    elif fault == "partial":
        adj = adj.iloc[:1]
    elif fault == "duplicate":
        adj = pd.concat([adj, adj.iloc[:1]])
    else:
        adj.loc[0, "adj_factor"] = {"zero": 0, "nan": float("nan"), "inf": float("inf")}[fault]
    daily_source.adj_factor.return_value = adj
    with pytest.raises(RuntimeError):
        archive.sync_archive_through("20260909", full_backfill_days=1)
    assert archive.archived_dates() == []


@pytest.mark.parametrize("fault", ["empty", "short", "wrong_date", "bad_price", "duplicate"])
def test_invalid_historical_daily_response_fails(archive_db, daily_source, fault):
    daily_source.trade_cal.return_value = pd.DataFrame([
        {"cal_date": "20260908", "is_open": 1},
        {"cal_date": "20260909", "is_open": 1},
    ])
    daily = daily_source.daily.return_value.copy()
    daily["trade_date"] = "20260908"
    if fault == "empty":
        daily = daily.iloc[:0]
    elif fault == "short":
        daily = daily.iloc[:1]
    elif fault == "wrong_date":
        daily["trade_date"] = "20260907"
    elif fault == "bad_price":
        daily.loc[0, "close"] = float("nan")
    else:
        daily = pd.concat([daily.iloc[:1], daily.iloc[:1]])
    daily_source.daily.return_value = daily
    with pytest.raises(RuntimeError):
        archive.sync_archive_through("20260909", full_backfill_days=2)
    assert archive.archived_dates() == []
    daily_source.daily.assert_called_once()


def test_empty_calendar_does_not_report_success(daily_source):
    daily_source.trade_cal.return_value = pd.DataFrame(columns=["cal_date", "is_open"])
    with pytest.raises(RuntimeError):
        archive.sync_archive_through("20260909", full_backfill_days=1)
    daily_source.daily.assert_not_called()


@pytest.mark.parametrize("factor", [None, float("nan"), 0, -1, float("inf")])
@pytest.mark.parametrize("position", [0, -1])
def test_qfq_never_uses_missing_or_invalid_factors(factor, position):
    rows = [dict(high=11, low=9, close=10, adj_factor=1.0) for _ in range(2)]
    rows[position]["adj_factor"] = factor
    with pytest.raises(ScanDataUnavailable):
        v._qfq_series(rows)


def test_qfq_removes_split_jump_with_complete_factors():
    rows = [dict(high=22, low=18, close=20, adj_factor=1.0),
            dict(high=11, low=9, close=10, adj_factor=2.0)]
    assert v._qfq_series(rows) == ([11.0, 11.0], [9.0, 9.0], [10.0, 10.0])


@pytest.fixture
def calibration_archive(archive_db, monkeypatch):
    # A later split changes the normalization only after the signal date.
    rows = []
    for d, h, l, c in zip(DATES, HIGHS, LOWS, CLOSES):
        factor = 2.0 if d > "20260819" else 1.0
        rows.append((d, "002980.SZ", h / factor, l / factor, c / factor, factor))
    with closing(archive_db()) as conn:
        conn.executemany("INSERT INTO stock_daily_archive VALUES (?, ?, ?, ?, ?, ?)", rows)
        conn.execute("CREATE TABLE screener_picks (screener_id INTEGER, pick_date TEXT)")
        conn.execute("INSERT INTO screener_picks VALUES (23, '2026-08-19')")
        conn.commit()
    monkeypatch.setattr(archive, "sync_archive_through", Mock())
    monkeypatch.setattr(v, "bulk_mv_and_names", lambda _: {
        "002980.SZ": {"name": "fixture", "circ_mv": 100, "industry": "test"},
    })
    monkeypatch.setattr(v.tc, "resolve_trade_date", lambda *a, **k: "20260819")
    monkeypatch.setattr(v, "_ensure_screener", lambda: 23)
    # #23 已于 2026-11-03 退役；本组锁扫描链路，隔离生产库 archived 状态
    monkeypatch.setattr(v, "is_screener_retired", lambda _sid: False)
    monkeypatch.setattr(v, "evaluate_in_progress", Mock())
    monkeypatch.setattr(screener_base, "_record_scan_batch", Mock())
    return archive_db


def test_historical_signal_ignores_newer_bars_and_split(calibration_archive):
    before = v.scan_v_rebound("20260819")
    assert len(before["results"]) == 1
    assert before["results"][0]["close"] == round(CLOSES[DATES.index("20260819")], 2)
    with closing(calibration_archive()) as conn:
        conn.execute("DELETE FROM stock_daily_archive WHERE trade_date > '20260819'")
        conn.commit()
    assert v.scan_v_rebound("20260819") == before


@pytest.mark.parametrize("metadata", [
    {}, {"name": "fixture", "circ_mv": 0}, {"name": "fixture", "circ_mv": float("nan")},
    {"name": "fixture", "circ_mv": float("inf")}, {"name": "", "circ_mv": 100},
])
def test_metadata_failure_preserves_existing_picks(calibration_archive, monkeypatch, metadata):
    monkeypatch.setattr(v, "bulk_mv_and_names", lambda _: {"002980.SZ": metadata})
    with pytest.raises(ScanDataUnavailable):
        v.sync_v_rebound_today("20260819")
    with closing(calibration_archive()) as conn:
        assert conn.execute("SELECT COUNT(*) FROM screener_picks").fetchone()[0] == 1
    v.evaluate_in_progress.assert_not_called()


@pytest.mark.parametrize("mv", [5, 300])
def test_valid_market_cap_outside_strategy_range_is_an_exclusion(calibration_archive, monkeypatch, mv):
    monkeypatch.setattr(v, "bulk_mv_and_names", lambda _: {
        "002980.SZ": {"name": "fixture", "circ_mv": mv},
    })
    assert v.scan_v_rebound("20260819")["results"] == []


def test_archive_failure_preserves_picks(calibration_archive, monkeypatch):
    monkeypatch.setattr(archive, "sync_archive_through", Mock(side_effect=ScanDataUnavailable("not ready")))
    with pytest.raises(ScanDataUnavailable):
        v.sync_v_rebound_today("20260819")
    with closing(calibration_archive()) as conn:
        assert conn.execute("SELECT COUNT(*) FROM screener_picks").fetchone()[0] == 1


def test_scheduler_retries_until_metadata_arrives(calibration_archive, monkeypatch):
    metadata = {}
    monkeypatch.setattr(v, "bulk_mv_and_names", lambda _: metadata)
    monkeypatch.setattr(signal_screener, "_get_scan_schedule", lambda: [
        ("v_rebound", "V", v.scan_v_rebound, 17 * 60 + 45, False),
    ])
    last = asyncio.run(signal_screener._run_due_scans(18 * 60, "20260819", "2026-08-19", {}))
    assert last == {}
    metadata["002980.SZ"] = {"name": "fixture", "circ_mv": 100}
    last = asyncio.run(signal_screener._run_due_scans(18 * 60, "20260819", "2026-08-19", last))
    assert last == {"v_rebound": "2026-08-19"}
