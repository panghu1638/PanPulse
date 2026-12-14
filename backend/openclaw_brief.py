# -*- coding: utf-8 -*-
"""OpenClaw 盘中轻量只读聚合简报（2026-12-08 拍板）。

设计边界（单一真源 · fail-closed · 零重算）：
- 面向 OpenClaw 盘中脚本（09:40 定调 / 12:50 午间快讯 / snapshot.py）提供一次
  HTTP 拉全的单源事实契约，避免 OpenClaw 侧重复抓源或重写 5 闸逻辑；
- 每个子块独立 try/except 降级，单块不可用不拖垮整包，缺档显式标 unavailable/degraded
  绝不补零；
- 响应体积严格精简（目标 ≤ 2.5KB），不返回大数组（不带分时点、不带板块明细），
  防止撑破 OpenClaw snapshot 65KB 输出上限；
- 所有盘中读取 `persist_ledger=False`，严禁只读查询污染 5 闸实时台账。
"""
from __future__ import annotations

import json
import logging
from contextlib import closing
from datetime import datetime
from zoneinfo import ZoneInfo

from db import get_conn

logger = logging.getLogger(__name__)
CN_TZ = ZoneInfo("Asia/Shanghai")


def _now_cn(now: datetime | None = None) -> datetime:
    value = now or datetime.now(CN_TZ)
    return value if value.tzinfo else value.replace(tzinfo=CN_TZ)


def _num(value) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _resolve_trading_day_meta(
    date: str | None,
    current: datetime,
) -> tuple[str, str, bool | None]:
    """返回 (target_iso, today_iso, today_is_trading_day)。"""
    today_iso = current.date().isoformat()
    today_compact = current.strftime("%Y%m%d")
    target_iso = str(date or "").strip() or today_iso
    is_trading_day: bool | None = None
    try:
        import tushare_client as tc

        latest_compact = tc.resolve_calendar_trade_date(None)
        if latest_compact:
            is_trading_day = latest_compact == today_compact
            if not date:
                target_iso = tc._format_date(latest_compact)
    except Exception:  # noqa: BLE001
        logger.warning("openclaw_brief_calendar_failed", exc_info=True)
    return target_iso, today_iso, is_trading_day


def _load_market_breadth_brief(
    trade_date: str,
    cutoff_hhmm: str | None = None,
) -> dict:
    """按 trade_date（及可选 cutoff）读取全市场真实广度与涨幅中位数。"""
    query = (
        "SELECT snapshot_key, payload FROM market_sector_snapshots "
        "WHERE trade_date=? AND source='eastmoney_sector_fund_flow' "
        "AND snapshot_key NOT LIKE '%09:2%'"
    )
    params: list[str] = [trade_date]
    if cutoff_hhmm:
        query += " AND snapshot_key <= ?"
        params.append(f"{trade_date} {cutoff_hhmm[-5:]}")
    query += " ORDER BY snapshot_key DESC LIMIT 1"

    breadth: dict | None = None
    snap_key: str | None = None
    try:
        with closing(get_conn()) as conn:
            row = conn.execute(query, tuple(params)).fetchone()
        if row:
            snap_key = str(row["snapshot_key"] or "")
            payload = json.loads(row["payload"] or "{}")
            market_block = ((payload.get("stock_level") or {}).get("market") or {})
            if isinstance(market_block.get("market_breadth"), dict):
                breadth = dict(market_block["market_breadth"])
            else:
                ths_fb = payload.get("stock_level_fallback_ths") or {}
                if isinstance(ths_fb.get("market_breadth"), dict):
                    breadth = dict(ths_fb["market_breadth"])
    except Exception:  # noqa: BLE001
        logger.warning("openclaw_brief_breadth_db_failed date=%s", trade_date, exc_info=True)

    # 无盘中 THS 广度时，仅在不截断（或截断≥15:00）时回退至收盘归档表，防午盘读取未来收盘数
    if breadth is None and (not cutoff_hhmm or str(cutoff_hhmm)[-5:] >= "15:00"):
        try:
            import market_sources

            breadth = market_sources._resolve_intraday_market_breadth(None, trade_date)
        except Exception:  # noqa: BLE001
            breadth = None

    if not isinstance(breadth, dict) or breadth.get("up_ratio_pct") is None:
        return {
            "status": "unavailable",
            "source": None,
            "up_count": None,
            "down_count": None,
            "flat_count": None,
            "total_count": None,
            "up_ratio_pct": None,
            "median_pct_chg": None,
            "captured_at": snap_key,
            "line": "全市场广度缺档",
        }

    up_c = int(breadth.get("up_count") or 0)
    down_c = int(breadth.get("down_count") or 0)
    flat_c = int(breadth.get("flat_count") or 0)
    total_c = int(breadth.get("total_count") or (up_c + down_c + flat_c))
    up_ratio = round(float(breadth["up_ratio_pct"]), 1)
    median = _num(breadth.get("median_pct_chg"))
    med_txt = f"中位数 {median:+.2f}%" if median is not None else "中位数 缺档"
    return {
        "status": "ok",
        "source": breadth.get("source") or "ths_full_market",
        "up_count": up_c,
        "down_count": down_c,
        "flat_count": flat_c,
        "total_count": total_c,
        "up_ratio_pct": up_ratio,
        "median_pct_chg": round(median, 2) if median is not None else None,
        "captured_at": breadth.get("captured_at") or snap_key,
        "line": f"上涨 {up_ratio:.1f}%({up_c}/{down_c})｜{med_txt}",
    }


def _load_style_spread_brief(trade_date: str) -> dict:
    """读取大小盘剪刀差（中证1000 - 上证50），强校验 trade_date 防跨日错拼。"""
    try:
        import index_trends

        trends = index_trends.get_index_trends()
    except Exception:  # noqa: BLE001
        logger.warning("openclaw_brief_style_spread_failed", exc_info=True)
        return {"status": "degraded", "line": "大小盘剪刀差缺档"}

    if not isinstance(trends, dict) or trends.get("degraded"):
        return {"status": "unavailable", "line": "大小盘剪刀差缺档"}
    if str(trends.get("trade_date") or "") != trade_date:
        return {
            "status": "unavailable",
            "reason": "trade_date_mismatch",
            "line": "大小盘剪刀差未对齐当日",
        }
    spread = trends.get("style_spread")
    if not isinstance(spread, dict) or spread.get("spread_pct") is None:
        return {"status": "unavailable", "line": "大小盘剪刀差缺档"}

    small_pct = _num(spread.get("small_pct"))
    large_pct = _num(spread.get("large_pct"))
    spread_pct = round(float(spread["spread_pct"]), 2)
    label = str(spread.get("label") or "")
    regime = str(spread.get("regime") or "")
    detail = (
        f"中证1000 {small_pct:+.2f}% vs 上证50 {large_pct:+.2f}%"
        if small_pct is not None and large_pct is not None
        else ""
    )
    tail = f"（{label}）" if label else ""
    return {
        "status": "ok",
        "small_code": spread.get("small_code") or "000852.SH",
        "large_code": spread.get("large_code") or "000016.SH",
        "small_pct": round(small_pct, 2) if small_pct is not None else None,
        "large_pct": round(large_pct, 2) if large_pct is not None else None,
        "spread_pct": spread_pct,
        "regime": regime,
        "label": label,
        "detail": detail,
        "line": f"剪刀差 {spread_pct:+.2f}%{tail}",
    }


def _load_prev_limit_premium_brief(trade_date: str) -> dict:
    """轻量读取昨日涨停/昨连板实时溢价率（不触发慢链路 strong_trend_open）。"""
    try:
        import opening_signals

        raw = opening_signals.get_prev_limit_premium_fast(date=trade_date)
    except Exception:  # noqa: BLE001
        logger.warning("openclaw_brief_prev_limit_failed date=%s", trade_date, exc_info=True)
        return {"status": "degraded", "reason": "premium_error", "line": "昨板溢价缺档"}

    if not isinstance(raw, dict) or raw.get("status") != "ok":
        reason = (raw or {}).get("reason") if isinstance(raw, dict) else "unavailable"
        reason_cn = {
            "pre_open": "盘前未开盘",
            "prev_pool_empty": "昨日涨停池为空",
            "quotes_empty": "行情取数为空",
            "history_missing": "历史归档缺失",
            "prev_pool": "昨日涨停池暂不可用",
            "calendar": "交易日历暂不可用",
        }.get(str(reason or ""), "数据缺档")
        return {
            "status": str((raw or {}).get("status") or "unavailable"),
            "reason": reason,
            "line": f"缺档（{reason_cn}）",
        }

    avg_pct = _num(raw.get("avg_pct"))
    med_pct = _num(raw.get("median_pct"))
    red_ratio = _num(raw.get("red_ratio_pct"))
    lb_avg = _num(raw.get("lianban_avg_pct"))
    big_loss = raw.get("big_loss_count")
    label = str(raw.get("label") or "")

    parts = []
    if avg_pct is not None:
        parts.append(f"均{avg_pct:+.2f}%")
    if red_ratio is not None:
        parts.append(f"红盘{red_ratio:.1f}%")
    if lb_avg is not None:
        parts.append(f"连板{lb_avg:+.2f}%")
    if big_loss is not None:
        parts.append(f"大面{int(big_loss)}只")
    tail = f"（{label}）" if label else ""
    line = "｜".join(parts) + tail if parts else "缺档"

    return {
        "status": "ok",
        "source": raw.get("source"),
        "prev_count": raw.get("prev_count"),
        "sampled": raw.get("sampled"),
        "avg_pct": round(avg_pct, 2) if avg_pct is not None else None,
        "median_pct": round(med_pct, 2) if med_pct is not None else None,
        "red_ratio_pct": round(red_ratio, 1) if red_ratio is not None else None,
        "lianban_count": raw.get("lianban_count"),
        "lianban_avg_pct": round(lb_avg, 2) if lb_avg is not None else None,
        "big_loss_count": int(big_loss) if big_loss is not None else None,
        "tone": raw.get("tone"),
        "label": label,
        "line": line,
    }


def _load_reversal_unlock_brief(
    trade_date: str,
    cutoff_hhmm: str | None = None,
    now: datetime | None = None,
) -> dict:
    """只读加载 5 闸试错解禁摘要（严禁写库污染台账）。"""
    try:
        import intraday_reversal_unlock as iru

        raw = iru.build_intraday_reversal_unlock(
            trade_date=trade_date,
            now=now,
            cutoff_hhmm=cutoff_hhmm,
            persist_ledger=False,
        )
    except Exception:  # noqa: BLE001
        logger.warning("openclaw_brief_unlock_failed date=%s", trade_date, exc_info=True)
        return {
            "status": "degraded",
            "in_retreat_context": False,
            "stage": "unavailable",
            "unlocked": False,
            "revoked": False,
            "passed_count": 0,
            "total_gates": 5,
            "trial_cap_pct": 0.0,
            "line": "五闸状态缺档",
        }

    stage = str(raw.get("stage") or "unavailable")
    passed = int(raw.get("passed_count") or 0)
    total = int(raw.get("total_gates") or 5)
    unlocked = bool(raw.get("unlocked"))
    revoked = stage == "revoked"
    first_at = raw.get("first_unlock_at")
    revoked_at = raw.get("revoked_at")
    revoke_reason = raw.get("revoke_reason")
    cap_pct = float(raw.get("trial_cap_pct") or 0.0)
    emp = raw.get("empirical_note") or {}
    emp_compact = {
        "status": emp.get("status", "validating"),
        "sample_days": emp.get("sample_days"),
        "target_days": emp.get("target_days"),
    }

    if stage == "unlocked":
        ts = f"，{first_at}触发" if first_at else ""
        line = f"五闸全通({passed}/{total}{ts}) · 允许1/6({cap_pct:.1f}%)轻仓试错（验证中{emp_compact.get('sample_days') or 20}/{emp_compact.get('target_days') or 50}日）"
    elif stage == "revoked":
        ts = f"{revoked_at}触发" if revoked_at else "盘中触发"
        why = f"，{revoke_reason}" if revoke_reason else ""
        line = f"反转已证伪收回（{ts}{why}）· 回归防守"
    elif stage == "not_applicable":
        line = f"非退潮日（前日{raw.get('prev_phase') or '常规'}）· 沿用常规纪律"
    elif stage in ("watching", "approaching"):
        line = f"{raw.get('stage_label') or '退潮观察'}（{passed}/{total}）· 暂不解禁"
    else:
        line = "五闸评估缺档 · 按保守处理"

    return {
        "status": str(raw.get("status") or "degraded"),
        "in_retreat_context": bool(raw.get("in_retreat_context")),
        "prev_phase": raw.get("prev_phase"),
        "stage": stage,
        "stage_label": raw.get("stage_label"),
        "passed_count": passed,
        "total_gates": total,
        "unlocked": unlocked,
        "revoked": revoked,
        "trial_cap_pct": cap_pct,
        "first_unlock_at": first_at,
        "revoked_at": revoked_at,
        "revoke_reason": revoke_reason,
        "headline": raw.get("headline"),
        "empirical_note": emp_compact,
        "line": line,
    }


def _compose_style_breadth_line(breadth: dict, spread: dict) -> str:
    b_ok = breadth.get("status") == "ok"
    s_ok = spread.get("status") == "ok"
    if not b_ok and not s_ok:
        return "📈 风格/广度：缺档（全市场广度与大小盘剪刀差暂不可用）"
    parts = [
        breadth["line"] if b_ok else "全市场广度缺档",
        spread["line"] if s_ok else "剪刀差缺档",
    ]
    return "📈 风格/广度：" + "｜".join(parts)


def build_openclaw_intraday_brief(
    date: str | None = None,
    cutoff: str | None = None,
    *,
    now: datetime | None = None,
) -> dict:
    """组装 OpenClaw 盘中轻量只读简报（单源、fail-closed、≤2.5KB）。"""
    current = _now_cn(now)
    target_iso, today_iso, is_trading_day = _resolve_trading_day_meta(date, current)
    clean_cutoff = str(cutoff).strip()[-5:] if cutoff else None
    if clean_cutoff:
        as_of_hhmm = clean_cutoff
    elif target_iso == today_iso:
        hhmm = current.strftime("%H:%M")
        as_of_hhmm = "15:00" if hhmm > "15:00" else hhmm
    else:
        as_of_hhmm = "15:00"

    market_breadth = _load_market_breadth_brief(target_iso, cutoff_hhmm=clean_cutoff)
    style_spread = _load_style_spread_brief(target_iso)
    prev_limit_premium = _load_prev_limit_premium_brief(target_iso)
    reversal_unlock = _load_reversal_unlock_brief(
        target_iso, cutoff_hhmm=clean_cutoff, now=current,
    )

    ok_blocks = sum(
        1
        for block in (market_breadth, style_spread, prev_limit_premium, reversal_unlock)
        if block.get("status") == "ok"
    )
    overall_status = "ok" if ok_blocks > 0 else "degraded"

    return {
        "status": overall_status,
        "trade_date": target_iso,
        "today_iso": today_iso,
        "is_trading_day": is_trading_day,
        "as_of_hhmm": as_of_hhmm,
        "cutoff": clean_cutoff,
        "market_breadth": market_breadth,
        "style_spread": style_spread,
        "prev_limit_premium": prev_limit_premium,
        "reversal_unlock": reversal_unlock,
        "style_breadth_line": _compose_style_breadth_line(market_breadth, style_spread),
        "prev_limit_line": f"🔥 昨板溢价：{prev_limit_premium.get('line') or '缺档'}",
    }
