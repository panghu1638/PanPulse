"""指数分时端点单测（03 作战一屏阶段 2，2026-10-02；备源路径同日补）。

覆盖：三指数结构 / session 口径（live|closed 与 15:05 截界）/ 60s 缓存命中
（第二次不触网）/ 失败与跨日失配降级同构（degraded parity）/ 零补零 /
腾讯 minute 备源（东财失败→腾讯成功、混供标注、双失败降级）/ API 契约
与零真实网络（外呼封装全部打桩）。
"""

# PEP 604 注解惰性化（系统 python3.9 定义期求值兼容，CI 3.12 零影响）2026-10-17
from __future__ import annotations

import os
import sys
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

import pytest

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

os.environ.setdefault("TUSHARE_TOKEN", "test-token")  # main→tushare_client 链路需要

import index_trends  # noqa: E402

_CN_TZ = ZoneInfo("Asia/Shanghai")
DAY = "2026-10-02"
PREV_DAY = "2026-09-30"

# 五指数合成档：末日收 3250/10100/2079/2835/6180 → 涨跌幅 +1.56% / +1.00% / -1.00% / +0.53% / +3.00%
# （含 2026-12-08 新增上证50 000016.SH + 中证1000 000852.SH，大小盘剪刀差 +2.47%）
_DEFAULT_TRENDS = {
    "000001.SH": (DAY, [("09:30", 3205.0), ("10:30", 3218.0), ("15:00", 3250.0)], 3200.0),
    "399001.SZ": (DAY, [("09:30", 10020.0), ("10:30", 10060.0), ("15:00", 10100.0)], 10000.0),
    "399006.SZ": (DAY, [("09:30", 2115.0), ("10:30", 2098.0), ("15:00", 2079.0)], 2100.0),
    "000016.SH": (DAY, [("09:30", 2810.0), ("10:30", 2824.0), ("15:00", 2835.0)], 2820.0),
    "000852.SH": (DAY, [("09:30", 6020.0), ("10:30", 6110.0), ("15:00", 6180.0)], 6000.0),
}
_SECIDS = {code: secid for code, secid, _ in index_trends._INDEXES}
_TX_SYMBOLS = {index_trends._tx_symbol(code) for code in _DEFAULT_TRENDS}


def _trend_payload(day: str, points: list[tuple[str, float]], prev_close: float) -> dict:
    """trends2 合成载荷：行 "YYYY-MM-DD HH:MM,open,price,high,low,vol,amount,avg"。"""
    lines = [
        f"{day} {hhmm},{price},{price},{price + 1},{price - 1},120,1_000_000,{price}"
        for hhmm, price in points
    ]
    return {"data": {"preClose": prev_close, "trends": lines}}


def _tx_minute_payload(tx_symbol: str, day_compact: str, points: list[tuple[str, float]], prev_close: float) -> dict:
    """腾讯 minute 合成载荷（结构照贴 stock_indicators._fetch_tx_minute 的解析口径）：
    data.<symbol>.data.data 行 "HHMM 价格 成交量(手) 成交额(元)"；qt[4]=昨收。"""
    lines = [
        f"{hhmm.replace(':', '')} {price} 120 1000000" for hhmm, price in points
    ]
    return {
        "data": {
            tx_symbol: {
                "data": {"date": day_compact, "data": lines},
                "qt": {tx_symbol: [1, tx_symbol, "指数", points[-1][1], prev_close]},
            },
        },
    }


def _stub_emhttp(trends: dict, calls: list | None = None, tx: dict | None = None):
    """按 secid 分发的 get_json_first_ok 桩 + 按 code 分发的 get_json（腾讯备源）桩。

    - trends 缺该 secid → 东财源挂（该指数走备源）；
    - tx 缺该 code（默认整个备源不可用）→ 备源也挂（该指数进降级 reasons）。
    """
    @contextmanager
    def _ctx():
        def _dispatch(urls, params=None, **kwargs):
            if calls is not None:
                calls.append(params.get("secid") if isinstance(params, dict) else str(params))
            secid = (params or {}).get("secid", "")
            for code, (day, points, prev_close) in trends.items():
                if _SECIDS[code] == secid:
                    return _trend_payload(day, points, prev_close)
            raise RuntimeError(f"东财 trends2 全主机不可用: {secid}")

        def _dispatch_tx(url, params=None, **kwargs):
            code = (params or {}).get("code", "")
            for ts_code, (day_compact, points, prev_close) in (tx or {}).items():
                if index_trends._tx_symbol(ts_code) == code:
                    return _tx_minute_payload(code, day_compact, points, prev_close)
            raise RuntimeError(f"腾讯 minute 备源不可用: {code}")

        with mock.patch.object(index_trends.emhttp, "get_json_first_ok", side_effect=_dispatch), \
             mock.patch.object(index_trends.emhttp, "get_json", side_effect=_dispatch_tx):
            yield

    return _ctx()


@pytest.fixture(autouse=True)
def _fresh_cache(monkeypatch):
    """每用例独立缓存（防跨用例串档）；恢复时同样清空。"""
    monkeypatch.setattr(index_trends, "_cache", None)
    yield
    index_trends._cache = None


def _at(day: str, hhmm: str) -> datetime:
    return datetime.strptime(f"{day} {hhmm}", "%Y-%m-%d %H:%M").replace(tzinfo=_CN_TZ)


# ---------------- 三指数结构与 session 口径 ----------------

def test_full_payload_structure_live_session():
    with _stub_emhttp(_DEFAULT_TRENDS):
        body = index_trends.get_index_trends(now=_at(DAY, "10:30"))
    # 顶层字段锁定（完整与降级共用的同构锚点）
    assert set(body) == {
        "source", "source_note", "session", "trade_date",
        "indexes", "style_spread", "degraded", "generated_at",
    }
    assert body["source"] == "eastmoney"
    assert body["source_note"]
    assert body["degraded"] is None
    assert body["session"] == "live"
    assert body["trade_date"] == DAY
    assert [item["code"] for item in body["indexes"]] == [
        "000001.SH", "399001.SZ", "399006.SZ", "000016.SH", "000852.SH",
    ]
    assert [item["name"] for item in body["indexes"]] == ["上证指数", "深证成指", "创业板指", "上证50", "中证1000"]
    by_code = {item["code"]: item for item in body["indexes"]}
    for item in body["indexes"]:
        assert set(item) == {"code", "name", "points", "last", "avg", "prev_close", "pct_chg", "session"}
        assert item["session"] == "live"
        assert item["points"] == [
            {"t": hhmm, "price": price, "avg": round(price, 2)}
            for hhmm, price in _DEFAULT_TRENDS[item["code"]][1]
        ]
        assert item["last"] == item["points"][-1]["price"]
        assert item["avg"] == item["points"][-1]["avg"]
    # 涨跌幅按 last/prev_close 自算（红涨绿跌双色分支都覆盖）
    assert by_code["000001.SH"]["pct_chg"] == 1.56
    assert by_code["399001.SZ"]["pct_chg"] == 1.00
    assert by_code["399006.SZ"]["pct_chg"] == -1.00
    assert by_code["000016.SH"]["pct_chg"] == 0.53
    assert by_code["000852.SH"]["pct_chg"] == 3.00
    # 大小盘风格剪刀差：中证1000(+3.00) − 上证50(+0.53) = +2.47 → small_lead
    assert body["style_spread"]["spread_pct"] == 2.47
    assert body["style_spread"]["regime"] == "small_lead"


def test_closed_session_after_hours_same_day():
    """交易日盘后：trends2 返回当日全天线，session 切 closed（终态）。"""
    with _stub_emhttp(_DEFAULT_TRENDS):
        body = index_trends.get_index_trends(now=_at(DAY, "20:00"))
    assert body["session"] == "closed"
    assert body["trade_date"] == DAY
    assert all(item["session"] == "closed" for item in body["indexes"])
    assert body["degraded"] is None


def test_closed_session_non_trading_day_returns_latest_full_day():
    """非交易日（节假日/盘前）：源返回最近交易日全天线，session=closed。"""
    trends = {code: (PREV_DAY, points, prev) for code, (_, points, prev) in _DEFAULT_TRENDS.items()}
    with _stub_emhttp(trends):
        body = index_trends.get_index_trends(now=_at(DAY, "10:30"))
    assert body["session"] == "closed"
    assert body["trade_date"] == PREV_DAY
    assert body["degraded"] is None


def test_live_cutoff_boundary_1505():
    """15:05 截界：当日线 15:04 仍 live、15:06 起 closed（收盘缓冲后终态）。"""
    with _stub_emhttp(_DEFAULT_TRENDS):
        assert index_trends.get_index_trends(now=_at(DAY, "15:04"))["session"] == "live"
        index_trends._cache = None
        assert index_trends.get_index_trends(now=_at(DAY, "15:06"))["session"] == "closed"


# ---------------- 60s 缓存命中（第二次不触网） ----------------

def test_cache_hit_second_call_skips_network():
    calls: list = []
    with _stub_emhttp(_DEFAULT_TRENDS, calls):
        first = index_trends.get_index_trends(now=_at(DAY, "10:30"))
        assert len(calls) == 5  # 五指数各一次
        second = index_trends.get_index_trends(now=_at(DAY, "10:31"))
        assert len(calls) == 5  # TTL 内命中缓存，零新外呼
    assert second == first
    assert second["generated_at"] == first["generated_at"]  # 命中即回放，不重写时刻


def test_cache_expiry_refetches():
    calls: list = []
    with _stub_emhttp(_DEFAULT_TRENDS, calls):
        index_trends.get_index_trends(now=_at(DAY, "10:30"))
        # 人工过期（2026-10-18：0.0 在 macOS 上不是过期——本机
        # time.monotonic() 从进程启动计，测试进程只跑零点几秒，
        # now-0.0≈0.1<TTL 仍判新鲜；用 now-TTL-1 制造跨平台真过期）
        index_trends._cache = (
            time.monotonic() - index_trends._CACHE_TTL_SECONDS - 1,
            index_trends._cache[1],
        )
        index_trends.get_index_trends(now=_at(DAY, "10:32"))
        assert len(calls) == 10  # 过期后重拉五指数


# ---------------- 失败/失配降级（degraded parity + 零补零） ----------------

def test_degraded_on_single_index_failure_keeps_parity():
    """任一指数失败整条降级：不半指数混真，降级与完整负载同构。"""
    trends = {code: value for code, value in _DEFAULT_TRENDS.items() if code != "399001.SZ"}
    with _stub_emhttp(trends):
        body = index_trends.get_index_trends(now=_at(DAY, "10:30"))
    assert body["degraded"] is not None
    assert "399001.SZ:fetch_failed" in body["degraded"]["reasons"]
    assert body["degraded"]["reason"] == "399001.SZ:fetch_failed"
    assert body["degraded"]["note"]
    # degraded parity：与完整负载同字段；indexes 空=不半指数混真、不补零
    assert set(body) == {
        "source", "source_note", "session", "trade_date",
        "indexes", "style_spread", "degraded", "generated_at",
    }
    assert body["style_spread"] is None
    assert body["indexes"] == []
    assert body["trade_date"] == ""
    assert body["source"] == "eastmoney"  # 降级不丢 source（spec 实锤家族）
    assert body["source_note"]


def test_degraded_on_date_mismatch_no_cross_day_mixing():
    """三指数交易日不一致（单源滞留昨日）不许合成「大盘」，整条降级。"""
    trends = dict(_DEFAULT_TRENDS)
    trends["399006.SZ"] = (PREV_DAY, [("09:30", 2115.0), ("15:00", 2079.0)], 2100.0)
    with _stub_emhttp(trends):
        body = index_trends.get_index_trends(now=_at(DAY, "10:30"))
    assert body["degraded"] is not None
    assert any(r.startswith("date_mismatch:") for r in body["degraded"]["reasons"])
    assert body["indexes"] == []


def test_no_zero_fill_on_missing_prev_close_or_empty_trends():
    """preClose 缺失/非法、trends 空行：降级不补零（不伪造 0 昨收/空线成功）。"""
    broken = dict(_DEFAULT_TRENDS)
    broken["000001.SH"] = (DAY, [("09:30", 3205.0)], 0.0)  # preClose=0 → 涨跌幅不可算
    with _stub_emhttp(broken):
        body = index_trends.get_index_trends(now=_at(DAY, "10:30"))
    assert body["degraded"] is not None
    assert "000001.SH:fetch_failed" in body["degraded"]["reasons"]
    assert body["indexes"] == []

    index_trends._cache = None
    empty = dict(_DEFAULT_TRENDS)
    empty["399001.SZ"] = (DAY, [], 10000.0)  # 无可解析行
    with _stub_emhttp(empty):
        body = index_trends.get_index_trends(now=_at(DAY, "10:30"))
    assert body["degraded"] is not None
    assert "399001.SZ:fetch_failed" in body["degraded"]["reasons"]
    assert body["indexes"] == []


def test_degraded_short_negative_cache_blocks_storm_and_recovers_after_ttl():
    """降级走短负缓存（15s）：窗内防雪崩不重复触网，15s 过期后立即自愈（不钉死 60s）。"""
    calls: list = []
    with _stub_emhttp(_DEFAULT_TRENDS, calls):
        index_trends._cache = None
        # 先造一次降级（缓存为空、东财临时全挂；备源桩 tx=None 同样全挂）
        with mock.patch.object(
            index_trends.emhttp, "get_json_first_ok",
            side_effect=RuntimeError("TLS 掐连"),
        ):
            degraded_body = index_trends.get_index_trends(now=_at(DAY, "10:30"))
        assert degraded_body["degraded"] is not None
        assert calls == []  # 全挂桩下零成功外呼记录
        # 短负缓存窗内：后续调用直接复用降级快照，不再次轰炸上游
        suppressed = index_trends.get_index_trends(now=_at(DAY, "10:30"))
        assert suppressed["degraded"] is not None
        assert calls == []
        # 仅推进 15s 负缓存过期（远早于 60s 正常缓存）→ 立即重探并恢复
        index_trends._cache = (
            time.monotonic() - index_trends._DEGRADED_CACHE_TTL_SECONDS - 1,
            index_trends._cache[1],
        )
        recovered = index_trends.get_index_trends(now=_at(DAY, "10:30"))
    assert recovered["degraded"] is None
    assert len(recovered["indexes"]) == 5
    assert len(calls) == 5  # 恢复轮重新触网五指数


# ---------------- 腾讯 minute 备源（2026-10-02 阶段 2 遗留拍板）----------------

def _tx_archive(day: str) -> dict:
    """腾讯备源三指数合成档（行/昨收结构与个股 _fetch_tx_minute 先例同款）。"""
    compact = day.replace("-", "")
    return {
        code: (compact, points, prev_close)
        for code, (_, points, prev_close) in _DEFAULT_TRENDS.items()
    }


def test_tencent_backup_when_eastmoney_fully_down():
    """东财掐连（urllib 全挂）→ 腾讯备源整条接管：source 标注 tencent。"""
    with _stub_emhttp({}, tx=_tx_archive(DAY)):
        body = index_trends.get_index_trends(now=_at(DAY, "10:30"))
    assert body["degraded"] is None
    assert body["source"] == "tencent"
    assert body["source_note"].startswith("腾讯 minute")
    assert body["trade_date"] == DAY
    assert [item["code"] for item in body["indexes"]] == [
        "000001.SH", "399001.SZ", "399006.SZ", "000016.SH", "000852.SH",
    ]
    # 备源线点与涨跌幅（3205→3250 / 昨收 3200 → +1.56%，与东财档同结论）
    sh = body["indexes"][0]
    assert sh["points"][0] == {"t": "09:30", "price": 3205.0, "avg": 3205.0}
    assert sh["last"] == 3250.0
    assert sh["pct_chg"] == 1.56


def test_mixed_sources_labelled_when_partial_fallback():
    """部分指数走备源：混供标注 eastmoney+tencent，交易日一致仍可合成。"""
    em_ok = {code: value for code, value in _DEFAULT_TRENDS.items() if code != "399006.SZ"}
    with _stub_emhttp(em_ok, tx=_tx_archive(DAY)):
        body = index_trends.get_index_trends(now=_at(DAY, "10:30"))
    assert body["degraded"] is None
    assert body["source"] == "eastmoney+tencent"
    assert body["trade_date"] == DAY
    assert len(body["indexes"]) == 5


def test_double_failure_degrades_with_source_field_kept():
    """东财+腾讯双失败：整条降级（degraded parity，source 字段不丢）。"""
    with _stub_emhttp({}):
        body = index_trends.get_index_trends(now=_at(DAY, "10:30"))
    assert body["degraded"] is not None
    assert body["indexes"] == []
    assert body["source"] == "eastmoney"  # 降级恒用主源口径（无命中可言）
    assert body["source_note"]
    assert sorted(body["degraded"]["reasons"]) == [
        "000001.SH:fetch_failed", "000016.SH:fetch_failed", "000852.SH:fetch_failed", "399001.SZ:fetch_failed", "399006.SZ:fetch_failed",
    ]


def test_tencent_prev_close_missing_does_not_zero_fill():
    """备源 qt 昨收缺失：该指数不冒充成功（不补零昨收），进降级 reasons。"""
    tx = _tx_archive(DAY)
    broken = dict(tx)
    broken["399001.SZ"] = (DAY.replace("-", ""), [("0930", 10020.0), ("1500", 10100.0)], 0.0)
    with _stub_emhttp({}, tx=broken):
        body = index_trends.get_index_trends(now=_at(DAY, "10:30"))
    assert body["degraded"] is not None
    assert "399001.SZ:fetch_failed" in body["degraded"]["reasons"]
    assert body["indexes"] == []


def test_tencent_backup_date_mismatch_still_degrades():
    """备源单指数滞留昨日（跨日混线）：三指数交易日不一致仍整条降级。"""
    tx = _tx_archive(DAY)
    tx["399006.SZ"] = (PREV_DAY.replace("-", ""), [("0930", 2115.0), ("1500", 2079.0)], 2100.0)
    with _stub_emhttp({}, tx=tx):
        body = index_trends.get_index_trends(now=_at(DAY, "10:30"))
    assert body["degraded"] is not None
    assert any(r.startswith("date_mismatch:") for r in body["degraded"]["reasons"])
    assert body["indexes"] == []


# ---------------- API 契约与零真实网络 ----------------

@pytest.fixture()
def client():
    import main
    from fastapi.testclient import TestClient

    return TestClient(main.app, client=("127.0.0.1", 50000))


def test_api_contract(client):
    """路由挂载 /api/stocks/market/index-trends：200 + 完整形态（真实时钟下
    session 可能 live 或 closed，按数据日=今天构造至少断言非降级）。"""
    today = datetime.now(_CN_TZ).strftime("%Y-%m-%d")
    trends = {code: (today, points, prev) for code, (_, points, prev) in _DEFAULT_TRENDS.items()}
    with _stub_emhttp(trends):
        response = client.get("/api/stocks/market/index-trends")
    assert response.status_code == 200
    body = response.json()
    assert body["degraded"] is None
    assert body["session"] in {"live", "closed"}
    assert len(body["indexes"]) == 5
    assert body["trade_date"] == today


def test_api_degraded_is_http_200_not_error(client):
    """源全挂（东财+腾讯备源双失败）：HTTP 200 + 同构 degraded（不 500、不补零）。"""
    with mock.patch.object(
        index_trends.emhttp, "get_json_first_ok",
        side_effect=RuntimeError("东财全主机掐连"),
    ), mock.patch.object(
        index_trends.emhttp, "get_json",
        side_effect=RuntimeError("腾讯 minute 备源不可用"),
    ):
        response = client.get("/api/stocks/market/index-trends")
    assert response.status_code == 200
    body = response.json()
    assert body["degraded"] is not None
    assert body["indexes"] == []
    assert body["source"] == "eastmoney"


def test_zero_real_network(client):
    """外呼封装打桩为触发即 AssertionError：任何绕过 emhttp 的直连都会炸响。"""
    def _boom(*args, **kwargs):
        raise AssertionError("指数分时不得绕过 emhttp 直连上游")

    with mock.patch.object(index_trends.emhttp, "get_json_first_ok", side_effect=_boom), \
         mock.patch.object(index_trends.emhttp, "get_json", side_effect=_boom):
        body = client.get("/api/stocks/market/index-trends").json()
    assert body["degraded"] is not None  # 失败进降级，不冒充成功
