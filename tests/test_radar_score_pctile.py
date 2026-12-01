"""板块雷达截面百分位 score_pctile（11-04-radar-score-percentile）。

绝对分各分项 clamp 到 0-100，大涨日资金/价格大面积顶格（2026-11-04：27/20 板），≥60 的 41 板
只有 18 种分数，半导体设备(+15.22%) 77 分 < CRO(+6.32%) 81 分。score_pctile 对截断前原始分项
做截面百分位再按原权重加权；score 及其下游（02/作战计划/生命周期/领涨阈值）不变（D5）。
"""
import copy
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import db  # noqa: E402
import flow_acceleration  # noqa: E402
import main  # noqa: E402
import radar_ledger  # noqa: E402
import sector_history  # noqa: E402
import sector_radar_scoring as srs  # noqa: E402
import stocks_api  # noqa: E402
import tushare_client  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

# ---------------- 回归锁：改动前采样的绝对分结果 ----------------

GOLDEN = [
    (
        {"today_net_yi": 12.0, "five_day_net_yi": 30.0, "ten_day_net_yi": 50.0, "amount_yi": 120.0,
         "pct_chg": 3.0, "up_ratio": 78.0, "turnover_pct": 8.0, "state": "sustained_inflow", "is_dynamic": True},
        {"today_net_yi": 2.0, "score": 48},
        (88, "launch", "mainline"),
        [("flow_rate", 100.0, 25.0), ("flow_delta", 100.0, 20.0), ("price", 80.0, 12.0),
         ("breadth", 78.0, 11.7), ("continuity", 85.0, 12.8), ("turnover", 64.0, 6.4)],
    ),
    (
        {"today_net_yi": -8.0, "five_day_net_yi": -20.0, "ten_day_net_yi": -5.0, "amount_yi": 90.0,
         "pct_chg": -2.5, "up_ratio": 20.0, "turnover_pct": 3.0, "state": "active_retreat"},
        None,
        (14, "retreat", "risk"),
        [("flow_rate", 0.0, 0.0), ("price", 25.0, 4.7), ("breadth", 20.0, 3.8),
         ("continuity", 15.0, 2.8), ("turnover", 24.0, 3.0)],
    ),
    (
        {"today_net_yi": 5.0, "amount_yi": 60.0, "pct_chg": 1.2, "up_ratio": 65.0, "state": "profit_taking"},
        {"today_net_yi": 6.0, "score": 66},
        (63, "divergence", "risk"),
        [("flow_rate", 100.0, 33.3), ("flow_delta", 16.7, 4.4), ("price", 62.0, 12.4), ("breadth", 65.0, 13.0)],
    ),
    (
        {"today_net_yi": 30.0, "five_day_net_yi": 10.0, "amount_yi": 200.0, "pct_chg": 12.0,
         "up_ratio": 100.0, "turnover_pct": 15.0, "state": "active_reflow"},
        {"today_net_yi": 1.0, "score": 70},
        (96, "strengthening", "mainline"),
        [("flow_rate", 100.0, 25.0), ("flow_delta", 100.0, 20.0), ("price", 100.0, 15.0),
         ("breadth", 100.0, 15.0), ("continuity", 72.0, 10.8), ("turnover", 100.0, 10.0)],
    ),
]


@pytest.mark.parametrize("item,previous,expected,breakdown", GOLDEN)
def test_absolute_score_unchanged(item, previous, expected, breakdown):
    scored = srs._score_direct_sector_item(item, previous)
    assert (scored["score"], scored["lifecycle"], scored["decision_state"]) == expected
    assert [(b["key"], b["value"], b["contribution"]) for b in scored["score_breakdown"]] == breakdown


# ---------------- attach_score_pctile ----------------

def _board(code, **raw):
    base = {"board_code": code, "sector": code, "score": 80}
    base.update(raw)
    return base


def _by_code(snapshot):
    return {item["board_code"]: item for item in snapshot["items"]}


def test_capped_boards_ordered_by_raw_values():
    snap = {"items": [
        _board("SEMI", pct_chg=15.22, flow_rate_pct=8.95, flow_delta_yi=4.0, amount_yi=100.0, up_ratio=100.0,
               five_day_net_yi=5.0, ten_day_net_yi=5.0, turnover_pct=13.0),
        _board("CRO", pct_chg=6.32, flow_rate_pct=5.46, flow_delta_yi=3.0, amount_yi=100.0, up_ratio=98.1,
               five_day_net_yi=5.0, ten_day_net_yi=5.0, turnover_pct=13.0),
        _board("BANK", pct_chg=0.4, flow_rate_pct=-1.0, flow_delta_yi=-2.0, amount_yi=100.0, up_ratio=40.0,
               five_day_net_yi=-5.0, ten_day_net_yi=-5.0, turnover_pct=1.0),
    ]}
    out = _by_code(srs.attach_score_pctile(snap))
    assert out["SEMI"]["score_pctile"] > out["CRO"]["score_pctile"] > out["BANK"]["score_pctile"]
    assert all(0 <= item["score_pctile"] <= 100 for item in out.values())
    assert out["BANK"]["score_pctile"] == 0


def test_missing_components_do_not_dilute():
    snap = {"items": [
        _board("A", pct_chg=5.0),
        _board("B", pct_chg=1.0, up_ratio=10.0),
        _board("C", pct_chg=3.0, up_ratio=90.0),
    ]}
    out = _by_code(srs.attach_score_pctile(snap))
    assert out["A"]["score_pctile"] == 100  # 只有价格分项，且价格最高
    assert out["B"]["score_pctile"] == 0


def test_single_board_and_empty_components():
    assert srs.attach_score_pctile({"items": [_board("A", pct_chg=1.0)]})["items"][0]["score_pctile"] == 50
    assert srs.attach_score_pctile({"items": [_board("A")]})["items"][0]["score_pctile"] is None


def test_attach_is_pure_and_idempotent():
    snap = {"trade_date": "2026-11-04", "items": [_board("A", pct_chg=1.0), _board("B", pct_chg=2.0)]}
    before = copy.deepcopy(snap)
    once = srs.attach_score_pctile(snap)
    twice = srs.attach_score_pctile(once)
    assert snap == before
    assert [i["score_pctile"] for i in once["items"]] == [i["score_pctile"] for i in twice["items"]]
    assert [i["score"] for i in once["items"]] == [80, 80]


def test_empty_snapshot_passthrough():
    assert srs.attach_score_pctile({}) == {}
    assert srs.attach_score_pctile({"items": []}) == {"items": []}


# ---------------- 路由挂载 ----------------

ARCHIVE = {
    "trade_date": "2026-10-30", "status": "ready", "generated_at": "2026-10-30T15:02:00+08:00",
    "items": [_board("BK1", pct_chg=3.0), _board("BK2", pct_chg=1.0)],
}
LIVE = {"trade_date": "2026-10-30", "status": "ready", "generated_at": "x",
        "items": [_board("BK3", pct_chg=2.0), _board("BK4", pct_chg=4.0)]}


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "reviews.db"))
    monkeypatch.setattr(tushare_client, "resolve_calendar_trade_date",
                        lambda date_iso=None: (date_iso or "2026-11-03").replace("-", ""))
    monkeypatch.setattr(flow_acceleration, "annotate_radar_snapshot", lambda snap, through: snap)
    monkeypatch.setattr(radar_ledger, "get_sector_mainline_stats", lambda: None)
    monkeypatch.setattr(sector_history, "list_sector_close_snapshots", lambda start="", end="": [ARCHIVE])
    monkeypatch.setattr(stocks_api.tc.market_sources, "build_source_routing", lambda snap: [])
    monkeypatch.setattr(stocks_api.tc, "get_technology_flow_7d",
                        lambda date=None: {"trade_date": "2026-10-30", "direct_sector_funds": LIVE, "source_routing": []})
    db.init_db()
    return TestClient(main.app, client=("127.0.0.1", 50000))


def test_route_attaches_pctile_for_live_and_close(client):
    for params in ({"date": "2026-10-30"}, {"date": "2026-10-30", "basis": "close"}):
        body = client.get("/api/stocks/market/technology-flow-7d", params=params).json()
        items = body["direct_sector_funds"]["items"]
        assert items and all("score_pctile" in item for item in items)
    closed = client.get("/api/stocks/market/technology-flow-7d", params={"date": "2026-10-30", "basis": "close"}).json()
    by = {i["board_code"]: i["score_pctile"] for i in closed["direct_sector_funds"]["items"]}
    assert by == {"BK1": 100, "BK2": 0}


def test_route_survives_pctile_failure(client, monkeypatch):
    def boom(snapshot):
        raise RuntimeError("boom")

    monkeypatch.setattr(srs, "attach_score_pctile", boom)
    resp = client.get("/api/stocks/market/technology-flow-7d", params={"date": "2026-10-30"})
    assert resp.status_code == 200
    assert all("score_pctile" not in item for item in resp.json()["direct_sector_funds"]["items"])
