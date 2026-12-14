# -*- coding: utf-8 -*-
"""自选盯单规则事件的飞书分级分发。观察信号只做通知。"""
from __future__ import annotations

import asyncio

import hashlib
import logging
from collections import defaultdict
from contextlib import closing
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

import intraday_alerts
from db import get_conn
from watch_rules import ensure_tables
from watchlist_monitor import get_watchlist_snapshot

logger = logging.getLogger(__name__)

CN_TZ = ZoneInfo("Asia/Shanghai")
SCHEDULER_TICK_SECONDS = 15
SCHEDULER_RUN_TIMEOUT_SECONDS = 45
DAILY_MESSAGE_LIMIT = 30
IMPORTANT_BUCKET_SECONDS = 300
INFO_BUCKET_SECONDS = 1800
MAX_DISPLAY_EVENTS = 5
FOOTER = "观察提醒，不是交易指令"
_SEVERITY_LABEL = {"urgent": "紧急", "important": "重要", "info": "信息"}
_DIRECTION_LABEL = {"up": "向上", "down": "向下", "warn": "警示"}
_ALERT_LEVEL = {"urgent": "critical", "important": "severe", "info": "hit"}


def scheduler_window_active(now: datetime) -> bool:
    if now.weekday() >= 5:
        return False
    current = now.timetz().replace(tzinfo=None)
    return time(9, 25) <= current < time(11, 30) or (
        time(13, 0) <= current < time(15, 0)
    )


def scheduler_tick_allowed(now: datetime, is_trading_day=None) -> bool:
    if not scheduler_window_active(now):
        return False
    if is_trading_day is None:
        from market_sources import _is_calendar_trading_day

        is_trading_day = _is_calendar_trading_day
    return bool(is_trading_day(now))


def _urgent_key(dedup_key: str) -> str:
    return hashlib.sha256(dedup_key.encode("utf-8")).hexdigest()[:20]


def _cn_datetime(value: datetime | None = None) -> datetime:
    now = value or datetime.now(CN_TZ)
    return now if now.tzinfo else now.replace(tzinfo=CN_TZ)


def _event_epoch(event: dict) -> int:
    try:
        parsed = datetime.fromisoformat(str(event["ts"]))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=CN_TZ)
        return int(parsed.timestamp())
    except (KeyError, TypeError, ValueError):
        return 0


def _bucket_start(event: dict, seconds: int) -> int:
    return _event_epoch(event) // seconds * seconds


def _bucket_key(severity: str, bucket: int, catchup_end: int | None = None) -> str:
    prefix = _bucket_prefix(severity)
    if catchup_end is None or catchup_end == bucket:
        return f"watch_rule:{prefix}:{bucket}"
    return f"watch_rule:{prefix}:catchup:{bucket}:{catchup_end}"


def _bucket_prefix(severity: str) -> str:
    return {"important": "i5", "info": "i30", "urgent": "u5"}[severity]


def _covered_bucket_starts(
    states: dict[str, str],
    severity: str,
    bucket_seconds: int,
) -> set[int]:
    prefix = _bucket_prefix(severity)
    covered: set[int] = set()
    for key in states:
        if not key.startswith(f"watch_rule:{prefix}:"):
            continue
        remainder = key[len(f"watch_rule:{prefix}:"):]
        parts = remainder.split(":")
        try:
            if len(parts) == 1:
                covered.add(int(parts[0]))
            elif len(parts) == 3 and parts[0] == "catchup":
                first, last = int(parts[1]), int(parts[2])
                covered.update(range(first, last + 1, bucket_seconds))
        except ValueError:
            continue
    return covered


def _display_time(epoch: int) -> str:
    return datetime.fromtimestamp(epoch, CN_TZ).strftime("%H:%M:%S")


def _event_line(event: dict, names: dict[str, str]) -> str:
    detail = str(event.get("detail") or "无明细")
    return (
        f"- {event['code']} {names.get(str(event['code']), str(event['code']))} | "
        f"{event.get('rule_name') or '盯单规则'} | "
        f"{_DIRECTION_LABEL.get(str(event.get('direction') or ''), '警示')} | "
        f"{detail} | 事件 {_display_time(_event_epoch(event))}"
    )


def _format_message(
    title: str,
    events: list[dict],
    names: dict[str, str],
    data_time: str,
) -> str:
    lines = [f"【自选盯单·{title}】", f"数据时间 {data_time}"]
    lines.extend(_event_line(event, names) for event in events[:MAX_DISPLAY_EVENTS])
    hidden = len(events) - MAX_DISPLAY_EVENTS
    if hidden > 0:
        lines.append(f"另有 {hidden} 条未展开")
    lines.append(FOOTER)
    return "\n".join(lines)


def _retryable(status: str | None) -> bool:
    return status in (None, "pending", "sending")


def _closed_groups(
    events: list[dict],
    severity: str,
    bucket_seconds: int,
    now_epoch: int,
    states: dict[str, str],
) -> list[tuple[str, list[dict]]]:
    covered_buckets = _covered_bucket_starts(states, severity, bucket_seconds)
    by_bucket: dict[int, list[dict]] = defaultdict(list)
    for event in events:
        by_bucket[_bucket_start(event, bucket_seconds)].append(event)

    buckets = sorted(
        bucket
        for bucket, bucket_events in by_bucket.items()
        if bucket_events
        and bucket + bucket_seconds <= now_epoch
        and bucket not in covered_buckets
    )
    if not buckets:
        return []

    ranges: list[tuple[int, int]] = []
    start = previous = buckets[0]
    for bucket in buckets[1:]:
        if bucket - previous == bucket_seconds:
            previous = bucket
            continue
        ranges.append((start, previous))
        start = previous = bucket
    ranges.append((start, previous))

    groups: list[tuple[str, list[dict]]] = []
    for first, last in ranges:
        alert_key = _bucket_key(severity, first, last)
        if not _retryable(states.get(alert_key)):
            continue
        grouped_events = [
            event
            for bucket in buckets
            if first <= bucket <= last
            for event in by_bucket[bucket]
        ]
        groups.append((alert_key, grouped_events))
    return groups


def _deliver(
    trade_date: str,
    alert_key: str,
    severity: str,
    message: str,
) -> str:
    claim = intraday_alerts._claim_alert(
        trade_date,
        alert_key,
        _ALERT_LEVEL[severity],
        alert_key,
        message,
    )
    return str(intraday_alerts._handle_claim(trade_date, alert_key, claim))


def dispatch_watch_feishu_alerts(
    now: datetime | None = None,
    snapshot_provider=get_watchlist_snapshot,
) -> dict[str, int]:
    """消费当日已确认事件；每轮只触发一次共享快照。"""
    current = _cn_datetime(now)
    trade_date = current.date().isoformat()
    snapshot = snapshot_provider()
    data_time = str(snapshot.get("generated_at") or current.isoformat(timespec="seconds"))
    names = {
        str(row.get("code")): str(row.get("name") or row.get("code") or "")
        for row in snapshot.get("stocks", [])
        if row.get("code")
    }

    with closing(get_conn()) as connection:
        ensure_tables(connection)
        rows = connection.execute(
            "SELECT e.ts, e.code, e.rule_id, e.severity, e.dedup_key, "
            "e.detail, r.name AS rule_name, r.direction "
            "FROM rule_events e JOIN watch_rules r ON r.id=e.rule_id "
            "WHERE e.trade_date=? AND e.cooldown_state='fired' AND r.enabled=1 "
            "ORDER BY e.ts, e.id",
            (trade_date,),
        ).fetchall()
        state_rows = connection.execute(
            "SELECT alert_key, status FROM intraday_alert_state "
            "WHERE trade_date=? AND alert_key LIKE 'watch_rule:%'",
            (trade_date,),
        ).fetchall()
        used_count = int(connection.execute(
            "SELECT COUNT(*) FROM intraday_alert_state "
            "WHERE trade_date=? AND alert_key LIKE 'watch_rule:%' "
            "AND status IN ('pending', 'sending', 'sent')",
            (trade_date,),
        ).fetchone()[0])

    events = [dict(row) for row in rows]
    states = {str(row["alert_key"]): str(row["status"]) for row in state_rows}
    by_severity: dict[str, list[dict]] = defaultdict(list)
    for event in events:
        by_severity[str(event["severity"])].append(event)

    result = {"urgent": 0, "important": 0, "info": 0, "limited_urgent": 0}
    now_epoch = int(current.timestamp())

    for event in by_severity["urgent"]:
        alert_key = f"watch_rule:u:{_urgent_key(str(event['dedup_key']))}"
        if not _retryable(states.get(alert_key)) or used_count >= DAILY_MESSAGE_LIMIT:
            continue
        message = _format_message(
            _SEVERITY_LABEL["urgent"],
            [event],
            names,
            data_time,
        )
        action = _deliver(trade_date, alert_key, "urgent", message)
        states[alert_key] = "sending" if action == "send" else action
        if action == "send":
            result["urgent"] += 1
            used_count += 1
        logger.info(
            "watch_feishu_alert_dispatched kind=urgent action=%s alert_key=%s",
            action,
            alert_key,
        )

    aggregate_specs = (
        ("important", IMPORTANT_BUCKET_SECONDS, _SEVERITY_LABEL["important"]),
        ("info", INFO_BUCKET_SECONDS, _SEVERITY_LABEL["info"]),
    )
    for severity, bucket_seconds, label in aggregate_specs:
        groups = _closed_groups(
            by_severity[severity],
            severity,
            bucket_seconds,
            now_epoch,
            states,
        )
        if not groups:
            continue
        if used_count >= DAILY_MESSAGE_LIMIT:
            logger.warning(
                "watch_feishu_alert_limit_dropped kind=%s events=%s limit=%s",
                severity,
                sum(len(group_events) for _, group_events in groups),
                DAILY_MESSAGE_LIMIT,
            )
            continue
        for alert_key, group_events in groups:
            if used_count >= DAILY_MESSAGE_LIMIT:
                logger.warning(
                    "watch_feishu_alert_limit_dropped kind=%s alert_key=%s",
                    severity,
                    alert_key,
                )
                continue
            title = f"{label}{'30' if severity == 'info' else '5'}分钟闭桶"
            # 2026-12-09：「午休补发」只给真正跨午休积压的 important 桶（事件发生在 11:30 前）；
            # 午休后新产生的桶/info 桶不再误标
            lunch_close_epoch = _cn_datetime(
                current.replace(hour=11, minute=30, second=0, microsecond=0)
            ).timestamp()
            if (
                severity == "important"
                and now_epoch >= _cn_datetime(
                    current.replace(hour=13, minute=0, second=0, microsecond=0)
                ).timestamp()
                and any(_event_epoch(ev) < lunch_close_epoch for ev in group_events)
            ):
                title += "（午休补发）"
            message = _format_message(title, group_events, names, data_time)
            action = _deliver(trade_date, alert_key, severity, message)
            states[alert_key] = "sending" if action == "send" else action
            if action == "send":
                result[severity] += 1
                used_count += 1
            logger.info(
                "watch_feishu_alert_dispatched kind=%s bucket_seconds=%s "
                "action=%s alert_key=%s",
                severity,
                bucket_seconds,
                action,
                alert_key,
            )

    if used_count >= DAILY_MESSAGE_LIMIT:
        pending_immediate = {
            f"watch_rule:u:{_urgent_key(str(event['dedup_key']))}"
            for event in by_severity["urgent"]
            if f"watch_rule:u:{_urgent_key(str(event['dedup_key']))}" in states
        }
        urgent_groups = _closed_groups(
            [
                event
                for event in by_severity["urgent"]
                if f"watch_rule:u:{_urgent_key(str(event['dedup_key']))}"
                not in pending_immediate
            ],
            "urgent",
            IMPORTANT_BUCKET_SECONDS,
            now_epoch,
            states,
        )
        for alert_key, group_events in urgent_groups:
            message = _format_message(
                "紧急·已限流（5分钟聚合）",
                group_events,
                names,
                data_time,
            )
            action = _deliver(trade_date, alert_key, "urgent", message)
            states[alert_key] = "sending" if action == "send" else action
            if action == "send":
                result["limited_urgent"] += 1
            logger.info(
                "watch_feishu_alert_dispatched kind=limited_urgent action=%s "
                "alert_key=%s",
                action,
                alert_key,
            )

    return result


def _next_window_delay(now: datetime) -> float:
    current = _cn_datetime(now)
    candidates = [
        current.replace(hour=9, minute=25, second=0, microsecond=0),
        current.replace(hour=13, minute=0, second=0, microsecond=0),
        current.replace(hour=9, minute=25, second=0, microsecond=0)
        + timedelta(days=1),
    ]
    due = min(candidate for candidate in candidates if candidate > current)
    return max(1.0, (due - current).total_seconds())


async def run_watch_feishu_alert_scheduler(stop_event: asyncio.Event) -> None:
    """交易窗口 15 秒一轮；窗口外睡到下一窗口，不做空轮询。"""
    from market_sources import _is_calendar_trading_day
    import scheduler_health

    while not stop_event.is_set():
        try:
            now = datetime.now(CN_TZ)
            if scheduler_window_active(now):
                is_trading_day = await asyncio.to_thread(
                    _is_calendar_trading_day, now
                )
                if is_trading_day:
                    await asyncio.wait_for(
                        asyncio.to_thread(dispatch_watch_feishu_alerts, now),
                        timeout=SCHEDULER_RUN_TIMEOUT_SECONDS,
                    )
                    await asyncio.to_thread(scheduler_health.record_success, "watch_feishu_alerts")
                else:
                    await asyncio.sleep(3600)
                    continue
            else:
                await asyncio.sleep(_next_window_delay(now))
                continue
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("watch_feishu_alert_scheduler_failed")
            await asyncio.to_thread(
                scheduler_health.record_failure, "watch_feishu_alerts", exc
            )
        try:
            await asyncio.wait_for(
                stop_event.wait(), timeout=SCHEDULER_TICK_SECONDS
            )
        except asyncio.TimeoutError:
            continue
