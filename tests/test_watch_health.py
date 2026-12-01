# -*- coding: utf-8 -*-
"""盯单体检面板（2026-11-10 P1）：五层证据只摆事实、逐层独立兜底、不下结论。"""
import sqlite3

import pytest

import watch_health as wh

TODAY = "2026-11-10"


def _row(**kw):
    base = {
        "code": "600001", "name": "甲", "price": 10.5, "industry": "白酒", "board_code": "BK0001",
        "pct_chg": 1.3, "board_pct": -1.8, "excess": 3.1, "board_flow_window_yi": 2.3,
        "speed_5m": -0.4, "volume_ratio": 2.5, "commit_ratio": -12.0, "float_mv": 50e8,
        "verdict": {"verdict": "doubt", "votes": {"flow": 0}, "branch": "normal", "hhmm": "10:30", "price": 10.5},
        "flow_days": [
            {"date": "2026-11-05", "main_net": 1e7},
            {"date": "2026-11-06", "main_net": -3e7},
            {"date": "2026-11-07", "main_net": -5e7},
            {"date": TODAY, "main_net": 1e7},
        ],
    }
    base.update(kw)
    return base


@pytest.fixture()
def conn_factory(tmp_path):
    path = tmp_path / "h.db"
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE reviews (id INTEGER PRIMARY KEY, symbol TEXT, review_date TEXT, position_status TEXT,
            holding_cost REAL, stop_price REAL, entry_date TEXT, max_holding_days INTEGER, logic_status TEXT);
        CREATE TABLE sector_decision_history (trade_date TEXT, sector TEXT, decision_state TEXT,
            decision_label TEXT, board_code TEXT, evidence TEXT);
    """)
    conn.commit()
    conn.close()

    def factory():
        c = sqlite3.connect(path)
        c.row_factory = sqlite3.Row
        return c
    return factory


def _exec(factory, sql, *args):
    c = factory()
    c.execute(sql, args)
    c.commit()
    c.close()


def _build(factory, row=None, **kw):
    snapshot = {"stocks": [row or _row()]}
    defaults = dict(
        snapshot=snapshot, conn_factory=factory, today=TODAY,
        trade_dates_after=lambda d, n: ["2026-11-07", "2026-11-10", "2026-11-11"],
        market_verdict=lambda: {"posture": "只做核心", "phase_label": "分歧", "effective_permission": "trial"},
        sentiment=lambda d: {"available": True, "factor": 0.5, "factor_reasons": ["退潮"]},
    )
    defaults.update(kw)
    return wh.build_health("600001", **defaults)


def test_not_in_watchlist_raises_lookup(conn_factory):
    with pytest.raises(LookupError):
        wh.build_health("999999", snapshot={"stocks": [_row()]}, conn_factory=conn_factory, today=TODAY)


def test_flow_layer_last_three_days_with_float_pct(conn_factory):
    flow = _build(conn_factory)["flow"]
    assert flow["status"] == "ok"
    assert [d["date"] for d in flow["days"]] == ["2026-11-06", "2026-11-07", TODAY]
    assert flow["days"][0]["float_pct"] == pytest.approx(-0.6)       # −0.3亿 ÷ 50亿流通盘
    assert [d["live"] for d in flow["days"]] == [False, False, True]


def test_flow_layer_missing_when_no_history(conn_factory):
    flow = _build(conn_factory, _row(flow_days=[]))["flow"]
    assert flow["status"] == "missing"


def test_not_holding_when_no_review(conn_factory):
    holding = _build(conn_factory)["holding"]
    assert holding == {"status": "ok", "held": False}


def test_holding_layer_uses_latest_review(conn_factory):
    _exec(conn_factory, "INSERT INTO reviews VALUES (1,'600001','2026-11-06','holding',10.0,9.8,'2026-11-06',2,'valid')")
    _exec(conn_factory, "INSERT INTO reviews VALUES (2,'600001','2026-11-07','holding',10.0,10.2,'2026-11-06',2,'weakened')")
    holding = _build(conn_factory)["holding"]
    assert holding["held"] is True
    assert holding["cost"] == 10.0 and holding["stop"] == 10.2
    assert holding["pnl_pct"] == pytest.approx(5.0)
    assert holding["stop_gap_pct"] == pytest.approx(round((10.2 / 10.5 - 1) * 100, 2))
    assert holding["holding_days"] == 3                               # 11-06、11-07、11-10
    assert holding["max_holding_days"] == 2
    assert holding["logic_status"] == "weakened"


def test_latest_review_closed_means_not_holding(conn_factory):
    _exec(conn_factory, "INSERT INTO reviews VALUES (1,'600001','2026-11-06','holding',10.0,9.8,'2026-11-06',2,'valid')")
    _exec(conn_factory, "INSERT INTO reviews VALUES (2,'600001','2026-11-07','closed',10.0,9.8,'2026-11-06',2,'valid')")
    assert _build(conn_factory)["holding"]["held"] is False


def test_holding_days_none_without_calendar(conn_factory):
    _exec(conn_factory, "INSERT INTO reviews VALUES (1,'600001','2026-11-06','holding',10.0,9.8,'2026-11-06',2,'valid')")
    holding = _build(conn_factory, trade_dates_after=lambda d, n: [])["holding"]
    assert holding["holding_days"] is None                            # 缺日历不臆造


def test_sector_decision_matches_board_code(conn_factory):
    _exec(conn_factory, "INSERT INTO sector_decision_history VALUES ('2026-11-07','白酒','retreat','主动撤退','BK0001','x')")
    _exec(conn_factory, "INSERT INTO sector_decision_history VALUES ('2026-11-10','白酒','reflow','主动回流','BK0001','y')")
    sector = _build(conn_factory)["sector"]
    assert sector["status"] == "ok"
    assert sector["board_pct"] == -1.8 and sector["excess"] == 3.1 and sector["board_flow_window_yi"] == 2.3
    assert sector["decision"] == {"sector": "白酒", "label": "主动回流", "state": "reflow",
                                  "date": "2026-11-10", "evidence": "y"}


def _family_row(industry="元件"):
    return _row(industry=industry, board_code=None)


def test_sector_decision_aggregates_family_when_no_exact_match(conn_factory):
    """2026-11-11 线上实测：元件 被随手配到同族第一条 AI芯片——改为家族聚合并列出成员。"""
    _exec(conn_factory, "INSERT INTO sector_decision_history VALUES ('2026-11-10','AI芯片','reflow','轮动强势','BK1127','')")
    _exec(conn_factory, "INSERT INTO sector_decision_history VALUES ('2026-11-10','半导体','mainline','主线','BK2','')")
    decision = _build(conn_factory, _family_row())["sector"]["decision"]
    assert decision["sector"] == "半导体电子族"
    assert decision["state"] == "mainline" and decision["label"] == "主线"
    assert decision["evidence"] == "族内：AI芯片 轮动强势、半导体 主线"


def test_sector_decision_family_split_is_explicit(conn_factory):
    _exec(conn_factory, "INSERT INTO sector_decision_history VALUES ('2026-11-10','AI芯片','reflow','轮动强势','BK1127','')")
    _exec(conn_factory, "INSERT INTO sector_decision_history VALUES ('2026-11-10','半导体','repair','修复','BK2','')")
    _exec(conn_factory, "INSERT INTO sector_decision_history VALUES ('2026-11-10','消费电子','retreat','主动撤退','BK3','')")
    decision = _build(conn_factory, _family_row())["sector"]["decision"]
    assert decision["label"] == "族内分歧" and decision["state"] == ""


def test_sector_decision_exact_name_beats_family(conn_factory):
    _exec(conn_factory, "INSERT INTO sector_decision_history VALUES ('2026-11-10','AI芯片','retreat','主动撤退','BK1127','')")
    _exec(conn_factory, "INSERT INTO sector_decision_history VALUES ('2026-11-10','元件','reflow','轮动强势','BK9','e')")
    decision = _build(conn_factory, _family_row())["sector"]["decision"]
    assert decision["sector"] == "元件" and decision["label"] == "轮动强势"


def test_today_follows_snapshot_not_host_timezone(conn_factory):
    """后端进程跑在美西时区，快照按北京时间——「今天·盘中」必须跟快照的 today 走。"""
    snapshot = {"today": TODAY, "stocks": [_row()]}
    out = wh.build_health("600001", snapshot=snapshot, conn_factory=conn_factory,
                          trade_dates_after=lambda d, n: [], market_verdict=lambda: {},
                          sentiment=lambda d: {"available": False})
    assert [d["live"] for d in out["flow"]["days"]] == [False, False, True]
    assert out["generated_at"].endswith("+08:00")


def test_sector_decision_null_when_unmatched(conn_factory):
    _exec(conn_factory, "INSERT INTO sector_decision_history VALUES ('2026-11-10','半导体','reflow','主动回流','BK9','')")
    assert _build(conn_factory)["sector"]["decision"] is None


def test_intraday_layer_passes_verdict_through(conn_factory):
    intraday = _build(conn_factory)["intraday"]
    assert intraday["verdict"]["verdict"] == "doubt"
    assert intraday["speed_5m"] == -0.4 and intraday["volume_ratio"] == 2.5 and intraday["commit_ratio"] == -12.0


def test_market_layer(conn_factory):
    market = _build(conn_factory)["market"]
    assert market["status"] == "ok"
    assert market["posture"] == "只做核心" and market["phase_label"] == "分歧"
    assert market["sentiment"]["factor"] == 0.5


def test_default_sentiment_uses_latest_closed_day(monkeypatch):
    """盘中当日情绪档未收：退回最近已收档日并带出日期，不再整层缺档。"""
    import sentiment_cycle

    monkeypatch.setattr(sentiment_cycle, "get_opening_dashboard",
                        lambda d: {"trade_date": "2026-11-07", "sentiment": {"pool": 50}})
    monkeypatch.setattr(sentiment_cycle, "cycle_cap_factor", lambda snap, d: (0.5, [f"退潮@{d}"]))
    assert wh._default_sentiment(TODAY) == {"available": True, "trade_date": "2026-11-07",
                                            "factor": 0.5, "factor_reasons": ["退潮@2026-11-07"]}


def test_default_sentiment_failure_is_explicit(monkeypatch):
    import sentiment_cycle

    def boom(d):
        raise ValueError("情绪日档缺失")
    monkeypatch.setattr(sentiment_cycle, "get_opening_dashboard", boom)
    assert wh._default_sentiment(TODAY) == {"available": False, "reason": "情绪日档缺失"}


def test_one_layer_failure_does_not_break_others(conn_factory):
    def boom():
        raise RuntimeError("大盘源断")
    out = _build(conn_factory, market_verdict=boom)
    assert out["market"]["status"] == "missing"
    assert "大盘源断" in out["market"]["reason"]
    assert out["flow"]["status"] == "ok" and out["sector"]["status"] == "ok"


def test_reviews_table_absent_marks_holding_missing(tmp_path):
    def factory():
        c = sqlite3.connect(tmp_path / "empty.db")
        c.row_factory = sqlite3.Row
        return c
    out = _build(factory)
    assert out["holding"]["status"] == "missing"
    assert out["sector"]["status"] == "ok" and out["sector"]["decision"] is None


# ---------------------------------------------------------------- 路由

def _client():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    import watchlist_api

    app = FastAPI()
    app.include_router(watchlist_api.router, prefix="/api/watchlist")
    return TestClient(app)


def test_route_404_when_not_in_watchlist(monkeypatch):
    def missing(code):
        raise LookupError(f"{code} 不在自选")
    monkeypatch.setattr(wh, "build_health", missing)
    resp = _client().get("/api/watchlist/health/600001")
    assert resp.status_code == 404


def test_route_rejects_bad_code():
    assert _client().get("/api/watchlist/health/abc").status_code == 400


def test_route_returns_payload(monkeypatch):
    monkeypatch.setattr(wh, "build_health", lambda code: {"code": code, "flow": {"status": "ok"}})
    resp = _client().get("/api/watchlist/health/600001")
    assert resp.status_code == 200 and resp.json()["code"] == "600001"
