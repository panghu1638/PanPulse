# -*- coding: utf-8 -*-
"""盘中接力失败/冲高回落预警（2026-11-12）。

只复用已有数据：指数分时、涨停池 5 分钟桶、日特征、资金快照。判定分三段：
昨日强势 + 今日首桶承接不足 = 观察；指数冲高回落 + 炸板生态恶化 = 预警；
跌破开盘价 + 炸板率/涨停数/主力资金同时确认 = 确认。观察不推送，预警/确认
复用 intraday_alerts 的持久化告警状态机，同日各最多一条。
"""
from __future__ import annotations

import json
import logging
import statistics
from contextlib import closing
from datetime import datetime
from zoneinfo import ZoneInfo

from db import get_conn

logger = logging.getLogger(__name__)

CN_TZ = ZoneInfo("Asia/Shanghai")
RULE_VERSION = 1

# 预注册阈值（2026-11-12，案例回放校准；改动需同步文档与测试）
PREV_LIMIT_UP_MIN = 60
PREV_UP_RATIO_MIN = 60.0
PREV_LIMIT_UP_WITH_BREADTH_MIN = 40
OPEN_RECEPTION_RATIO_MAX = 0.30
INDEX_HIGH_START_HHMM = "09:45"
WARN_START_HHMM = "10:15"
WARN_MIN_INDEXES = 2
WARN_DRAWDOWN_PCT = 0.30
WARN_BROKEN_RATE_DELTA_PP = 5.0
WARN_NEW_BROKEN_MIN = 5
WARN_BROKEN_RATE_MIN = 25.0
CONFIRM_START_HHMM = "13:00"
CONFIRM_MIN_INDEXES = 2
CONFIRM_DRAWDOWN_PCT = 0.80
CONFIRM_BROKEN_RATE_MIN = 35.0
CONFIRM_UP_PEAK_RATIO_MAX = 0.85
CASE_OPEN_RATIO_MAX = 0.30
CASE_MIN_N = 8
DISCLAIMER = "风险提示，不是卖出指令"

_STAGE_LABEL = {
    "none": "未触发",
    "watch": "观察",
    "warn": "预警",
    "confirm": "确认",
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


def _ratio(value) -> float | None:
    try:
        return round(float(value), 4)
    except (TypeError, ValueError):
        return None


def _empty_ecology() -> dict:
    return {
        "peak_up": None,
        "current_up": None,
        "current_broken": None,
        "broken_rate": None,
        "broken_rate_at_high": None,
        "broken_rate_delta_pp": None,
        "new_broken_30m": None,
    }


def _unavailable(reason: str) -> dict:
    return {
        "status": "degraded",
        "rule_version": RULE_VERSION,
        "stage": "unavailable",
        "stage_label": _STAGE_LABEL["unavailable"],
        "prev_day": None,
        "open_reception": None,
        "index_structure": [],
        "limit_ecology": _empty_ecology(),
        "main_net_yi": None,
        "reasons": [reason],
        "actions": [],
        "gaps": [reason],
        "cases": [],
        "case_summary": {
            "status": "insufficient",
            "n": 0,
            "negative_n": 0,
            "deep_drop_n": 0,
            "median_next_index_pct": None,
        },
    }


# ---------------------------------------------------------------- 纯函数：结构

def index_structure(
    payload: dict | None,
    trade_date: str,
    now: datetime | None = None,
) -> list[dict]:
    """把指数分时压成开盘/盘中高点/现价结构；只用 9:45 后的点判定高点。"""
    if not isinstance(payload, dict) or payload.get("degraded"):
        return []
    if str(payload.get("trade_date") or "") != str(trade_date):
        return []
    current = _now_cn(now)
    cutoff = (
        current.strftime("%H:%M")
        if str(trade_date) == current.date().isoformat()
        else "15:10"
    )
    cutoff_minute = _minutes(cutoff)
    high_start = _minutes(INDEX_HIGH_START_HHMM)
    rows: list[dict] = []
    for item in payload.get("indexes") or []:
        points = []
        for point in item.get("points") or []:
            point_minute = _minutes(point.get("t"))
            if point_minute is None or cutoff_minute is None or point_minute > cutoff_minute:
                continue
            try:
                price = float(point.get("price"))
            except (TypeError, ValueError):
                continue
            raw_avg = point.get("avg")
            try:
                avg_val = float(raw_avg) if raw_avg is not None else None
            except (TypeError, ValueError):
                avg_val = None
            points.append({"t": str(point.get("t")), "price": price, "avg": avg_val})
        if not points:
            continue
        open_price = points[0]["price"]
        high_points = [
            point for point in points
            if high_start is not None and (_minutes(point["t"]) or 0) >= high_start
        ]
        if not high_points:
            # 9:45 前的高点只是开盘噪声，不能当作「冲高」的起点。
            continue
        high_point = max(high_points, key=lambda point: point["price"])
        low_point = min(points, key=lambda point: point["price"])
        last = points[-1]["price"]
        last_minute = _minutes(points[-1]["t"]) or 0
        # 优先使用分时点自带均线，缺省退化为截断前简单均价
        last_avg = points[-1].get("avg")
        if last_avg is None or last_avg <= 0:
            last_avg = sum(p["price"] for p in points) / len(points)
        try:
            prev_close = float(item.get("prev_close")) if item.get("prev_close") is not None else None
        except (TypeError, ValueError):
            prev_close = None
        pct_chg = (
            round((last / prev_close - 1) * 100, 2)
            if prev_close is not None and prev_close > 0
            else None
        )
        # 近 20 分钟是否再创当日新低（判断止跌企稳）
        recent_20m = [
            p for p in points
            if (_minutes(p["t"]) or 0) >= last_minute - 20
        ]
        earlier = [
            p for p in points
            if (_minutes(p["t"]) or 0) < last_minute - 20
        ]
        recent_new_low_20m = bool(
            recent_20m
            and earlier
            and min(p["price"] for p in recent_20m) < min(p["price"] for p in earlier)
        )
        if open_price <= 0 or high_point["price"] <= 0:
            continue
        rebound_from_low_pct = (
            round((last / low_point["price"] - 1) * 100, 2)
            if low_point["price"] > 0
            else None
        )
        rows.append({
            "code": str(item.get("code") or ""),
            "name": str(item.get("name") or ""),
            "open": round(open_price, 2),
            "high": round(high_point["price"], 2),
            "high_time": high_point["t"],
            "low": round(low_point["price"], 2),
            "low_time": low_point["t"],
            "last": round(last, 2),
            "avg": round(last_avg, 2),
            "prev_close": round(prev_close, 2) if prev_close is not None else None,
            "pct_chg": pct_chg,
            "above_avg": last >= last_avg,
            "rebound_from_low_pct": rebound_from_low_pct,
            "recent_new_low_20m": recent_new_low_20m,
            "drawdown_pct": round((last / high_point["price"] - 1) * 100, 2),
            "vs_open_pct": round((last / open_price - 1) * 100, 2),
            "below_open": last < open_price,
        })
    return rows


def _broken_rate_at(buckets: list[dict], hhmm: str | None) -> float | None:
    target = _minutes(hhmm)
    if target is None:
        return None
    eligible = [
        bucket for bucket in buckets
        if _minutes(bucket.get("bucket")) is not None
        and (_minutes(bucket.get("bucket")) or 0) <= target
        and bucket.get("broken_rate") is not None
    ]
    if not eligible:
        return None
    return _ratio(eligible[-1].get("broken_rate"))


def limit_ecology(
    snapshot: dict | None,
    now: datetime | None = None,
) -> dict | None:
    """从涨停桶序列提取当前涨停/炸板生态；缺当前有效 up 档时返回 None。"""
    if not isinstance(snapshot, dict):
        return None
    current = _now_cn(now)
    cutoff = current.strftime("%H:%M")
    cutoff_minute = _minutes(cutoff)
    buckets = []
    for bucket in snapshot.get("buckets") or []:
        bucket_minute = _minutes(bucket.get("bucket"))
        if bucket_minute is None or cutoff_minute is None or bucket_minute > cutoff_minute:
            continue
        buckets.append(bucket)
    if not buckets:
        return None
    latest = buckets[-1]
    try:
        current_up = int(latest.get("up") or 0)
        current_broken = int(latest.get("broken") or 0)
    except (TypeError, ValueError):
        return None
    # get_snapshot_view 在缺 up/broken 行时会把 broken_rate 留空；空值必须
    # 视为缺档，不能把「没有炸板行」算成 0% 炸板，否则会伪造健康生态。
    rate = latest.get("broken_rate")
    if rate is None:
        return None
    latest_minute = _minutes(latest.get("bucket")) or 0
    new_broken_30m = 0
    for bucket in buckets:
        bucket_minute = _minutes(bucket.get("bucket"))
        if bucket_minute is None or bucket_minute < latest_minute - 30:
            continue
        try:
            new_broken_30m += int(bucket.get("new_broken") or 0)
        except (TypeError, ValueError):
            continue
    return {
        "peak_up": max(int(bucket.get("up") or 0) for bucket in buckets),
        "current_up": current_up,
        "current_broken": current_broken,
        "broken_rate": _ratio(rate),
        "broken_rate_at_high": None,
        "broken_rate_delta_pp": None,
        "new_broken_30m": new_broken_30m,
        "_buckets": buckets,
    }


# ---------------------------------------------------------------- 纯函数：判定

def classify_stage(
    *,
    prev_day: dict | None,
    open_reception: dict | None,
    indexes: list[dict] | None,
    limit_ecology: dict | None,
    main_net_yi: float | None,
    now: datetime | None = None,
) -> dict:
    """三段式判定；所有关键字段缺失时 fail-closed，不升级到 confirm。"""
    current = _now_cn(now)
    current_hhmm = current.strftime("%H:%M")
    reasons: list[str] = []
    actions: list[str] = []
    gaps: list[str] = []
    # 保持既有冲高回落预警的三大宽基统计口径不因新增上证50/中证1000漂移（2026-12-08）
    indexes = [
        item for item in (indexes or [])
        if str(item.get("code") or "") not in ("000016.SH", "000852.SH")
    ]

    if not prev_day:
        return {
            "stage": "unavailable",
            "reasons": ["昨日强势数据缺档"],
            "actions": [],
            "gaps": ["昨日强势数据缺档"],
        }
    if not prev_day.get("is_strong"):
        return {
            "stage": "none",
            "reasons": ["昨日不属于强势日"],
            "actions": [],
            "gaps": [],
        }
    if not open_reception or open_reception.get("ratio") is None:
        return {
            "stage": "unavailable",
            "reasons": ["今日首桶承接数据缺档"],
            "actions": [],
            "gaps": ["今日首桶承接数据缺档"],
        }

    ratio = float(open_reception["ratio"])
    prev_limit_up = int(prev_day.get("limit_up") or 0)
    prev_up_ratio = float(prev_day.get("up_ratio") or 0)
    reasons.append(f"昨日涨停 {prev_limit_up} 家、上涨 {prev_up_ratio:.1f}%")
    reasons.append(
        f"今日首桶 {int(open_reception.get('count') or 0)} 家，"
        f"承接 {ratio * 100:.1f}%"
    )
    if ratio > OPEN_RECEPTION_RATIO_MAX:
        return {
            "stage": "none",
            "reasons": reasons + ["首桶承接未低于 30%"],
            "actions": [],
            "gaps": gaps,
        }

    weak_warn = sum(
        1 for item in indexes
        if item.get("drawdown_pct") is not None
        and float(item["drawdown_pct"]) <= -WARN_DRAWDOWN_PCT
    )
    weak_confirm = sum(
        1 for item in indexes
        if item.get("below_open")
        and item.get("drawdown_pct") is not None
        and float(item["drawdown_pct"]) <= -CONFIRM_DRAWDOWN_PCT
    )
    if len(indexes) < WARN_MIN_INDEXES:
        gaps.append("指数分时可用不足 2 个")
    if not limit_ecology:
        gaps.append("涨停桶数据缺档")
    if main_net_yi is None:
        gaps.append("主力净额缺档")

    ecology = limit_ecology or _empty_ecology()
    rate = ecology.get("broken_rate")
    at_high = ecology.get("broken_rate_at_high")
    delta = None
    if rate is not None and at_high is not None:
        delta = round((float(rate) - float(at_high)) * 100, 1)
    new_broken = ecology.get("new_broken_30m")
    up_now = ecology.get("current_up")
    up_peak = ecology.get("peak_up")

    if indexes:
        high_times = [
            _minutes(item.get("high_time")) for item in indexes
            if _minutes(item.get("high_time")) is not None
        ]
        high_hhmm = None
        if high_times:
            high_hhmm = f"{min(high_times) // 60:02d}:{min(high_times) % 60:02d}"
        if high_hhmm and ecology.get("_buckets"):
            ecology["broken_rate_at_high"] = _broken_rate_at(
                ecology["_buckets"], high_hhmm,
            )
            if rate is not None and ecology["broken_rate_at_high"] is not None:
                at_high = ecology["broken_rate_at_high"]
                delta = round((float(rate) - float(at_high)) * 100, 1)
        ecology["broken_rate_delta_pp"] = delta

    confirm_conditions = (
        current_hhmm >= CONFIRM_START_HHMM
        and len(indexes) >= CONFIRM_MIN_INDEXES
        and weak_confirm >= CONFIRM_MIN_INDEXES
        and rate is not None
        and float(rate) >= CONFIRM_BROKEN_RATE_MIN / 100
        and up_now is not None
        and up_peak is not None
        and float(up_now) <= float(up_peak) * CONFIRM_UP_PEAK_RATIO_MAX
        and main_net_yi is not None
        and float(main_net_yi) < 0
    )
    if confirm_conditions:
        reasons.append(
            f"{weak_confirm}/{len(indexes)} 指数跌破开盘价且自高点回撤 ≥"
            f"{CONFIRM_DRAWDOWN_PCT:.1f}%"
        )
        reasons.append(
            f"炸板率 {float(rate) * 100:.1f}%｜涨停 {up_now}/{up_peak}"
        )
        reasons.append(f"主力净额 {float(main_net_yi):+.0f} 亿")
        return {
            "stage": "confirm",
            "reasons": reasons,
            "actions": ["停止接力", "持仓收紧止损"],
            "gaps": gaps,
        }

    warn_conditions = (
        current_hhmm >= WARN_START_HHMM
        and len(indexes) >= WARN_MIN_INDEXES
        and weak_warn >= WARN_MIN_INDEXES
        and rate is not None
        and (
            (delta is not None and delta >= WARN_BROKEN_RATE_DELTA_PP)
            or (new_broken is not None and int(new_broken) >= WARN_NEW_BROKEN_MIN)
            or (
                float(rate) >= WARN_BROKEN_RATE_MIN / 100
                and up_now is not None
                and up_peak is not None
                and up_now < up_peak
            )
        )
    )
    if warn_conditions:
        reasons.append(
            f"{weak_warn}/{len(indexes)} 指数自高点回撤 ≥{WARN_DRAWDOWN_PCT:.1f}%"
        )
        if delta is not None:
            reasons.append(f"炸板率较见高时 {delta:+.1f}pp")
        elif new_broken is not None:
            reasons.append(f"最近 30 分钟新炸 {new_broken} 家")
        return {
            "stage": "warn",
            "reasons": reasons,
            "actions": ["不追高", "不补仓，等跌破开盘价确认"],
            "gaps": gaps,
        }

    return {
        "stage": "watch",
        "reasons": reasons,
        "actions": ["不追高，等确认"],
        "gaps": gaps,
    }


# ---------------------------------------------------------------- 历史同型案例

def _case_outcome(next_index_pct: float | None) -> str:
    if next_index_pct is None:
        return "结果缺档"
    if next_index_pct <= -0.8:
        return "次日深跌"
    if next_index_pct < 0:
        return "次日收跌"
    if next_index_pct >= 0.8:
        return "次日上涨"
    return "次日平盘"


def summarize_cases(rows: list[dict] | None) -> dict:
    """汇总同型样本；只描述分布，不输出收益承诺。"""
    cases = []
    for row in rows or []:
        try:
            close_width = int(row.get("close_width"))
            next_open = int(row.get("next_open_reception"))
            next_pct = float(row.get("next_index_pct"))
        except (TypeError, ValueError):
            continue
        if close_width <= 0:
            continue
        ratio = next_open / close_width
        if ratio > CASE_OPEN_RATIO_MAX:
            continue
        cases.append({
            "trade_date": str(row.get("trade_date") or ""),
            "prev_limit_up": close_width,
            "next_open_reception": next_open,
            "open_ratio": round(ratio, 4),
            "next_index_pct": round(next_pct, 2),
            "outcome": _case_outcome(next_pct),
        })
    cases.sort(key=lambda item: item["trade_date"], reverse=True)
    if not cases:
        return {
            "status": "insufficient",
            "n": 0,
            "negative_n": 0,
            "deep_drop_n": 0,
            "median_next_index_pct": None,
            "cases": [],
        }
    values = [case["next_index_pct"] for case in cases]
    return {
        "status": "ok" if len(cases) >= CASE_MIN_N else "insufficient",
        "n": len(cases),
        "negative_n": sum(1 for value in values if value < 0),
        "deep_drop_n": sum(1 for value in values if value <= -0.8),
        "median_next_index_pct": round(statistics.median(values), 2),
        "cases": cases[:3],
    }


def _analog_cases(conn, trade_date: str) -> dict:
    # 前一交易日的 next_* 指向请求日当天，盘中读它就是拿未来数据做「历史案例」。
    # 用 pulse 的上一交易日作为截断点；pulse 缺档时退回特征表上一行。
    rows = conn.execute(
        """
        SELECT trade_date, close_width, next_open_reception, next_index_pct
        FROM daily_regime_features
        WHERE trade_date < COALESCE(
            (SELECT MAX(trade_date) FROM market_pulse_history WHERE trade_date < ?),
            (SELECT MAX(trade_date) FROM daily_regime_features WHERE trade_date < ?)
        )
          AND close_width >= ?
          AND next_open_reception IS NOT NULL
          AND next_index_pct IS NOT NULL
          AND (1.0 * next_open_reception / close_width) <= ?
        ORDER BY trade_date DESC
        """,
        (trade_date, trade_date, PREV_LIMIT_UP_MIN, CASE_OPEN_RATIO_MAX),
    ).fetchall()
    return summarize_cases([dict(row) for row in rows])


# ---------------------------------------------------------------- 数据组装

def _prev_day(conn, trade_date: str) -> dict | None:
    row = conn.execute(
        """
        SELECT m.trade_date, m.limit_up, m.up, m.flat, m.down,
               COALESCE(f.close_width, m.limit_up) AS close_width
        FROM market_pulse_history m
        LEFT JOIN daily_regime_features f ON f.trade_date = m.trade_date
        WHERE m.trade_date < ?
        ORDER BY m.trade_date DESC
        LIMIT 1
        """,
        (trade_date,),
    ).fetchone()
    if row is None:
        return None
    up = int(row["up"] or 0)
    flat = int(row["flat"] or 0)
    down = int(row["down"] or 0)
    total = up + flat + down
    up_ratio = round(up / total * 100, 1) if total else 0.0
    limit_up = int(row["limit_up"] or 0)
    close_width = int(row["close_width"] or limit_up)
    is_strong = (
        limit_up >= PREV_LIMIT_UP_MIN
        or (
            up_ratio >= PREV_UP_RATIO_MIN
            and limit_up >= PREV_LIMIT_UP_WITH_BREADTH_MIN
        )
    )
    return {
        "trade_date": str(row["trade_date"]),
        "limit_up": limit_up,
        "up_ratio": up_ratio,
        "close_width": close_width,
        "is_strong": is_strong,
    }


def _main_net_yi(trade_date: str, cutoff_hhmm: str | None = None) -> float | None:
    try:
        with closing(get_conn()) as conn:
            query = (
                "SELECT payload FROM market_sector_snapshots "
                "WHERE trade_date = ? "
                "AND source = 'eastmoney_sector_fund_flow' "
                "AND snapshot_key NOT LIKE '%09:2%' "
            )
            params: tuple = (trade_date,)
            if cutoff_hhmm:
                # 盘中回放/实时构建不得读取晚于 as_of 的资金档，否则会用
                # 收盘值判定早盘状态（look-ahead）。
                query += "AND snapshot_key <= ? "
                params = (trade_date, f"{trade_date} {cutoff_hhmm}")
            query += "ORDER BY snapshot_key DESC LIMIT 1"
            row = conn.execute(query, params).fetchone()
        if row is None:
            return None
        from intraday_alerts import main_force_net_from_payload

        return main_force_net_from_payload(json.loads(row["payload"]))
    except Exception:
        logger.warning("reversal_warning_main_net_failed date=%s", trade_date, exc_info=True)
        return None


def _degraded(trade_date: str, now: datetime, reason: str) -> dict:
    payload = _unavailable(reason)
    payload.update({
        "trade_date": trade_date,
        "is_today_live": trade_date == now.date().isoformat(),
        "as_of": now.isoformat(timespec="seconds"),
    })
    return payload


def build_reversal_warning(
    trade_date: str | None = None,
    now: datetime | None = None,
) -> dict:
    """组装当前预警；任何关键源缺档都显式降级，不补零。"""
    current = _now_cn(now)
    td_iso = trade_date or current.date().isoformat()
    is_today = td_iso == current.date().isoformat()
    try:
        with closing(get_conn()) as conn:
            prev = _prev_day(conn, td_iso)
            case_summary = _analog_cases(conn, td_iso)
    except Exception:
        logger.warning("reversal_warning_db_failed date=%s", td_iso, exc_info=True)
        return _degraded(td_iso, current, "数据库读取失败")

    try:
        import limit_pool_snapshots

        first_count = limit_pool_snapshots.open_reception_width(td_iso, "up")
        snapshot = limit_pool_snapshots.get_snapshot_view(td_iso)
    except Exception:
        logger.warning("reversal_warning_limit_pool_failed date=%s", td_iso, exc_info=True)
        first_count = None
        snapshot = None

    open_reception = None
    if prev and prev.get("close_width") and first_count is not None:
        open_reception = {
            "first_bucket": None,
            "count": int(first_count),
            "ratio": round(int(first_count) / int(prev["close_width"]), 4),
        }
        first_bucket = next(iter((snapshot or {}).get("buckets") or []), None)
        if first_bucket is not None:
            open_reception["first_bucket"] = first_bucket.get("bucket")

    index_payload = None
    indexes = []
    if is_today:
        try:
            import index_trends

            index_payload = index_trends.get_index_trends(now=current)
            indexes = index_structure(index_payload, td_iso, now=current)
        except Exception:
            logger.warning("reversal_warning_index_failed date=%s", td_iso, exc_info=True)

    ecology = limit_ecology(snapshot, now=current)
    main_net = _main_net_yi(
        td_iso,
        cutoff_hhmm=current.strftime("%H:%M") if is_today else None,
    )
    classified = classify_stage(
        prev_day=prev,
        open_reception=open_reception,
        indexes=indexes,
        limit_ecology=ecology,
        main_net_yi=main_net,
        now=current,
    )
    stage = classified["stage"]
    if not is_today:
        # 历史日没有可复现的指数分时：可以展示已落库的昨强/首桶/案例，
        # 但不能把缺分时当成「未触发」，统一降为不可用。
        stage = "unavailable"
    ecology_out = dict(ecology or _empty_ecology())
    ecology_out.pop("_buckets", None)
    gaps = list(classified.get("gaps") or [])
    if not is_today:
        gaps.append("历史日无指数分时，仅展示当日已落库数据")
    payload = {
        "status": "ok" if not gaps else "degraded",
        "rule_version": RULE_VERSION,
        "trade_date": td_iso,
        "is_today_live": is_today,
        "as_of": current.isoformat(timespec="seconds"),
        "stage": stage,
        "stage_label": _STAGE_LABEL.get(stage, "不可用"),
        "prev_day": prev,
        "open_reception": open_reception,
        "index_structure": indexes,
        "limit_ecology": ecology_out,
        "main_net_yi": round(main_net, 1) if main_net is not None else None,
        "reasons": classified["reasons"],
        "actions": classified["actions"],
        "gaps": gaps,
        "case_summary": {
            key: value for key, value in case_summary.items() if key != "cases"
        },
        "cases": case_summary.get("cases") or [],
    }
    if not is_today:
        payload["reason"] = "index_history_unavailable"
    return payload


# ---------------------------------------------------------------- 飞书

def format_message(payload: dict) -> str:
    from intraday_alerts import _format_alert

    stage = str(payload.get("stage") or "")
    tag = "接力失败确认" if stage == "confirm" else "冲高回落预警"
    lines = [
        f"阶段：{payload.get('stage_label') or tag}",
    ]
    prev = payload.get("prev_day") or {}
    if prev:
        lines.append(
            f"昨日强势：涨停 {prev.get('limit_up', '--')} 家 / "
            f"上涨 {float(prev.get('up_ratio') or 0):.1f}%"
        )
    reception = payload.get("open_reception") or {}
    if reception:
        lines.append(
            f"今日首桶：{reception.get('count', '--')} 家 / "
            f"承接 {float(reception.get('ratio') or 0) * 100:.1f}%"
        )
    indexes = payload.get("index_structure") or []
    if indexes:
        lines.append(
            "指数自高点：" + " / ".join(
                f"{item.get('name') or item.get('code')} "
                f"{float(item.get('drawdown_pct') or 0):+.2f}%"
                for item in indexes[:3]
            )
        )
    ecology = payload.get("limit_ecology") or {}
    if ecology.get("broken_rate") is not None:
        extra = ""
        if ecology.get("broken_rate_delta_pp") is not None:
            extra = f"（较见高时 {float(ecology['broken_rate_delta_pp']):+.1f}pp）"
        lines.append(
            f"炸板率 {float(ecology['broken_rate']) * 100:.1f}%{extra} / "
            f"涨停 {ecology.get('current_up', '--')}/{ecology.get('peak_up', '--')}"
        )
    if payload.get("main_net_yi") is not None:
        lines.append(f"主力净额 {float(payload['main_net_yi']):+.0f} 亿")
    actions = payload.get("actions") or []
    if actions:
        lines.append("动作：" + "、".join(actions))
    summary = payload.get("case_summary") or {}
    if summary:
        if summary.get("status") == "ok" and summary.get("n"):
            lines.append(
                f"同型样本 {summary['n']} 日：收跌 {summary['negative_n']}、"
                f"深跌 {summary['deep_drop_n']}，中位 "
                f"{float(summary.get('median_next_index_pct') or 0):+.2f}%"
                "（仅形态参考）"
            )
        else:
            lines.append(
                f"同型样本不足（n={summary.get('n') or 0}，仅形态参考）"
            )
    lines.append(DISCLAIMER)
    return _format_alert(tag, lines)


def on_market_bucket(
    trade_date: str,
    bucket: str,
    now: datetime | None = None,
) -> dict:
    """采集钩子：warn/confirm 各推一次；watch 只展示。"""
    global _LAST_HOOK_KEY
    try:
        payload = build_reversal_warning(trade_date, now=now)
        stage = str(payload.get("stage") or "")
        memo_key = (trade_date, bucket, stage)
        if _LAST_HOOK_KEY == memo_key:
            return payload
        if not payload.get("is_today_live") or stage not in ("warn", "confirm"):
            _LAST_HOOK_KEY = memo_key
            return payload
        alert_key = f"reversal_warning:{stage}"
        level = "severe" if stage == "confirm" else "hit"
        message = format_message(payload)
        import intraday_alerts

        claim = intraday_alerts._claim_alert(
            trade_date,
            alert_key,
            level=level,
            event_key=bucket,
            message=message,
            now=now,
        )
        intraday_alerts._handle_claim(trade_date, alert_key, claim)
        logger.info(
            "reversal_warning_hook stage=%s bucket=%s action=%s",
            stage, bucket, claim.get("action"),
        )
        if claim.get("action") != "error":
            _LAST_HOOK_KEY = memo_key
        return payload
    except Exception:
        logger.warning("reversal_warning_hook_failed bucket=%s", bucket, exc_info=True)
        return {"status": "degraded", "stage": "unavailable", "reason": "hook_error"}
