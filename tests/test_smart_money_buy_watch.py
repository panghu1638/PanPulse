"""聪明钱买进观察提醒：市场确认 + 个股资金结构契约。"""
import inspect
import sqlite3
from datetime import datetime

import db
import intraday_alerts
import main
import scheduler_health
import smart_money_buy_watch as alert


DAY = "2026-11-13"


def _row(**overrides):
    row = {
        "code": "600001",
        "name": "样例",
        "price": 10.0,
        "pct_chg": 3.0,
        "amount": 2.0e9,
        "main_net": 1.5e8,
        "main_net_pct": 7.5,
        "super_large_net": 9.0e7,
        "small_net": -5.0e7,
        "board_flow_window_yi": 2.0,
        "avg_dev_pct": 0.2,
        "flow_days": [
            {"date": "2026-11-11", "main_net": 1.0e8},
            {"date": "2026-11-12", "main_net": 1.2e8},
            {"date": DAY, "main_net": 1.5e8},
        ],
    }
    row.update(overrides)
    return row


def test_requires_all_smart_money_legs():
    passing = alert.select_buy_watch([_row()])
    assert [item["code"] for item in passing] == ["600001"]

    rejects = {
        "fund_absent": {"main_net": None},
        "fund_ratio": {"main_net": 1.5e8, "main_net_pct": 4.0},
        "elg_share": {"super_large_net": 5.0e7},
        "retail_absorb": {"small_net": 1.0e7},
        "sector_outflow": {"board_flow_window_yi": -0.1},
        "overheated": {"pct_chg": 8.0},
        "below_avg": {"avg_dev_pct": -0.1},
        "short_history": {"flow_days": []},
    }
    for reason, overrides in rejects.items():
        assert alert.select_buy_watch([_row(**overrides)]) == [], reason


def test_market_gate_requires_fund_feedback_confirm():
    assert alert.market_gate_open({"stage": "inflow_confirm"})
    assert not alert.market_gate_open({"stage": "overheat"})
    assert not alert.market_gate_open(None)


def test_message_is_watch_only_and_has_failure_conditions():
    message = alert.format_message(DAY, [_row(), _row(code="600002", name="二号")])
    assert "BUY_WATCH" in message
    assert "回踩确认" in message
    assert "失效" in message
    assert "不是交易指令" in message
    assert "买入" not in message


def test_run_check_dedupes_and_uses_feishu_state(tmp_path, monkeypatch):
    path = tmp_path / "alerts.db"
    monkeypatch.setattr(db, "DB_PATH", str(path))
    db.init_db()

    def open_conn():
        connection = sqlite3.connect(path)
        connection.row_factory = sqlite3.Row
        return connection

    monkeypatch.setattr(alert, "get_conn", open_conn)
    monkeypatch.setattr(intraday_alerts, "get_conn", open_conn)
    monkeypatch.setattr(
        intraday_alerts, "_push_feishu_result", lambda message: (True, "")
    )
    monkeypatch.setenv("FEISHU_WEBHOOK_URL", "test")
    monkeypatch.setattr(
        alert, "build_fund_feedback", lambda trade_date, now: {"stage": "inflow_confirm"}
    )
    monkeypatch.setattr(alert, "get_watchlist_snapshot", lambda: {"stocks": [_row()]})

    first = alert.run_check()
    second = alert.run_check()
    assert first == {"candidates": 1, "pushed": "send"}
    assert second == {"candidates": 1, "pushed": "noop"}

    with sqlite3.connect(path) as check:
        rows = check.execute(
            "SELECT status FROM intraday_alert_state WHERE alert_key='smart_money_buy_watch'"
        ).fetchall()
    assert rows == [("sent",)]


def test_scheduler_registration_and_health_chain():
    assert "run_smart_money_buy_watch_scheduler(stop_event)" in inspect.getsource(main.lifespan)
    assert scheduler_health.EXPECTED_PERIOD_MINUTES["smart_money_buy_watch"] == 10
    assert "smart_money_buy_watch" in scheduler_health.ALERT_CHAINS


def test_scheduler_window_covers_market_confirm_window():
    assert alert._due(datetime(2026, 11, 13, 10, 20))
    assert alert._due(datetime(2026, 11, 13, 11, 30))
    assert not alert._due(datetime(2026, 11, 13, 11, 31))
    assert not alert._due(datetime(2026, 11, 13, 12, 0))
    assert not alert._due(datetime(2026, 11, 13, 12, 59))
    assert alert._due(datetime(2026, 11, 13, 13, 0))
    assert alert._due(datetime(2026, 11, 13, 13, 59))
    assert not alert._due(datetime(2026, 11, 13, 10, 19))
    assert not alert._due(datetime(2026, 11, 13, 14, 0))
