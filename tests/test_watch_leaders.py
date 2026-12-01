# -*- coding: utf-8 -*-
"""板块龙头区（2026-11-03）：龙头选取纯函数 + 快照组装降级。"""
import sqlite3

import watch_leaders as wl


def _s(code, industry, streak=1, t="10:00:00", name=None):
    return {"symbol": code, "name": name or code, "industry": industry,
            "streak": streak, "first_limit_time": t}


def test_pick_leader_by_streak_then_first_seal():
    up = [
        _s("000001", "半导体", 2, "10:30:00"),
        _s("000002", "半导体", 3, "11:00:00"),
        _s("000003", "半导体", 3, "09:45:00"),
    ]
    leaders = wl.pick_leaders(up, [])
    assert [x["code"] for x in leaders] == ["000003"]
    assert leaders[0] == {"code": "000003", "name": "000003", "sector": "半导体",
                          "sector_count": 3, "streak": 3, "first_limit_time": "09:45:00",
                          "state": "sealed"}


def test_broken_highest_board_can_lead():
    up = [_s("000001", "军工", 1), _s("000002", "军工", 2)]
    broken = [_s("000009", "军工", 4, "09:31:00")]
    leaders = wl.pick_leaders(up, broken)
    assert leaders[0]["code"] == "000009" and leaders[0]["state"] == "broken"
    assert leaders[0]["sector_count"] == 2      # 家数只数涨停池


def test_sectors_need_two_limit_ups_and_cap_at_top():
    up = []
    for i in range(8):
        up += [_s(f"6000{i}1", f"板块{i}", 1, f"10:0{i}:00"), _s(f"6000{i}2", f"板块{i}", 1, "11:00:00")]
    up += [_s("600999", "板块X", 1)] * 3   # 3 家 → 排第一
    up += [_s("300001", "孤板", 5)]          # 只 1 家：不成线
    leaders = wl.pick_leaders(up, [], top=6)
    assert len(leaders) == 6
    assert leaders[0]["sector"] == "板块X"
    assert "孤板" not in {x["sector"] for x in leaders}
    # 同家数按板块最早首封排序
    assert [x["sector"] for x in leaders[1:]] == [f"板块{i}" for i in range(5)]


def test_missing_industry_or_time_handled():
    up = [_s("000001", ""), _s("000002", "AI", 2, None), _s("000003", "AI", 2, "13:00:00")]
    leaders = wl.pick_leaders(up, [])
    assert leaders[0]["code"] == "000003"   # 缺首封时刻排最后


def _offline_calendar(monkeypatch):
    import market_sources

    monkeypatch.setattr(market_sources, "_is_calendar_trading_day", lambda now: True)
    monkeypatch.setattr(market_sources, "_is_intraday_window", lambda now: True)


def test_leaders_snapshot_degrades_when_pool_down(monkeypatch):
    _offline_calendar(monkeypatch)
    wl._cache.update({"at": 0.0, "payload": None})
    monkeypatch.setattr(wl, "_load_pools", lambda: (_ for _ in ()).throw(RuntimeError("池挂了")))
    payload = wl.get_leaders_snapshot()
    assert payload["stocks"] == []
    assert payload["reason"] == "涨停池暂不可用"
    assert "limit_pool" in payload["source_gaps"]


def test_leaders_snapshot_assembles_rows(monkeypatch, tmp_path):
    import watchlist_monitor as wm

    _offline_calendar(monkeypatch)
    wl._cache.update({"at": 0.0, "payload": None})
    monkeypatch.setattr(wl, "_load_pools", lambda: (
        [_s("000002", "军工", 2, "09:40:00", "甲"), _s("000003", "军工", 1)], []))
    seen = {}

    def fake_assemble(watch, payload, today_iso, today_compact):
        seen["watch"] = watch
        return [w["code"] for w in watch], [
            {"code": w["code"], "name": w["name"], "signals": [], "suspended": False} for w in watch]
    monkeypatch.setattr(wm, "_assemble_rows", fake_assemble)
    db = tmp_path / "l.db"
    monkeypatch.setattr(wl, "get_conn", lambda: sqlite3.connect(db))

    payload = wl.get_leaders_snapshot()
    assert seen["watch"][0]["code"] == "000002"
    row = payload["stocks"][0]
    assert row["leader"]["sector"] == "军工" and row["leader"]["streak"] == 2
    assert payload["sectors"] == [{"name": "军工", "limit_count": 2}]


def test_api_routes_registered_before_dynamic_code_route():
    import watchlist_api

    paths = [r.path for r in watchlist_api.router.routes]
    assert paths.index("/leaders") < paths.index("/{code}")
    assert "/verdict-stats" in paths
