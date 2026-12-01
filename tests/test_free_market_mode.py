"""无 TUSHARE_TOKEN 免费公开源模式与按需注册提示契约测试（全部离线）。"""
from __future__ import annotations

from unittest import mock

import pytest
from fastapi.testclient import TestClient


def test_import_main_and_health_without_tushare_token(monkeypatch):
    monkeypatch.setenv("TUSHARE_TOKEN", "")
    import tushare_client as tc

    assert tc.has_tushare_token() is False

    import main

    client = TestClient(main.app, client=("127.0.0.1", 50000))
    resp = client.get("/api/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


def test_free_mode_search_quote_kline_and_index(monkeypatch):
    monkeypatch.setenv("TUSHARE_TOKEN", "")
    import free_market_sources as fms
    import tushare_client as tc

    tc._cache.clear()
    monkeypatch.setattr(
        fms,
        "free_get_trade_dates",
        lambda target, limit=30: ["20261127", "20261130"],
    )
    monkeypatch.setattr(
        fms,
        "free_search_stocks",
        lambda kw, limit=20: [
            {
                "ts_code": "600519.SH",
                "symbol": "600519",
                "name": "贵州茅台",
                "area": "",
                "industry": "",
                "asset_type": "stock",
            }
        ],
    )
    monkeypatch.setattr(
        fms,
        "free_get_quote",
        lambda sym, td: {
            "symbol": "600519",
            "name": "贵州茅台",
            "asset_type": "stock",
            "trade_date": "2026-11-30",
            "open": 1465.0,
            "high": 1490.0,
            "low": 1456.36,
            "close": 1465.5,
            "pre_close": 1472.36,
            "change": -6.86,
            "pct_chg": -0.47,
            "amount_yuan": 7007969842.0,
            "vol_lots": 47754.0,
            "turnover_rate": 0.38,
            "pe": 22.3,
            "pb": 6.76,
            "total_mv": 183199500.0,
            "circ_mv": 183199500.0,
        },
    )
    monkeypatch.setattr(
        fms,
        "free_get_kline",
        lambda sym, days=120, end_compact=None, is_index=False: [
            {
                "date": "2026-11-27",
                "open": 1469.99,
                "close": 1472.36,
                "high": 1481.41,
                "low": 1452.99,
                "vol": 39808.0,
                "amount": 586100.0,
            },
            {
                "date": "2026-11-30",
                "open": 1465.0,
                "close": 1465.5,
                "high": 1490.0,
                "low": 1456.36,
                "vol": 47754.0,
                "amount": 700796.98,
            },
        ],
    )

    assert tc.resolve_trade_date("2026-11-30") == "20261130"
    assert tc.search_stocks("600519")[0]["name"] == "贵州茅台"
    assert tc.get_quote("600519", "2026-11-30")["close"] == 1465.5
    assert len(tc.get_kline("600519", 2, "2026-11-30")) == 2
    assert len(tc.get_index_daily("000001.SH", 2, "2026-11-30")) == 2


def test_moneyflow_returns_503_with_tushare_guide_when_free_source_unavailable(monkeypatch):
    monkeypatch.setenv("TUSHARE_TOKEN", "")
    import free_market_sources as fms
    import main
    import tushare_client as tc

    tc._cache.clear()
    monkeypatch.setattr(fms, "free_get_trade_dates", lambda target, limit=30: ["20261130"])
    monkeypatch.setattr(fms, "free_get_etf_list", lambda: __import__("pandas").DataFrame(columns=["ts_code"]))
    monkeypatch.setattr(fms, "free_get_moneyflow", lambda sym, days, end: None)

    with pytest.raises(tc.TushareTokenRequiredError, match="TUSHARE_TOKEN"):
        tc.get_moneyflow("600519", 5, "2026-11-30")

    client = TestClient(main.app, client=("127.0.0.1", 50000))
    resp = client.get("/api/stocks/600519/moneyflow?days=5&date=2026-11-30")
    assert resp.status_code == 503
    assert "TUSHARE_TOKEN" in resp.json()["detail"]


def test_lazy_pro_raises_without_token_and_respects_patch_and_init_once(monkeypatch):
    monkeypatch.setenv("TUSHARE_TOKEN", "")
    import tushare_client as tc

    proxy = tc._LazyProClient()
    with pytest.raises(tc.TushareTokenRequiredError, match="TUSHARE_TOKEN"):
        proxy.daily(trade_date="20261130")

    with mock.patch.object(tc.pro, "daily", return_value="patched") as mocked:
        assert tc.pro.daily(trade_date="20261130") == "patched"
        mocked.assert_called_once()

    monkeypatch.setenv("TUSHARE_TOKEN", "fake-token-for-unit-test")
    with mock.patch.object(tc.ts, "set_token") as set_tok, mock.patch.object(
        tc.ts, "pro_api", return_value=mock.MagicMock()
    ) as pro_api:
        proxy2 = tc._LazyProClient()
        proxy2.daily(trade_date="20261130")
        proxy2.stock_basic(exchange="")
        set_tok.assert_called_once_with("fake-token-for-unit-test")
        pro_api.assert_called_once_with("fake-token-for-unit-test")


def test_eastmoney_clist_paginates_all_pages_and_rejects_partial(monkeypatch):
    import free_market_sources as fms

    fms._EM_CLIST_COOLDOWN_UNTIL = 0.0
    calls: list[tuple[str, str]] = []

    def fake_get_json(url, *, params=None, timeout=5.0):
        host = url.split("/api/")[0]
        pn = str((params or {}).get("pn"))
        calls.append((host, pn))
        # 第一个主机第一页返回 total=250 但只给100行，第二页断流，应视为不完整并切到下一个主机
        if host == fms._EASTMONEY_HOSTS[0]:
            if pn == "1":
                return {"data": {"total": 250, "diff": [{"f12": f"{i:06d}"} for i in range(100)]}}
            raise RuntimeError("disconnected mid-pagination")
        if host == fms._EASTMONEY_HOSTS[1]:
            if pn == "1":
                return {"data": {"total": 250, "diff": [{"f12": f"{i:06d}"} for i in range(100)]}}
            if pn == "2":
                return {"data": {"total": 250, "diff": [{"f12": f"{i:06d}"} for i in range(100, 200)]}}
            if pn == "3":
                return {"data": {"total": 250, "diff": [{"f12": f"{i:06d}"} for i in range(200, 250)]}}
        raise RuntimeError("unused host")

    monkeypatch.setattr(fms, "_get_json", fake_get_json)
    rows = fms._fetch_eastmoney_clist("m:0+t:6", "f12")
    assert len(rows) == 250
    assert (fms._EASTMONEY_HOSTS[1], "3") in calls


def test_free_kline_falls_back_to_sina_when_em_and_tx_fail(monkeypatch):
    import free_market_sources as fms

    fms._EM_HIS_COOLDOWN_UNTIL = 0.0
    fms._TX_KLINE_COOLDOWN_UNTIL = 0.0

    monkeypatch.setattr(fms.emhttp, "get_json_first_ok", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("em down")))
    monkeypatch.setattr(fms, "_get_json", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("tx 501")))

    class _FakeResp:
        def raise_for_status(self):
            return None

        def json(self):
            return [
                {"day": "2026-11-27", "open": "1469.99", "high": "1481.41", "low": "1452.99", "close": "1472.36", "volume": "3980800"},
                {"day": "2026-11-30", "open": "1465.00", "high": "1490.00", "low": "1456.36", "close": "1465.50", "volume": "4775400"},
            ]

    class _FakeSession:
        trust_env = False

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, *args, **kwargs):
            return _FakeResp()

    monkeypatch.setattr(fms, "_new_session", lambda: _FakeSession())
    bars = fms.free_get_kline("600519.SH", days=2, end_compact="20261130")
    assert len(bars) == 2
    assert bars[-1]["date"] == "2026-11-30"
    assert bars[-1]["close"] == 1465.5
    assert bars[-1]["vol"] == 47754.0


def test_free_quote_never_spoofs_historical_date_and_empty_stock_list_not_cached(monkeypatch):
    monkeypatch.setenv("TUSHARE_TOKEN", "")
    import pandas as pd
    import free_market_sources as fms
    import tushare_client as tc

    monkeypatch.setattr(
        fms,
        "free_fetch_tx_quote_raw",
        lambda sym: {"symbol": "600519", "name": "贵州茅台", "trade_date": "2026-11-30", "close": 1465.5},
    )
    monkeypatch.setattr(fms, "free_get_kline", lambda *a, **kw: [])
    # 请求历史日 2026-11-10 且无 K 线时，绝不能用 2026-11-30 的快照冒充
    assert fms.free_get_quote("600519", "20261110") is None

    # 东财 clist 首页空时不能触发 UnboundLocalError
    fms._EM_CLIST_COOLDOWN_UNTIL = 0.0
    monkeypatch.setattr(fms, "_get_json", lambda *a, **kw: {"data": {"total": 0, "diff": []}})
    assert fms._fetch_eastmoney_clist("m:0+t:6", "f12") == []

    # _get_stock_list 返回空时不能被缓存 24 小时
    tc._stock_list = None
    tc._stock_list_ts = 0
    monkeypatch.setattr(fms, "free_get_stock_list", lambda: pd.DataFrame(columns=["ts_code", "symbol", "name", "area", "industry", "list_date"]))
    empty_df = tc._get_stock_list()
    assert len(empty_df) == 0
    assert tc._stock_list is None


def test_stock_indicators_handles_none_and_zero_vol_and_maintenance_empty_db(monkeypatch, tmp_path):
    monkeypatch.setenv("TUSHARE_TOKEN", "")
    import sqlite3
    import stock_indicators
    import maintenance
    import tushare_client as tc

    # 零成交量 / None 成交量不能产生 inf 导致 JSON 崩溃
    fake_bars = [
        {"date": f"2026-11-{i+1:02d}", "open": 10.0, "close": 10.2, "high": 10.3, "low": 9.9, "vol": 0.0 if i < 6 else None, "amount": 0.0}
        for i in range(10)
    ]
    monkeypatch.setattr(tc, "get_kline", lambda *a, **kw: fake_bars)
    res = stock_indicators.get_stock_indicators("600519", days=10, date_iso="2026-11-10")
    assert res["count"] == 10
    assert all(item["vol_multiple"] is None for item in res["items"])

    # 全新空库执行 run_retention_cleanup 不抛 no such table
    db_file = tmp_path / "empty.db"
    sqlite3.connect(db_file).close()
    monkeypatch.setattr(maintenance, "DB_PATH", str(db_file))
    assert maintenance.run_retention_cleanup() == {}


def test_screener_scan_returns_503_on_missing_token_and_masks_internal_errors(monkeypatch, tmp_path):
    monkeypatch.setenv("TUSHARE_TOKEN", "")
    import db
    import main
    import sector_screener
    import tushare_client as tc
    from local_security import PROXY_SECRET_HEADER, _PROXY_SECRET

    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "reviews.db"))
    db.init_db()
    headers = {"X-Stock-Review-Client": "decision-workbench"}
    if _PROXY_SECRET:
        headers[PROXY_SECRET_HEADER] = _PROXY_SECRET

    monkeypatch.setattr(tc, "resolve_trade_date", lambda *a, **kw: "20261130")
    monkeypatch.setattr(
        sector_screener,
        "sync_sector_today",
        lambda *a, **kw: (_ for _ in ()).throw(tc.TushareTokenRequiredError(tc.TUSHARE_TOKEN_GUIDE)),
    )
    client = TestClient(main.app, client=("127.0.0.1", 50000))
    r1 = client.post("/api/screeners/scan/sector?date=2026-11-30", headers=headers)
    assert r1.status_code == 503
    assert "TUSHARE_TOKEN" in r1.json()["detail"]

    monkeypatch.setattr(
        sector_screener,
        "sync_sector_today",
        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("secret internal path /tmp/x")),
    )
    r2 = client.post("/api/screeners/scan/sector?date=2026-11-30", headers=headers)
    assert r2.status_code == 500
    assert "/tmp/x" not in r2.json()["detail"]


def test_dxc_refresh_returns_503_on_missing_token_and_masks_internal_errors(monkeypatch):
    monkeypatch.setenv("TUSHARE_TOKEN", "")
    import main
    import dxc_screener
    import tushare_client as tc
    from local_security import PROXY_SECRET_HEADER, _PROXY_SECRET

    headers = {"X-Stock-Review-Client": "decision-workbench"}
    if _PROXY_SECRET:
        headers[PROXY_SECRET_HEADER] = _PROXY_SECRET
    client = TestClient(main.app, client=("127.0.0.1", 50001))

    monkeypatch.setattr(
        dxc_screener, "sync_dxc",
        lambda: (_ for _ in ()).throw(tc.TushareTokenRequiredError(tc.TUSHARE_TOKEN_GUIDE)),
    )
    r1 = client.post("/api/screeners/dxc/refresh", headers=headers)
    assert r1.status_code == 503
    assert "TUSHARE_TOKEN" in r1.json()["detail"]

    monkeypatch.setattr(
        dxc_screener, "sync_dxc",
        lambda: (_ for _ in ()).throw(RuntimeError("secret internal path /tmp/x")),
    )
    r2 = client.post("/api/screeners/dxc/refresh", headers=headers)
    assert r2.status_code == 500
    assert "/tmp/x" not in r2.json()["detail"]
    assert "打新底仓刷新失败" in r2.json()["detail"]
