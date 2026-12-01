"""盘面总览收盘口径（2026-11-03 用户拍板：总览是复盘页，全部用收盘后数据）。

/market/sector-radar 与 /market/technology-flow-7d 的可选参数 basis=close：
有 T 日收盘档就用收盘档替换东财直连快照，无档走原路径；不传 basis 行为不变。
"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import db
import flow_acceleration
import main
import radar_ledger
import sector_history
import stocks_api
import tushare_client
from fastapi.testclient import TestClient

ARCHIVE = {
    "trade_date": "2026-10-30",
    "status": "ready",
    "generated_at": "2026-10-30T15:02:00+08:00",
    "items": [{"sector": "电池", "board_code": "BK1033", "side": "technology"}],
}
LIVE = {"trade_date": "2026-10-30", "status": "unavailable", "items": [], "generated_at": "x"}


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "reviews.db"))
    monkeypatch.setattr(
        tushare_client, "resolve_calendar_trade_date",
        lambda date_iso=None: (date_iso or "2026-11-03").replace("-", ""),
    )
    monkeypatch.setattr(flow_acceleration, "annotate_radar_snapshot", lambda snap, through: snap)
    monkeypatch.setattr(radar_ledger, "get_sector_mainline_stats", lambda: None)
    db.init_db()
    return TestClient(main.app, client=("127.0.0.1", 50000))


def _patch_sources(monkeypatch, archives):
    calls = {"live": 0}

    def live(trade_date, latest, force_refresh=False):
        calls["live"] += 1
        return LIVE

    monkeypatch.setattr(stocks_api.tc.market_sources, "get_eastmoney_sector_fund_snapshot", live)
    monkeypatch.setattr(sector_history, "list_sector_close_snapshots", lambda start="", end="": archives)
    return calls


def test_get_close_snapshot_exact_date_only(monkeypatch):
    monkeypatch.setattr(sector_history, "list_sector_close_snapshots", lambda start="", end="": [
        {**ARCHIVE, "trade_date": "2026-10-29"},
    ])
    # 邻近日不顶包
    assert sector_history.get_close_snapshot("2026-10-30") is None
    monkeypatch.setattr(sector_history, "list_sector_close_snapshots", lambda start="", end="": [ARCHIVE])
    assert sector_history.get_close_snapshot("2026-10-30")["generated_at"] == ARCHIVE["generated_at"]


def test_sector_radar_close_basis_uses_archive(client, monkeypatch):
    calls = _patch_sources(monkeypatch, [ARCHIVE])
    body = client.get("/api/stocks/market/sector-radar", params={"date": "2026-10-30", "basis": "close"}).json()
    assert body["basis"] == "close_archive"
    assert body["items"][0]["board_code"] == "BK1033"
    assert calls["live"] == 0


def test_sector_radar_close_basis_without_archive_falls_back(client, monkeypatch):
    calls = _patch_sources(monkeypatch, [])
    body = client.get("/api/stocks/market/sector-radar", params={"date": "2026-10-30", "basis": "close"}).json()
    assert body["status"] == "unavailable"
    assert "basis" not in body
    assert calls["live"] == 1


def test_sector_radar_default_ignores_archive(client, monkeypatch):
    calls = _patch_sources(monkeypatch, [ARCHIVE])
    body = client.get("/api/stocks/market/sector-radar", params={"date": "2026-10-30"}).json()
    assert body["status"] == "unavailable"
    assert calls["live"] == 1


def test_technology_flow_close_basis_swaps_direct_snapshot(client, monkeypatch):
    _patch_sources(monkeypatch, [ARCHIVE])
    base = {"trade_date": "2026-10-30", "direct_sector_funds": LIVE, "source_routing": []}
    monkeypatch.setattr(stocks_api.tc, "get_technology_flow_7d", lambda date=None: dict(base))
    monkeypatch.setattr(stocks_api.tc.market_sources, "build_source_routing", lambda snap: [{"key": snap["status"]}])
    body = client.get("/api/stocks/market/technology-flow-7d", params={"date": "2026-10-30", "basis": "close"}).json()
    assert body["direct_sector_funds"]["basis"] == "close_archive"
    assert body["source_routing"] == [{"key": "ready"}]
    plain = client.get("/api/stocks/market/technology-flow-7d", params={"date": "2026-10-30"}).json()
    assert plain["direct_sector_funds"]["status"] == "unavailable"
