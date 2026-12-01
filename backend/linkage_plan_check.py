# -*- coding: utf-8 -*-
"""盘中联动计划验证条（2026-10-26 终审契约）。

只读联动雷达（linkage_fund_radar）最新 close 档，取六态进攻态（加速/扩散/启动）
按总分前 PLAN_TOP_N 个作盘后计划（2026-11-03 统一口径，与 /linkage 所见一致），
叠加当日东财板块快照给出四态判决：fulfilled / weakening / pending / missing。

设计铁律：
- **不自比**：实时快照的 trade_date 必须**晚于**盘后计划日才可用；收盘后/非交易时段
  最新计划与实时同日时，回退到实时日之前最近一份 ready 计划来验证（如 T-1 计划 × T 收盘），
  找不到更早计划才一律判 missing；
- 盘后计划与实时快照彻底分离：实时源挂了只降级 live_available=False 并给 live_reason，
  盘后计划本身（板块清单、六态、理由）原样保留；
- 雷达读失败/不可用/无进攻态 → 空计划并给 plan_reason，绝不回退旧决策板；
- fulfilled 需同时过两闸：绝对涨幅 >= 1.0 且 >= 实时池中位数（防普涨日灌票）；
- 实时池只是资金榜动态子集（约 69 个板块），榜外计划板块按 BK 代码补报价（ulist f3），
  有时间闸防串日、60 秒缓存（失败也缓存）防分钟轮询打爆限流；中位数仍只用实时池。
"""
from __future__ import annotations

import logging
import time
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import linkage_fund_radar
import market_sources
import sector_history
import tushare_client as tc

logger = logging.getLogger("linkage_plan_check")

# fulfilled 的绝对涨幅闸（与决策板 C 类启动下限同量级）
FULFILLED_ABS_PCT = 1.0
# weakening 的转跌闸（与决策板 B 类 RISK_TODAY_PCT 一致）
WEAKENING_PCT = -0.5

_VERDICT_KEYS = ("fulfilled", "weakening", "pending", "missing")

# 计划口径（2026-11-03 统一）：联动雷达六态里的进攻态，须与 _classify_sector_state 返回值逐字一致
OFFENSIVE_STATES = ("加速", "扩散", "启动")
PLAN_TOP_N = 10

_CN_TZ = ZoneInfo("Asia/Shanghai")
_QUOTE_TTL_SECONDS = 60
_QUOTE_CACHE: dict[tuple[str, tuple[str, ...]], tuple[float, dict[str, float]]] = {}


def _median(values: list[float]) -> float | None:
    ordered = sorted(v for v in values if v is not None)
    n = len(ordered)
    if n == 0:
        return None
    return ordered[n // 2] if n % 2 == 1 else (ordered[n // 2 - 1] + ordered[n // 2]) / 2


def _load_live() -> tuple[dict[str, float], str, bool, str]:
    """实时板块快照 → (板块→涨幅映射, 生成时间, 是否拿到, 快照交易日)。失败降级为空。"""
    try:
        live_date = tc._format_date(tc.resolve_live_trade_date())
        payload = market_sources.get_eastmoney_sector_fund_snapshot(live_date, live_date) or {}
        items = payload.get("items") or []
        live = {i["sector"]: i["pct_chg"] for i in items if i.get("sector") is not None}
        live = {s: v for s, v in live.items() if v is not None}
        return live, payload.get("generated_at") or "", bool(live), payload.get("trade_date") or ""
    except Exception:
        logger.warning("实时板块快照读取失败，验证条降级为盘后计划", exc_info=True)
        return {}, "", False, ""


def _quote_fill_allowed(live_trade_date: str, now: datetime | None = None) -> bool:
    """此刻的板块报价是否就是实时日的数据（防串日）。

    当日：过 09:25 集合竞价才算当日；已过实时日：非交易日或次日 09:15 竞价前，
    报价仍停在实时日收盘，可用；次日竞价窗内报价已变，不补。
    """
    now = now or datetime.now(_CN_TZ)
    today = now.date().isoformat()
    hhmm = now.strftime("%H%M")
    if today == live_trade_date:
        return hhmm >= "0925"
    if today > live_trade_date:
        return hhmm < "0915" or not tc._is_open_trade_day(now.strftime("%Y%m%d"))
    return False


def _fill_off_list_quotes(codes: list[str], live_trade_date: str) -> dict[str, float]:
    """榜外计划板块按代码补实时涨幅；失败/闸关一律返回空（维持 missing）。"""
    if not codes or not _quote_fill_allowed(live_trade_date):
        return {}
    key = (live_trade_date, tuple(sorted(codes)))
    cached = _QUOTE_CACHE.get(key)
    if cached and time.monotonic() - cached[0] < _QUOTE_TTL_SECONDS:
        return cached[1]
    try:
        quotes = market_sources.get_board_quote_pcts(codes)
    except Exception:
        logger.warning("榜外计划板块补报价失败，维持缺实时", exc_info=True)
        quotes = {}
    _QUOTE_CACHE.clear()  # 只留最新一组，防无界增长
    _QUOTE_CACHE[key] = (time.monotonic(), quotes)
    return quotes


def _verdict(live_pct: float | None, live_median: float | None) -> str:
    if live_pct is None:
        return "missing"
    if live_pct >= FULFILLED_ABS_PCT and (live_median is None or live_pct >= live_median):
        return "fulfilled"
    if live_pct <= WEAKENING_PCT:
        return "weakening"
    return "pending"


def _previous_ready_plan_date(live_trade_date: str) -> str:
    """实时日之前最近一份 ready（非 partial）收盘计划日；没有返回空串。"""
    prev_day = (date.fromisoformat(live_trade_date) - timedelta(days=1)).isoformat()
    for payload in reversed(sector_history.list_sector_close_snapshots(end=prev_day)):
        if str(payload.get("status") or "") != "partial":
            return str(payload.get("trade_date") or "")
    return ""


def _load_plan(date_iso: str | None = None) -> tuple[str, list[dict], str]:
    """联动雷达 close 档（缺省最新）→ (计划日, 进攻态前 PLAN_TOP_N 行, 空计划原因)。

    fail-closed：雷达读失败/不可用/无进攻态一律空计划并披露原因，绝不回退旧决策板。
    """
    try:
        radar = linkage_fund_radar.get_linkage_fund_radar(date_iso)
    except Exception:
        logger.warning("联动雷达读取失败，验证条空计划", exc_info=True)
        return "", [], "联动雷达读取失败"
    plan_date = radar.get("trade_date") or ""
    if not radar.get("available"):
        warnings = radar.get("risk_warnings") or []
        reason = (warnings[0].get("message") if warnings else "") or "联动雷达不可用"
        return plan_date, [], reason
    # sector_layer 已按 total_score 降序，沿用雷达顺序与 /linkage 表格顶部一致
    rows = [r for r in radar.get("sector_layer") or [] if r.get("sector_state") in OFFENSIVE_STATES]
    if not rows:
        return plan_date, [], f"联动雷达 {plan_date} 无进攻态板块（加速/扩散/启动）"
    return plan_date, rows[:PLAN_TOP_N], ""


def get_linkage_plan_check() -> dict:
    """盘后联动计划的盘中验证总装。"""
    plan_date, plan_rows, plan_reason = _load_plan()

    live, live_at, live_ok, live_trade_date = _load_live()
    # 收盘后最新计划与实时同日：改验实时日之前最近一份 ready 计划（T-1 计划 × T 实时/收盘）
    if live_ok and live_trade_date and plan_date and live_trade_date <= plan_date:
        try:
            prev_date = _previous_ready_plan_date(live_trade_date)
        except Exception:
            logger.warning("读取上一份 ready 计划日失败，维持自比闸", exc_info=True)
            prev_date = ""
        if prev_date:
            plan_date, plan_rows, plan_reason = _load_plan(prev_date)
    # 自比闸（终审 P1-1）：实时日必须晚于计划日，否则=自己验证自己，全部判 missing。
    live_reason = ""
    if not live_ok:
        live_reason = "实时板块快照不可用（源故障或无数据），仅有盘后计划"
    elif not live_trade_date or not plan_date or live_trade_date <= plan_date:
        live_reason = f"实时日 {live_trade_date or '未知'} ≤ 计划日 {plan_date}，等下一交易日盘中验证"
        live_ok = False
    live_available = live_ok
    live_median = _median(list(live.values())) if live_available else None
    effective_live = live if live_available else {}
    off_list_codes = [
        str(row.get("sector_code"))
        for row in plan_rows
        if live_available and row.get("sector_code") and (row.get("sector_name") or "") not in effective_live
    ]
    code_quotes = _fill_off_list_quotes(off_list_codes, live_trade_date)

    items: list[dict] = []
    for row in plan_rows:
        sector = row.get("sector_name") or ""
        live_pct = effective_live.get(sector)
        if live_pct is None and live_available:
            live_pct = code_quotes.get(str(row.get("sector_code") or ""))
        items.append({
            "sector": sector,
            "plan_state": row.get("sector_state") or "",
            "state_reason": row.get("state_reason") or "",
            "plan_score": row.get("total_score"),
            "live_pct": live_pct,
            "verdict": _verdict(live_pct, live_median),
        })

    counts = {k: sum(1 for i in items if i["verdict"] == k) for k in _VERDICT_KEYS}
    return {
        "plan_date": plan_date,
        "plan_reason": plan_reason,
        "live_at": live_at if live_available else "",
        # 实时快照所属交易日：前端三源串联闸据此拒绝与非当日池/资金档串日混算
        "live_trade_date": live_trade_date if live_available else "",
        "live_available": live_available,
        "live_reason": live_reason,
        "items": items,
        "counts": counts,
    }
