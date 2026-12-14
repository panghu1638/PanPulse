# -*- coding: utf-8 -*-
"""盘中自选规则事件的飞书分级推送契约。"""
from __future__ import annotations

import inspect
import sqlite3
import sys
from datetime import datetime
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

import pytest

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import db
import intraday_alerts
import scheduler_health
import watch_rules
import watchlist_monitor

try:
    import watch_feishu_alerts as dispatcher
except ModuleNotFoundError:
    dispatcher = None

CN = ZoneInfo("Asia/Shanghai")
DAY = "2026-11-12"
FOOTER = "观察提醒，不是交易指令"
SNAPSHOT = {
    "today": DAY,
    "generated_at": f"{DAY}T10:00:02+08:00",
    "stocks": [{"code": "600519", "name": "贵州茅台"}],
}


@pytest.fixture()
def alert_db(tmp_path, monkeypatch):
    path = tmp_path / "alerts.db"
    monkeypatch.setattr(db, "DB_PATH", str(path))
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    db.init_db()
    watch_rules.ensure_tables(connection)
    yield connection, str(path)
    connection.close()


def _rule(conn, rule_id="rule:break"):
    created = f"{DAY}T09:00:00+08:00"
    conn.execute(
        "INSERT INTO watch_rules (id, code, kind, name, severity, direction, "
        "metric, op, value, noise_mode, cooldown_s, sensitivity, enabled, origin, "
        "created_at, updated_at) VALUES (?, '600519', 'threshold', '破止损', "
        "'urgent', 'down', 'price', '<=', 10, 'first', 300, 0, 1, 'manual', ?, ?)",
        (rule_id, created, created),
    )
    conn.commit()


def _event(
    conn,
    *,
    rule_id="rule:break",
    dedup_key="evt-1",
    ts="10:00:00",
    severity="urgent",
    state="fired",
    detail="现价9.9",
):
    conn.execute(
        "INSERT INTO rule_events (trade_date, ts, code, rule_id, severity, "
        "fired_kind, dedup_key, cooldown_state, detail, created_at) VALUES "
        "(?, ?, '600519', ?, ?, 'first', ?, ?, ?, ?)",
        (
            DAY,
            f"{DAY}T{ts}+08:00",
            rule_id,
            severity,
            dedup_key,
            state,
            detail,
            f"{DAY}T{ts[:5]}:01+08:00",
        ),
    )
    conn.commit()


def _wire(monkeypatch, path):
    assert dispatcher is not None
    monkeypatch.setattr(dispatcher, "get_conn", lambda: _open(path))
    monkeypatch.setattr(intraday_alerts, "get_conn", lambda: _open(path))
    monkeypatch.setattr(
        intraday_alerts, "_push_feishu_result", lambda message: (True, "")
    )
    monkeypatch.setenv("FEISHU_WEBHOOK_URL", "test")


def _open(path):
    connection = sqlite3.connect(path, timeout=10)
    connection.row_factory = sqlite3.Row
    return connection


def _states(path, prefix="watch_rule:%"):
    with sqlite3.connect(path) as connection:
        return connection.execute(
            "SELECT alert_key, status, message FROM intraday_alert_state "
            "WHERE alert_key LIKE ? ORDER BY alert_key",
            (prefix,),
        ).fetchall()


def _at(hour, minute, second=0):
    return datetime(2026, 11, 12, hour, minute, second, tzinfo=CN)


def test_scheduler_window_and_shared_snapshot_budget():
    assert dispatcher.SCHEDULER_TICK_SECONDS == 15
    assert watchlist_monitor.SNAPSHOT_TTL == 9.0
    valid = [_at(9, 25), _at(11, 29), _at(13, 0), _at(14, 59)]
    invalid = [_at(11, 31), _at(12, 59), _at(15, 1), _at(9, 24, 59)]
    assert all(dispatcher.scheduler_window_active(value) for value in valid)
    assert not any(dispatcher.scheduler_window_active(value) for value in invalid)
    weekend = datetime(2026, 11, 14, 10, 0, tzinfo=CN)
    assert not dispatcher.scheduler_window_active(weekend)


def test_interleaved_page_and_scheduler_source_budget():
    def max_builds_per_minute(ttl_seconds: float) -> int:
        builds = []
        for page_offset in range(10):
            arrivals = sorted(
                set(range(page_offset, 600, 10)) | set(range(0, 600, 15))
            )
            count = 0
            last_build = float("-inf")
            for arrival in arrivals:
                if arrival - last_build >= ttl_seconds:
                    count += 1
                    last_build = arrival
            builds.append(count)
        return max(builds)

    assert max_builds_per_minute(watchlist_monitor.SNAPSHOT_TTL) <= max_builds_per_minute(5.0)


def test_health_and_lifespan_register_watch_chain():
    assert scheduler_health.EXPECTED_PERIOD_MINUTES["watch_feishu_alerts"] == 1
    assert "run_watch_feishu_alert_scheduler(stop_event)" in inspect.getsource(
        __import__("main").lifespan
    )


def test_urgent_immediate_and_restart_dedupe(alert_db, monkeypatch):
    connection, path = alert_db
    _wire(monkeypatch, path)
    _rule(conn=connection)
    _event(conn=connection)
    calls = []

    def snapshot():
        calls.append(1)
        return SNAPSHOT

    first = dispatcher.dispatch_watch_feishu_alerts(_at(10, 0, 1), snapshot)
    second = dispatcher.dispatch_watch_feishu_alerts(_at(10, 0, 1), snapshot)

    assert calls == [1, 1]
    assert first["urgent"] == 1
    assert second["urgent"] == 0
    rows = _states(path)
    assert len(rows) == 1
    assert rows[0][1] == "sent"
    assert rows[0][0] == f"watch_rule:u:{dispatcher._urgent_key('evt-1')}"
    message = rows[0][2]
    for text in ("600519", "贵州茅台", "破止损", "现价9.9", "10:00:00", FOOTER):
        assert text in message
    assert "买入" not in message and "卖出" not in message


def test_important_five_minute_bucket_waits_then_aggregates(alert_db, monkeypatch):
    connection, path = alert_db
    _wire(monkeypatch, path)
    _rule(conn=connection)
    _event(
        conn=connection,
        dedup_key="imp-1",
        ts="10:01:00",
        severity="important",
        detail="涨幅6%",
    )
    _event(
        conn=connection,
        dedup_key="imp-2",
        ts="10:04:59",
        severity="important",
        detail="涨幅7%",
    )

    before = dispatcher.dispatch_watch_feishu_alerts(_at(10, 4, 59), lambda: SNAPSHOT)
    after = dispatcher.dispatch_watch_feishu_alerts(_at(10, 5, 0), lambda: SNAPSHOT)

    assert before["important"] == 0
    assert after["important"] == 1
    rows = _states(path)
    assert len(rows) == 1
    assert rows[0][0].startswith("watch_rule:i5:")
    message = rows[0][2]
    assert "涨幅6%" in message and "涨幅7%" in message


def test_info_thirty_minute_bucket_and_five_item_cap(alert_db, monkeypatch):
    connection, path = alert_db
    _wire(monkeypatch, path)
    _rule(conn=connection)
    for index in range(6):
        _event(
            conn=connection,
            dedup_key=f"info-{index}",
            ts=f"10:{index + 1:02d}:00",
            severity="info",
            detail=f"信息{index}",
        )

    before = dispatcher.dispatch_watch_feishu_alerts(_at(10, 29), lambda: SNAPSHOT)
    after = dispatcher.dispatch_watch_feishu_alerts(_at(10, 30), lambda: SNAPSHOT)

    assert before["info"] == 0
    assert after["info"] == 1
    message = _states(path)[0][2]
    assert "信息0" in message and "信息4" in message
    assert "信息5" not in message
    assert "另有 1 条未展开" in message


def test_only_enabled_fired_rules_are_consumed(alert_db, monkeypatch):
    connection, path = alert_db
    _wire(monkeypatch, path)
    _rule(conn=connection)
    _event(conn=connection, dedup_key="suppressed", state="suppressed")
    disabled_rule_id = "rule:disabled"
    created = f"{DAY}T09:00:00+08:00"
    connection.execute(
        "INSERT INTO watch_rules (id, code, kind, name, severity, direction, "
        "metric, op, value, noise_mode, cooldown_s, sensitivity, enabled, origin, "
        "created_at, updated_at) VALUES (?, '600519', 'threshold', '已停用', "
        "'urgent', 'down', 'price', '<=', 10, 'first', 300, 0, 0, 'manual', ?, ?)",
        (disabled_rule_id, created, created),
    )
    connection.commit()
    _event(conn=connection, dedup_key="disabled", rule_id=disabled_rule_id)

    result = dispatcher.dispatch_watch_feishu_alerts(_at(10, 0, 1), lambda: SNAPSHOT)
    assert result == {"urgent": 0, "important": 0, "info": 0, "limited_urgent": 0}
    assert _states(path) == []


def test_lunch_break_closed_bucket_recovers_after_restart(alert_db, monkeypatch):
    connection, path = alert_db
    _wire(monkeypatch, path)
    _rule(conn=connection)
    _event(
        conn=connection,
        dedup_key="lunch",
        ts="11:20:10",
        severity="important",
        detail="午休前触发",
    )

    result = dispatcher.dispatch_watch_feishu_alerts(_at(13, 0), lambda: SNAPSHOT)
    assert result["important"] == 1
    rows = _states(path)
    assert len(rows) == 1
    assert "11:20:10" in rows[0][2]
    assert "补发" in rows[0][2]


def test_lunch_break_label_only_for_pre_close_backlog(alert_db, monkeypatch):
    """2026-12-09：「午休补发」只给真正跨午休积压（事件在 11:30 前）的 important 桶；
    午休后才产生的事件与 info 桶不再误标。"""
    connection, path = alert_db
    _wire(monkeypatch, path)
    _rule(conn=connection)
    _event(
        conn=connection,
        dedup_key="after-close",
        ts="11:31:00",
        severity="important",
        detail="收盘后触发",
    )
    _event(
        conn=connection,
        dedup_key="info-backlog",
        ts="11:20:00",
        severity="info",
        detail="信息积压",
    )

    result = dispatcher.dispatch_watch_feishu_alerts(_at(13, 30), lambda: SNAPSHOT)
    assert result["important"] == 1 and result["info"] == 1
    rows = {row[0].split(":")[1]: row[2] for row in _states(path)}
    assert "收盘后触发" in rows["i5"] and "补发" not in rows["i5"]
    assert "信息积压" in rows["i30"] and "补发" not in rows["i30"]

    # 真跨午休的 important 桶照旧标注
    _event(conn=connection, dedup_key="real-backlog", ts="11:29:00", severity="important",
           detail="临收盘触发")
    dispatcher.dispatch_watch_feishu_alerts(_at(13, 35), lambda: SNAPSHOT)
    rows = {row[0]: row[2] for row in _states(path)}
    assert any("临收盘触发" in m and "补发" in m for m in rows.values())


def test_catchup_bucket_does_not_duplicate_previous_buckets(
    alert_db, monkeypatch
):
    connection, path = alert_db
    _wire(monkeypatch, path)
    _rule(conn=connection)
    for index, minute in enumerate((0, 5, 10)):
        _event(
            conn=connection,
            dedup_key=f"catchup-{index}",
            ts=f"10:{minute:02d}:00",
            severity="important",
            detail=f"闭桶{index}",
        )

    first = dispatcher.dispatch_watch_feishu_alerts(
        _at(10, 10), lambda: SNAPSHOT
    )
    second = dispatcher.dispatch_watch_feishu_alerts(
        _at(10, 15), lambda: SNAPSHOT
    )

    assert first["important"] == 1
    assert second["important"] == 1
    rows = _states(path, "watch_rule:i5:%")
    assert len(rows) == 2
    messages = {row[2] for row in rows}
    assert any(
        "闭桶0" in message and "闭桶1" in message for message in messages
    )
    assert any(
        "闭桶2" in message
        and "闭桶0" not in message
        and "闭桶1" not in message
        for message in messages
    )


def test_daily_limit_drops_aggregates_and_delays_urgent(alert_db, monkeypatch):
    connection, path = alert_db
    _wire(monkeypatch, path)
    _rule(conn=connection)
    with sqlite3.connect(path) as state:
        state.executemany(
            "INSERT INTO intraday_alert_state (trade_date, alert_key, status, "
            "updated_at) VALUES (?, ?, 'sent', ?)",
            [
                (DAY, f"watch_rule:filled:{index}", f"{DAY}T09:30:00+08:00")
                for index in range(dispatcher.DAILY_MESSAGE_LIMIT)
            ],
        )
        state.commit()
    _event(conn=connection, dedup_key="limited", ts="10:00:00", severity="urgent")
    _event(
        conn=connection,
        dedup_key="limited-imp",
        ts="10:00:00",
        severity="important",
    )

    before = dispatcher.dispatch_watch_feishu_alerts(_at(10, 1), lambda: SNAPSHOT)
    after = dispatcher.dispatch_watch_feishu_alerts(_at(10, 5), lambda: SNAPSHOT)

    assert before == {"urgent": 0, "important": 0, "info": 0, "limited_urgent": 0}
    assert after["important"] == 0
    assert after["limited_urgent"] == 1
    assert _states(path, "watch_rule:i5:%") == []
    limited = _states(path, "watch_rule:u5:%")
    assert len(limited) == 1
    assert "已限流" in limited[0][2]
    assert "600519" in limited[0][2]


def test_daily_limit_counts_only_deliverable_alert_states(
    alert_db, monkeypatch
):
    connection, path = alert_db
    _wire(monkeypatch, path)
    _rule(conn=connection)
    with sqlite3.connect(path) as state:
        state.executemany(
            "INSERT INTO intraday_alert_state (trade_date, alert_key, status, "
            "updated_at) VALUES (?, ?, ?, ?)",
            [
                (
                    DAY,
                    f"watch_rule:not-delivered:{index}",
                    "disabled" if index < 29 else "exhausted",
                    f"{DAY}T09:30:00+08:00",
                )
                for index in range(dispatcher.DAILY_MESSAGE_LIMIT)
            ],
        )
        state.commit()
    _event(conn=connection, dedup_key="deliverable", ts="10:00:00")

    result = dispatcher.dispatch_watch_feishu_alerts(
        _at(10, 0, 1), lambda: SNAPSHOT
    )

    assert result["urgent"] == 1
    rows = _states(path, "watch_rule:u:%")
    assert len(rows) == 1
    assert rows[0][1] == "sent"


def test_limited_urgent_does_not_duplicate_pending_immediate_alert(
    alert_db, monkeypatch
):
    connection, path = alert_db
    _wire(monkeypatch, path)
    _rule(conn=connection)
    _event(conn=connection, dedup_key="pending-urgent", ts="10:00:00")
    with sqlite3.connect(path) as state:
        state.execute(
            "INSERT INTO intraday_alert_state (trade_date, alert_key, status, "
            "attempts, next_retry_at, updated_at) VALUES (?, ?, 'pending', 1, "
            "'9999-12-31T00:00:00+08:00', ?)",
            (
                DAY,
                f"watch_rule:u:{dispatcher._urgent_key('pending-urgent')}",
                f"{DAY}T09:30:00+08:00",
            ),
        )
        state.executemany(
            "INSERT INTO intraday_alert_state (trade_date, alert_key, status, "
            "updated_at) VALUES (?, ?, 'sent', ?)",
            [
                (DAY, f"watch_rule:filled:{index}", f"{DAY}T09:30:00+08:00")
                for index in range(dispatcher.DAILY_MESSAGE_LIMIT)
            ],
        )
        state.commit()

    result = dispatcher.dispatch_watch_feishu_alerts(_at(10, 5), lambda: SNAPSHOT)

    assert result["urgent"] == 0
    assert result["limited_urgent"] == 0
    assert _states(path, "watch_rule:u5:%") == []


def test_scheduler_uses_one_shared_snapshot_and_trading_gate(alert_db, monkeypatch):
    _connection, path = alert_db
    _wire(monkeypatch, path)
    provider = mock.Mock(return_value=SNAPSHOT)
    dispatcher.dispatch_watch_feishu_alerts(_at(10, 0), provider)
    assert provider.call_count == 1
    assert not dispatcher.scheduler_tick_allowed(
        _at(10, 0), is_trading_day=lambda now: False
    )
    assert dispatcher.scheduler_tick_allowed(
        _at(10, 0), is_trading_day=lambda now: True
    )
