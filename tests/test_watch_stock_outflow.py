# -*- coding: utf-8 -*-
"""自选个股持续主力流出内部监控（2026-11-13 拍板：10 分钟确认 + 5 分钟急撤）。"""
import sqlite3
from datetime import datetime
from zoneinfo import ZoneInfo

import db
import intraday_alerts
import watch_feishu_alerts as dispatcher

import pytest

import watch_rules as wr
import watchlist_monitor as wm

CN = ZoneInfo("Asia/Shanghai")


def _row(**overrides):
    row = {
        "code": "600001",
        "name": "样例",
        "price": 10.0,
        "amount": 2.0e9,
        "float_mv": 50.0e8,
        "main_net": -1.0e8,
        "main_net_pct": -5.0,
        "main_delta_5m": -1.0e6,
        "main_delta_10m": -1.0e6,
        "main_delta_10m_prev": -1.0e6,
        "sealed": False,
    }
    row.update(overrides)
    return row


def test_ten_minute_persistent_outflow_is_confirmed():
    row = _row(main_delta_10m=-3.0e7, main_delta_10m_prev=-1.0e7)
    result = wm.classify_stock_outflow(row)
    assert result["outflow_10m_confirmed"] == 1
    assert result["outflow_5m_escape"] == 0
    assert result["outflow_unknown"] == 0


def test_large_cumulative_outflow_is_confirmed_without_previous_window():
    row = _row(
        main_delta_10m=-5.0e6,
        main_delta_10m_prev=None,
        main_net=-3.5e8,
        main_net_pct=-4.0,
    )
    result = wm.classify_stock_outflow(row)
    assert result["outflow_10m_confirmed"] == 1


def test_small_or_isolated_outflow_is_not_confirmed():
    row = _row(main_delta_10m=-1.0e7, main_delta_10m_prev=-5.0e6)
    assert wm.classify_stock_outflow(row)["outflow_10m_confirmed"] == 0
    row = _row(main_delta_10m=-3.0e7, main_delta_10m_prev=1.0e6)
    assert wm.classify_stock_outflow(row)["outflow_10m_confirmed"] == 0


@pytest.mark.parametrize(
    "delta_5m,amount",
    [(-2.0e7, 8.0e8), (-6.0e7, 5.0e9)],
    ids=["ratio", "absolute"],
)
def test_five_minute_escape(delta_5m, amount):
    result = wm.classify_stock_outflow(_row(main_delta_5m=delta_5m, amount=amount))
    assert result["outflow_5m_escape"] == 1


def test_small_five_minute_flow_does_not_escape():
    result = wm.classify_stock_outflow(_row(main_delta_5m=-3.31e6))
    assert result["outflow_5m_escape"] == 0


def test_sealed_stock_has_no_fund_conclusion():
    row = _row(
        sealed=True,
        main_delta_5m=-6.0e7,
        main_delta_10m=-6.0e7,
        main_delta_10m_prev=-6.0e7,
    )
    result = wm.classify_stock_outflow(row)
    assert result["outflow_10m_confirmed"] == 0
    assert result["outflow_5m_escape"] == 0
    assert result["outflow_unknown"] == 0
    missing = wm.classify_stock_outflow(
        {**row, "main_delta_5m": None, "main_delta_10m": None},
        outage=True,
    )
    assert missing["outflow_unknown"] == 1


def test_missing_windows_become_unknown_only_when_gate_open_and_outage():
    row = _row(main_delta_5m=None, main_delta_10m=None, main_delta_10m_prev=None)
    assert wm.classify_stock_outflow(row)["outflow_unknown"] == 0
    assert wm.classify_stock_outflow(row, gate_open=False)["outflow_unknown"] == 0
    assert wm.classify_stock_outflow(row, gate_open=True, outage=True)["outflow_unknown"] == 1
    sampled = wm.classify_stock_outflow(
        _row(main_delta_5m=None), gate_open=True, outage=True
    )
    assert sampled["outflow_unknown"] == 0


def test_ths_mainnet_samples_are_independent_and_day_scoped(monkeypatch):
    clock = {"t": 1000.0}
    monkeypatch.setattr(wm, "_sample_now", lambda: clock["t"])
    monkeypatch.setattr(wm, "_f62_samples", {})
    monkeypatch.setattr(wm, "_f62_samples_day", "2026-11-13")
    monkeypatch.setattr(wm, "_ths_mainnet_samples", {})
    monkeypatch.setattr(wm, "_ths_mainnet_samples_day", "2026-11-13")

    assert wm.record_ths_mainnet("600001", 1.0e8, "2026-11-13") == {}
    clock["t"] += 300
    ths = wm.record_ths_mainnet("600001", 7.0e7, "2026-11-13")
    assert ths["main_delta_5m"] == -3.0e7

    clock["t"] += 300
    ths = wm.record_ths_mainnet("600001", 5.0e7, "2026-11-13")
    assert ths["main_delta_10m"] == -5.0e7

    # The Eastmoney store has no samples and is untouched by THS sampling.
    assert wm.record_f62("600001", 2.0e8, "2026-11-13") == {}

    # A new trading day resets only that source's own store.
    assert wm.record_ths_mainnet("600001", 9.0e7, "2026-11-14") == {}
    assert wm._ths_mainnet_samples["600001"][0][1] == 9.0e7


def test_ths_fallback_fills_only_missing_windows_and_discloses_source():
    row = _row(
        main_delta_5m=None, main_delta_10m=None, main_delta_10m_prev=None,
    )
    wm.merge_fallback_deltas(row, {
        "main_delta_5m": -6.0e7,
        "main_delta_10m": -3.0e7,
        "main_delta_10m_prev": -1.0e7,
    })
    assert row["main_delta_5m"] == -6.0e7
    assert row["main_delta_10m"] == -3.0e7
    assert row["main_delta_10m_prev"] == -1.0e7
    assert row["main_delta_source"] == "ths_dde_sample"

    partial = _row(
        main_delta_5m=-5.0e7, main_delta_10m=None, main_delta_10m_prev=None,
    )
    wm.merge_fallback_deltas(partial, {
        "main_delta_5m": -9.0e7,
        "main_delta_10m": -3.0e7,
        "main_delta_10m_prev": -1.0e7,
    })
    assert partial["main_delta_5m"] == -5.0e7
    assert partial["main_delta_10m"] == -3.0e7
    assert partial["main_delta_source"] == "mixed"

    complete = _row()
    wm.merge_fallback_deltas(complete, {
        "main_delta_5m": -9.0e7,
        "main_delta_10m": -9.0e7,
        "main_delta_10m_prev": -9.0e7,
    })
    assert complete["main_delta_source"] == "eastmoney"
    assert complete["main_delta_5m"] == -1.0e6


def test_ths_alert_sampler_is_gated_by_intraday_window(monkeypatch):
    requested = []
    monkeypatch.setattr(
        wm, "_ths_mainnet_map",
        lambda today: requested.append(today) or {"600001": 1.0},
    )
    assert wm._sample_ths_mainnet_for_alerts(
        {"generated_at": "2026-11-13T10:00:00+08:00"}, "2026-11-13"
    ) == {"600001": 1.0}
    assert wm._sample_ths_mainnet_for_alerts(
        {"generated_at": "2026-11-13T09:39:00+08:00"}, "2026-11-13"
    ) is None
    assert requested == ["2026-11-13"]


def test_outflow_gate_uses_shanghai_time_even_under_utc(monkeypatch):
    monkeypatch.setenv("TZ", "UTC")
    assert wm._outflow_gate_open({"generated_at": "2026-11-13T10:00:00+08:00"})
    assert wm._outflow_gate_open({"generated_at": "2026-11-13T02:00:00Z"})
    assert wm._outflow_gate_open({"generated_at": "2026-11-13T10:00:00"})
    assert not wm._outflow_gate_open({"generated_at": "2026-11-13T09:39:00+08:00"})


def test_internal_metrics_are_not_manual_rule_metrics():
    assert wr.INTERNAL_METRIC_KEYS.isdisjoint(wr.METRIC_KEYS)
    with pytest.raises(ValueError):
        wr._validate_payload(
            {"code": "600001", "kind": "threshold", "severity": "important",
             "direction": "down", "metric": "outflow_10m_confirmed", "op": ">=",
             "value": 1}
        )


def test_internal_outflow_rules_sync_and_follow_watchlist():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    wr.ensure_tables(conn)
    wr.sync_outflow_rules(conn, ["600001", "600002"])
    rules = wr.load_rules(conn)
    assert {rule["id"] for rule in rules} == {
        "auto:outflow:10m:600001", "auto:outflow:5m:600001",
        "auto:outflow:gap:600001", "auto:outflow:10m:600002",
        "auto:outflow:5m:600002", "auto:outflow:gap:600002",
    }
    by_id = {rule["id"]: rule for rule in rules}
    assert by_id["auto:outflow:5m:600001"]["severity"] == "urgent"
    assert by_id["auto:outflow:5m:600001"]["cooldown_s"] == 600
    assert by_id["auto:outflow:10m:600001"]["severity"] == "important"
    assert by_id["auto:outflow:gap:600001"]["metric"] == "outflow_unknown"

    conn.execute("UPDATE watch_rules SET enabled=0 WHERE id='auto:outflow:10m:600001'")
    conn.commit()
    wr.sync_outflow_rules(conn, ["600002"])
    remaining = {rule["id"] for rule in wr.load_rules(conn)}
    assert "auto:outflow:10m:600001" not in remaining
    assert "auto:outflow:5m:600001" not in remaining


def test_internal_rule_toggle_survives_watchlist_sync(tmp_path, monkeypatch):
    path = tmp_path / "toggle.db"
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    wr.ensure_tables(conn)
    wr.sync_outflow_rules(conn, ["600001"])
    def open_rule_conn():
        connection = sqlite3.connect(path)
        connection.row_factory = sqlite3.Row
        return connection

    monkeypatch.setattr(wr, "get_conn", open_rule_conn)

    disabled = wr.patch_manual_rule(
        "auto:outflow:10m:600001", {"enabled": 0}
    )
    assert disabled["enabled"] == 0
    wr.sync_outflow_rules(conn, ["600001"])
    assert wr.get_rule("auto:outflow:10m:600001")["enabled"] == 0

    with pytest.raises(PermissionError):
        wr.patch_manual_rule(
            "auto:outflow:10m:600001", {"enabled": 1, "value": 2.0}
        )
    with pytest.raises(PermissionError):
        wr.delete_manual_rule("auto:outflow:10m:600001")
    conn.close()
def test_evaluate_accepts_internal_metrics_only_for_internal_rules():
    rules = wr.internal_outflow_rules("600001")
    row = _row(
        main_delta_5m=-6.0e7,
        main_delta_10m=-3.0e7,
        main_delta_10m_prev=-1.0e7,
        main_net=-3.5e8,
        main_net_pct=-4.0,
        outflow_10m_confirmed=1,
        outflow_5m_escape=1,
        outflow_unknown=0,
    )
    probes, skips = wr.evaluate_watch_rules([row], rules, {"is_trading_day": True, "session": "morning"})
    fired = {probe["rule_id"]: probe["triggered"] for probe in probes}
    assert fired["auto:outflow:10m:600001"] is True
    assert fired["auto:outflow:5m:600001"] is True
    assert fired["auto:outflow:gap:600001"] is False
    assert not skips
    details = {probe["rule_id"]: probe.get("detail") for probe in probes}
    assert details["auto:outflow:10m:600001"] == "当日主力 -3.50亿"
    assert details["auto:outflow:5m:600001"] == "近5分 -0.60亿"


def test_internal_events_dispatch_through_existing_feishu_chain(tmp_path, monkeypatch):
    path = tmp_path / "outflow.db"
    monkeypatch.setattr(db, "DB_PATH", str(path))
    db.init_db()

    def open_conn():
        connection = sqlite3.connect(path)
        connection.row_factory = sqlite3.Row
        return connection

    conn = open_conn()
    wr.ensure_tables(conn)
    wr.sync_outflow_rules(conn, ["600001"])
    row = _row(
        main_delta_5m=-6.0e7,
        main_delta_10m=-3.0e7,
        main_delta_10m_prev=-1.0e7,
        main_net=-3.5e8,
        main_net_pct=-4.0,
    )
    row.update(wm.classify_stock_outflow(row))
    epoch = int(datetime(2026, 11, 13, 10, 0, tzinfo=CN).timestamp())
    monkeypatch.setattr(wr.time, "time", lambda: epoch)
    section, _ = wr.build_rule_section(
        wr.load_rules(conn), [row], {}, conn,
        {"trade_date": "2026-11-13", "is_trading_day": True, "session": "morning"},
    )
    assert len(section["rule_events"]) == 2

    monkeypatch.setattr(dispatcher, "get_conn", open_conn)
    monkeypatch.setattr(intraday_alerts, "get_conn", open_conn)
    monkeypatch.setattr(
        intraday_alerts, "_push_feishu_result", lambda message: (True, "")
    )
    monkeypatch.setenv("FEISHU_WEBHOOK_URL", "test")
    snapshot = {
        "today": "2026-11-13",
        "generated_at": "2026-11-13T10:00:01+08:00",
        "stocks": [row],
    }
    urgent = dispatcher.dispatch_watch_feishu_alerts(
        datetime(2026, 11, 13, 10, 0, 1, tzinfo=CN), lambda: snapshot
    )
    important = dispatcher.dispatch_watch_feishu_alerts(
        datetime(2026, 11, 13, 10, 5, tzinfo=CN), lambda: snapshot
    )
    conn.close()
    assert urgent["urgent"] == 1
    assert important["important"] == 1
    with sqlite3.connect(path) as check:
        states = check.execute(
            "SELECT alert_key, status FROM intraday_alert_state "
            "WHERE alert_key LIKE 'watch_rule:%' ORDER BY alert_key"
        ).fetchall()
    assert len(states) == 2
    assert all(status == "sent" for _, status in states)


def test_unknown_gap_event_does_not_claim_a_flow_direction():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    wr.ensure_tables(conn)
    rules = wr.internal_outflow_rules("600001")
    row = _row(
        main_delta_5m=None,
        main_delta_10m=None,
        main_delta_10m_prev=None,
        outflow_unknown=1,
    )
    section, _ = wr.build_rule_section(
        rules, [row], {}, conn,
        {"trade_date": "2026-11-13", "is_trading_day": True, "session": "morning"},
    )
    assert len(section["rule_events"]) == 1
    event = section["rule_events"][0]
    assert event["rule_id"] == "auto:outflow:gap:600001"
    assert event["detail"] == "5/10分钟主力增量判不了"
    assert "流出" not in event["detail"]
