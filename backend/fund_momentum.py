# -*- coding: utf-8 -*-
"""盘中资金动能衰减预警（2026-11-12）。

在绝对流出阶梯之前，先识别“正峰值后的连续回吐”：
- decay：峰值 >=30 亿，随后连续 3 个 10 分钟档严格下降，回吐 >=70% 且 >=30 亿，
  指数 2/3 自高点回撤 >=0.30%；
- outflow：正峰值之后由正转负，指数 2/3 自高点回撤 >=0.30%。

只复用已有资金快照与指数分时；缺档一律 fail-closed。告警复用
intraday_alerts 的持久化状态机，不新增发送实现。
"""
from __future__ import annotations

import logging
from contextlib import closing
from datetime import datetime, time
from functools import lru_cache
from zoneinfo import ZoneInfo

from db import get_conn
from fund_case_match import select_cases as _select_similar_cases

logger = logging.getLogger(__name__)

CN_TZ = ZoneInfo("Asia/Shanghai")
RULE_VERSION = 1

# 预注册阈值（2026-11-12，11-12 / 11-04 本地回放校准；改动需同步文档与测试）。
PEAK_MIN_YI = 30.0
MIN_GIVEBACK_YI = 30.0
GIVEBACK_RATIO_MIN = 0.70
# 2026-12-10 大峰值回吐补充档：当峰值 ≥150 亿（如 581→458 亿连降），70% 比例需砸掉 400 亿
# 造成盘中严重滞后；大峰值下连续 ≥3 档下降且回吐 ≥50 亿且 ≥20% 即触发衰减预警（不破 100→70 原边界）
LARGE_PEAK_MIN_YI = 150.0
LARGE_MIN_GIVEBACK_YI = 50.0
LARGE_GIVEBACK_RATIO_MIN = 0.20
MIN_DOWN_STEPS = 3
START_HHMM = "10:15"
MIN_INDEXES = 2
WEAK_INDEX_DRAWDOWN_PCT = 0.30
CASE_LOOKBACK_DAYS = 60
CASE_MIN_N = 8
DISCLAIMER = "风险提示：仅形态参考，不是自动清仓指令"

_STAGE_LABEL = {
    "none": "未触发",
    "watch": "观察",
    "decay": "预警",
    "outflow": "减仓",
    "unavailable": "不可用",
}

_LAST_HOOK_KEY: tuple[str, str, str] | None = None


# ---------------------------------------------------------------- 基础工具

def _now_cn(now: datetime | None = None) -> datetime:
    value = now or datetime.now(CN_TZ)
    return value if value.tzinfo else value.replace(tzinfo=CN_TZ)


def _minutes(value: str | None) -> int | None:
    text = str(value or "").strip()
    if " " in text:
        text = text.split(" ")[-1]
    try:
        hour, minute = (int(part) for part in text[-5:].split(":"))
    except (TypeError, ValueError):
        return None
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return hour * 60 + minute


def _clean_points(
    series: list[tuple[str, float]] | None,
    cutoff_hhmm: str | None = None,
) -> list[tuple[str, float]]:
    cutoff = _minutes(cutoff_hhmm) if cutoff_hhmm else None
    points: list[tuple[str, float]] = []
    for bucket, value in series or []:
        bucket_text = str(bucket)
        minute = _minutes(bucket_text)
        if minute is None:
            continue
        if cutoff is not None and minute > cutoff:
            continue
        try:
            points.append((bucket_text[-5:], float(value)))
        except (TypeError, ValueError):
            continue
    points.sort(key=lambda item: item[0])
    return points


def _positive_peak(points: list[tuple[str, float]]) -> int | None:
    if not points:
        return None
    peak_idx = max(range(len(points)), key=lambda index: points[index][1])
    if points[peak_idx][1] < PEAK_MIN_YI:
        return None
    return peak_idx


def _last_negative_cross(points: list[tuple[str, float]]) -> int | None:
    for index in range(len(points) - 1, 0, -1):
        if points[index][1] < 0 <= points[index - 1][1]:
            return index
    return None


def _meets_giveback_threshold(peak: float, giveback: float) -> bool:
    """原 70%/30亿档，或大峰值（≥150亿）20%/50亿档。"""
    if peak <= 0 or giveback <= 0:
        return False
    ratio = giveback / peak
    if giveback >= MIN_GIVEBACK_YI and ratio >= GIVEBACK_RATIO_MIN:
        return True
    if peak >= LARGE_PEAK_MIN_YI and giveback >= LARGE_MIN_GIVEBACK_YI and ratio >= LARGE_GIVEBACK_RATIO_MIN:
        return True
    return False


def _decay_leg(points: list[tuple[str, float]]) -> int | None:
    """返回当前下降腿的最高峰值起点（峰值后前 3 档严格下降）。

    只要求峰值后的前 3 个档严格下降；之后允许小幅回抽，只要当前值仍
    满足回吐门槛（常规 ≥70% 且 ≥30 亿，或大峰值 ≥150 亿时 ≥20% 且 ≥50 亿）。
    """
    if len(points) < MIN_DOWN_STEPS + 1:
        return None
    # 从最早起点向后找：当前下降腿若从更高峰值一路严格下行，必须保留
    # 最初的高点，不能退化成“越跌越新的小腿”，否则触发档会一路后移。
    for start in range(0, len(points) - MIN_DOWN_STEPS):
        leg_values = [
            value for _, value in points[start:start + MIN_DOWN_STEPS + 1]
        ]
        if any(leg_values[index] <= leg_values[index + 1]
               for index in range(len(leg_values) - 1)):
            continue
        peak = leg_values[0]
        if peak < PEAK_MIN_YI:
            continue
        current_value = points[-1][1]
        if current_value >= peak:
            continue
        giveback = peak - current_value
        if not _meets_giveback_threshold(peak, giveback):
            continue
        return start
    return None


def _trigger_index(
    points: list[tuple[str, float]],
    start: int,
) -> int | None:
    """返回该下降腿第一次同时满足回吐金额/比例的档位。"""
    peak = points[start][1]
    if peak <= 0:
        return None
    for index in range(start + MIN_DOWN_STEPS, len(points)):
        value = points[index][1]
        if value >= peak:
            # 峰后创新高，旧下降腿失效；新的峰值需要重新等待 3 档下降。
            break
        giveback = peak - value
        if _meets_giveback_threshold(peak, giveback):
            return index
    return None


def _empty_payload(trade_date: str, current: datetime) -> dict:
    return {
        "status": "degraded",
        "rule_version": RULE_VERSION,
        "trade_date": trade_date,
        "is_today_live": trade_date == current.date().isoformat(),
        "as_of": current.isoformat(timespec="seconds"),
        "stage": "unavailable",
        "stage_label": _STAGE_LABEL["unavailable"],
        "peak_net_yi": None,
        "peak_bucket": None,
        "current_net_yi": None,
        "current_bucket": None,
        "trigger_bucket": None,
        "trigger_yi": None,
        "giveback_pct": None,
        "consecutive_down": None,
        "weak_index_count": None,
        "index_structure": [],
        "series_tail": [],
        "reasons": [],
        "actions": [],
        "gaps": [],
        "case_summary": {
            "status": "insufficient",
            "n": 0,
            "continued_n": 0,
            "recovered_n": 0,
        },
        "cases": [],
    }


def _degraded(trade_date: str, current: datetime, reason: str) -> dict:
    payload = _empty_payload(trade_date, current)
    payload["reason"] = reason
    payload["gaps"] = [reason]
    return payload


# ---------------------------------------------------------------- 纯判定

def classify_fund_momentum(
    series: list[tuple[str, float]] | None,
    indexes: list[dict] | None = None,
    now: datetime | None = None,
    cutoff_hhmm: str | None = None,
) -> dict:
    """按 as-of 截断后的资金序列判定 decay / outflow / watch / none。"""
    current = _now_cn(now)
    cutoff = cutoff_hhmm or current.strftime("%H:%M")
    points = _clean_points(series, cutoff)
    payload = _empty_payload(current.date().isoformat(), current)
    payload["status"] = "ok"
    payload["stage"] = "unavailable"
    if not points:
        payload["gaps"] = ["主力净额序列缺档"]
        return payload

    payload.update({
        "current_bucket": points[-1][0],
        "current_net_yi": round(points[-1][1], 1),
        "series_tail": [
            {"bucket": bucket, "net_yi": round(value, 1)}
            for bucket, value in points[-6:]
        ],
    })
    peak_idx = _positive_peak(points[:-1]) if len(points) >= 2 else None
    cross_idx = _last_negative_cross(points)
    leg_idx = _decay_leg(points)
    candidate: str | None = None
    peak_use: int | None = None
    trigger_use: int | None = None
    consecutive: int | None = None

    if points[-1][1] < 0 and peak_idx is not None and cross_idx is not None:
        candidate = "outflow"
        peak_use = peak_idx
        trigger_use = cross_idx
    elif points[-1][1] >= 0 and leg_idx is not None:
        candidate = "decay"
        peak_use = leg_idx
        trigger_use = _trigger_index(points, leg_idx)
        consecutive = len(points) - 1 - leg_idx

    if candidate is None or peak_use is None or trigger_use is None:
        payload["stage"] = "none"
        payload["stage_label"] = _STAGE_LABEL["none"]
        payload["reasons"] = ["未出现正峰值后的连续衰减"]
        return payload

    peak_bucket, peak_value = points[peak_use]
    current_bucket, current_value = points[-1]
    trigger_bucket = points[trigger_use][0]
    giveback = peak_value - current_value
    # 2026-12-16 拍板：由正转负后回吐百分比超 100% 失真，仅正值阶段保留 [0, 100] 百分比，
    # 翻负阶段置 None 并改报峰值至今回落亿元（与飞书 format_message / 前端卡片一致）。
    giveback_pct = (
        giveback / peak_value * 100
        if (peak_value > 0 and current_value >= 0)
        else None
    )

    payload.update({
        "peak_net_yi": round(peak_value, 1),
        "peak_bucket": peak_bucket,
        "current_bucket": current_bucket,
        "current_net_yi": round(current_value, 1),
        "trigger_bucket": trigger_bucket,
        "trigger_yi": round(points[trigger_use][1], 1),
        "giveback_pct": round(giveback_pct, 1) if giveback_pct is not None else None,
        "consecutive_down": consecutive,
    })

    reasons = [
        f"{peak_bucket} 峰值 {peak_value:+.1f}亿 → "
        f"{current_bucket} {current_value:+.1f}亿",
    ]
    if candidate == "decay":
        reasons.append(f"连续 {consecutive} 档下降，回吐 {giveback_pct:.1f}%")
    else:
        reasons.append("主力净额由正转负")
        reasons.append(f"峰值至今回落 {giveback:.1f}亿")

    available = [
        dict(item) for item in (indexes or [])
        if item.get("drawdown_pct") is not None
    ]
    weak = [
        item for item in available
        if float(item["drawdown_pct"]) <= -WEAK_INDEX_DRAWDOWN_PCT
    ]
    if weak:
        reasons.append(
            f"{len(weak)} 个指数自高点回撤 >= {WEAK_INDEX_DRAWDOWN_PCT:.2f}%"
        )

    gaps: list[str] = []
    if points[-1][0] < START_HHMM:
        gaps.append(f"{START_HHMM} 前只观察")
    if len(available) < MIN_INDEXES:
        gaps.append("指数分时可用不足 2 个")
    if len(weak) < MIN_INDEXES:
        gaps.append("指数自高点回撤未达 2/3")

    payload.update({
        "index_structure": available,
        "weak_index_count": len(weak),
        "reasons": reasons,
        "gaps": gaps,
    })
    if gaps:
        payload["stage"] = "watch"
        payload["stage_label"] = _STAGE_LABEL["watch"]
        payload["actions"] = []
    elif candidate == "outflow":
        payload["stage"] = "outflow"
        payload["stage_label"] = _STAGE_LABEL["outflow"]
        payload["actions"] = ["减至防守仓", "收紧止损", "不接飞刀"]
    else:
        payload["stage"] = "decay"
        payload["stage_label"] = _STAGE_LABEL["decay"]
        payload["actions"] = [
            "停止加仓、不追高",
            "短线仓可减一部分",
            "收紧止损",
        ]
    return payload


# ---------------------------------------------------------------- 数据组装

def _series_for_date(
    trade_date: str,
    cutoff_hhmm: str | None = None,
) -> list[tuple[str, float]]:
    import intraday_alerts

    return intraday_alerts._tier_series_from_db(
        trade_date, cutoff_hhmm=cutoff_hhmm,
    )


def _indexes_for(trade_date: str, as_of: datetime) -> list[dict]:
    import index_trends
    import reversal_warning

    payload = index_trends.get_index_trends(now=as_of)
    return reversal_warning.index_structure(payload, trade_date, now=as_of)


def _first_decay_case(
    series: list[tuple[str, float]],
) -> dict | None:
    """从完整日序列提取第一笔可交易衰减及当日资金结局。"""
    points = _clean_points(series)
    if len(points) < MIN_DOWN_STEPS + 1:
        return None
    for end in range(MIN_DOWN_STEPS + 1, len(points) + 1):
        window = points[:end]
        start = _decay_leg(window)
        if start is None:
            continue
        trigger_idx = _trigger_index(window, start)
        if trigger_idx is None:
            continue
        trigger_bucket = window[trigger_idx][0]
        if trigger_bucket < START_HHMM:
            continue
        peak_bucket, peak_value = window[start]
        trigger_value = window[trigger_idx][1]
        post = points[trigger_idx:]
        min_after = min(value for _, value in post)
        close_value = points[-1][1]
        if close_value >= trigger_value + 20:
            outcome = "午后回流"
        elif close_value <= trigger_value - 20 or min_after < trigger_value - 20:
            outcome = "继续流出"
        else:
            outcome = "震荡"
        return {
            "trade_date": "",
            "peak_bucket": peak_bucket,
            "trigger_bucket": trigger_bucket,
            "peak_yi": round(peak_value, 1),
            "trigger_yi": round(trigger_value, 1),
            "close_bucket": points[-1][0],
            "close_yi": round(close_value, 1),
            "outcome": outcome,
        }
    return None


@lru_cache(maxsize=8)
def _historical_cases(trade_date: str) -> dict:
    """扫描严格早于请求日的资金快照；只描述形态结局，不做收益承诺。"""
    with closing(get_conn()) as conn:
        rows = conn.execute(
            "SELECT DISTINCT trade_date FROM market_sector_snapshots "
            "WHERE source='eastmoney_sector_fund_flow' AND trade_date < ? "
            "ORDER BY trade_date DESC LIMIT ?",
            (trade_date, CASE_LOOKBACK_DAYS),
        ).fetchall()
    dates = [str(row[0]) for row in rows if str(row[0]) < trade_date]
    cases: list[dict] = []
    for date in dates:
        try:
            series = _series_for_date(date)
        except Exception:
            continue
        case = _first_decay_case(series)
        if case is None:
            continue
        case["trade_date"] = date
        cases.append(case)
    return {
        "status": "ok" if len(cases) >= CASE_MIN_N else "insufficient",
        "n": len(cases),
        "continued_n": sum(1 for case in cases
                           if case["outcome"] == "继续流出"),
        "recovered_n": sum(1 for case in cases
                           if case["outcome"] == "午后回流"),
        "cases": cases,
    }


def _as_of_for_cutoff(current: datetime, cutoff_hhmm: str | None) -> datetime:
    if not cutoff_hhmm:
        return current
    cutoff_key = str(cutoff_hhmm)
    if " " in cutoff_key:
        cutoff_key = cutoff_key.split()[-1]
    try:
        hour, minute = (int(part) for part in cutoff_key[-5:].split(":"))
    except (TypeError, ValueError):
        return current
    return datetime.combine(
        current.date(), time(hour=hour, minute=minute), tzinfo=current.tzinfo,
    )


def _case_reference(payload: dict) -> dict:
    current = payload.get("current_net_yi")
    trigger = payload.get("trigger_yi")
    if current is None:
        current = trigger
    if trigger is None:
        trigger = current
    return {
        "ref_bucket": payload.get("current_bucket"),
        "ref_value": current,
        "ref_peak": payload.get("peak_net_yi"),
        "ref_trigger": trigger,
    }


def build_fund_momentum_warning(
    trade_date: str | None = None,
    now: datetime | None = None,
    cutoff_hhmm: str | None = None,
) -> dict:
    """组装当前资金动能块；关键数据缺档时显式降级。"""
    current = _now_cn(now)
    td_iso = trade_date or current.date().isoformat()
    is_today = td_iso == current.date().isoformat()
    cutoff = cutoff_hhmm or (
        current.strftime("%H:%M") if is_today else "15:00"
    )
    try:
        series = _series_for_date(td_iso, cutoff_hhmm=cutoff)
    except Exception:
        logger.warning("fund_momentum_series_failed date=%s", td_iso, exc_info=True)
        return _degraded(td_iso, current, "资金序列读取失败")

    indexes: list[dict] = []
    if is_today:
        try:
            indexes = _indexes_for(td_iso, _as_of_for_cutoff(current, cutoff))
        except Exception:
            logger.warning("fund_momentum_index_failed date=%s", td_iso, exc_info=True)

    payload = classify_fund_momentum(
        series, indexes, now=current, cutoff_hhmm=cutoff,
    )
    payload.update({
        "trade_date": td_iso,
        "is_today_live": is_today,
        "as_of": current.isoformat(timespec="seconds"),
    })
    if not is_today:
        payload["stage"] = "unavailable"
        payload["stage_label"] = _STAGE_LABEL["unavailable"]
        payload["reason"] = "index_history_unavailable"
        payload["gaps"] = list(payload.get("gaps") or []) + [
            "历史日无指数分时，仅展示当日已落库资金",
        ]
    try:
        case_summary = _historical_cases(td_iso)
    except Exception:
        logger.warning("fund_momentum_cases_failed date=%s", td_iso, exc_info=True)
        case_summary = {
            "status": "insufficient", "n": 0,
            "continued_n": 0, "recovered_n": 0, "cases": [],
        }
    payload["case_summary"] = {
        key: value for key, value in case_summary.items() if key != "cases"
    }
    payload["cases"] = _select_similar_cases(
        case_summary.get("cases") or [],
        _case_reference(payload),
        "继续流出",
        "午后回流",
        limit=2,
    )
    payload["status"] = "ok" if not payload.get("gaps") else "degraded"
    return payload


# ---------------------------------------------------------------- 飞书

def _case_lines(payload: dict, limit: int = 2) -> list[str]:
    """汇总行之后的具体案例行；只取严格早于请求日的数据。"""
    trade_date = str(payload.get("trade_date") or "")
    lines: list[str] = []
    for case in payload.get("cases") or []:
        case_date = str(case.get("trade_date") or "")
        if not case_date or (trade_date and case_date >= trade_date):
            continue
        try:
            peak_yi = float(case["peak_yi"])
            trigger_yi = float(case["trigger_yi"])
        except (KeyError, TypeError, ValueError):
            continue
        close_raw = case.get("close_yi")
        close_text = (
            f"{float(close_raw):+.1f}亿" if close_raw is not None else "--"
        )
        close_bucket = str(case.get("close_bucket") or "")
        close_label = "收盘" if close_bucket in ("", "15:00") else "末档"
        close_part = (
            f"{close_bucket} {close_label} {close_text}"
            if close_bucket else f"收盘 {close_text}"
        )
        line = (
            f"案例：{case_date} {case.get('peak_bucket') or '--'} "
            f"峰值 {peak_yi:+.1f}亿 → {case.get('trigger_bucket') or '--'} "
            f"触发 {trigger_yi:+.1f}亿 → {close_part}，"
            f"{case.get('outcome') or '--'}"
        )
        note = str(case.get("match_note") or "")
        if note:
            line += f"（{note}）"
        lines.append(line)
        if len(lines) >= limit:
            break
    return lines


def format_message(payload: dict) -> str:
    from intraday_alerts import _format_alert

    stage = str(payload.get("stage") or "")
    if stage == "outflow":
        tag = "流入转流出"
        label = _STAGE_LABEL["outflow"]
    elif stage == "decay":
        tag = "资金动能衰减"
        label = _STAGE_LABEL["decay"]
    else:
        tag = "资金动能"
        label = str(payload.get("stage_label") or _STAGE_LABEL["watch"])

    lines = [f"阶段：{label}"]
    peak = payload.get("peak_net_yi")
    current = payload.get("current_net_yi")
    if peak is not None and current is not None:
        lines.append(
            f"{payload.get('peak_bucket') or '--'} 峰值 {float(peak):+.1f}亿 → "
            f"{payload.get('current_bucket') or '--'} {float(current):+.1f}亿"
        )
    consecutive = payload.get("consecutive_down")
    giveback = payload.get("giveback_pct")
    if stage == "decay" and consecutive:
        lines.append(
            f"连续 {int(consecutive)} 档下降，回吐 "
            f"{float(giveback or 0):.1f}%"
        )
    elif stage == "outflow":
        lines.append("主力净额由正转负")
        if peak is not None and current is not None:
            lines.append(f"峰值至今回落 {float(peak) - float(current):.1f}亿")

    indexes = payload.get("index_structure") or []
    if indexes:
        lines.append(
            "指数自高点：" + " / ".join(
                f"{item.get('name') or item.get('code') or '--'} "
                f"{float(item.get('drawdown_pct') or 0):+.2f}%"
                for item in indexes[:3]
            )
        )
    actions = payload.get("actions") or []
    if actions:
        lines.append("动作：" + "、".join(actions))

    summary = payload.get("case_summary") or {}
    n = int(summary.get("n") or 0)
    if n:
        suffix = (
            "样本不足，仅形态参考"
            if summary.get("status") != "ok" or n < CASE_MIN_N
            else "仅形态参考"
        )
        lines.append(
            f"历史样本 {n} 例：继续流出 {int(summary.get('continued_n') or 0)}、"
            f"午后回流 {int(summary.get('recovered_n') or 0)}（{suffix}）"
        )
    else:
        lines.append("历史样本不足（仅形态参考）")
    lines.extend(_case_lines(payload))
    lines.append(DISCLAIMER)
    return _format_alert(tag, lines)


# ---------------------------------------------------------------- 采集钩子

def on_tier_captured(
    trade_date: str,
    bucket: str,
    now: datetime | None = None,
) -> dict:
    """当前资金档落库后评估；decay/outflow 各推一次，异常不外抛。"""
    global _LAST_HOOK_KEY
    try:
        current = _now_cn(now)
        cutoff = str(bucket)[-5:]
        series = _series_for_date(trade_date, cutoff_hhmm=cutoff)
        if not series:
            return _degraded(trade_date, current, "资金序列缺档")
        latest_bucket = str(series[-1][0])[-5:]
        if latest_bucket != cutoff:
            return _degraded(trade_date, current, "当前资金档未落库")

        payload = build_fund_momentum_warning(
            trade_date, now=current, cutoff_hhmm=cutoff,
        )
        stage = str(payload.get("stage") or "")
        if stage not in ("decay", "outflow"):
            return payload
        if not payload.get("is_today_live"):
            return payload

        memo_key = (trade_date, cutoff, stage)
        if _LAST_HOOK_KEY == memo_key:
            return payload

        import intraday_alerts

        alert_key = f"fund_momentum:{stage}"
        level = "severe" if stage == "outflow" else "hit"
        message = format_message(payload)
        claim = intraday_alerts._claim_alert(
            trade_date,
            alert_key,
            level=level,
            event_key=cutoff,
            message=message,
            now=current,
        )
        intraday_alerts._handle_claim(trade_date, alert_key, claim)
        logger.info(
            "fund_momentum_hook stage=%s bucket=%s action=%s",
            stage, cutoff, claim.get("action"),
        )
        if claim.get("action") != "error":
            _LAST_HOOK_KEY = memo_key
        return payload
    except Exception:
        logger.warning(
            "fund_momentum_hook_failed bucket=%s", bucket, exc_info=True,
        )
        return {
            "status": "degraded",
            "stage": "unavailable",
            "reason": "hook_error",
        }
