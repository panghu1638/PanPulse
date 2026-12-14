"""Wave 1（2026-12-08 进化审）稳定性回归护栏：
1. pull_trap_verdict 东财熔断/断连节流单行 warning（不刷 full traceback）；
2. market_sources bkzj 替补独立预算、TimeoutError 不误触发 clist_trip；
3. 节假日查日历异常不锁死整日缓存；
4. 盘中两调度器采集明确失败记 record_failure，不假报 record_success。
"""
import asyncio
import logging
import time
from datetime import datetime
from unittest import mock

import pytest

import emhttp
import market_sources as ms
import pull_trap_verdict as ptv
import scheduler_health


def test_pull_trap_verdict_throttles_circuit_warnings_without_traceback(caplog, monkeypatch):
    ptv._log_throttle_last.clear()
    monkeypatch.setattr(
        ptv, "fetch_trends",
        mock.Mock(side_effect=emhttp.EastmoneyCircuitOpen("东财 push2 族熔断冷却中")),
    )
    row = {"code": "600371", "price": 10.0, "pct_chg": 2.0, "pre_close": 9.8}
    with caplog.at_level(logging.WARNING, logger="pull_trap_verdict"):
        for _ in range(5):
            verdict, gap = ptv.verdict_for_row(row)
            assert gap is True
            assert isinstance(verdict, dict)

    warnings = [r for r in caplog.records if r.name == "pull_trap_verdict" and r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert warnings[0].exc_info is None
    assert "EastmoneyCircuitOpen" in warnings[0].getMessage()


def test_bkzj_fallback_uses_independent_budget_even_when_primary_deadline_expired(monkeypatch):
    seen_deadlines = []

    def fake_request_json(*args, **kwargs):
        raise RuntimeError("push2 closed")

    def fake_bkzj(codes, keys, deadline):
        seen_deadlines.append(deadline)
        return {"BK0475": {"f3": 1.25}}

    monkeypatch.setattr(ms, "_request_json", fake_request_json)
    monkeypatch.setattr(ms, "_bkzj_board_table", fake_bkzj)

    expired_deadline = time.monotonic() - 5.0
    out = ms._fetch_board_quotes(["BK0475"], deadline=expired_deadline)
    assert out == {"BK0475": {"f3": 1.25}}
    assert len(seen_deadlines) == 1
    assert seen_deadlines[0] > time.monotonic() + 3.0


def test_board_stock_flows_timeout_does_not_trip_clist_breaker(monkeypatch):
    ms.clist_record_success()
    codes = [f"BK{1000 + i}" for i in range(ms._CLIST_COOLDOWN_MIN_BOARDS + 2)]

    def fake_request_json(url, timeout):
        raise TimeoutError("shared budget exhausted")

    monkeypatch.setattr(ms, "_request_json", fake_request_json)
    result, failed = ms._fetch_board_stock_flows(codes, deadline=time.monotonic() + 5.0)
    assert result == {}
    assert len(failed) == len(codes)
    assert ms.clist_blocked() is False


def test_lookup_calendar_trading_day_marks_fallback_non_authoritative(monkeypatch):
    import tushare_client as tc

    monkeypatch.setattr(tc, "resolve_calendar_trade_date", mock.Mock(side_effect=RuntimeError("tushare down")))
    monday = datetime(2026, 10, 5, 10, 0)  # 国庆假期（周一）
    is_trading, authoritative = ms._lookup_calendar_trading_day(monday)
    assert is_trading is True
    assert authoritative is False


def test_limit_pool_self_capture_records_failure_when_capture_returns_false(monkeypatch):
    recorded_ok = []
    recorded_fail = []
    stop_event = asyncio.Event()

    async def fake_wait_for(coro, timeout):
        stop_event.set()
        if hasattr(coro, "close"):
            coro.close()
        return True

    monkeypatch.setattr(ms, "_lookup_calendar_trading_day", lambda now: (True, True))
    monkeypatch.setattr(ms, "_limit_pool_self_capture_due", lambda now, trading: True)
    monkeypatch.setattr(ms, "_limit_snapshot_bucket_missing", lambda now: True)
    monkeypatch.setattr(ms, "_capture_limit_pool_snapshots_once", lambda: False)
    monkeypatch.setattr(ms, "_LIMIT_POOL_SELF_CAPTURE_MAX_LAG_SECONDS", 3600)
    monkeypatch.setattr(scheduler_health, "record_success", lambda chain: recorded_ok.append(chain))
    monkeypatch.setattr(scheduler_health, "record_failure", lambda chain, exc: recorded_fail.append((chain, str(exc))))
    monkeypatch.setattr(ms.asyncio, "wait_for", fake_wait_for)

    asyncio.run(ms.run_limit_pool_self_capture_scheduler(stop_event))
    assert recorded_ok == []
    assert len(recorded_fail) == 1
    assert recorded_fail[0][0] == "limit_pool_self_capture"


def test_intraday_snapshot_scheduler_records_failure_when_snapshot_unavailable(monkeypatch):
    recorded_ok = []
    recorded_fail = []
    stop_event = asyncio.Event()

    async def fake_wait_for(coro, timeout):
        stop_event.set()
        if hasattr(coro, "close"):
            coro.close()
        return True

    monkeypatch.setattr(ms, "_intraday_capture_due", lambda now, captured: "2026-12-08 10:00")
    monkeypatch.setattr(ms, "_lookup_calendar_trading_day", lambda now: (True, True))
    monkeypatch.setattr(
        ms, "get_eastmoney_sector_fund_snapshot",
        lambda *args, **kwargs: {"status": "unavailable", "detail": "all sources down", "generated_at": ""},
    )
    monkeypatch.setattr(ms, "_INTRADAY_ALERT_RETRY_INTERVAL_SECONDS", 999999)
    monkeypatch.setattr(ms, "_TGB_INTRADAY_SYNC_INTERVAL_SECONDS", 999999)
    monkeypatch.setattr(ms, "_AUCTION_CHECKPOINT_MINUTE", 9999)
    monkeypatch.setattr(scheduler_health, "record_success", lambda chain: recorded_ok.append(chain))
    monkeypatch.setattr(scheduler_health, "record_failure", lambda chain, exc: recorded_fail.append((chain, str(exc))))
    monkeypatch.setattr(ms.asyncio, "wait_for", fake_wait_for)

    asyncio.run(ms.run_intraday_snapshot_scheduler(stop_event))
    assert recorded_ok == []
    assert len(recorded_fail) == 1
    assert recorded_fail[0][0] == "intraday_snapshot"


def test_limit_pool_self_capture_dedupes_failure_per_five_minute_bucket(monkeypatch):
    """2026-12-08 13:01 事故回归：同一 5 分钟桶内 30s 重试 3 次只计 1 次 failure，不制造 90s 假连败。"""
    recorded_ok = []
    recorded_fail = []
    stop_event = asyncio.Event()
    ticks = [
        datetime(2026, 12, 8, 13, 0, 14),
        datetime(2026, 12, 8, 13, 0, 44),
        datetime(2026, 12, 8, 13, 1, 14),
        datetime(2026, 12, 8, 13, 5, 14),  # 下一个不同 5 分钟桶应再次计 1 次
    ]
    idx = {"i": 0}

    class _FakeDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            current = ticks[min(idx["i"], len(ticks) - 1)]
            return current.replace(tzinfo=tz) if tz else current

    async def fake_wait_for(coro, timeout):
        if hasattr(coro, "close"):
            coro.close()
        idx["i"] += 1
        if idx["i"] >= len(ticks):
            stop_event.set()
            return True
        raise asyncio.TimeoutError()

    monkeypatch.setattr(ms, "datetime", _FakeDateTime)
    monkeypatch.setattr(ms, "_lookup_calendar_trading_day", lambda now: (True, True))
    monkeypatch.setattr(ms, "_limit_pool_self_capture_due", lambda now, trading: True)
    monkeypatch.setattr(ms, "_limit_snapshot_bucket_missing", lambda now: True)
    monkeypatch.setattr(ms, "_capture_limit_pool_snapshots_once", lambda: False)
    monkeypatch.setattr(ms, "_LIMIT_POOL_SELF_CAPTURE_MAX_LAG_SECONDS", 3600)
    monkeypatch.setattr(scheduler_health, "record_success", lambda chain: recorded_ok.append(chain))
    monkeypatch.setattr(scheduler_health, "record_failure", lambda chain, exc: recorded_fail.append((chain, str(exc))))
    monkeypatch.setattr(ms.asyncio, "wait_for", fake_wait_for)

    asyncio.run(ms.run_limit_pool_self_capture_scheduler(stop_event))
    assert recorded_ok == []
    # 13:00 桶重试 3 次只记 1 次，13:05 新桶记第 2 次
    assert len(recorded_fail) == 2
    assert "2026-12-08 13:00" in recorded_fail[0][1]
    assert "2026-12-08 13:05" in recorded_fail[1][1]


def test_conftest_isolates_scheduler_health_from_production_db():
    """2026-12-08 12:54 事故回归：单测未 mock db 时，scheduler_health 写入绝不触碰生产 reviews.db。"""
    import os
    from pathlib import Path
    import db

    assert "FEISHU_WEBHOOK_URL" not in os.environ
    with scheduler_health.get_conn() as conn:
        db_file = conn.execute("PRAGMA database_list").fetchone()[2]
    assert Path(db_file).resolve() != Path(db.DB_PATH).resolve()
