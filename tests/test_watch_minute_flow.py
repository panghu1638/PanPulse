# -*- coding: utf-8 -*-
"""盯单分钟级主力增量 + 五档补源（2026-11-11 盘中实测驱动）。

坑与契约：
1. 「5分」主力增量此前只靠前端轮询现采 f62 差分——页面没连续开满 5 分钟
   就恒为 --（13:00:59 开页、13:05:43 才出数实测）。改用东财 1 分钟资金流
   （fflow/kline klt=1，当日每分钟累计主力净额，13:06 行 -41121535 与 ulist
   f62 -41121537 同源），开页即有近1/5/10分；拉不到才退回采样差分。
2. 东财 stock/get 现对全部域名把五档字段（f11~f40）返回 None，内外盘/均价
   照常——请求「成功」不走腾讯兜底，五档总量被算成 0、委比恒空。五档整体
   缺失且有现价时从腾讯补五档（内外盘/均价仍用东财）。
"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import watchlist_monitor as wm


def _kline(hhmm: str, main: float, day: str = "2026-11-11") -> str:
    """东财 fflow klt=1 行：时间,主力,小单,中单,大单,超大单（f51~f56）。"""
    return f"{day} {hhmm},{main},0.0,0.0,0.0,0.0"


# ---------------------------------------------------------------- 纯函数差分


def test_minute_flow_deltas_by_trading_bars():
    lines = [_kline(f"10:{m:02d}", 1000.0 * m) for m in range(1, 13)]   # 10:01..10:12
    out = wm.minute_flow_deltas(lines, "2026-11-11")
    assert out["main_delta_1m"] == 1000.0     # 12000 - 11000
    assert out["main_delta_5m"] == 5000.0     # 12000 - 7000
    assert out["main_delta_10m"] == 10000.0   # 12000 - 2000


def test_minute_flow_deltas_cross_lunch_counts_trading_minutes():
    """午休不计时：13:02 的近5分 = 对 11:27 那根（按交易分钟回溯 5 根）。"""
    lines = [_kline(f"11:{m:02d}", 100.0 * m) for m in range(25, 31)]   # 11:25..11:30
    lines += [_kline("13:01", 5000.0), _kline("13:02", 6000.0)]
    out = wm.minute_flow_deltas(lines, "2026-11-11")
    assert out["main_delta_5m"] == 6000.0 - 100.0 * 27


def test_minute_flow_deltas_insufficient_bars_is_honest_none():
    lines = [_kline(f"09:{m:02d}", 10.0 * m) for m in range(31, 34)]   # 3 根
    out = wm.minute_flow_deltas(lines, "2026-11-11")
    assert out["main_delta_1m"] == 10.0
    assert out["main_delta_5m"] is None
    assert out["main_delta_10m"] is None


def test_minute_flow_deltas_ignores_other_days_and_bad_rows():
    """开盘前接口可能还是昨日分钟线：不得拿昨日差分冒充今日。脏行跳过。"""
    yesterday = [_kline(f"14:{m:02d}", 1.0 * m, day="2026-11-10") for m in range(40, 59)]
    assert wm.minute_flow_deltas(yesterday, "2026-11-11") == {}
    assert wm.minute_flow_deltas([], "2026-11-11") == {}
    lines = [_kline("10:01", 1.0), "2026-11-11 10:02,-", _kline("10:03", 3.0)]
    assert wm.minute_flow_deltas(lines, "2026-11-11")["main_delta_1m"] == 2.0


# ---------------------------------------------------------------- 取数与缓存


def test_minute_flow_fetch_caches_per_code(monkeypatch):
    calls = {"n": 0}
    lines = [_kline(f"10:{m:02d}", 1.0 * m) for m in range(1, 12)]

    def fake_first_ok(urls, *, params=None, **kwargs):
        calls["n"] += 1
        assert "fflow/kline/get" in urls[0]
        assert params["klt"] == 1 and params["secid"] == "0.300189"
        return {"data": {"klines": lines}}

    monkeypatch.setattr(wm.emhttp, "get_json_first_ok", fake_first_ok)
    monkeypatch.setattr(wm, "_minute_flow_cache", {})
    out1 = wm.minute_flow_for("300189", "2026-11-11")
    out2 = wm.minute_flow_for("300189", "2026-11-11")
    assert out1 == out2 and out1["main_delta_10m"] == 10.0
    assert calls["n"] == 1   # TTL 内命中缓存，不随 5s 快照放大请求


def test_minute_flow_fetch_failure_returns_empty(monkeypatch):
    def boom(*a, **kw):
        raise RuntimeError("push2 掐连接")

    monkeypatch.setattr(wm.emhttp, "get_json_first_ok", boom)
    monkeypatch.setattr(wm, "_minute_flow_cache", {})
    assert wm.minute_flow_for("300189", "2026-11-11") == {}


def test_record_f62_fallback_also_offers_10m(monkeypatch):
    """分钟线拉不到时退回采样差分：同样给 10m（样本窗 660s 覆盖 600s）。"""
    clock = {"t": 1000.0}
    monkeypatch.setattr(wm, "_sample_now", lambda: clock["t"])
    monkeypatch.setattr(wm, "_f62_samples", {})
    monkeypatch.setattr(wm, "_f62_samples_day", "2026-11-11")
    for i in range(0, 62):
        out = wm.record_f62("300189", 100.0 * i, "2026-11-11")
        clock["t"] += 10
    assert out["main_delta_10m"] == pytest.approx(100.0 * 61 - 100.0 * 1, abs=200)


def test_merge_minute_deltas_prefers_kline_keeps_sample_gaps():
    row = {"main_delta_1m": 5.0, "main_delta_5m": None, "main_delta_10m": None}
    wm.merge_minute_deltas(row, {"main_delta_1m": 7.0, "main_delta_5m": 9.0, "main_delta_10m": None})
    assert row == {"main_delta_1m": 7.0, "main_delta_5m": 9.0, "main_delta_10m": None}
    row = {"main_delta_1m": 5.0}
    wm.merge_minute_deltas(row, {})
    assert row == {"main_delta_1m": 5.0}


# ---------------------------------------------------------------- 五档补源


EM_BOOK_NO_LEVELS = {
    **{f"f{n}": None for n in range(11, 21)},
    **{f"f{n}": None for n in range(31, 41)},
    "f43": 5.31, "f47": 899111, "f49": 352060, "f161": 547594,
    "f51": 6.5, "f52": 4.34, "f71": 5.33,
}


def test_fetch_order_book_fills_missing_levels_from_tencent(monkeypatch):
    monkeypatch.setattr(wm.emhttp, "get_json_first_ok",
                        lambda urls, **kw: {"data": dict(EM_BOOK_NO_LEVELS)})
    monkeypatch.setattr(wm, "_order_book_tencent", lambda code, timeout=8.0: {
        "bid_vol": 3698.0, "ask_vol": 9981.0, "outer": 1.0, "inner": 2.0,
        "limit_up": 6.5, "limit_down": 4.34, "avg_price": 5.0,
        "seal_amount": 258066.0, "quote_source": "tencent",
    })
    book = wm.fetch_order_book("300189")
    assert book["bid_vol"] == 3698.0 and book["ask_vol"] == 9981.0
    assert book["seal_amount"] == 258066.0
    # 内外盘/均价/涨跌停仍是东财口径
    assert book["outer"] == 352060 and book["inner"] == 547594
    assert book["avg_price"] == 5.33
    assert book["levels_source"] == "tencent"
    assert wm.compute_commit_ratio(book["bid_vol"], book["ask_vol"]) is not None


def test_fetch_order_book_missing_levels_tencent_down_is_honest_none(monkeypatch):
    """五档补源也挂：五档量给 None（不是 0），其余东财字段照常。"""
    monkeypatch.setattr(wm.emhttp, "get_json_first_ok",
                        lambda urls, **kw: {"data": dict(EM_BOOK_NO_LEVELS)})

    def tx_boom(code, timeout=8.0):
        raise RuntimeError("腾讯也挂")

    monkeypatch.setattr(wm, "_order_book_tencent", tx_boom)
    book = wm.fetch_order_book("300189")
    assert book["bid_vol"] is None and book["ask_vol"] is None
    assert book["seal_amount"] is None
    assert book["outer"] == 352060
    assert wm.compute_commit_ratio(book["bid_vol"], book["ask_vol"]) is None
