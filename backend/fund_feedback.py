# -*- coding: utf-8 -*-
"""盘中资金正向反馈（2026-11-12）。

与 ``fund_momentum`` 负向前置层并列，只回答“资金流入是否形成正反馈”：

- inflow_watch：资金加速流入，但指数/广度/板块尚未全部确认；
- inflow_confirm：资金三连升创新高，且指数、涨停广度、板块共振同时确认；
- overheat：资金仍为正，但自峰值明显回吐且广度恶化，提示停止追高。

只做页面观察，不推送、不接服务端买入闸门；任一腿缺档一律 fail-closed。
"""
from __future__ import annotations

import json
import logging
from contextlib import closing
from datetime import datetime, time
from functools import lru_cache
from zoneinfo import ZoneInfo

from db import get_conn
from fund_case_match import select_cases as _select_similar_cases
from tushare_client import _cache_get, _cache_set

logger = logging.getLogger(__name__)

CN_TZ = ZoneInfo("Asia/Shanghai")
RULE_VERSION = 1

# 预注册阈值（2026-11-12，近 38 个交易日回放校准；改动需同步文档与测试）。
WATCH_START_HHMM = "10:00"
WATCH_MIN_YI = 20.0
WATCH_MIN_DELTA_YI = 5.0
CONFIRM_START_HHMM = "10:20"
CONFIRM_END_HHMM = "14:00"
CONFIRM_MIN_YI = 50.0
CONFIRM_MIN_RISE_STEPS = 3
INDEX_MIN_COUNT = 2
INDEX_MAX_DRAWDOWN_PCT = 0.30
BREADTH_MAX_LAG_MINUTES = 10
BREADTH_UP_DELTA_30M_MIN = 5
BREADTH_BROKEN_RATE_MAX_DELTA_PP = 3.0
SECTOR_MAX_LAG_MINUTES = 20
SECTOR_MIN_NET_YI = 10.0
SECTOR_MIN_PCT = 1.0
SECTOR_MIN_UP_RATIO = 60.0
OVERHEAT_MIN_PEAK_YI = 50.0
OVERHEAT_MIN_GIVEBACK_YI = 20.0
OVERHEAT_MIN_GIVEBACK_RATIO = 0.25
OVERHEAT_UP_DROP_MIN = 3
OVERHEAT_BROKEN_RATE_DELTA_PP = 3.0
CASE_LOOKBACK_DAYS = 60
CASE_MIN_N = 8
HISTORY_CACHE_TTL_SECONDS = 60.0
DISCLAIMER = "风险提示：仅形态参考，不构成交易建议"

_STAGE_LABEL = {
    "none": "未见正反馈",
    "inflow_watch": "资金流入观察",
    "inflow_confirm": "正反馈确认",
    "overheat": "资金高位钝化",
    "unavailable": "不可用",
}

_STAGE_ACTIONS = {
    "inflow_confirm": ["持有强趋", "等回踩确认", "不追高"],
    "overheat": ["停止追高", "收紧止盈", "不新增仓位"],
}

_CASE_SCOPE = "fund_leg"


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


def _number(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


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


def _adjacent(prev: str, cur: str) -> bool:
    """两个档是否同日同时段的相邻 10 分钟档。稀疏 30 分钟档不算连续。"""
    prev_minute = _minutes(prev)
    cur_minute = _minutes(cur)
    if prev_minute is None or cur_minute is None:
        return False
    same_session = (
        570 <= prev_minute <= 690 and 570 <= cur_minute <= 690
    ) or (
        780 <= prev_minute <= 900 and 780 <= cur_minute <= 900
    )
    return same_session and cur_minute - prev_minute == 10


def _rising_run(points: list[tuple[str, float]]) -> tuple[int, int]:
    """返回当前连升腿的起点索引与连升档数；要求档位严格相邻。"""
    if not points:
        return 0, 0
    index = len(points) - 1
    while (
        index > 0
        and points[index][1] > points[index - 1][1]
        and _adjacent(points[index - 1][0], points[index][0])
    ):
        index -= 1
    return index, len(points) - 1 - index


def _recent_positive_cross(
    points: list[tuple[str, float]],
    lookback: int = 3,
) -> bool:
    start = max(1, len(points) - lookback)
    return any(
        points[index][1] >= 0 > points[index - 1][1]
        for index in range(start, len(points))
    )


def _strong_indexes(indexes: list[dict] | None) -> tuple[list[dict], list[dict]]:
    # 保持既有 fund_feedback 三大宽基统计口径不因新增上证50/中证1000漂移
    available = [
        dict(item) for item in (indexes or [])
        if str(item.get("code") or "") not in ("000016.SH", "000852.SH")
        and item.get("drawdown_pct") is not None
        and item.get("vs_open_pct") is not None
    ]
    strong = [
        item for item in available
        if float(item["vs_open_pct"]) >= 0
        and float(item["drawdown_pct"]) > -INDEX_MAX_DRAWDOWN_PCT
    ]
    return available, strong


def _nearest_breadth_bucket(
    buckets: list[dict],
    bucket: str,
    max_lag: int = 10,
) -> dict | None:
    target = _minutes(bucket)
    if target is None:
        return None
    eligible = [
        item for item in buckets
        if _minutes(item.get("bucket")) is not None
        and (_minutes(item.get("bucket")) or 0) <= target
    ]
    if not eligible:
        return None
    latest = eligible[-1]
    lag = target - (_minutes(latest.get("bucket")) or 0)
    return latest if 0 <= lag <= max_lag else None


def _breadth_out(breadth: dict | None) -> dict | None:
    if not breadth:
        return None
    return {key: value for key, value in breadth.items() if key != "buckets"}


def _empty_payload(trade_date: str, current: datetime) -> dict:
    result = {
        "status": "degraded",
        "rule_version": RULE_VERSION,
        "trade_date": trade_date,
        "is_today_live": trade_date == current.date().isoformat(),
        "as_of": current.isoformat(timespec="seconds"),
        "stage": "unavailable",
        "stage_label": _STAGE_LABEL["unavailable"],
        "current_net_yi": None,
        "current_bucket": None,
        "trigger_yi": None,
        "trigger_bucket": None,
        "rise_steps": None,
        "peak_net_yi": None,
        "peak_bucket": None,
        "giveback_pct": None,
        "breadth": None,
        "sector": None,
        "strong_index_count": 0,
        "index_structure": [],
        "series_tail": [],
        "reasons": [],
        "actions": [],
        "gaps": [],
        "case_summary": {
            "status": "insufficient",
            "n": 0,
            "continued_n": 0,
            "fade_n": 0,
            "range_n": 0,
            "scope": _CASE_SCOPE,
        },
        "cases": [],
    }
    return result


def _degraded(trade_date: str, current: datetime, reason: str) -> dict:
    payload = _empty_payload(trade_date, current)
    payload["reason"] = reason
    payload["gaps"] = [reason]
    return payload


# ---------------------------------------------------------------- 纯判定

def classify_fund_feedback(
    series: list[tuple[str, float]] | None,
    indexes: list[dict] | None = None,
    breadth: dict | None = None,
    sector: dict | None = None,
    now: datetime | None = None,
    cutoff_hhmm: str | None = None,
) -> dict:
    """按 as-of 截断后的资金序列判定正向反馈三态。"""
    current = _now_cn(now)
    cutoff = cutoff_hhmm or current.strftime("%H:%M")
    points = _clean_points(series, cutoff)
    payload = _empty_payload(current.date().isoformat(), current)
    payload["status"] = "ok"
    if not points:
        payload["gaps"] = ["主力净额序列缺档"]
        return payload

    current_bucket, current_value = points[-1]
    peak_index = max(range(len(points)), key=lambda index: points[index][1])
    peak_bucket, peak_value = points[peak_index]
    giveback = peak_value - current_value
    # 2026-12-16 拍板：仅当达有效正峰值（≥OVERHEAT_MIN_PEAK_YI=50亿）且当前仍 ≥0 才计回吐百分比，
    # 防微弱正脉冲翻负产出 877% 畸变值（overheat_fund 原门槛已要求 peak≥50 且 cur≥20，逻辑零变）。
    giveback_pct = (
        giveback / peak_value * 100
        if (peak_value >= OVERHEAT_MIN_PEAK_YI and current_value >= 0)
        else None
    )
    rise_start, rise_steps = _rising_run(points)
    # 连升腿为 0 时（例如由负转正但相邻档稀疏），用上一档做对比基准，
    # 不能把当前档同时当触发档，否则 UI 会出现“10:20 → 10:20 / 连续 0 档”。
    trigger_index = rise_start if rise_steps else max(0, len(points) - 2)
    trigger_bucket, trigger_value = points[trigger_index]
    available, strong = _strong_indexes(indexes)
    above_open = [
        item for item in available
        if float(item["vs_open_pct"]) >= 0
    ]
    breadth_payload = _breadth_out(breadth)
    breadth_buckets = list((breadth or {}).get("buckets") or [])

    payload.update({
        "current_net_yi": round(current_value, 1),
        "current_bucket": current_bucket,
        "trigger_yi": round(trigger_value, 1),
        "trigger_bucket": trigger_bucket,
        "rise_steps": rise_steps or None,
        "peak_net_yi": round(peak_value, 1),
        "peak_bucket": peak_bucket,
        "giveback_pct": round(giveback_pct, 1) if giveback_pct is not None else None,
        "breadth": breadth_payload,
        "sector": dict(sector) if sector else None,
        "strong_index_count": len(strong),
        "index_structure": available,
        "series_tail": [
            {"bucket": bucket, "net_yi": round(value, 1)}
            for bucket, value in points[-6:]
        ],
    })

    if rise_steps:
        reasons = [
            f"{trigger_bucket} {trigger_value:+.1f}亿 → "
            f"{current_bucket} {current_value:+.1f}亿，连续 {rise_steps} 档上升",
        ]
    else:
        reasons = [
            f"{current_bucket} {current_value:+.1f}亿"
            f"（当日峰值 {peak_bucket} {peak_value:+.1f}亿）",
        ]
    gaps: list[str] = []

    # 过热优先：资金仍在高位，但自峰值回吐且广度恶化。
    overheat_fund = (
        peak_value >= OVERHEAT_MIN_PEAK_YI
        and current_value >= WATCH_MIN_YI
        and giveback >= OVERHEAT_MIN_GIVEBACK_YI
        and giveback_pct is not None
        and giveback_pct / 100 >= OVERHEAT_MIN_GIVEBACK_RATIO
    )
    overheat_breadth = False
    if overheat_fund:
        payload.update({
            "trigger_bucket": peak_bucket,
            "trigger_yi": round(peak_value, 1),
        })
        reasons.append(
            f"自峰值回吐 {giveback:.1f}亿（{giveback_pct:.1f}%）"
        )
        peak_breadth = _nearest_breadth_bucket(breadth_buckets, peak_bucket)
        if breadth_payload is None:
            gaps.append("涨停广度缺档或与资金档错位")
        elif peak_breadth is None:
            gaps.append("资金峰值档的涨停桶缺档")
        else:
            up_drop = int(peak_breadth.get("up") or 0) - int(
                breadth_payload.get("up") or 0
            )
            rate_peak = _number(peak_breadth.get("broken_rate"))
            rate_now = _number(breadth_payload.get("broken_rate"))
            rate_delta = (
                rate_now - rate_peak
                if rate_peak is not None and rate_now is not None
                else None
            )
            if up_drop >= OVERHEAT_UP_DROP_MIN:
                overheat_breadth = True
                reasons.append(f"涨停较资金峰值少 {up_drop} 家")
            elif (
                rate_delta is not None
                and rate_delta >= OVERHEAT_BROKEN_RATE_DELTA_PP
            ):
                overheat_breadth = True
                reasons.append(
                    f"炸板率较资金峰值 {rate_peak:.1f}% → "
                    f"{rate_now:.1f}%（{rate_delta:+.1f}pp）"
                )
            else:
                gaps.append("涨停广度尚未恶化到过热阈值")
        if len(available) < INDEX_MIN_COUNT:
            gaps.append("指数分时可用不足 2 个")
        elif len(above_open) < INDEX_MIN_COUNT:
            gaps.append("指数未达 2/3 站上开盘价")
        if overheat_breadth and len(above_open) >= INDEX_MIN_COUNT:
            reasons.append(
                f"指数 {len(above_open)}/{len(available)} 仍站上开盘价，"
                "资金高位钝化"
            )
            weak_drawdown = sum(
                1 for item in above_open
                if float(item["drawdown_pct"]) <= -INDEX_MAX_DRAWDOWN_PCT
            )
            if weak_drawdown:
                reasons.append(
                    f"{weak_drawdown} 个指数自高点回撤 "
                    f">= {INDEX_MAX_DRAWDOWN_PCT:.2f}%"
                )
            payload.update({
                "stage": "overheat",
                "stage_label": _STAGE_LABEL["overheat"],
                "reasons": reasons,
                "actions": list(_STAGE_ACTIONS["overheat"]),
                "gaps": [],
                "status": "ok",
            })
            return payload

    confirm_fund = (
        CONFIRM_START_HHMM <= current_bucket <= CONFIRM_END_HHMM
        and rise_steps >= CONFIRM_MIN_RISE_STEPS
        and current_value >= CONFIRM_MIN_YI
        and len(points) >= 2
        and current_value > max(value for _, value in points[:-1])
    )
    if confirm_fund:
        confirm_gaps: list[str] = []
        if len(available) < INDEX_MIN_COUNT:
            confirm_gaps.append("指数分时可用不足 2 个")
        elif len(strong) < INDEX_MIN_COUNT:
            confirm_gaps.append("指数未达 2/3 站上开盘价且回撤 < 0.30%")
        else:
            reasons.append(
                f"指数 {len(strong)}/{len(available)} 站上开盘价且回撤 < 0.30%"
            )

        if breadth_payload is None:
            confirm_gaps.append("涨停广度缺档或与资金档错位")
        else:
            up_now = int(breadth_payload.get("up") or 0)
            up_10m = breadth_payload.get("up_10m_ago")
            up_30m = breadth_payload.get("up_30m_ago")
            rate_now = _number(breadth_payload.get("broken_rate"))
            rate_30m = _number(breadth_payload.get("broken_rate_30m_ago"))
            if up_10m is None or up_30m is None:
                confirm_gaps.append("涨停桶 10/30 分钟前档缺档")
            else:
                delta_10m = up_now - int(up_10m)
                delta_30m = up_now - int(up_30m)
                if delta_30m < BREADTH_UP_DELTA_30M_MIN:
                    confirm_gaps.append(
                        f"涨停扩张不足：30 分钟 {delta_30m:+d} 家"
                        f"（阈值 >={BREADTH_UP_DELTA_30M_MIN:+d}）"
                    )
                if delta_10m < 0:
                    confirm_gaps.append(
                        f"涨停家数较 10 分钟前下降 {abs(delta_10m)} 家"
                    )
                if delta_10m >= 0 and delta_30m >= BREADTH_UP_DELTA_30M_MIN:
                    reasons.append(
                        f"涨停 {up_now} 家（30 分钟 {delta_30m:+d}、"
                        f"10 分钟 {delta_10m:+d}）"
                    )
            if rate_now is None or rate_30m is None:
                confirm_gaps.append("炸板率当前档或 30 分钟前档缺档")
            else:
                rate_delta = rate_now - rate_30m
                reasons.append(
                    f"炸板率 {rate_now:.1f}%（30 分钟 {rate_delta:+.1f}pp）"
                )
                if rate_delta >= BREADTH_BROKEN_RATE_MAX_DELTA_PP:
                    confirm_gaps.append(
                        f"炸板率较 30 分钟前 {rate_delta:+.1f}pp"
                        f"（阈值 <{BREADTH_BROKEN_RATE_MAX_DELTA_PP:+.1f}pp）"
                    )

        strong_count = int((sector or {}).get("strong_count") or 0)
        top = (sector or {}).get("top") or {}
        if sector is None:
            confirm_gaps.append("板块资金快照缺档或与资金档错位")
        elif strong_count < 1:
            confirm_gaps.append("无板块资金/涨幅/上涨占比共振")
        else:
            reasons.append(
                f"板块共振 {strong_count} 个，{top.get('sector') or '--'} "
                f"{float(top.get('net_yi') or 0):+.1f}亿 / "
                f"{float(top.get('pct_chg') or 0):+.2f}% / "
                f"上涨 {float(top.get('up_ratio') or 0):.1f}%"
            )

        if not confirm_gaps:
            reasons.append("四腿共振，正反馈成立；只做持有与回踩，不追高")
            payload.update({
                "stage": "inflow_confirm",
                "stage_label": _STAGE_LABEL["inflow_confirm"],
                "reasons": reasons,
                "actions": list(_STAGE_ACTIONS["inflow_confirm"]),
                "gaps": [],
                "status": "ok",
            })
            return payload
        gaps = confirm_gaps

    watch_fund = (
        len(points) >= 2
        and current_bucket >= WATCH_START_HHMM
        and current_value >= WATCH_MIN_YI
        and (
            current_value - points[-2][1] >= WATCH_MIN_DELTA_YI
            or _recent_positive_cross(points)
        )
    )
    if watch_fund:
        if not confirm_fund:
            if current_bucket < CONFIRM_START_HHMM:
                gaps.append(f"{CONFIRM_START_HHMM} 前只观察")
            elif current_bucket > CONFIRM_END_HHMM:
                gaps.append(f"已过 {CONFIRM_END_HHMM} 确认窗口")
            elif rise_steps < CONFIRM_MIN_RISE_STEPS:
                gaps.append(
                    f"连续上升 {rise_steps} 档"
                    f"（确认需 >={CONFIRM_MIN_RISE_STEPS}）"
                )
            elif current_value < CONFIRM_MIN_YI:
                gaps.append(
                    f"当前净额 {current_value:+.1f}亿"
                    f"（确认需 >={CONFIRM_MIN_YI:.0f}亿）"
                )
            else:
                gaps.append("当前未创当日新高")
        if not confirm_fund:
            if breadth_payload is not None:
                rate_now = _number(breadth_payload.get("broken_rate"))
                if rate_now is not None:
                    reasons.append(
                        f"涨停 {int(breadth_payload.get('up') or 0)} 家，"
                        f"炸板率 {rate_now:.1f}%"
                    )
            if sector is not None:
                top = (sector or {}).get("top") or {}
                reasons.append(
                    f"板块共振 {int((sector or {}).get('strong_count') or 0)} 个，"
                    f"{top.get('sector') or '--'} "
                    f"{float(top.get('net_yi') or 0):+.1f}亿"
                )
        payload.update({
            "stage": "inflow_watch",
            "stage_label": _STAGE_LABEL["inflow_watch"],
            "reasons": reasons,
            "actions": [],
            "gaps": gaps,
            "status": "degraded",
        })
        return payload

    payload.update({
        "stage": "none",
        "stage_label": _STAGE_LABEL["none"],
        "reasons": (
            reasons if overheat_fund
            else ["资金未形成持续加速流入"]
        ),
        "actions": [],
        "gaps": gaps,
        "status": "ok" if not gaps else "degraded",
    })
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


def _limit_snapshot(trade_date: str) -> dict:
    import limit_pool_snapshots

    return limit_pool_snapshots.get_snapshot_view(trade_date)


def _breadth_for(
    trade_date: str,
    bucket: str,
    as_of: datetime,
    snapshot: dict | None = None,
) -> dict | None:
    """把 5 分钟涨停桶压成确认所需字段；与资金档错位 >10 分钟则缺档。"""
    import reversal_warning

    ecology = reversal_warning.limit_ecology(
        snapshot if snapshot is not None else _limit_snapshot(trade_date),
        now=as_of,
    )
    if ecology is None:
        return None
    buckets = [
        item for item in ecology.get("_buckets") or []
        if _minutes(item.get("bucket")) is not None
    ]
    if not buckets:
        return None
    latest = buckets[-1]
    latest_minute = _minutes(latest.get("bucket"))
    bucket_minute = _minutes(bucket)
    if latest_minute is None or bucket_minute is None:
        return None
    if abs(latest_minute - bucket_minute) > BREADTH_MAX_LAG_MINUTES:
        return None

    def at_offset(offset: int) -> dict | None:
        target = latest_minute - offset
        eligible = [
            item for item in buckets
            if (_minutes(item.get("bucket")) or 0) <= target
        ]
        if not eligible:
            return None
        candidate = eligible[-1]
        if target - (_minutes(candidate.get("bucket")) or 0) > 5:
            return None
        return candidate

    def rate_pct(item: dict | None) -> float | None:
        if item is None:
            return None
        value = _number(item.get("broken_rate"))
        return round(value * 100, 1) if value is not None else None

    bucket_10m = at_offset(10)
    bucket_30m = at_offset(30)
    return {
        "as_of": str(latest.get("bucket"))[-5:],
        "up": int(latest.get("up") or 0),
        "broken": int(latest.get("broken") or 0),
        "broken_rate": rate_pct(latest),
        "up_10m_ago": (
            int(bucket_10m.get("up") or 0) if bucket_10m else None
        ),
        "up_30m_ago": (
            int(bucket_30m.get("up") or 0) if bucket_30m else None
        ),
        "broken_rate_30m_ago": rate_pct(bucket_30m),
        "peak_up": max(int(item.get("up") or 0) for item in buckets),
        "buckets": [
            {
                "bucket": str(item.get("bucket"))[-5:],
                "up": int(item.get("up") or 0),
                "broken": int(item.get("broken") or 0),
                "broken_rate": rate_pct(item),
            }
            for item in buckets
        ],
    }


def _sector_for(
    trade_date: str,
    bucket: str,
) -> dict | None:
    """读取与资金档对齐的板块快照，统计资金/涨幅/上涨占比共振。"""
    bucket_minute = _minutes(bucket)
    if bucket_minute is None:
        return None
    with closing(get_conn()) as conn:
        row = conn.execute(
            "SELECT snapshot_key, payload FROM market_sector_snapshots "
            "WHERE trade_date=? AND source='eastmoney_sector_fund_flow' "
            "AND snapshot_key <= ? ORDER BY snapshot_key DESC LIMIT 1",
            (trade_date, f"{trade_date} {bucket}"),
        ).fetchone()
    if not row:
        return None
    snapshot_key, payload_text = row
    lag = bucket_minute - (_minutes(snapshot_key) or 0)
    if lag < 0 or lag > SECTOR_MAX_LAG_MINUTES:
        return None
    try:
        payload = json.loads(payload_text)
    except (TypeError, ValueError):
        return None
    status = str(payload.get("status") or "")
    if status and status not in ("ready", "partial"):
        return None
    items = payload.get("items") or []
    strong: list[dict] = []
    valid: list[dict] = []
    for item in items:
        net_yi = _number(item.get("today_net_yi"))
        pct_chg = _number(item.get("pct_chg"))
        up_ratio = _number(item.get("up_ratio"))
        if net_yi is None or pct_chg is None or up_ratio is None:
            continue
        valid.append({
            "sector": str(item.get("sector") or item.get("board_name") or ""),
            "net_yi": net_yi,
            "pct_chg": pct_chg,
            "up_ratio": up_ratio,
        })
        if (
            net_yi >= SECTOR_MIN_NET_YI
            and pct_chg > SECTOR_MIN_PCT
            and up_ratio >= SECTOR_MIN_UP_RATIO
        ):
            strong.append({
                "sector": str(item.get("sector") or item.get("board_name") or ""),
                "net_yi": net_yi,
                "pct_chg": pct_chg,
                "up_ratio": up_ratio,
            })
    top = max(valid, key=lambda item: item["net_yi"]) if valid else None
    return {
        "as_of": str(snapshot_key)[-5:],
        "strong_count": len(strong),
        "top": top,
    }


def _first_inflow_case(
    series: list[tuple[str, float]],
) -> dict | None:
    """从完整日序列提取第一笔资金腿三连升，及当日资金结局。"""
    points = _clean_points(series)
    if len(points) < CONFIRM_MIN_RISE_STEPS + 1:
        return None
    for end in range(CONFIRM_MIN_RISE_STEPS + 1, len(points) + 1):
        window = points[:end]
        bucket, value = window[-1]
        if bucket < CONFIRM_START_HHMM or bucket > CONFIRM_END_HHMM:
            continue
        if value < CONFIRM_MIN_YI:
            continue
        leg = window[-4:]
        if not all(
            _adjacent(leg[index][0], leg[index + 1][0])
            for index in range(len(leg) - 1)
        ):
            continue
        if not all(
            leg[index][1] < leg[index + 1][1]
            for index in range(len(leg) - 1)
        ):
            continue
        if value <= max(item[1] for item in window[:-1]):
            continue
        post = points[end - 1:]
        peak_bucket, peak_value = max(post, key=lambda item: item[1])
        close_bucket, close_value = points[-1]
        if close_value >= value + 30:
            outcome = "延续流入"
        elif (
            close_value < value
            or (peak_value >= value + 50 and close_value < value + 30)
        ):
            outcome = "高位回落"
        else:
            outcome = "震荡"
        return {
            "trade_date": "",
            "trigger_bucket": bucket,
            "trigger_yi": round(value, 1),
            "peak_bucket": peak_bucket,
            "peak_yi": round(peak_value, 1),
            "close_bucket": close_bucket,
            "close_yi": round(close_value, 1),
            "outcome": outcome,
        }
    return None


@lru_cache(maxsize=8)
def _historical_cases(trade_date: str) -> dict:
    """扫描严格早于请求日的资金快照；只描述资金腿形态结局。"""
    key = f"fund_feedback_history:{trade_date}"
    cached = _cache_get(key)
    if cached is not None:
        return cached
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
        case = _first_inflow_case(series)
        if case is None:
            continue
        case["trade_date"] = date
        cases.append(case)
    result = {
        "status": "ok" if len(cases) >= CASE_MIN_N else "insufficient",
        "n": len(cases),
        "continued_n": sum(
            1 for case in cases if case["outcome"] == "延续流入"
        ),
        "fade_n": sum(
            1 for case in cases if case["outcome"] == "高位回落"
        ),
        "range_n": sum(
            1 for case in cases if case["outcome"] == "震荡"
        ),
        "scope": _CASE_SCOPE,
        "cases": cases,
    }
    _cache_set(key, result, ttl=HISTORY_CACHE_TTL_SECONDS)
    return result


def _select_cases(cases: list[dict], reference: dict, stage: str) -> list[dict]:
    """同向案例优先；反向案例仅在近同型时补第二条。"""
    primary = "延续流入" if stage == "inflow_confirm" else "高位回落"
    secondary = "高位回落" if primary == "延续流入" else "延续流入"
    return _select_similar_cases(
        cases, reference, primary, secondary, limit=2,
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


def build_fund_feedback(
    trade_date: str | None = None,
    now: datetime | None = None,
    cutoff_hhmm: str | None = None,
) -> dict:
    """组装资金正向反馈块；关键数据缺档时显式降级。"""
    current = _now_cn(now)
    td_iso = trade_date or current.date().isoformat()
    is_today = td_iso == current.date().isoformat()
    cutoff = cutoff_hhmm or (
        current.strftime("%H:%M") if is_today else "15:00"
    )
    try:
        series = _series_for_date(td_iso, cutoff_hhmm=cutoff)
    except Exception:
        logger.warning(
            "fund_feedback_series_failed date=%s", td_iso, exc_info=True,
        )
        return _degraded(td_iso, current, "资金序列读取失败")

    points = _clean_points(series, cutoff)
    current_bucket = points[-1][0] if points else cutoff
    as_of = _as_of_for_cutoff(current, current_bucket)
    indexes: list[dict] = []
    breadth = None
    sector = None
    if is_today:
        try:
            indexes = _indexes_for(td_iso, as_of)
        except Exception:
            logger.warning(
                "fund_feedback_index_failed date=%s", td_iso, exc_info=True,
            )
        if points:
            try:
                breadth = _breadth_for(
                    td_iso,
                    current_bucket,
                    as_of,
                    snapshot=_limit_snapshot(td_iso),
                )
            except Exception:
                logger.warning(
                    "fund_feedback_breadth_failed date=%s",
                    td_iso, exc_info=True,
                )
            try:
                sector = _sector_for(td_iso, current_bucket)
            except Exception:
                logger.warning(
                    "fund_feedback_sector_failed date=%s",
                    td_iso, exc_info=True,
                )

    payload = classify_fund_feedback(
        series,
        indexes,
        breadth,
        sector,
        now=current,
        cutoff_hhmm=cutoff,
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
        logger.warning(
            "fund_feedback_cases_failed date=%s", td_iso, exc_info=True,
        )
        case_summary = {
            "status": "insufficient",
            "n": 0,
            "continued_n": 0,
            "fade_n": 0,
            "range_n": 0,
            "scope": _CASE_SCOPE,
            "cases": [],
        }
    payload["case_summary"] = {
        key: value for key, value in case_summary.items() if key != "cases"
    }
    payload["cases"] = _select_cases(
        case_summary.get("cases") or [],
        _case_reference(payload),
        str(payload.get("stage") or ""),
    )
    payload["status"] = "ok" if not payload.get("gaps") else "degraded"
    return payload
