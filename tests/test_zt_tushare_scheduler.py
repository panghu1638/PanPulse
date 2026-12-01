"""涨停日档调度：收盘归档及其后的回填、T+1 结算，每个交易日都要跑一次。"""
import asyncio
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1] / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import pull_trap_verdict
import scheduler_health
import tushare_client as tc
import watchlist_push
import zt_archive_tushare as zt

COMPACT = "20261109"


class TickingStop:
    """把每次等待变成立即超时，跑满指定轮数后停止调度循环。"""

    def __init__(self, ticks: int):
        self.remaining = ticks + 1  # 启动时的 30 秒等待也消耗一次

    def is_set(self) -> bool:
        return self.remaining <= 0

    async def wait(self) -> None:
        self.remaining -= 1
        raise asyncio.TimeoutError


@pytest.fixture
def scheduler(monkeypatch):
    calls = {"archive": [], "push": 0, "settle": 0, "ok": 0, "fail": []}
    state = {"missing": [COMPACT], "archived": [86], "awaiting": False}

    def archive(compact):
        calls["archive"].append(compact)
        count = state["archived"].pop(0) if len(state["archived"]) > 1 else state["archived"][0]
        return {"date": compact, "archived": count}

    def push():
        calls["push"] += 1
        return {}

    def settle(_conn_factory):
        calls["settle"] += 1
        return {"pending": 0, "settled": 0}

    monkeypatch.setattr(zt, "_last_run_compact", "")
    monkeypatch.setattr(zt, "_scheduler_may_run", lambda _now: True)
    monkeypatch.setattr(zt, "backfill", lambda: {"missing": 0, "done": 0, "failed": []})
    monkeypatch.setattr(zt, "missing_days", lambda _start, _end: state["missing"])
    monkeypatch.setattr(zt, "archive_tushare_day", archive)
    monkeypatch.setattr(tc, "resolve_trade_date", lambda *_a, **_k: COMPACT)
    monkeypatch.setattr(tc, "awaiting_today_bar", lambda _now, _compact: state["awaiting"])
    monkeypatch.setattr(watchlist_push, "backfill_next_day_returns", push)
    monkeypatch.setattr(pull_trap_verdict, "settle_verdicts", settle)
    monkeypatch.setattr(scheduler_health, "record_success",
                        lambda _chain: calls.__setitem__("ok", calls["ok"] + 1))
    monkeypatch.setattr(scheduler_health, "record_failure",
                        lambda _chain, exc: calls["fail"].append(str(exc)))
    return calls, state


def run_ticks(ticks: int) -> None:
    asyncio.run(zt.run_zt_tushare_scheduler(TickingStop(ticks)))


def test_day_without_archive_is_archived_and_settled_once(scheduler):
    calls, _state = scheduler

    run_ticks(3)

    assert calls["archive"] == [COMPACT]
    assert calls["push"] == 1
    assert calls["settle"] == 1
    assert calls["fail"] == []


def test_day_archived_early_is_rewritten_and_settled(scheduler):
    """盘后过早的启动补漏可能写入不全：11-04 16:11 写 115 家，17:31 重跑 123 家。"""
    calls, state = scheduler
    state["missing"] = []

    run_ticks(2)

    assert calls["archive"] == [COMPACT]
    assert calls["settle"] == 1


def test_empty_archive_counts_as_failure_and_retries(scheduler):
    calls, state = scheduler
    state["archived"] = [0, 86]

    run_ticks(3)

    assert calls["archive"] == [COMPACT, COMPACT]
    assert calls["settle"] == 1
    assert len(calls["fail"]) == 1
    assert COMPACT in calls["fail"][0]


def test_awaiting_today_bar_does_nothing(scheduler):
    calls, state = scheduler
    state["awaiting"] = True

    run_ticks(2)

    assert calls["archive"] == []
    assert calls["settle"] == 0
