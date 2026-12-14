"""贴线·核心低吸选股器（#31，2026-12-10 拍板预注册）测试。

覆盖：纯函数全边界、排序/每板 3 只/全天 8 只/跨板去重、fail-closed（当日脉搏缺失/
F10 概念命中率 <60%/正向断供/市值/复权因子，均不覆盖既有当日票）、情绪门控零出票
留痕、退潮日自动 shadow 前缀（经 replace_today_picks 单源）与非退潮日 live 原样、
note 禁区、wiring 三连；2026-12-10 实跑增强：换手率估算下限 2%、财报/年度伪概念伞
过滤、东财成分空时同花顺 ths_concept → block_constituents 兜底。

全部离线：合成前复权面板 + 临时 sqlite；概念源（F10/push2/同花顺）与资金流全部打桩，
绝不触网、不读写生产库与 concept_cache.json。2026-12-10 L2 审查加固：P0-1 同花顺概念成分
本地存档 ths_concept_constituents_cache（30 天窗、不碰东财日档、SQLite 异常不崩溃）；
P0-2 F10 当日命中率不足时 7 日内本地概念缓存补位（显性披露 stale_concept_hits、过期/未来
不计、仍不足照常 fail-closed）。
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import sqlite3
from collections import Counter
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

import pandas as pd
import pytest

import board_strongest_screener as bss
import concept_overlay as co
import db
import decision_engine
import local_security
import ma5_core_screener as ma5
import pattern_exclusion
import screener_api
import screener_base as base
import screener_metrics
import screener_regime_router as rrr
import screener_tiers
import signal_screener
import ths_session
import tushare_client as tc
from fastapi import HTTPException

N = ma5.LOOKBACK_DAYS
DATES = [d.strftime("%Y-%m-%d") for d in pd.bdate_range(end="2026-12-10", periods=N)]
DC = [d.replace("-", "") for d in DATES]
TD_ISO, TD = DATES[-1], DC[-1]


@pytest.fixture(autouse=True)
def _isolate_concept_cache_and_sqlite(monkeypatch, tmp_path):
    """本模块全部用例默认隔离（2026-12-10 L2 审查加固配套）：
    - concept_overlay 内存缓存换成空白副本、缓存文件指向临时路径、标记已加载——P0-2 补位只会
      读到这里注入的条目，绝不读写生产 concept_cache.json；
    - db.DB_PATH 指向临时库——P0-1 存档读写绝不落生产 reviews.db。需要完整库的用例再叠加 temp_db。
    """
    monkeypatch.setattr(co, "_concept_cache", {})
    monkeypatch.setattr(co, "_cache_loaded", True)
    monkeypatch.setattr(co, "_CACHE_FILE", tmp_path / "concept_cache.json")
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "ma5_isolated.db"))


# ---------------------------------------------------------------- 合成前复权面板

def bars(closes, *, open_today=None, amount_k=8e5, dates=None):
    """个股前复权日线：open 默认=前收；amount 单位千元（8e5 千元 = 8 亿）。"""
    dates = dates or DATES
    assert len(closes) == len(dates)
    rows, prev = [], closes[0]
    for i, close in enumerate(closes):
        open_ = prev if (open_today is None or i != len(closes) - 1) else open_today
        rows.append({"trade_date": dates[i].replace("-", ""), "date": dates[i],
                     "open": float(open_), "high": max(open_, close) * 1.01,
                     "low": min(open_, close) * 0.99, "close": float(close),
                     "vol": 1e5, "amount": float(amount_k)})
        prev = close
    return rows


HUG = [10.0] * 16 + [10.10, 10.20, 10.30, 10.40, 10.50]   # 贴线核心：MA5=10.30 距+1.94%
LIMIT_UP = [10.0] * 20 + [11.0]                            # 10% 涨停（涨停价 11.00）
FAR = [10.0] * 20 + [10.70]                                # 距 MA5 +5.52% 过远
FAKE_YIN = [10.0] * 20 + [10.10]                           # 高开低走的假阴线

SERIES = {
    "600001.SH": bars(HUG),                             # 甲：入选
    "600002.SH": bars(FAR),                             # 乙：距 MA5 过远
    "600003.SH": bars(FAKE_YIN, open_today=10.30),      # 丙：假阴线
    "600009.SH": bars(HUG[:5] + HUG[6:], dates=DATES[:5] + DATES[6:]),   # 丁：窗口内停牌一日 → 弃计
    "600010.SH": bars(HUG[11:], dates=DATES[11:]),      # 戊：次新窗口不足 → 弃计
    "600101.SH": bars(LIMIT_UP),                        # 涨停一（stk_limit 给价）
    "600102.SH": bars(LIMIT_UP),                        # 涨停二（stk_limit 缺行 → 涨幅阈值兜底）
    "600103.SH": bars(LIMIT_UP),                        # 涨停三
    "600104.SH": bars(LIMIT_UP),                        # *ST 涨停 → 不进涨停集
    "688001.SH": bars(LIMIT_UP),                        # 科创涨停 → 不进涨停集
    "601999.SH": bars([10.0] * N),                      # 非板块成分
}
MV = {
    "600001.SH": {"circ_mv": 120.0, "name": "甲", "industry": "通用设备"},
    "600002.SH": {"circ_mv": 80.0, "name": "乙", "industry": ""},
    "600003.SH": {"circ_mv": 60.0, "name": "丙", "industry": ""},
    "600009.SH": {"circ_mv": 100.0, "name": "丁", "industry": ""},
    "600010.SH": {"circ_mv": 50.0, "name": "戊", "industry": ""},
    "600101.SH": {"circ_mv": 300.0, "name": "涨停一", "industry": ""},
    "600102.SH": {"circ_mv": 200.0, "name": "涨停二", "industry": ""},
    "600103.SH": {"circ_mv": 150.0, "name": "涨停三", "industry": ""},
    "600104.SH": {"circ_mv": 20.0, "name": "*ST甲", "industry": ""},
    "688001.SH": {"circ_mv": 60.0, "name": "科创乙", "industry": ""},
    "601999.SH": {"circ_mv": 500.0, "name": "填充", "industry": "银行"},
}
BOARD = {"board": "机器人概念", "limit_count": 3,
         "constituents": ["600001", "600002", "600003", "600009", "600010",
                          "600101", "600102", "600103"]}
PANEL_COLS = ["ts_code", "trade_date", "open", "high", "low", "close", "vol", "amount"]


def build_panel(series=None) -> pd.DataFrame:
    return pd.concat(
        [pd.DataFrame([{"ts_code": ts, **r} for r in rows]) for ts, rows in (series or SERIES).items()],
        ignore_index=True,
    )


def with_extra_limit_ups(panel_series=None, mv=None, n=2):
    """再追加 n 个 10% 涨停票（600105…），用于凑命中率分子/分母。"""
    series = dict(panel_series or SERIES)
    caps = dict(mv or MV)
    for k in range(n):
        ts = f"{600105 + k}.SH"
        series[ts] = bars(LIMIT_UP)
        caps[ts] = {"circ_mv": 100.0, "name": f"涨停{k}", "industry": ""}
    return series, caps


def wire_scan(monkeypatch, *, series=None, mv=None, limits="default", flows=None,
              precluster=None, boards=None, hits=None, dates=None, panel_override=None,
              real_panel=False, real_caps=False):
    """扫描层数据源全打桩。返回 calls 字典（panel/caps 调用参数）。"""
    calls = {}
    dates = dates or DC
    monkeypatch.setattr(ma5.tc, "_recent_trade_dates", lambda td, n: list(dates)[-n:])
    if not real_panel:
        panel = build_panel(series) if series is not None else build_panel()
        if panel_override is not None:
            panel = panel_override
        calls["panel"] = mock.Mock(side_effect=lambda d, **kw: panel.copy())
        monkeypatch.setattr(ma5, "bulk_daily_panel", calls["panel"])
    if real_caps:
        caps_frame = pd.DataFrame([
            {"ts_code": ts, "circ_mv": (mv or MV).get(ts, {}).get("circ_mv", 0.0) * 1e4}
            for ts in (series or SERIES) if ts in (mv or MV)
        ])
        names_frame = pd.DataFrame([
            {"ts_code": ts, "name": info["name"], "industry": info.get("industry", "")}
            for ts, info in (mv or MV).items()
        ])
        monkeypatch.setattr(base, "MIN_MARKET_ROWS", 1)
        monkeypatch.setattr(ma5.tc.pro, "daily_basic", lambda **kw: caps_frame)
        monkeypatch.setattr(ma5.tc, "_get_stock_list", lambda: names_frame)
    else:
        calls["caps"] = mock.Mock(side_effect=mv if callable(mv) else (
            lambda td, expected_codes=(): dict(MV if mv is None else mv)))
        monkeypatch.setattr(ma5, "bulk_mv_and_names", calls["caps"])
    if limits == "default":
        lim = pd.DataFrame([{"ts_code": ts, "up_limit": 11.0} for ts in (series or SERIES)
                            if ts != "600102.SH"])
        monkeypatch.setattr(ma5.tc.pro, "stk_limit", lambda **kw: lim)
    elif limits == "raise":
        monkeypatch.setattr(ma5.tc.pro, "stk_limit", mock.Mock(side_effect=RuntimeError("tushare down")))
    if flows == "raise":
        monkeypatch.setattr(ma5.tc, "get_moneyflow_by_date", mock.Mock(side_effect=RuntimeError("mf down")))
    else:
        monkeypatch.setattr(ma5.tc, "get_moneyflow_by_date", lambda td: dict(flows or {}))
    pre = precluster if precluster is not None else Counter({"机器人概念": 3})
    if callable(pre):
        monkeypatch.setattr(bss, "_precluster_concepts", pre)
    else:
        monkeypatch.setattr(bss, "_precluster_concepts", lambda limit_set, td_iso: pre)
    if callable(boards):
        monkeypatch.setattr(ma5, "_discover_boards_with_ths_fallback", boards)
    else:
        monkeypatch.setattr(ma5, "_discover_boards_with_ths_fallback",
                            lambda mc, limit_set, td_iso: [BOARD] if boards is None else boards)
    # #17 的裸成分路径不得再被 discover_boards 触达（2026-12-10 换成带同花顺兜底的本地实现）
    monkeypatch.setattr(bss, "_boards_from_constituents",
                        mock.Mock(side_effect=AssertionError("discover_boards 不得裸调 #17 成分路径")))
    monkeypatch.setattr(ths_session, "ths_query", mock.Mock(side_effect=AssertionError("network")))
    monkeypatch.setattr(co, "get_concept_board_code", mock.Mock(side_effect=AssertionError("network")))
    monkeypatch.setattr(co, "get_board_constituents", mock.Mock(side_effect=AssertionError("network")))
    hit_set = {"600101", "600102"} if hits is None else set(hits)
    monkeypatch.setattr(co, "peek_stock_concepts", lambda sym, td, **kw: ["机器人概念"] if sym in hit_set else [])
    # 真网络路径一律封死：任何漏桩的概念拉取立即炸测试，绝不触网/不写 concept_cache.json
    monkeypatch.setattr(co, "prefetch_concepts", mock.Mock(side_effect=AssertionError("network")))
    monkeypatch.setattr(co, "get_stock_concepts", mock.Mock(side_effect=AssertionError("network")))
    return calls


# ---------------------------------------------------------------- 纯函数：个股判定

BASE = dict(open_t=10.10, close_t=10.30, ma5=10.0, pct_today=0.98, ret_5d=3.0, ret_20d=3.0,
            amount_yi=8.0, ma5_amount_yi=8.0, circ_mv_yi=120.0, up_limit=11.0)
# 基线换手率估算：amount_yi / circ_mv_yi * 100 = 8 / 120 * 100 ≈ 6.67% ≥ MIN_TURNOVER_PCT(2.0)
assert BASE["amount_yi"] / BASE["circ_mv_yi"] * 100 >= ma5.MIN_TURNOVER_PCT


def ev(**over):
    return ma5.evaluate_ma5_core(over.pop("symbol", "600001"), over.pop("name", "甲"), **{**BASE, **over})


def test_baseline_passes_and_returns_metrics():
    out = ev()
    assert out is not None
    assert out["dist_ma5_pct"] == pytest.approx(3.0)
    assert out["vol_ratio"] == pytest.approx(1.0)
    assert out["circ_mv_yi"] == 120.0
    assert out["turnover_pct"] == pytest.approx(6.67)      # 换手率估算，保留 2 位


@pytest.mark.parametrize("close_t,ok", [(10.0, True), (10.55, True), (10.551, False)])
def test_dist_to_ma5_boundary(close_t, ok):
    """距 MA5 0% / 5.5% 入选，5.51% 出局。"""
    assert (ev(close_t=close_t, open_t=10.0) is not None) is ok   # open 压到最低，只测乖离维度
    assert ev(ma5=10.31, open_t=10.0) is None                      # 收盘低于 MA5


@pytest.mark.parametrize("pct,ok", [(0.8, True), (0.79, False)])
def test_pct_today_boundary(pct, ok):
    assert (ev(pct_today=pct) is not None) is ok


def test_fake_yin_line_rejected():
    """假阴线：涨幅达标但 close < open → 不算主动收阳；平盘 open==close 放行。"""
    assert ev(open_t=10.35) is None
    assert ev(open_t=10.30) is not None


@pytest.mark.parametrize("over,ok", [
    ({"pct_today": 9.3}, False),            # 10cm：9.8-0.5=9.3 贴涨停线（严格小于）
    ({"pct_today": 9.29}, True),
    ({"up_limit": 10.30}, False),           # 收盘价 = 交易所涨停价
    ({"up_limit": None}, True),             # 无涨停价 → 仅涨幅缓冲兜底
    ({"up_limit": float("nan")}, True),
    ({"symbol": "300001", "pct_today": 19.3}, False),   # 20cm：19.8-0.5
    ({"symbol": "300001", "pct_today": 19.29}, True),
])
def test_limit_up_and_near_limit_blocked(over, ok):
    assert (ev(**over) is not None) is ok


@pytest.mark.parametrize("over,ok", [
    ({"ret_5d": 12.0}, True), ({"ret_5d": 12.01}, False),
    ({"ret_20d": 15.0}, True), ({"ret_20d": 15.01}, False),
    ({"ret_5d": -4.0, "ret_20d": -9.0}, True),   # 只封顶不封底：未透支看上限
])
def test_not_overextended_5d_20d(over, ok):
    assert (ev(**over) is not None) is ok


@pytest.mark.parametrize("over,ok", [
    ({"amount_yi": 5.0, "ma5_amount_yi": 5.0}, True), ({"amount_yi": 4.99, "ma5_amount_yi": 5.0}, False),
    ({"circ_mv_yi": 40.0}, True), ({"circ_mv_yi": 39.99}, False),
    ({"amount_yi": 8.5, "ma5_amount_yi": 10.0}, True),      # 量比恰 0.85
    ({"amount_yi": 8.49, "ma5_amount_yi": 10.0}, False),    # 0.849
    ({"ma5_amount_yi": 0.0}, False),                        # 均额为 0 无法判量能 → 出局
])
def test_capacity_and_turnover_boundaries(over, ok):
    assert (ev(**over) is not None) is ok


@pytest.mark.parametrize("over,ok", [
    ({"amount_yi": 5.0, "ma5_amount_yi": 5.0, "circ_mv_yi": 250.0}, True),       # 5/250 恰 2.0%：含入
    ({"amount_yi": 5.0, "ma5_amount_yi": 5.0, "circ_mv_yi": 250.1}, False),     # 1.9992%：淘汰
    # 2026-12-10 实跑：海康威视 3202 亿流通市值、成交 15.2 亿、换手仅 0.47% → 靠纯成交额挤掉活跃中军
    ({"amount_yi": 15.2, "ma5_amount_yi": 15.2, "circ_mv_yi": 3202.0}, False),
    ({"amount_yi": 64.04, "ma5_amount_yi": 64.04, "circ_mv_yi": 3202.0}, True),   # 恰 2.0%
    ({"amount_yi": 64.0, "ma5_amount_yi": 64.0, "circ_mv_yi": 3202.0}, False),    # 1.99875%
])
def test_turnover_floor_boundary(over, ok):
    """换手率估算下限 MIN_TURNOVER_PCT=2.0（端点含入，EPS 容差）；其余条件全部达标，只测换手维度。"""
    out = ev(**over)
    assert (out is not None) is ok
    if out is not None:
        assert out["turnover_pct"] == pytest.approx(2.0)


@pytest.mark.parametrize("symbol,name", [
    ("688001", "甲"), ("689001", "甲"), ("830001", "甲"), ("430001", "甲"), ("920001", "甲"),
    ("600001", "ST甲"), ("600001", "*ST甲"), ("600001", "退市甲"), ("600001", "甲退"),
])
def test_excluded_boards_and_st_names(symbol, name):
    assert ev(symbol=symbol, name=name) is None


def test_invalid_numbers_fail_closed():
    assert ev(close_t=float("nan")) is None
    assert ev(circ_mv_yi=None) is None
    assert ma5.evaluate_ma5_core("600001", "甲", **{**BASE, "amount_yi": "n/a"}) is None


# ---------------------------------------------------------------- 纯函数：序列指标 / 涨停判定

def test_stock_metrics_from_adjusted_bars():
    m = ma5.stock_metrics(bars(HUG))
    assert m["ma5"] == pytest.approx(10.30)
    assert m["pct_today"] == pytest.approx(0.9615, abs=1e-3)
    assert m["ret_5d"] == pytest.approx(5.0) and m["ret_20d"] == pytest.approx(5.0)
    assert m["amount_yi"] == pytest.approx(8.0) and m["ma5_amount_yi"] == pytest.approx(8.0)   # 千元 → 亿元
    assert ma5.stock_metrics(bars(HUG)[:-1]) is None      # 窗口不足 → 弃计


def test_is_limit_up_prefers_exchange_price_then_pct_threshold():
    assert ma5.is_limit_up("600101", 11.0, 10.0, 11.0)
    assert ma5.is_limit_up("600101", 11.0, 10.0, None)            # 回退：+10% ≥ 9.8
    assert not ma5.is_limit_up("600101", 10.97, 10.0, None)        # +9.7% < 9.8
    assert ma5.is_limit_up("300001", 12.00, 10.0, None)           # 20cm 回退：+20% ≥ 19.8
    assert not ma5.is_limit_up("300001", 11.90, 10.0, None)       # +19.0% 未涨停
    assert not ma5.is_limit_up("600101", 11.0, 0.0, float("nan"))  # 无昨收且无涨停价 → 不判涨停


def test_build_limit_set_excludes_st_star_and_falls_back():
    panel = build_panel()
    prev = dict(zip(panel.loc[panel["date"] == DATES[-2], "ts_code"], panel.loc[panel["date"] == DATES[-2], "close"]))
    today = panel[panel["date"] == DATES[-1]]
    rows = [{"ts_code": r.ts_code, "close": r.close, "pre_close": prev.get(r.ts_code, 0.0)}
            for r in today.itertuples()]
    rows.append({"ts_code": "300001.SZ", "close": 12.00, "pre_close": 10.0})
    rows.append({"ts_code": "300002.SZ", "close": 11.90, "pre_close": 10.0})
    up = {ts: 11.0 for ts in SERIES if ts != "600102.SH"}
    names = {ts: info["name"] for ts, info in MV.items()}
    # 600102 无 stk_limit 行 → is_close_limit 兜底仍在集；*ST/科创不进集；创业板按 19.8 阈值
    assert ma5.build_limit_set(rows, up, names) == {"600101", "600102", "600103", "300001"}


# ---------------------------------------------------------------- 纯函数：排序与限额

def cand(sym, amount, dist=1.0):
    return {"symbol": sym, "amount_yi": amount, "dist_ma5_pct": dist}


def test_select_orders_by_amount_then_dist_then_symbol_and_caps_per_board():
    boards = [{"board": "A", "limit_count": 5}]
    cands = [cand("600005", 9.0), cand("600002", 9.0, 2.0), cand("600001", 9.0, 1.0),
             cand("600004", 12.0), cand("600003", 9.0, 2.0), cand("600006", 30.0)]
    picks = ma5.select_ma5_core(boards, {"A": cands})
    assert [p["symbol"] for p in picks] == ["600006", "600004", "600001"]   # 每板最多 3 只
    assert [p["rank"] for p in picks] == [1, 2, 3]
    assert picks[0]["board"] == "A" and picks[0]["limit_count"] == 5
    assert len(ma5.select_ma5_core(boards, {"A": cands}, picks_per_board=2)) == 2


def test_select_global_cap_8_across_boards_in_cluster_order():
    boards = [{"board": f"B{i}", "limit_count": c} for i, c in enumerate([3, 9, 5, 4])]
    cands = {b["board"]: [cand(f"6000{i}{j}", 10 - j) for j in range(5)] for i, b in enumerate(boards)}
    picks = ma5.select_ma5_core(boards, cands)
    assert [p["board"] for p in picks] == ["B1", "B1", "B1", "B2", "B2", "B2", "B3", "B3"]
    assert len(picks) == ma5.MAX_DAILY_PICKS == 8
    per_board: dict[str, int] = {}
    for p in picks:
        per_board[p["board"]] = per_board.get(p["board"], 0) + 1
    assert max(per_board.values()) == 3 and "B0" not in per_board       # 聚集最弱的线被全局上限截断


def test_select_cross_board_dedup_keeps_strongest_board_and_backfills():
    boards = [{"board": "弱线", "limit_count": 3}, {"board": "强线", "limit_count": 8}]
    cands = {"强线": [cand("600001", 5.0)],
             "弱线": [cand("600001", 5.0), cand("600002", 4.0), cand("600003", 3.0), cand("600004", 2.0)]}
    picks = ma5.select_ma5_core(boards, cands)
    by_symbol = {p["symbol"]: p["board"] for p in picks}
    assert len(picks) == 4 and by_symbol["600001"] == "强线"            # 同票只留聚集最强线
    assert picks[0]["board"] == "强线"                                   # 强线先出
    assert [p["symbol"] for p in picks[1:]] == ["600002", "600003", "600004"]   # 弱线按同一排序递补满 3 只


def test_select_ignores_empty_boards_and_caps_board_count():
    boards = [{"board": f"L{i}", "limit_count": 3} for i in range(6)]
    cands = {b["board"]: [cand(f"60000{i}", 1.0)] for i, b in enumerate(boards) if i % 2}
    picks = ma5.select_ma5_core(boards, cands)
    # 6 条线同聚集数按名称序只取前 4 条（L0..L3）：有候选的 L1/L3 入选，L5 被 MAX_BOARDS=4 截断
    assert [p["board"] for p in picks] == ["L1", "L3"]
    assert "L5" not in {p["board"] for p in picks} and len(boards) > ma5.MAX_BOARDS
    many = [{"board": f"M{i:02d}", "limit_count": 3} for i in range(10)]
    picked_boards = [p["board"] for p in ma5.select_ma5_core(
        many, {b["board"]: [cand(f"6000{i:02d}", 1.0)] for i, b in enumerate(many)})]
    assert picked_boards == [b["board"] for b in many[:ma5.MAX_BOARDS]]      # 最多取 4 条线


# ---------------------------------------------------------------- 纯函数：遥测与文案

def _flows(n, **extra):
    flows = {f"{i:06d}": {"main": 0.0} for i in range(n)}
    flows.update(extra)
    return flows


def test_flow_tag_is_best_effort_telemetry():
    assert ma5.flow_tag("600001", _flows(4000, **{"600001": {"main": 12300.0}})) == "主力+1.23亿"
    assert ma5.flow_tag("600001", _flows(5000, **{"600001": {"main": -4500.0}})) == "主力-0.45亿"
    assert len(_flows(3998, **{"600001": {"main": 12300.0}})) == 3999
    assert ma5.flow_tag("600001", _flows(3998, **{"600001": {"main": 12300.0}})) == "主力—"   # 半份档不写
    assert ma5.flow_tag("600001", _flows(4000)) == "主力—"                                  # 个股不在档
    assert ma5.flow_tag("600001", _flows(4000, **{"600001": {"main": "x"}})) == "主力—"
    assert ma5.flow_tag("600001", None) == "主力—"


def test_note_format_and_forbidden_words():
    p = {"board": "机器人概念", "limit_count": 5, "ma5": 10.3, "dist_ma5_pct": 1.9, "pct_today": 0.96,
         "ret_5d": 5.0, "ret_20d": 5.0, "amount_yi": 8.0, "circ_mv_yi": 120.0, "turnover_pct": 6.67,
         "flow_tag": "主力+1.23亿"}
    assert ma5.build_note(p) == ("机器人概念(涨停5家)·MA5(前复权)防守10.30(距+1.9%)·今日+1.0%"
                                 "·5日+5.0%/20日+5.0%·额8.0亿·流值120亿·换手6.7%·主力+1.23亿")
    assert ma5.risk_level_of(p) == "贴线低吸·距MA5+1.9%"
    # 禁区兜底：外部概念名夹带保留字也不得进 note
    dirty = ma5.build_note({**p, "board": "红线支撑概念"})
    assert "红线" not in dirty and "支撑" not in dirty
    assert dirty.startswith("概念(涨停5家)")
    # 乖离显示钳到 ≥0：浮点把 0 算成 -0.04 时不得显示「距-0.0%」
    tiny = {**p, "dist_ma5_pct": -0.04}
    assert "(距+0.0%)" in ma5.build_note(tiny) and ma5.risk_level_of(tiny) == "贴线低吸·距MA5+0.0%"
    for text in (ma5.build_note(p), ma5.risk_level_of(p), ma5.SCREENER_DESC):
        assert "红线" not in text and "支撑" not in text


def test_moneyflow_outage_never_blocks_scan(monkeypatch):
    wire_scan(monkeypatch, flows="raise")
    scan = ma5.scan_ma5_core(TD)
    assert [p["symbol"] for p in scan["results"]] == ["600001"]
    assert scan["results"][0]["flow_tag"] == "主力—"


def test_moneyflow_tag_written_only_with_full_archive(monkeypatch):
    wire_scan(monkeypatch, flows=_flows(4000, **{"600001": {"main": 20700.0}}))
    scan = ma5.scan_ma5_core(TD)
    assert scan["results"][0]["flow_tag"] == "主力+2.07亿"
    wire_scan(monkeypatch, flows=_flows(2500, **{"600001": {"main": 20700.0}}))
    assert ma5.scan_ma5_core(TD)["results"][0]["flow_tag"] == "主力—"


# ---------------------------------------------------------------- 扫描层

def test_scan_picks_hugging_core_and_discards_incomplete_windows(monkeypatch):
    calls = wire_scan(monkeypatch)
    scan = ma5.scan_ma5_core(TD)
    assert scan["date"] == TD_ISO
    assert [p["symbol"] for p in scan["results"]] == ["600001"]
    p = scan["results"][0]
    assert p["board"] == "机器人概念" and p["rank"] == 1 and p["name"] == "甲"
    assert p["dist_ma5_pct"] == pytest.approx(1.942, abs=1e-3) and p["vol_ratio"] == pytest.approx(1.0)
    assert p["turnover_pct"] == pytest.approx(6.67)                      # 8 亿 / 120 亿
    assert scan["funnel"] == {"limit_ups": 3, "concept_hits": 2, "concept_total": 3,
                              "concept_hit_ratio": pytest.approx(2 / 3, abs=1e-4),
                              "stale_concept_hits": 0,           # 无断供补位：显性披露为 0
                              "boards": 1, "universe": 6, "matched": 1}
    assert scan["boards"] == [{"board": "机器人概念", "limits": 3, "candidates": 1, "picks": 1}]
    # 数据准备口径：含当日在内 21 个交易日的前复权面板；市值 fail-closed 覆盖当日全市场
    calls["panel"].assert_called_once_with(DC, iso_dates=True, adjust=True)
    today_codes = set(build_panel().loc[build_panel()["date"] == TD_ISO, "ts_code"])
    calls["caps"].assert_called_once_with(TD, expected_codes=today_codes)


def test_scan_hit_ratio_below_60pct_raises(monkeypatch):
    """P0 反向断供守卫：F10/emweb 断供 → 命中率 1/3 → 抛错，绝不静默零票。"""
    wire_scan(monkeypatch, hits={"600101"})
    with pytest.raises(base.ScanDataUnavailable, match="命中率 33%（1/3）<60%"):
        ma5.scan_ma5_core(TD)
    # 命中率恰 60%（3/5）放行；2/5 拦
    series, caps = with_extra_limit_ups(n=2)
    wire_scan(monkeypatch, series=series, mv=caps, hits={"600101", "600102", "600105"})
    assert ma5.scan_ma5_core(TD)["funnel"]["concept_hit_ratio"] == pytest.approx(0.6)
    wire_scan(monkeypatch, series=series, mv=caps, hits={"600101", "600102"})
    with pytest.raises(base.ScanDataUnavailable, match="40%（2/5）"):
        ma5.scan_ma5_core(TD)


def test_scan_precluster_evidence_but_no_boards_raises(monkeypatch):
    """正向断供守卫（#17 同款）：F10 证有 ≥3 家线索而板块产出为空 → 抛错。"""
    wire_scan(monkeypatch, boards=[])
    with pytest.raises(base.ScanDataUnavailable, match="预聚集最强 3 家但板块产出为空"):
        ma5.scan_ma5_core(TD)


def test_discover_boards_guards_are_pure_over_injected_sources(monkeypatch):
    hit = lambda syms: (lambda s, td, **kw: ["x"] if s in syms else [])  # noqa: E731
    assert ma5.discover_boards({"600001", "600002"}, TD_ISO)["boards"] == []     # 涨停不足 3 家：不触网
    with mock.patch.object(bss, "_precluster_concepts", mock.Mock(side_effect=AssertionError("network"))), \
         mock.patch.object(ma5, "_discover_boards_with_ths_fallback", mock.Mock(side_effect=AssertionError("network"))):
        assert ma5.discover_boards(set(), TD_ISO)["concept_hit_ratio"] is None
        bss._precluster_concepts.assert_not_called()
        ma5._discover_boards_with_ths_fallback.assert_not_called()
    with mock.patch.object(bss, "_precluster_concepts", return_value=Counter({"A": 3})), \
         mock.patch.object(bss, "_boards_from_constituents", mock.Mock(side_effect=AssertionError("不得裸调 #17 成分路径"))), \
         mock.patch.object(ma5, "_discover_boards_with_ths_fallback", return_value=[BOARD]) as discover, \
         mock.patch.object(co, "peek_stock_concepts", hit({"600001", "600002"})):
        out = ma5.discover_boards({"600001", "600002", "600003"}, TD_ISO)
    assert out["boards"] == [BOARD] and out["concept_hits"] == 2 and out["concept_total"] == 3
    assert out["concept_hit_ratio"] == pytest.approx(2 / 3, abs=1e-4)
    discover.assert_called_once_with(Counter({"A": 3}), {"600001", "600002", "600003"}, TD_ISO)
    assert ma5.concept_hit_stats(["600001.SH", "600002", "600002"], TD_ISO, peek=hit({"600002"})) == (1, 2)


# ---------------------------------------------------------------- 板块发现：伪伞过滤 + 同花顺兜底

THS_INDEX = [{"代码": "URFI885517", "名称": "机器人概念"},
             {"代码": "URFI886069", "名称": "人形机器人"},
             {"代码": "URFI885730", "名称": "量子科技"}]
THS_CONSTITUENTS = {
    "URFI885517": [{"代码": f"USHA{s}"} for s in ("600101", "600102", "600301", "600302")]
                  + [{"代码": "USZA000001"}, {"代码": "USZA000002"},    # 深市前缀同样剥 4 位
                     {"代码": "600999"}, {"代码": "USHK00700"},         # 无前缀 / 港股 5 位 → 弃用
                     {"代码": None}, "not-a-dict"],                     # 空值 / 非 dict 行 → 弃用
    "URFI886069": [{"代码": "USHA600100"}, {"代码": "USHA600101"}, {"代码": "USHA600102"}],
    "URFI885730": [{"代码": "USHA600201"}, {"代码": "USZA000002"}],
}


def wire_real_discovery(monkeypatch, *, precluster, hits, em_codes=None, em_constituents=None, ths=None):
    """真实 _discover_boards_with_ths_fallback 全链：东财/同花顺两层成分源全部打桩（离线不触网）。

    em_codes {概念名: BK 代码}（缺省 {} = 东财概念映射断供）；em_constituents {BK: 成分}
    （缺省 {} = 东财成分断供且无本地存档）；ths 为 ths_query 替身（缺省按 THS_INDEX /
    THS_CONSTITUENTS 分发，未知名返回 None）。返回 (em_code, em_const, ths) 三个 Mock。
    """
    monkeypatch.setattr(bss, "_precluster_concepts", lambda limit_set, td_iso: Counter(precluster))
    hit_set = set(hits)
    monkeypatch.setattr(co, "peek_stock_concepts", lambda sym, td, **kw: ["x"] if sym in hit_set else [])
    monkeypatch.setattr(co, "prefetch_concepts", mock.Mock(side_effect=AssertionError("network")))
    monkeypatch.setattr(co, "get_stock_concepts", mock.Mock(side_effect=AssertionError("network")))
    codes, consts = em_codes or {}, em_constituents or {}
    em_code = mock.Mock(side_effect=lambda name, td: codes.get(name))
    em_const = mock.Mock(side_effect=lambda code, td: list(consts.get(code, [])))
    monkeypatch.setattr(co, "get_concept_board_code", em_code)
    monkeypatch.setattr(co, "get_board_constituents", em_const)

    def _dispatch(method, *args):
        if method == "ths_concept":
            return [dict(r) for r in THS_INDEX]
        rows = THS_CONSTITUENTS.get(args[0] if args else "")
        return list(rows) if rows is not None else None

    ths = ths if ths is not None else mock.Mock(side_effect=_dispatch)
    monkeypatch.setattr(ths_session, "ths_query", ths)
    return em_code, em_const, ths


@pytest.mark.parametrize("concept,filtered", [
    ("2026中报预增", True), ("2025年报预告", True), ("2026一季预增", True), ("2026三季报增", True),
    ("2026业绩预增", True), ("2026年报披露", True),
    ("机器人概念", False), ("量子科技", False), ("物联网", False),
    ("中报预增", False), ("业绩预增", False), ("年报", False),           # 无年份前缀的真实交易名不被误伤
    ("预增2026", False), ("", False), (None, False),
])
def test_report_umbrella_regex_filters_year_prefixed_financial_pseudo_concepts(concept, filtered):
    assert ma5._is_report_umbrella(concept) is filtered
    assert ma5._REPORT_UMBRELLA_RE.pattern == r"^\d{4}(?:一季|中报|三季|年报|业绩)"


def test_ths_helpers_build_index_and_strip_market_prefix():
    with mock.patch.object(ths_session, "ths_query", mock.Mock(return_value=THS_INDEX)) as ths:
        assert ma5._ths_concept_index() == {"机器人概念": "URFI885517", "人形机器人": "URFI886069", "量子科技": "URFI885730"}
        ths.assert_called_once_with("ths_concept")
    with mock.patch.object(ths_session, "ths_query",
                           mock.Mock(return_value=THS_INDEX + [{"代码": "URFI000001"}, {"名称": "无代码"}])):
        assert ma5._ths_concept_index() == {"机器人概念": "URFI885517", "人形机器人": "URFI886069", "量子科技": "URFI885730"}
    with mock.patch.object(ths_session, "ths_query", mock.Mock(side_effect=RuntimeError("thsdk down"))):
        assert ma5._ths_concept_index() == {}
    with mock.patch.object(ths_session, "ths_query", mock.Mock(return_value="not-a-list")):
        assert ma5._ths_concept_index() == {}
    # USHA600519 / USZA000001 剥前 4 位 → 6 位代码；无前缀、港股 5 位、空值、非 dict 行一律弃用
    with mock.patch.object(ths_session, "ths_query", mock.Mock(return_value=THS_CONSTITUENTS["URFI885517"])) as ths:
        assert ma5._ths_board_constituents("URFI885517") == {"600101", "600102", "600301", "600302", "000001", "000002"}
        ths.assert_called_once_with("block_constituents", "URFI885517")
    with mock.patch.object(ths_session, "ths_query", mock.Mock(side_effect=RuntimeError("thsdk down"))):
        assert ma5._ths_board_constituents("URFI885517") == set()
    for bad in (None, "not-a-list", [{"代码": 123}, {"代码": "USHA600519X600519"}, "x"]):
        with mock.patch.object(ths_session, "ths_query", mock.Mock(return_value=bad)):
            assert ma5._ths_board_constituents("URFI885517") == set()


def test_discover_boards_falls_back_to_ths_when_em_constituents_empty(monkeypatch):
    """2026-12-10 实跑现场：东财 push2 熔断且无本地成分存档 → 预聚集第 1/第 2 的
    机器人概念/量子科技曾因 const=0 静默掉线。现在 discover_boards 自动走同花顺
    ths_concept → block_constituents 兜底识别；财报伪伞 2026中报预增 不占槽。"""
    limit_set = {"600101", "600102", "600103", "600201", "600202", "600301"}
    em_code, em_const, ths = wire_real_discovery(
        monkeypatch,
        precluster={"机器人概念": 3, "量子科技": 3, "2026中报预增": 3, "物联网": 2},
        hits=limit_set, em_codes={"物联网": "BK0003"},
    )
    out = ma5.discover_boards(set(limit_set), TD_ISO)
    assert out["concept_hit_ratio"] == 1.0 and out["concept_total"] == 6
    # 机器人概念：THS 成分 ∩ 涨停集 = 600101/600102/600301 → 3 家成板（USHA/USZA 前缀已剥成 6 位）；
    # 量子科技 ∩ 涨停集仅 600201 → 不成板；物联网东财有映射但成分空、THS 清单无此名 → 不成板；
    # 2026中报预增 在取成分前已剔除，不占槽
    assert out["boards"] == [{"board": "机器人概念", "limit_count": 3,
                              "constituents": ["000001", "000002", "600101", "600102", "600301", "600302"]}]
    assert [c.args[0] for c in em_code.call_args_list] == ["机器人概念", "量子科技", "物联网"]
    assert [c.args[0] for c in em_const.call_args_list] == ["BK0003"]            # 伪伞不拉东财成分
    assert [(c.args[0], c.args[1:]) for c in ths.call_args_list] == [
        ("ths_concept", ()),                                   # 懒加载：整轮只拉一次清单
        ("block_constituents", ("URFI885517",)),
        ("block_constituents", ("URFI885730",)),
    ]


def test_discovery_prefers_em_constituents_orders_and_caps_boards(monkeypatch):
    """东财有成分的概念绝不碰同花顺，只有成分空才兜底；按 (-cluster, board) 排序取前 4 条线。"""
    limit_set = {f"60010{i}" for i in range(9)}                                  # 600100..600108
    precluster = {"机器人概念": 5, "量子科技": 4, "人形机器人": 3, "物联网": 3, "AI芯片": 3,
                  "存算一体": 3, "预增2026": 2, "2026三季报增": 9}
    em_code, em_const, ths = wire_real_discovery(
        monkeypatch,
        precluster=precluster,
        hits=limit_set,
        em_codes={"机器人概念": "BK0001", "量子科技": "BK0002", "物联网": "BK0003", "人形机器人": "BK0004",
                  "AI芯片": "BK0005"},
        em_constituents={"BK0001": ["600100", "600101", "600102", "600103", "600104"],
                         "BK0002": ["600100", "600101", "600102", "600103", "600999"],
                         "BK0003": ["600100", "600101", "600102"],
                         "BK0004": [],                                            # 东财成分空 → 同花顺兜底
                         "BK0005": ["600100", "600101", "600102"]},
    )
    boards = ma5._discover_boards_with_ths_fallback(Counter(precluster), set(limit_set), TD_ISO)
    assert boards == [
        {"board": "机器人概念", "limit_count": 5, "constituents": ["600100", "600101", "600102", "600103", "600104"]},
        {"board": "量子科技", "limit_count": 4, "constituents": ["600100", "600101", "600102", "600103", "600999"]},
        {"board": "AI芯片", "limit_count": 3, "constituents": ["600100", "600101", "600102"]},
        {"board": "人形机器人", "limit_count": 3, "constituents": ["600100", "600101", "600102"]},
    ]                                                                           # 物联网（3 家）被 MAX_BOARDS=4 截断
    # 2026三季报增 预聚集 9 家却从不下发查成分；预增2026 预聚集 2 家也参评（但双源皆无）
    assert [c.args[0] for c in em_code.call_args_list] == [
        "机器人概念", "量子科技", "AI芯片", "人形机器人", "存算一体", "物联网", "预增2026"]   # (-预聚集数, 名称) 序
    assert [c.args[0] for c in em_const.call_args_list] == ["BK0001", "BK0002", "BK0005", "BK0004", "BK0003"]
    assert [(c.args[0], c.args[1:]) for c in ths.call_args_list] == [
        ("ths_concept", ()), ("block_constituents", ("URFI886069",))]          # 只为人形机器人碰同花顺


def test_discovery_caps_candidate_concepts_at_cand_concept_cap(monkeypatch):
    """预聚集 ≥2 家的概念最多参评前 CAND_CONCEPT_CAP 个（#17 同上限，约束成分拉取量）；伪伞不占名额。"""
    limit_set = {"600100", "600101", "600102"}
    names = [f"概念{i:03d}" for i in range(bss.CAND_CONCEPT_CAP + 10)]
    precluster = Counter({**dict.fromkeys(names, 2), "2026中报预增": 50})
    em_code, em_const, ths = wire_real_discovery(
        monkeypatch, precluster=precluster, hits=limit_set,
        ths=mock.Mock(return_value=None),                                        # 同花顺全断供
    )
    assert ma5._discover_boards_with_ths_fallback(precluster, set(limit_set), TD_ISO) == []
    assert [c.args[0] for c in em_code.call_args_list] == names[:bss.CAND_CONCEPT_CAP]
    assert ths.call_count == 1 and ths.call_args.args == ("ths_concept",)      # 清单仍只懒加载一次


def test_discovery_ths_outage_is_silent_and_forward_guard_still_fires(monkeypatch):
    """同花顺断供（抛错 / None / 非 list / 坏行）静默跳过不崩溃；东财与同花顺都取不到成分 →
    正向守卫照常抛错重试（绝不静默零票）。"""
    limit_set = {"600101", "600102", "600103"}
    precluster = {"机器人概念": 3}
    for ths in (mock.Mock(side_effect=RuntimeError("thsdk down")), mock.Mock(return_value=None),
                mock.Mock(return_value="garbage")):
        wire_real_discovery(monkeypatch, precluster=precluster, hits=limit_set, ths=ths)
        with pytest.raises(base.ScanDataUnavailable, match="预聚集最强 3 家但板块产出为空"):
            ma5.discover_boards(set(limit_set), TD_ISO)
        ths.assert_called_once_with("ths_concept")
    for rows in ([THS_INDEX, RuntimeError("boom")], [THS_INDEX, None], [THS_INDEX, [{"代码": "USHA"}, None, "x"]]):
        ths = mock.Mock(side_effect=rows)
        wire_real_discovery(monkeypatch, precluster=precluster, hits=limit_set, ths=ths)
        with pytest.raises(base.ScanDataUnavailable, match="预聚集最强 3 家但板块产出为空"):
            ma5.discover_boards(set(limit_set), TD_ISO)
        assert ths.call_count == 2                                               # 清单 + 一次成分，失败不重试不崩溃


def test_discover_boards_report_umbrella_only_is_legit_empty_not_outage(monkeypatch):
    """唯一 ≥3 家预聚集线索是财报伪伞 = 真实无线：正常返回空，不误报正向断供；
    正向守卫的证据只数真实概念线（伪伞 9 家 + 真实线 3 家取不到成分 → 报「最强 3 家」）。"""
    limit_set = {"600101", "600102", "600103"}
    em_code, em_const, ths = wire_real_discovery(
        monkeypatch, precluster={"2026中报预增": 3, "存算一体": 2}, hits=limit_set)
    out = ma5.discover_boards(set(limit_set), TD_ISO)
    assert out["boards"] == [] and out["concept_hit_ratio"] == 1.0
    assert [c.args[0] for c in em_code.call_args_list] == ["存算一体"]
    assert [c.args[0] for c in ths.call_args_list] == ["ths_concept"]
    wire_real_discovery(monkeypatch, precluster={"2026中报预增": 9, "机器人概念": 3}, hits=limit_set)
    with pytest.raises(base.ScanDataUnavailable, match="预聚集最强 3 家但板块产出为空"):
        ma5.discover_boards(set(limit_set), TD_ISO)


# ---------------------------------------------------------------- P0-1：同花顺概念成分本地存档（2026-12-10 L2 审查加固）

ROBO_CONSTITUENTS = ["000001", "000002", "600101", "600102", "600301", "600302"]   # THS 实时成分（升序）
ROBO_BOARD = {"board": "机器人概念", "limit_count": 3, "constituents": ROBO_CONSTITUENTS}


def _shift_days(days):
    """TD_ISO ± 自然日 → ISO 日期（存档日/缓存日偏移用）。"""
    return (date.fromisoformat(TD_ISO) + timedelta(days=days)).isoformat()


def _ths_cache_rows():
    with closing(db.get_conn()) as conn:
        conn.execute(ma5._THS_CACHE_DDL)
        return [dict(r) for r in conn.execute("SELECT * FROM ths_concept_constituents_cache ORDER BY concept")]


def _seed_ths_cache(concept, trade_date, codes_json, urfi="URFI885517"):
    with closing(db.get_conn()) as conn:
        conn.execute(ma5._THS_CACHE_DDL)
        conn.execute(
            "INSERT OR REPLACE INTO ths_concept_constituents_cache "
            "(concept, urfi_code, trade_date, codes_json, updated_at) VALUES (?,?,?,?,?)",
            (concept, urfi, trade_date, codes_json, "2026-12-01 18:35:00"),
        )
        conn.commit()


def test_ths_live_constituents_cached_then_reused_when_em_and_ths_both_dead(monkeypatch):
    """P0-1：同花顺实时成功 → 写独立表 ths_concept_constituents_cache（不碰东财 board_constituents_archive）；
    之后东财 push2 + 同花顺游客号同时失效（ths_query 全 None）→ 30 天内本地存档命中兜底成板，
    正向守卫不误报断供。存档读写均为用完即关的极短连接。"""
    limit_set = {"600101", "600102", "600301"}
    precluster = Counter({"机器人概念": 3, "量子科技": 3})   # 量子科技 THS 实时仅 2 只成分 → 不足不落档
    opened = []

    def _tracking_conn():                      # 记录每次存档读写打开的连接，事后核验已关闭
        conn = db.get_conn()
        opened.append(conn)
        return conn

    monkeypatch.setattr(ma5, "get_conn", _tracking_conn)
    wire_real_discovery(monkeypatch, precluster=precluster, hits=limit_set)
    first = ma5.discover_boards(set(limit_set), TD_ISO)
    assert first["boards"] == [ROBO_BOARD] and first["stale_concept_hits"] == 0
    rows = _ths_cache_rows()
    assert len(rows) == 1                                      # 只有拉到 ≥BOARD_MIN_LIMITS 只实时成分的概念落档
    row = rows[0]
    assert (row["concept"], row["urfi_code"], row["trade_date"]) == ("机器人概念", "URFI885517", TD_ISO)
    assert json.loads(row["codes_json"]) == ROBO_CONSTITUENTS and row["updated_at"]
    # 东财 + 同花顺实时双挂 → 读本地存档兜底成板（只读不回写）
    _, _, dead = wire_real_discovery(monkeypatch, precluster=precluster, hits=limit_set,
                                    ths=mock.Mock(return_value=None))
    again = ma5.discover_boards(set(limit_set), TD_ISO)
    assert again["boards"] == [ROBO_BOARD]
    dead.assert_called_once_with("ths_concept")               # 清单即断供：不再逐概念打实时成分
    assert _ths_cache_rows() == rows
    assert len(opened) == 3                                   # 一次写 + 两次读（量子科技无存档），各自独立极短事务
    for conn in opened:
        with pytest.raises(sqlite3.ProgrammingError, match="closed"):
            conn.execute("SELECT 1")                          # 绝不持有存档连接
    # 独立轻量表：东财日档 board_constituents_archive 未被创建、未被污染
    with closing(db.get_conn()) as conn:
        assert {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")} == {
            "ths_concept_constituents_cache"}


@pytest.mark.parametrize("offset,usable", [(0, True), (-1, True), (-30, True), (-31, False), (1, False)],
                         ids=["same-day", "-1d", "-30d", "-31d", "future"])
def test_ths_cache_window_is_30_calendar_days_and_never_crosses_into_future(monkeypatch, offset, usable):
    """存档日 ≤ 当日且距今 ≤THS_CACHE_MAX_DAYS(30) 自然日才可用：恰 30 天可用，31 天与未来日期拒用；
    拒用后东财/同花顺实时皆空 → 正向守卫照常 fail-closed（绝不拿过期/未来成分冒充）。"""
    assert ma5.THS_CACHE_MAX_DAYS == 30
    limit_set = {"600101", "600102", "600301"}
    precluster = Counter({"机器人概念": 3})
    _seed_ths_cache("机器人概念", _shift_days(offset), json.dumps(ROBO_CONSTITUENTS))
    wire_real_discovery(monkeypatch, precluster=precluster, hits=limit_set, ths=mock.Mock(return_value=None))
    assert (ma5._load_ths_constituents_cache("机器人概念", TD_ISO) is not None) is usable
    boards = ma5._discover_boards_with_ths_fallback(precluster, set(limit_set), TD_ISO)
    assert boards == ([ROBO_BOARD] if usable else [])
    if usable:
        assert ma5.discover_boards(set(limit_set), TD_ISO)["boards"] == [ROBO_BOARD]
    else:
        with pytest.raises(base.ScanDataUnavailable, match="预聚集最强 3 家但板块产出为空"):
            ma5.discover_boards(set(limit_set), TD_ISO)


@pytest.mark.parametrize("trade_date,codes_json,expected", [
    (_shift_days(-3), "[]", None),                                   # 空成分
    (_shift_days(-3), "not-json", None),                             # 坏 JSON
    (_shift_days(-3), '"[600101]"', None),                           # 非列表
    (_shift_days(-3), json.dumps(["6001", "600102X", 600102, None]), None),   # 无一合法 6 位代码
    (_shift_days(-3), json.dumps(["600101", "6001", 600102, None]), {"600101"}),   # 坏行剔除、好行保留
    ("2026-12-0x", json.dumps(ROBO_CONSTITUENTS), None),            # 非法存档日（字典序混过 SQL 过滤）
])
def test_ths_cache_rejects_unusable_payloads(monkeypatch, trade_date, codes_json, expected):
    _seed_ths_cache("机器人概念", trade_date, codes_json)
    hit = ma5._load_ths_constituents_cache("机器人概念", TD_ISO)
    assert hit is None if expected is None else hit == (trade_date, expected)
    assert ma5._load_ths_constituents_cache("无存档概念", TD_ISO) is None


def test_ths_cache_sqlite_failures_are_warnings_not_crashes(monkeypatch, caplog):
    """存档写失败不影响本轮用实时成分成板；读失败（双源皆空）按「无兜底」处理 → 正向守卫 fail-closed。"""
    limit_set = {"600101", "600102", "600301"}
    precluster = Counter({"机器人概念": 3})
    broken = mock.Mock(side_effect=sqlite3.OperationalError("database is locked"))
    monkeypatch.setattr(ma5, "get_conn", broken)
    with caplog.at_level(logging.WARNING, logger="ma5_core_screener"):
        wire_real_discovery(monkeypatch, precluster=precluster, hits=limit_set)
        assert ma5.discover_boards(set(limit_set), TD_ISO)["boards"] == [ROBO_BOARD]
        wire_real_discovery(monkeypatch, precluster=precluster, hits=limit_set,
                            ths=mock.Mock(return_value=None))
        with pytest.raises(base.ScanDataUnavailable, match="预聚集最强 3 家但板块产出为空"):
            ma5.discover_boards(set(limit_set), TD_ISO)
    assert broken.call_count == 2                               # 一次写 + 一次读，失败不重试不崩溃
    assert "ma5_core_ths_cache_write_failed" in caplog.text
    assert "ma5_core_ths_cache_read_failed" in caplog.text


# ---------------------------------------------------------------- P0-2：F10 概念 7 日补位（2026-12-10 L2 审查加固）

@pytest.mark.parametrize("entry,hits,members", [
    ({"date": _shift_days(-7), "concepts": ["机器人概念"]}, 1, Counter({"机器人概念": 1})),   # 恰 7 天
    ({"date": _shift_days(-1), "concepts": ["机器人概念"]}, 1, Counter({"机器人概念": 1})),   # 昨日
    ({"date": _shift_days(-8), "concepts": ["机器人概念"]}, 0, Counter()),      # 超过 7 天：过期不计
    ({"date": _shift_days(1), "concepts": ["机器人概念"]}, 0, Counter()),       # 未来日期：绝不穿越
    ({"date": TD_ISO, "concepts": ["机器人概念"]}, 0, Counter()),               # 当日缓存归命中率统计，不重复计
    ({"date": _shift_days(-3), "concepts": ["融资融券", "国企改革"]}, 1, Counter()),   # 纯伞：有数据但不进预聚集
    ({"date": _shift_days(-3), "concepts": []}, 0, Counter()),                   # 空列表
    ({"date": _shift_days(-3), "concepts": "机器人概念"}, 0, Counter()),        # 非列表
    ({"date": _shift_days(-3)}, 0, Counter()),                                    # 缺概念字段
    ({"date": "garbage", "concepts": ["机器人概念"]}, 0, Counter()),          # 非法日期
    ({"date": None, "concepts": ["机器人概念"]}, 0, Counter()),
    (None, 0, Counter()), ("garbage", 0, Counter()),
])
def test_stale_concept_backfill_validity_rules(monkeypatch, entry, hits, members):
    """补位只认「严格早于当日且 ≤STALE_CONCEPT_MAX_DAYS(7) 天」的非空概念缓存；命中口径与当日一致
    （原始缓存非空即算有概念数据），伞概念计入 member_count 时剔除。"""
    assert ma5.STALE_CONCEPT_MAX_DAYS == 7
    monkeypatch.setattr(co, "_concept_cache", {"600103": entry})
    assert ma5._stale_concept_backfill(["600103.SH", "600999", ""], TD_ISO) == (hits, members)
    assert ma5._cache_age_days(_shift_days(-7), TD_ISO) == 7
    assert ma5._cache_age_days(_shift_days(1), TD_ISO) == -1
    assert ma5._cache_age_days("bad", TD_ISO) is None and ma5._cache_age_days(None, TD_ISO) is None


def test_stale_concept_backfill_failure_degrades_to_fresh_ratio_only(temp_db, monkeypatch):
    """补位读缓存异常只 warning：退回纯当日命中率判定（40% <60% → fail-closed），既有当日票不动。"""
    series, caps = with_extra_limit_ups(n=2)
    wire_sync(monkeypatch, series=series, mv=caps, hits={"600101", "600102"})
    monkeypatch.setattr(co, "_concept_cache", {"600103": {"date": _shift_days(-2), "concepts": ["机器人概念"]}})
    set_pulse("attack", "进攻期")
    sid = ma5._ensure_screener()
    seed_pick(sid)
    monkeypatch.setattr(co, "_ensure_cache_loaded", mock.Mock(side_effect=RuntimeError("boom")))
    with pytest.raises(base.ScanDataUnavailable, match="补位 0 后有效覆盖率 40%"):
        ma5.sync_ma5_core_today(TD)
    assert [r["note"] for r in picks(sid)] == ["手工备注"]


def test_f10_low_hit_ratio_backfilled_by_concept_cache_within_7_days(temp_db, monkeypatch):
    """P0-2：5 只涨停当日仅命中 2 只（40% <60%），其余 3 只在 1..7 天内有本地概念缓存 →
    有效覆盖率 5/5 放行出票；补位概念并入预聚集（伞概念剔除）、funnel.stale_concept_hits 显性披露，
    concept_hit_ratio 仍只报当日新鲜命中率 0.4（补位绝不冒充当日缓存）。"""
    series, caps = with_extra_limit_ups(n=2)                   # 涨停集 600101/600102/600103/600105/600106
    discover = mock.Mock(return_value=[BOARD])
    wire_sync(monkeypatch, series=series, mv=caps, hits={"600101", "600102"},
              precluster=Counter({"机器人概念": 2}), boards=discover)
    monkeypatch.setattr(co, "_concept_cache", {
        "600103": {"date": _shift_days(-7), "concepts": ["机器人概念"]},             # 恰 7 天：计入
        "600105": {"date": _shift_days(-1), "concepts": ["量子科技", "融资融券"]},  # 伞概念不进预聚集
        "600106": {"date": _shift_days(-3), "concepts": ["机器人概念"]},
        "601999": {"date": _shift_days(-2), "concepts": ["非涨停票"]},             # 不在涨停集：不参与
    })
    set_pulse("attack", "进攻期")
    out = ma5.sync_ma5_core_today(TD)
    assert out["added"] == 1 and out["skipped_reason"] is None
    assert (out["funnel"]["concept_hits"], out["funnel"]["concept_total"]) == (2, 5)
    assert out["funnel"]["concept_hit_ratio"] == 0.4 and out["funnel"]["stale_concept_hits"] == 3
    discover.assert_called_once()
    assert discover.call_args.args[0] == Counter({"机器人概念": 4, "量子科技": 1})   # 当日 2 + 补位 2 / 补位 1


def test_f10_outage_with_expired_stale_cache_still_fails_closed(temp_db, monkeypatch):
    """超过 7 天/未来日期的过期缓存不计入补位：总覆盖仍 <60% → 依然 fail-closed 抛 ScanDataUnavailable，
    既有当日票不被覆盖；补到恰 60%（2+1）/5 才放行并披露补位 1。"""
    series, caps = with_extra_limit_ups(n=2)
    wire_sync(monkeypatch, series=series, mv=caps, hits={"600101", "600102"})
    set_pulse("attack", "进攻期")
    sid = ma5._ensure_screener()
    seed_pick(sid)
    stale_only = {
        "600103": {"date": _shift_days(-8), "concepts": ["机器人概念"]},      # 过期 8 天
        "600105": {"date": _shift_days(-45), "concepts": ["机器人概念"]},     # 过期 45 天
        "600106": {"date": _shift_days(1), "concepts": ["机器人概念"]},       # 未来日期
    }
    monkeypatch.setattr(co, "_concept_cache", stale_only)
    with pytest.raises(base.ScanDataUnavailable, match=re.escape(
            "命中率 40%（2/5）<60%（2026-12-10；7 日内本地缓存补位 0 后有效覆盖率 40% 仍不足")):
        ma5.sync_ma5_core_today(TD)
    assert [r["note"] for r in picks(sid)] == ["手工备注"]
    # 仅 1 只落在 7 日内 → (2+1)/5 恰 60%：放行，stale_concept_hits=1，当日命中率仍如实报 0.4
    monkeypatch.setattr(co, "_concept_cache", {
        **stale_only, "600103": {"date": _shift_days(-7), "concepts": ["机器人概念"]}})
    out = ma5.sync_ma5_core_today(TD)
    assert out["added"] == 1
    assert (out["funnel"]["concept_hit_ratio"], out["funnel"]["stale_concept_hits"]) == (0.4, 1)


def test_scan_drops_low_turnover_elephant_at_scan_level(monkeypatch):
    """2026-12-10 实跑：海康威视式大象股（3202 亿流值、成交 8 亿 → 换手 0.25%）其余条件全达标，
    仍被换手率估算下限在扫描层剔除（市值档透传到 evaluate_ma5_core，不靠纯成交额挤占槽位）。"""
    mv = {**MV, "600001.SH": {**MV["600001.SH"], "circ_mv": 3202.0}}
    wire_scan(monkeypatch, mv=mv)
    scan = ma5.scan_ma5_core(TD)
    assert scan["results"] == []
    assert scan["funnel"]["universe"] == 6 and scan["funnel"]["matched"] == 0
    assert scan["boards"] == [{"board": "机器人概念", "limits": 3, "candidates": 0, "picks": 0}]


def test_scan_without_cluster_line_is_legit_empty(monkeypatch):
    wire_scan(monkeypatch, series={k: v for k, v in SERIES.items() if k != "600103.SH"},
              mv={k: v for k, v in MV.items() if k != "600103.SH"},
              precluster=mock.Mock(side_effect=AssertionError("涨停不足 3 家不得触概念源")))
    scan = ma5.scan_ma5_core(TD)
    assert scan["results"] == [] and scan["funnel"]["limit_ups"] == 2 and scan["funnel"]["boards"] == 0


def test_scan_stk_limit_outage_still_blocks_limit_ups(monkeypatch):
    """stk_limit 接口挂 → 涨幅阈值兜底：涨停集照常识别，涨停票绝不静默入选。"""
    wire_scan(monkeypatch, limits="raise")
    scan = ma5.scan_ma5_core(TD)
    assert ma5.load_up_limits(TD) == {}                       # 接口挂 → 空 map → 全量走涨幅阈值
    assert scan["funnel"]["limit_ups"] == 3
    assert [p["symbol"] for p in scan["results"]] == ["600001"]


def test_scan_calendar_short_or_misaligned_raises(monkeypatch):
    wire_scan(monkeypatch, dates=DC[:-1])
    with pytest.raises(base.ScanDataUnavailable, match="交易日历不足"):
        ma5.scan_ma5_core(TD)
    shifted = [d.strftime("%Y-%m-%d") for d in pd.bdate_range(end="2026-12-09", periods=N)]
    wire_scan(monkeypatch, dates=[d.replace("-", "") for d in shifted])
    with pytest.raises(base.ScanDataUnavailable, match="交易日历不足"):
        ma5.scan_ma5_core(TD)


def _stale_panel():
    panel = build_panel()
    return panel[panel["date"] != TD_ISO]


@pytest.mark.parametrize("panel", [pd.DataFrame(columns=PANEL_COLS), _stale_panel()],
                         ids=["empty", "stale"])
def test_scan_empty_or_stale_panel_raises(monkeypatch, panel):
    wire_scan(monkeypatch, panel_override=panel)
    with pytest.raises(base.ScanDataUnavailable):
        ma5.scan_ma5_core(TD)


def test_scan_missing_adjust_factor_raises_through_real_panel(monkeypatch):
    """复权因子缺档：走真实 bulk_daily_panel → _apply_adj_factor 抛错（不复权裸价出票）。"""
    panel = build_panel()
    wire_scan(monkeypatch, real_panel=True)
    monkeypatch.setattr(base, "MIN_MARKET_ROWS", 1)
    monkeypatch.setattr(ma5.tc.pro, "daily",
                        lambda trade_date=None, fields=None, **kw: panel.loc[panel["trade_date"] == trade_date, PANEL_COLS].copy())
    factors = pd.DataFrame({"ts_code": list(SERIES), "adj_factor": 1.0})
    missing = factors[factors["ts_code"] != "600001.SH"]

    def adj_factor(trade_date=None, fields=None, **kw):
        return missing if trade_date == DC[0] else factors

    monkeypatch.setattr(ma5.tc.pro, "adj_factor", adj_factor)
    with pytest.raises(base.ScanDataUnavailable, match="复权因子缺失"):
        ma5.scan_ma5_core(TD)


def test_scan_missing_market_cap_raises_through_real_caps(monkeypatch):
    """市值缺档：真实 bulk_mv_and_names fail-closed（当日行情内有票无市值/名称即抛错）。"""
    caps = {k: v for k, v in MV.items() if k != "600002.SH"}
    wire_scan(monkeypatch, mv=caps, real_caps=True)
    with pytest.raises(base.ScanDataUnavailable, match="流通市值"):
        ma5.scan_ma5_core(TD)


# ---------------------------------------------------------------- 入库（临时库 + 真实 replace_today_picks）

@pytest.fixture
def temp_db(monkeypatch, tmp_path):
    path = tmp_path / "reviews.db"
    monkeypatch.setattr(db, "DB_PATH", str(path))
    db.init_db()
    return path


def wire_sync(monkeypatch, *, gate=None, **scan_kw):
    calls = wire_scan(monkeypatch, **scan_kw)
    g = {"ok": True, "reason": "", "pool_size": 60, "top_streak": 5} if gate is None else gate
    monkeypatch.setattr(ma5, "sentiment_gate_retryable", g if callable(g) else (lambda td_iso: dict(g)))
    monkeypatch.setattr(tc, "_is_open_trade_day", lambda compact: True)
    monkeypatch.setattr(pattern_exclusion, "tags_for_pick", lambda symbol, td_iso, **kw: [])
    monkeypatch.setattr(ma5, "evaluate_in_progress", lambda *a, **k: None)
    # 显式传参不得重解析日期（防指数发布闸钳日）
    monkeypatch.setattr(tc, "resolve_trade_date", mock.Mock(side_effect=AssertionError("不得重解析显式日期")))
    return calls


def set_pulse(posture, phase):
    with closing(db.get_conn()) as conn:
        conn.execute(
            "INSERT OR REPLACE INTO market_pulse_history (trade_date, posture_class, phase) VALUES (?,?,?)",
            (TD_ISO, posture, phase),
        )
        conn.commit()


def seed_pick(sid, symbol="600001", note="手工备注"):
    with closing(db.get_conn()) as conn:
        conn.execute(
            "INSERT INTO screener_picks (screener_id, pick_date, symbol, name, note) VALUES (?,?,?,?,?)",
            (sid, TD_ISO, symbol, "甲", note),
        )
        conn.commit()


def picks(sid):
    with closing(db.get_conn()) as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM screener_picks WHERE screener_id=? AND pick_date=? ORDER BY symbol", (sid, TD_ISO))]


def test_sync_non_retreat_day_keeps_live_note_and_fields(temp_db, monkeypatch):
    wire_sync(monkeypatch)
    set_pulse("attack", "进攻期")
    out = ma5.sync_ma5_core_today(TD)
    assert out["added"] == 1 and out["total"] == 1 and out["skipped_reason"] is None
    assert out["funnel"]["matched"] == 1 and out["boards"][0]["picks"] == 1
    assert out["new_picks"][0] == {
        "symbol": "600001", "name": "甲", "board": "机器人概念", "rank": 1, "entry_close": 10.5,
        "dist_ma5_pct": pytest.approx(1.942, abs=1e-3), "pct_today": pytest.approx(0.9615, abs=1e-3),
        "amount_yi": 8.0, "circ_mv_yi": 120.0, "risk_level": "贴线低吸·距MA5+1.9%",
    }
    rows = picks(out["screener_id"])
    assert len(rows) == 1
    row = rows[0]
    assert row["pick_date"] == TD_ISO and row["entry_close"] == 10.5 and row["entry_trade_date"] == TD_ISO
    assert row["sector"] == "机器人概念" and row["risk_level"] == "贴线低吸·距MA5+1.9%"
    assert row["note"] == ("机器人概念(涨停3家)·MA5(前复权)防守10.30(距+1.9%)·今日+1.0%"
                           "·5日+5.0%/20日+5.0%·额8.0亿·流值120亿·换手6.7%·主力—")
    assert not row["note"].startswith("影子·")
    assert "红线" not in row["note"] and "支撑" not in row["note"]
    with closing(db.get_conn()) as conn:
        screener = dict(conn.execute("SELECT * FROM screeners WHERE id=?", (out["screener_id"],)).fetchone())
        batch = dict(conn.execute("SELECT * FROM scan_batches WHERE screener_id=?", (out["screener_id"],)).fetchone())
    assert screener["name"] == ma5.SCREENER_NAME and screener["sort_order"] == ma5.SORT_ORDER
    assert screener["hold_days"] == 2 and screener["target_pct"] == 10.0 and screener["benchmark"] == "000300.SH"
    assert screener["description"] == ma5.SCREENER_DESC
    assert batch["pick_date"] == TD_ISO and batch["strategy_desc"] == ma5.SCREENER_DESC
    # 同日重跑：DELETE→upsert，不重复入池
    assert ma5.sync_ma5_core_today(TD)["total"] == 1


def test_sync_retreat_day_auto_shadow_prefix_via_single_source(temp_db, monkeypatch):
    """退潮日照常出票，前缀由 replace_today_picks 单源自动加；本模块零手动处理。"""
    wire_sync(monkeypatch)
    set_pulse("defend", "退潮期")
    out = ma5.sync_ma5_core_today(TD)
    assert out["added"] == 1
    row = picks(out["screener_id"])[0]
    assert row["note"].startswith("影子·机器人概念(涨停3家)·MA5(前复权)防守10.30")
    assert row["note"].count("影子·") == 1
    assert row["risk_level"] == "贴线低吸·距MA5+1.9%"      # risk_level 不承载分轨标记
    # 同日脉搏更新为非退潮 → 重扫恢复 live 原样（前缀随单源自动去除，非手动增删）
    set_pulse("trial", "混沌期")
    ma5.sync_ma5_core_today(TD)
    assert picks(out["screener_id"])[0]["note"].startswith("机器人概念(涨停3家)")


def test_sync_pulse_missing_raises_and_keeps_existing_picks(temp_db, monkeypatch):
    """P0 脉搏前置闸：当日脉搏未落库 → 抛错重试，不盲出 live 票、不覆盖既有当日票。"""
    wire_sync(monkeypatch)
    scan = mock.Mock(wraps=ma5.scan_ma5_core)
    monkeypatch.setattr(ma5, "scan_ma5_core", scan)
    with pytest.raises(base.ScanDataUnavailable, match="当日市场脉搏未就绪"):
        ma5.sync_ma5_core_today(TD)
    scan.assert_not_called()
    with closing(db.get_conn()) as conn:
        sid = conn.execute("SELECT id FROM screeners WHERE name=?", (ma5.SCREENER_NAME,)).fetchone()[0]
    seed_pick(sid)
    with pytest.raises(base.ScanDataUnavailable):
        ma5.sync_ma5_core_today(TD)
    assert [r["note"] for r in picks(sid)] == ["手工备注"]
    # 仅前日脉搏落库（exact 语义）同样拦截：绝不借用前日姿态
    with closing(db.get_conn()) as conn:
        conn.execute(
            "INSERT INTO market_pulse_history (trade_date, posture_class, phase) VALUES (?,?,?)",
            (DATES[-2], "attack", "进攻期"),
        )
        conn.commit()
    with pytest.raises(base.ScanDataUnavailable):
        ma5.sync_ma5_core_today(TD)


def test_sync_sentiment_gate_blocked_zero_picks_with_reason(temp_db, monkeypatch):
    wire_sync(monkeypatch, gate={"ok": False, "reason": "涨停35家<40且最高3板<4，冰点/退潮不出票",
                                 "pool_size": 35, "top_streak": 3})
    set_pulse("attack", "进攻期")
    scan = mock.Mock(side_effect=AssertionError("门拦日不得扫描"))
    monkeypatch.setattr(ma5, "scan_ma5_core", scan)
    sid = ma5._ensure_screener()
    seed_pick(sid)
    out = ma5.sync_ma5_core_today(TD)
    scan.assert_not_called()
    assert out["added"] == 0 and out["total"] == 0
    assert out["skipped_reason"] == "涨停35家<40且最高3板<4，冰点/退潮不出票"
    assert out["funnel"] == {"pool_size": 35, "top_streak": 3} and out["boards"] == []
    assert picks(sid) == []                                   # 门拦日当日批次清空
    asyncio.run(signal_screener._record_gate_block_from_result(out, TD_ISO))   # 门拦留痕可达 scan_gate_blocks
    with closing(db.get_conn()) as conn:
        row = conn.execute("SELECT blocked_reason FROM scan_gate_blocks WHERE screener_id=? AND pick_date=?",
                           (sid, TD_ISO)).fetchone()
    assert row[0] == out["skipped_reason"]


def test_sync_gate_data_unavailable_raises_keeps_picks(temp_db, monkeypatch):
    wire_sync(monkeypatch, gate=mock.Mock(side_effect=base.ScanDataUnavailable("涨停池缺失")))
    set_pulse("attack", "进攻期")
    sid = ma5._ensure_screener()
    seed_pick(sid)
    with pytest.raises(base.ScanDataUnavailable, match="涨停池缺失"):
        ma5.sync_ma5_core_today(TD)
    assert picks(sid)


def test_sync_archived_returns_retired(temp_db, monkeypatch):
    wire_sync(monkeypatch)
    set_pulse("attack", "进攻期")
    sid = ma5._ensure_screener()
    with closing(db.get_conn()) as conn:
        conn.execute("UPDATE screeners SET archived=1 WHERE id=?", (sid,))
        conn.commit()
    scan = mock.Mock(side_effect=AssertionError("归档器不得扫描"))
    monkeypatch.setattr(ma5, "scan_ma5_core", scan)
    out = ma5.sync_ma5_core_today(TD)
    scan.assert_not_called()
    assert out == {"date": TD_ISO, "screener_id": sid, "added": 0, "total": 0,
                   "skipped_reason": "已归档", "funnel": {}, "boards": []}


@pytest.mark.parametrize("scan_kw", [
    {"hits": {"600101"}},                 # F10 概念命中率 <60%
    {"boards": []},                       # 正向断供
    {"mv": mock.Mock(side_effect=base.ScanDataUnavailable("流通市值 数据缺失或不足"))},
    {"real_panel": True},                 # 复权因子缺失（下方单独接线）
])
def test_sync_data_outage_raises_and_keeps_existing_picks(temp_db, monkeypatch, scan_kw):
    wire_sync(monkeypatch, **scan_kw)
    set_pulse("attack", "进攻期")
    if scan_kw.get("real_panel"):
        panel = build_panel()
        monkeypatch.setattr(base, "MIN_MARKET_ROWS", 1)
        monkeypatch.setattr(ma5.tc.pro, "daily", lambda trade_date=None, fields=None, **kw: panel.loc[
            panel["trade_date"] == trade_date, PANEL_COLS].copy())
        monkeypatch.setattr(ma5.tc.pro, "adj_factor", lambda trade_date=None, fields=None, **kw: pd.DataFrame())
    sid = ma5._ensure_screener()
    seed_pick(sid)
    with pytest.raises(base.ScanDataUnavailable):
        ma5.sync_ma5_core_today(TD)
    assert [r["note"] for r in picks(sid)] == ["手工备注"]
    with closing(db.get_conn()) as conn:   # scan_batches 在首次成功 replace_today_picks 时才建表
        if screener_metrics.has_scan_batches_table(conn):
            assert conn.execute("SELECT COUNT(*) FROM scan_batches WHERE screener_id=?", (sid,)).fetchone()[0] == 0


def test_sync_no_cluster_line_records_empty_batch(temp_db, monkeypatch):
    series = {k: v for k, v in SERIES.items() if k != "600103.SH"}
    wire_sync(monkeypatch, series=series, mv={k: v for k, v in MV.items() if k != "600103.SH"})
    set_pulse("attack", "进攻期")
    out = ma5.sync_ma5_core_today(TD)
    assert out["added"] == 0 and out["skipped_reason"] is None
    assert out["funnel"]["limit_ups"] == 2 and out["boards"] == []
    assert picks(out["screener_id"]) == []


def test_sync_resolves_date_only_when_omitted(temp_db, monkeypatch):
    wire_sync(monkeypatch)
    set_pulse("attack", "进攻期")
    monkeypatch.setattr(tc, "resolve_trade_date", mock.Mock(return_value=TD))
    assert ma5.sync_ma5_core_today()["date"] == TD_ISO
    tc.resolve_trade_date.assert_called_once_with(None, force=True)


# ---------------------------------------------------------------- wiring

def test_wiring_signal_chain_api_endpoint_and_not_in_verdict_chain():
    sched = {key: (label, fn, minute, needs_idx) for key, label, fn, minute, needs_idx in
             signal_screener._get_scan_schedule()}
    label, fn, minute, needs_idx = sched["ma5_core"]
    assert (label, minute, needs_idx) == ("贴线核心低吸", 18 * 60 + 35, True)
    assert fn is ma5.sync_ma5_core_today
    assert minute > sched["turning_first_board"][2]          # 排在依赖脉搏的 #26 之后
    assert screener_api._SCAN_KEYS_BY_SCREENER_NAME["贴线·核心低吸"] == ("ma5_core",)
    assert sum(1 for keys in screener_api._SCAN_KEYS_BY_SCREENER_NAME.values() if "ma5_core" in keys) == 1
    routes = [r for r in screener_api.router.routes if getattr(r, "path", "") == "/scan/ma5-core"]
    assert len(routes) == 1 and "POST" in routes[0].methods
    assert any(getattr(d, "dependency", None) is local_security.require_local_write for d in routes[0].dependencies)
    verdict_tasks = decision_engine._post_verdict_tasks()
    assert "ma5_core" not in {key for key, _fn in verdict_tasks}
    assert all(fn is not ma5.sync_ma5_core_today for _key, fn in verdict_tasks)
    assert screener_api.scan_ma5_core_ep.__doc__ and "贴线·核心低吸" in screener_api.scan_ma5_core_ep.__doc__


def test_endpoint_delegates_annotates_redline_and_guards_unpublished_date(monkeypatch):
    result = {"date": TD_ISO, "screener_id": 31, "added": 0, "total": 0, "skipped_reason": None}
    sync = mock.Mock(return_value=result)
    monkeypatch.setattr(ma5, "sync_ma5_core_today", sync)
    annotate = mock.Mock()
    monkeypatch.setattr(screener_api, "_annotate_redline", annotate)
    assert screener_api.scan_ma5_core_ep(date=None) is result
    sync.assert_called_once_with(None)
    annotate.assert_called_once_with(TD_ISO)
    sync.reset_mock()
    monkeypatch.setattr(tc, "resolve_trade_date", lambda date, force=False: TD)
    assert screener_api.scan_ma5_core_ep(date=TD_ISO) is result
    sync.assert_called_once_with(TD)
    with pytest.raises(HTTPException) as exc:
        screener_api.scan_ma5_core_ep(date=DATES[-2])       # 未发布日：钳日即 400，不覆盖昨日批次
    assert exc.value.status_code == 400
    assert sync.call_count == 1
    sync.side_effect = base.ScanDataUnavailable("not ready")
    with pytest.raises(HTTPException) as exc:
        screener_api.scan_ma5_core_ep(date=None)
    # 公开版脱敏：原始异常文本只进服务端日志，不回传客户端
    assert exc.value.status_code == 500
    assert "贴线核心低吸扫描同步失败" in exc.value.detail
    assert "not ready" not in exc.value.detail
    sync.side_effect = tc.TushareTokenRequiredError("need token")
    with pytest.raises(HTTPException) as exc_tok:
        screener_api.scan_ma5_core_ep(date=None)
    assert exc_tok.value.status_code == 503 and "need token" in exc_tok.value.detail


def test_metadata_thresholds_and_tier_pinned():
    assert (ma5.SCREENER_NAME, ma5.SORT_ORDER, ma5.HOLD_DAYS, ma5.TARGET_PCT, ma5.BENCHMARK) == (
        "贴线·核心低吸", 31, 2, 10.0, "000300.SH")
    assert (ma5.LOOKBACK_DAYS, ma5.BOARD_MIN_LIMITS, ma5.MAX_BOARDS, ma5.PICKS_PER_BOARD,
            ma5.MAX_DAILY_PICKS, ma5.MIN_CONCEPT_HIT_RATIO) == (21, 3, 4, 3, 8, 0.60)
    assert (ma5.MIN_PCT_TODAY, ma5.MAX_DIST_MA5_PCT, ma5.MAX_RET_5D, ma5.MAX_RET_20D) == (0.8, 5.5, 12.0, 15.0)
    assert (ma5.MIN_AMOUNT_YI, ma5.MIN_CIRC_MV_YI, ma5.MIN_VOL_RATIO, ma5.LIMIT_BUFFER_PCT) == (5.0, 40.0, 0.85, 0.5)
    assert ma5.MIN_TURNOVER_PCT == 2.0                                           # 2026-12-10 实跑拍板：换手率估算下限
    assert (ma5.THS_CACHE_MAX_DAYS, ma5.STALE_CONCEPT_MAX_DAYS) == (30, 7)       # 2026-12-10 L2 审查加固
    assert ma5.LOOKBACK_DAYS == ma5.RET_20_WINDOW + 1 == 21
    assert (ma5.BOARD_MIN_LIMITS, ma5.MAX_BOARDS) == (bss.BOARD_MIN_LIMITS, bss.MAX_BOARDS)   # 与 #17 同口径
    assert screener_tiers.tier_of(31) == "B" == screener_tiers.tier_of(999)                  # 默认 B 观察
    assert ma5.SCREENER_NAME not in screener_tiers.TIERS


def test_module_leaves_shadow_prefix_to_single_source():
    """宪法 §2.3：不手动增删前缀、不入退潮 live 白名单——源码级防回归。"""
    src = Path(ma5.__file__).read_text(encoding="utf-8")
    for token in ("SHADOW_PREFIX", "影子", "RETREAT_LIVE_WHITELIST_IDS", "_post_verdict_tasks"):
        assert token not in src, token
    assert base.RETREAT_LIVE_WHITELIST_IDS == {19, 27}          # 退潮 live 白名单未扩容（宪法 §2.3）


def test_spec_preregistration_document_pinned():
    """公开版不含内部 .trellis 文档：直接锁定模块内预注册常量与契约锚点。"""
    assert ma5.SCREENER_NAME == "贴线·核心低吸"
    assert ma5.MIN_TURNOVER_PCT == 2.0
    assert ma5.THS_CACHE_MAX_DAYS == 30
    assert ma5.STALE_CONCEPT_MAX_DAYS == 7
    assert ma5.MIN_CONCEPT_HIT_RATIO > 0
    assert hasattr(ma5, "_REPORT_UMBRELLA_RE")
    doc = ma5.__doc__ or ""
    for anchor in ("T+1", "ths_concept_constituents_cache", "stale_concept_hits", "50 交易日"):
        assert anchor in doc, anchor
