# -*- coding: utf-8 -*-
"""盯单体检面板（2026-11-10 P1，任务 11-10-watch-signal-slim-panel）。

五层证据只摆事实、不下结论（持有/减仓/清仓留给 P3）：
持仓与纪律 / 个股资金三日 / 分时 / 板块 / 大盘。
每层独立兜底：取数失败只把该层置 {"status": "missing"}，不拖垮其他层——
这是展示层的宽容；fail-closed 由 P3 结论层表达（缺两层不给持有）。

零新增上游请求：个股数值取盯单快照缓存行，持仓取 reviews，板块判词取
sector_decision_history，大盘取 market_verdict 缓存与情绪闸只读摘要。
"""
from __future__ import annotations

import logging
from datetime import datetime
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

FLOW_DAYS = 3
FAMILY_MEMBERS_SHOWN = 5
# 2026-11-11 线上实测：后端进程跑在美西时区，「今天」必须按 A 股（北京时间）算
_CN_TZ = ZoneInfo("Asia/Shanghai")
_CALENDAR_LOOKAHEAD = 120


def _ok(**fields) -> dict:
    return {"status": "ok", **fields}


def _layer(name: str, code: str, fn) -> dict:
    try:
        return fn()
    except Exception as exc:  # noqa: BLE001 —— 展示层逐层兜底
        logger.warning("watch_health_layer_failed layer=%s code=%s", name, code, exc_info=True)
        return {"status": "missing", "reason": str(exc) or type(exc).__name__}


def _pct(a: float | None, b: float | None) -> float | None:
    if a is None or not b:
        return None
    return round((a / b - 1) * 100, 2)


def _holding_days(entry_date: str, today: str, trade_dates_after) -> int | None:
    """持有交易日数（含买入日，与 discipline.ts countHoldingTradingDays 同口径）；缺日历 → None。"""
    if not entry_date:
        return None
    after = trade_dates_after(entry_date, _CALENDAR_LOOKAHEAD)
    if not after:
        return None
    return 1 + sum(1 for d in after if d <= today)


def _holding_layer(code: str, row: dict, today: str, conn_factory, trade_dates_after) -> dict:
    from reviews_api import _symbol_variants

    variants = _symbol_variants(code)
    placeholders = ",".join("?" for _ in variants)
    conn = conn_factory()
    try:
        review = conn.execute(
            f"SELECT * FROM reviews WHERE symbol IN ({placeholders}) ORDER BY review_date DESC, id DESC LIMIT 1",
            variants,
        ).fetchone()
    finally:
        conn.close()
    if review is None or review["position_status"] != "holding":
        return _ok(held=False)
    price = row.get("price")
    cost = review["holding_cost"]
    keys = set(review.keys())
    init_stop = review["initial_stop_price"] if "initial_stop_price" in keys else None
    # 2026-12-08 进化审 Wave 2：与全仓口径对齐，stop_price 缺失时用 initial_stop_price 兜底
    stop = review["stop_price"] if (review["stop_price"] or 0) > 0 else init_stop
    return _ok(
        held=True, cost=cost, price=price, pnl_pct=_pct(price, cost),
        stop=stop, stop_gap_pct=_pct(stop, price),
        entry_date=review["entry_date"] or "",
        holding_days=_holding_days(review["entry_date"] or "", today, trade_dates_after),
        max_holding_days=review["max_holding_days"], logic_status=review["logic_status"] or "",
    )


def _flow_layer(row: dict, today: str) -> dict:
    days = list(row.get("flow_days") or [])[-FLOW_DAYS:]
    if not days:
        return {"status": "missing", "reason": "无资金历史"}
    from watchlist_monitor import compute_net_strength

    float_mv = row.get("float_mv")
    return _ok(days=[
        {"date": d["date"], "main_net": d["main_net"],
         "float_pct": compute_net_strength(d["main_net"], float_mv), "live": d["date"] == today}
        for d in days
    ])


def _intraday_layer(row: dict) -> dict:
    return _ok(verdict=row.get("verdict"), speed_5m=row.get("speed_5m"),
               volume_ratio=row.get("volume_ratio"), commit_ratio=row.get("commit_ratio"))


def _sector_decision(row: dict, conn_factory) -> dict | None:
    """最新交易日板块判词：board_code / 同名精确匹配优先；否则按行业家族聚合
    （sector_family.family_verdict，平票=族内分歧）并列出成员；取不到 → None。
    2026-11-11 线上实测：旧逻辑取同族第一条，「元件」被配成「AI芯片」，误导。"""
    try:
        conn = conn_factory()
        try:
            latest = conn.execute("SELECT MAX(trade_date) FROM sector_decision_history").fetchone()[0]
            if not latest:
                return None
            rows = conn.execute(
                "SELECT trade_date, sector, decision_state, decision_label, board_code, evidence"
                " FROM sector_decision_history WHERE trade_date=? ORDER BY rowid", (latest,),
            ).fetchall()
        finally:
            conn.close()
    except Exception:  # noqa: BLE001 —— 判词缺档不拖垮板块层的行内数值
        logger.warning("watch_health_sector_decision_failed code=%s", row.get("code"), exc_info=True)
        return None
    from sector_family import family_of, family_verdict

    board_code = row.get("board_code")
    industry = row.get("industry") or ""
    hit = next((r for r in rows if board_code and r["board_code"] == board_code), None)
    if hit is None:
        hit = next((r for r in rows if industry and r["sector"] == industry), None)
    if hit is not None:
        return {"sector": hit["sector"], "label": hit["decision_label"], "state": hit["decision_state"],
                "date": hit["trade_date"], "evidence": hit["evidence"] or ""}
    family = family_of(industry) if industry else ""
    members = [r for r in rows if family and family_of(r["sector"]) == family]
    if not members:
        return None
    agg = family_verdict([m["decision_state"] for m in members])
    state = agg["state"] if agg else ""
    label = (next(m["decision_label"] for m in members if m["decision_state"] == state)
             if agg else "族内分歧")
    shown = "、".join(f"{m['sector']} {m['decision_label']}" for m in members[:FAMILY_MEMBERS_SHOWN])
    more = f" 等{len(members)}个" if len(members) > FAMILY_MEMBERS_SHOWN else ""
    return {"sector": f"{family}族", "label": label, "state": state, "date": latest,
            "evidence": f"族内：{shown}{more}"}


def _sector_layer(row: dict, conn_factory) -> dict:
    return _ok(board=row.get("industry") or "", board_pct=row.get("board_pct"), excess=row.get("excess"),
               board_flow_window_yi=row.get("board_flow_window_yi"),
               decision=_sector_decision(row, conn_factory))


def _market_layer(today: str, market_verdict, sentiment) -> dict:
    verdict = market_verdict() or {}
    return _ok(posture=verdict.get("posture") or "", posture_class=verdict.get("posture_class") or "",
               phase_label=verdict.get("phase_label") or "",
               permission=verdict.get("effective_permission") or "", sentiment=sentiment(today))


def _default_market_verdict() -> dict:
    import market_verdict

    return market_verdict.get_market_verdict()


def _default_sentiment(today: str) -> dict:
    """最近一个已收档交易日的情绪闸系数（盘中当日档未生成，用前一日并标明日期）。
    只读展示：买入闸仍按复盘日严格校验，不受此处影响。"""
    import sentiment_cycle

    try:
        snapshot = sentiment_cycle.get_opening_dashboard(today)
        trade_date = str((snapshot or {}).get("trade_date") or "")
        factor, reasons = sentiment_cycle.cycle_cap_factor(snapshot, trade_date)
    except Exception as exc:  # noqa: BLE001 —— 展示层：缺档如实标注
        logger.warning("watch_health_sentiment_failed today=%s", today, exc_info=True)
        return {"available": False, "reason": str(exc) or "情绪日档缺失"}
    return {"available": True, "trade_date": trade_date, "factor": factor, "factor_reasons": reasons}


def _default_trade_dates_after(after_iso: str, count: int) -> list[str]:
    import eval_engine

    return eval_engine.market_trade_dates_after(after_iso, count)


def build_health(code: str, *, snapshot: dict | None = None, conn_factory=None, today: str | None = None,
                 trade_dates_after=None, market_verdict=None, sentiment=None) -> dict:
    """单票体检。票不在自选快照里 → LookupError（路由转 404）。"""
    if snapshot is None:
        import watchlist_monitor

        snapshot = watchlist_monitor.get_watchlist_snapshot()
    row = next((r for r in snapshot.get("stocks") or [] if str(r.get("code")) == code), None)
    if row is None:
        raise LookupError(f"{code} 不在自选")
    if conn_factory is None:
        from db import get_conn as conn_factory
    now = datetime.now(_CN_TZ)
    today = today or snapshot.get("today") or now.date().isoformat()
    trade_dates_after = trade_dates_after or _default_trade_dates_after
    market_verdict = market_verdict or _default_market_verdict
    sentiment = sentiment or _default_sentiment

    out = {
        "code": code,
        "name": row.get("name") or "",
        "today": today,   # 录入持仓表单的复盘日（北京时间，与快照同源）
        "generated_at": now.isoformat(timespec="seconds"),
        "holding": _layer("holding", code,
                          lambda: _holding_layer(code, row, today, conn_factory, trade_dates_after)),
        "flow": _layer("flow", code, lambda: _flow_layer(row, today)),
        "intraday": _layer("intraday", code, lambda: _intraday_layer(row)),
        "sector": _layer("sector", code, lambda: _sector_layer(row, conn_factory)),
        "market": _layer("market", code, lambda: _market_layer(today, market_verdict, sentiment)),
    }
    # P3（2026-11-11）：持仓结论；非持仓或持仓层缺档 → None
    from position_verdict import compute_conclusion

    out["conclusion"] = compute_conclusion(out)
    return out
