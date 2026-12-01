"""三池打包接口 /market/limit-pools-bundle 单测（2026-09-10 方案3）。

验证三件事：
- 三池与快照共用同一次交易日解析（9:25 切日瞬间不错配）；
- prev_trade_date 走交易日历（请求日语义），日历失败不毁主数据；
- 东财断供时单方向走本地存档兜底。

所有 Tushare/网络函数均被 monkeypatch 打桩，测试不产生任何真实网络请求。
"""
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))


@pytest.fixture()
def client(tmp_path, monkeypatch):
    import db
    import main

    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "reviews.db"))
    db.init_db()
    # peer 指定回环地址：remote_readonly_guard 按 socket 判定本机/远程
    return TestClient(main.app, client=("127.0.0.1", 50000))


def _fake_pool(trade_iso: str, direction: str) -> dict:
    return {
        "trade_date": trade_iso,
        "direction": direction,
        "total": 1,
        "stocks": [
            {
                "symbol": "600000",
                "ts_code": "600000.SH",
                "name": "测试股",
                "industry": "银行",
                "price": 10.0,
                "pct_chg": 10.0,
                "amount_yi": 1.0,
                "turnover_pct": 5.0,
                "sealed_amount_yi": 1.0,
                "streak": 1,
            }
        ],
        "source": "em",
    }


@pytest.fixture()
def stubbed(monkeypatch):
    """打桩行情/日历/快照，并返回解析调用计数器。"""
    import stocks_api
    import tushare_client as tc
    import limit_pool_snapshots

    resolve_calls = []

    def fake_resolve(date=None, force=False, now=None):
        resolve_calls.append(date)
        return "20260910"

    monkeypatch.setattr(tc, "resolve_live_trade_date", fake_resolve)
    monkeypatch.setattr(tc, "resolve_calendar_trade_date", lambda date_iso=None: "20260909")

    def fake_get_pool(date_iso=None, direction="up", limit=200):
        return _fake_pool("2026-09-10", direction)

    monkeypatch.setattr(tc, "get_market_limit_pool", fake_get_pool)
    overlay_calls = []
    monkeypatch.setattr(stocks_api, "_overlay_limit_pool_boards", lambda pool: overlay_calls.append(pool.get("direction")))
    monkeypatch.setattr(
        limit_pool_snapshots, "get_snapshot_view",
        lambda td, cb=None: {"trade_date": td, "latest_bucket": None, "buckets": []},
    )
    return {"resolve_calls": resolve_calls, "overlay_calls": overlay_calls}


def test_bundle_returns_three_pools_snapshots_and_prev(client, stubbed):
    response = client.get("/api/stocks/market/limit-pools-bundle?date=2026-09-10")
    assert response.status_code == 200
    body = response.json()
    # 三池共用同一次交易日解析：整包只有一个 trade_date，与各池一致
    assert body["trade_date"] == "2026-09-10"
    assert body["up"]["trade_date"] == "2026-09-10"
    assert body["down"]["trade_date"] == "2026-09-10"
    assert body["broken"]["trade_date"] == "2026-09-10"
    # prev_trade_date = 请求日的上一开市日（交易日历口径）
    assert body["prev_trade_date"] == "2026-09-09"
    assert body["snapshots"]["trade_date"] == "2026-09-10"
    assert body["up"]["total"] == 1 and body["down"]["total"] == 1 and body["broken"]["total"] == 1
    # up 池板块富化只跑一次
    assert stubbed["overlay_calls"] == ["up"]
    # 定格分组键三池都有（无竞价档/无概念 → 回退东财行业）
    for direction in ("up", "down", "broken"):
        assert body[direction]["stocks"][0]["digest_board"] == "银行"


def test_bundle_resolves_trade_date_once(client, stubbed):
    """三池+快照同源：交易日解析只发生一次（原三请求各自解析，9:25 边界可错配）。"""
    client.get("/api/stocks/market/limit-pools-bundle?date=2026-09-10")
    assert len(stubbed["resolve_calls"]) == 1


def test_bundle_em_failure_falls_back_to_archive(client, stubbed, monkeypatch):
    """东财断供（历史日期超出回看窗口）：单方向回退本地存档，整包仍 200。"""
    import stocks_api
    import tushare_client as tc

    def broken_pool(date_iso=None, direction="up", limit=200):
        if direction == "broken":
            raise RuntimeError("em down")
        return _fake_pool("2026-09-10", direction)

    monkeypatch.setattr(tc, "get_market_limit_pool", broken_pool)
    monkeypatch.setattr(
        stocks_api, "_archived_limit_pool_fallback",
        lambda date, direction, limit: {
            "trade_date": "2026-09-10", "direction": direction, "total": 0,
            "stocks": [], "source": "local_archive",
        },
    )
    response = client.get("/api/stocks/market/limit-pools-bundle?date=2026-09-10")
    assert response.status_code == 200
    body = response.json()
    assert body["broken"]["source"] == "local_archive"
    assert body["up"]["source"] == "em"


def test_bundle_prev_calendar_failure_keeps_response(client, stubbed, monkeypatch):
    """日历查询失败只缺省 prev_trade_date，不毁三池主数据。"""
    import tushare_client as tc

    def boom(date_iso=None):
        raise RuntimeError("trade_cal down")

    monkeypatch.setattr(tc, "resolve_calendar_trade_date", boom)
    response = client.get("/api/stocks/market/limit-pools-bundle?date=2026-09-10")
    assert response.status_code == 200
    assert response.json()["prev_trade_date"] == ""


def test_limit_pool_endpoint_carries_prev_trade_date(client, stubbed):
    """单池端点同样带 prev_trade_date（竞价预演锚定日，方案2）。"""
    response = client.get("/api/stocks/market/limit-pool?date=2026-09-10&direction=up")
    assert response.status_code == 200
    body = response.json()
    assert body["trade_date"] == "2026-09-10"
    assert body["prev_trade_date"] == "2026-09-09"
