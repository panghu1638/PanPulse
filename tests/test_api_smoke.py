"""API 冒烟测试：本地写防护（require_local_write）+ 行情 GET 的正常/降级路径。

所有 Tushare/网络函数均被 monkeypatch 打桩，测试不产生任何真实网络请求。
"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import db
import main
import stocks_api
import tushare_client
from fastapi.testclient import TestClient

WRITE_HEADERS = {"X-Stock-Review-Client": "decision-workbench"}
# 2026-10-30 审查 C1：无浏览器头的本机脚本写请求须持代理密钥（conftest 注入 env）
from local_security import PROXY_SECRET_HEADER, _PROXY_SECRET
if _PROXY_SECRET:
    WRITE_HEADERS[PROXY_SECRET_HEADER] = _PROXY_SECRET
POOL_ITEM = {"review_date": "2026-07-24", "symbol": "600519", "name": "测试股"}


@pytest.fixture()
def client(tmp_path, monkeypatch):
    """独立临时数据库 + 不触发 lifespan（避免启动后台快照调度器）。

    peer 指定回环地址：remote_readonly_guard 按 socket 判定本机/远程，
    TestClient 默认 peer 是 "testclient"，会被当成远程设备整体只读。
    交易日解析打桩（2026-10-15 flaky 根治）：/pool 写路由的
    _resolve_pool_trade_date 会真连 tushare trade_cal，限流/闪断时返回
    None → 400，test_local_write_* 随网络状态轮换假红——echo 桩让任意
    输入日都算已发布交易日，走 200 主路径。
    """
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "reviews.db"))
    monkeypatch.setattr(
        tushare_client, "resolve_calendar_trade_date",
        lambda date_iso=None: (date_iso or "").replace("-", "") or "20260101",
    )
    db.init_db()
    return TestClient(main.app, client=("127.0.0.1", 50000))


@pytest.fixture()
def remote_client(tmp_path, monkeypatch):
    """模拟局域网远程设备（非回环 socket）直连 :8000。"""
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "reviews.db"))
    monkeypatch.setattr(
        tushare_client, "resolve_calendar_trade_date",
        lambda date_iso=None: (date_iso or "").replace("-", "") or "20260101",
    )
    db.init_db()
    return TestClient(main.app, client=("192.168.1.23", 50000))


# ---------------- 本地写防护 ----------------

def test_write_without_marker_or_origin_rejected(client):
    """没有工作台标识、也没有 Origin 的浏览器外写请求必须被拒。

    2026-10-30 审查 C1 后：无浏览器头的写先被 remote_readonly_guard 的
    代理密钥校验拦下（远程只读文案），到不了 require_local_write。"""
    response = client.post("/api/reviews/pool", json=POOL_ITEM)
    assert response.status_code == 403
    assert "远程访问只读" in response.json()["detail"]


def test_write_from_foreign_origin_rejected(client):
    """携带非本地来源 Origin 的跨站写请求必须被拒（即使带了标识头）。

    remote_readonly_guard 中间件先于路由依赖执行：loopback socket 上出现
    非本地 host 的浏览器 Origin/Referer 属于"远程代理写入"，按远程只读拒绝。
    """
    response = client.post(
        "/api/reviews/pool",
        json=POOL_ITEM,
        headers={**WRITE_HEADERS, "Origin": "https://evil.example"},
    )
    assert response.status_code == 403
    assert "远程访问只读" in response.json()["detail"]


# ---------------- 远程只读门禁（remote_readonly_guard） ----------------

def test_remote_socket_write_rejected_even_with_marker(remote_client):
    """非回环 socket（局域网设备直连 :8000）写请求一律只读，伪造标识头也没用。"""
    response = remote_client.post(
        "/api/reviews/pool",
        json=POOL_ITEM,
        headers=WRITE_HEADERS,
    )
    assert response.status_code == 403
    assert "远程访问只读" in response.json()["detail"]


def test_remote_socket_get_always_allowed(remote_client, monkeypatch):
    """远程设备只读浏览：GET 永远放行。"""
    response = remote_client.get("/api/reviews?limit=5")
    assert response.status_code == 200


def test_loopback_with_remote_host_origin_rejected(client):
    """经本机 Next 代理的同源写入：Origin host 非本机（如远程主机名）→ 拒绝。"""
    response = client.post(
        "/api/reviews/pool",
        json=POOL_ITEM,
        headers={"Origin": "http://mac-mini.local:3000"},
    )
    assert response.status_code == 403
    assert "远程访问只读" in response.json()["detail"]


def test_screener_write_without_marker_rejected(client):
    response = client.post("/api/screeners", json={"name": "冒烟选股器"})
    assert response.status_code == 403


def test_review_delete_without_marker_rejected(client):
    response = client.delete("/api/reviews/1")
    assert response.status_code == 403


@pytest.mark.external_data
def test_local_write_with_marker_succeeds(client):
    """本地工具/脚本路径：显式标识头即可写入。"""
    response = client.post("/api/reviews/pool", json=POOL_ITEM, headers=WRITE_HEADERS)
    assert response.status_code == 200
    assert response.json()["symbol"] == "600519"


@pytest.mark.external_data
def test_local_write_with_allowed_origin_succeeds(client):
    """前端路径：浏览器自动附带的本地工作台 Origin 即可写入（无需标识头）。"""
    response = client.post(
        "/api/reviews/pool",
        json=POOL_ITEM,
        headers={"Origin": "http://localhost:3000"},
    )
    assert response.status_code == 200
    assert response.json()["symbol"] == "600519"


def test_screener_write_with_allowed_origin_succeeds(client):
    response = client.post(
        "/api/screeners",
        json={"name": "冒烟选股器"},
        headers={"Origin": "http://127.0.0.1:3000"},
    )
    assert response.status_code == 200
    assert response.json()["name"] == "冒烟选股器"


def test_get_routes_do_not_require_marker(client):
    """读路由不受写防护影响。"""
    response = client.get("/api/reviews?limit=5")
    assert response.status_code == 200
    assert response.json() == []


def test_hot_money_refresh_requires_local_marker(client):
    response = client.post("/api/stocks/market/hot-money/refresh?date=2026-07-29")

    assert response.status_code == 403


def test_hot_money_refresh_runs_for_local_client(client, monkeypatch):
    import hot_money

    expected = {
        "trade_date": "2026-07-29",
        "capture": {"state": "ready"},
    }
    monkeypatch.setattr(
        hot_money, "refresh_hot_money_overview", lambda date, lookback: expected,
    )

    response = client.post(
        "/api/stocks/market/hot-money/refresh?date=2026-07-29&lookback=6",
        headers=WRITE_HEADERS,
    )

    assert response.status_code == 200
    assert response.json() == expected


# ---------------- 行情 GET：正常与降级路径 ----------------

def test_market_overview_ok(client, monkeypatch):
    fake = {"trade_date": "2026-07-24", "up": 3000, "down": 2000, "amount_yi": 15000.0}
    monkeypatch.setattr(
        stocks_api.tc, "get_market_overview_resilient", lambda date=None: fake,
    )
    response = client.get("/api/stocks/market/overview")
    assert response.status_code == 200
    assert response.json()["trade_date"] == "2026-07-24"


def test_market_overview_degraded_returns_fixed_message(client, monkeypatch):
    """数据源彻底不可用时返回固定文案，不回传内部异常细节。"""

    def boom(date=None):
        raise RuntimeError("tushare token invalid deadbeef-internal-secret")

    monkeypatch.setattr(stocks_api.tc, "get_market_overview_resilient", boom)
    response = client.get("/api/stocks/market/overview")
    assert response.status_code == 500
    detail = response.json()["detail"]
    assert detail == "获取市场概览失败，请稍后重试"
    assert "deadbeef" not in detail


def test_kline_ok(client, monkeypatch):
    bars = [{"date": "2026-07-24", "open": 10.0, "close": 10.5,
             "high": 10.6, "low": 9.9, "vol": 12345.0, "amount": 6789.0}]
    monkeypatch.setattr(
        stocks_api.tc, "get_kline", lambda symbol, days=120, date_iso=None: bars,
    )
    response = client.get("/api/stocks/600519/kline?days=30")
    assert response.status_code == 200
    assert response.json()[0]["close"] == 10.5


# ---------------- 部署验证端点 ----------------

def test_health_endpoint_reports_service_sha(client):
    """部署验证（2026-10-15 联审）：/api/health 报 git SHA + 进程启动时刻。

    单仓库自部署、无外部消费方，语义化版本号无意义；SHA 带可选 -dirty
    脏标记（仓库无 .git 或 git 不可用时退 unknown）。
    """
    response = client.get("/api/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["service"] == "stock-review-api"
    import re
    assert re.fullmatch(r"[0-9a-f]{7,12}(-dirty)?|unknown", body["sha"])
    assert "started_at" in body and body["started_at"]
