# -*- coding: utf-8 -*-
"""盯单页录入持仓（2026-11-10 P1.5）：走既有 POST /api/reviews 同一闸链，
体检面板据此识别持仓。payload 形状与 frontend/components/watch/holdingEntry.ts 一致。"""
import pytest
from fastapi.testclient import TestClient

import db
import main
import reviews_api
import watch_health as wh
from local_security import PROXY_SECRET_HEADER, _PROXY_SECRET

TODAY = "2026-11-10"
HEADERS = {"X-Stock-Review-Client": "decision-workbench"}
if _PROXY_SECRET:
    HEADERS[PROXY_SECRET_HEADER] = _PROXY_SECRET

HOLD = {
    "symbol": "600001", "name": "甲", "review_date": TODAY, "position_status": "holding",
    "next_action": "hold", "holding_cost": 10.0, "stop_price": 9.5, "initial_stop_price": 9.5,
    "entry_date": TODAY, "max_holding_days": 2, "logic_status": "valid",
}


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "reviews.db"))
    db.init_db()
    monkeypatch.setattr(reviews_api, "_resolve_pool_trade_date", lambda d: d)   # 不打真实日历
    return TestClient(main.app, client=("127.0.0.1", 50000))


def _held():
    snapshot = {"today": TODAY, "stocks": [{"code": "600001", "name": "甲", "price": 10.5, "flow_days": []}]}
    return wh.build_health("600001", snapshot=snapshot, conn_factory=db.get_conn,
                           trade_dates_after=lambda d, n: [], market_verdict=lambda: {},
                           sentiment=lambda d: {"available": False})["holding"]


def test_hold_payload_passes_gate_and_health_sees_it(client):
    resp = client.post("/api/reviews", json=HOLD, headers=HEADERS)
    assert resp.status_code == 200, resp.text
    holding = _held()
    assert holding["held"] is True and holding["cost"] == 10.0 and holding["stop"] == 9.5


def test_hold_without_stop_is_rejected_by_server(client):
    resp = client.post("/api/reviews", json={**HOLD, "stop_price": None, "initial_stop_price": None},
                       headers=HEADERS)
    assert resp.status_code == 400
    assert "防守价" in resp.json()["detail"]


def test_exit_payload_clears_holding(client):
    client.post("/api/reviews", json=HOLD, headers=HEADERS)
    exit_payload = {**HOLD, "position_status": "exited", "next_action": "sell", "exit_date": TODAY,
                    "exit_price": 10.5, "exit_reason": "manual"}
    resp = client.post("/api/reviews", json=exit_payload, headers=HEADERS)
    assert resp.status_code == 200, resp.text
    assert _held()["held"] is False


def test_health_reports_today_for_entry_form(client):
    snapshot = {"today": TODAY, "stocks": [{"code": "600001", "price": 10.0}]}
    out = wh.build_health("600001", snapshot=snapshot, conn_factory=db.get_conn,
                          trade_dates_after=lambda d, n: [], market_verdict=lambda: {},
                          sentiment=lambda d: {"available": False})
    assert out["today"] == TODAY
