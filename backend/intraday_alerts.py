"""盘中紧急通知（飞书 webhook）——清单定稿 docs/intraday-alert-spec-2026-10-20.md。

P0 即推 4 条 / 中档 tier 断供；收盘后只写日志/审计，不推送飞书。

实现铁律：
- 去重以持久化事件为 key；同日升级只更新级别，不二推；
- 发送失败进入有限重试，达到上限后保留审计；
- fail-closed：FEISHU_WEBHOOK_URL 未配置只打日志，不推不炸；
- 告警状态或发送故障绝不阻断行情采集主链。

P0-4（东财 + 腾讯 + 同花顺三族全断）与 #7（THS tier 连续断供）使用
独立事件 key。三族探测和按 bucket 缓存由 market_sources 调度器负责。
"""
from __future__ import annotations

import json
import logging
import os
from contextlib import closing
from datetime import datetime, timedelta
from urllib.request import Request, urlopen

from db import (
    INTRADAY_ALERT_RETRY_INDEX_SQL,
    INTRADAY_ALERT_STATE_CREATE_SQL,
    get_conn,
)

logger = logging.getLogger(__name__)

# 当日累计主力净流出四档（docs/intraday-alert-spec-2026-10-20.md）。
FUND_OUTFLOW_TIERS = (
    {
        "alert_key": "fund_outflow_l1",
        "level": "l1",
        "threshold_yi": 50.0,
        "title": "L1 转弱",
        "action": "不追高、不新开仓",
    },
    {
        "alert_key": "fund_outflow_l2",
        "level": "l2",
        "threshold_yi": 150.0,
        "title": "L2 预警",
        "action": "降仓位、收紧止损",
    },
    {
        "alert_key": "fund_outflow_l3",
        "level": "l3",
        "threshold_yi": 300.0,
        "title": "L3 撤退",
        "action": "防守为主",
    },
    {
        "alert_key": "fund_outflow_l4",
        "level": "l4",
        "threshold_yi": 500.0,
        "title": "L4 系统撤退",
        "action": "严格风控",
    },
)
LIMIT_CRASH_DROP_PCT = 0.30      # P0-2：家数较当日峰值骤降≥30%
LIMIT_CRASH_PEAK_MIN = 8         # P0-2：峰值≥8家
TOP_BREAK_MIN_STREAK = 4         # P0-3：最高板≥4板时高度回落
TIER_OUTAGE_BUCKETS = 2          # #7：THS tier 连续断供档数门
# 2026-11-12 拍板：两档软恢复/单档强恢复形成滞后带并重武装新 episode。
FUND_OUTFLOW_RECOVERY_NET_YI = -25.0
FUND_OUTFLOW_STRONG_RECOVERY_NET_YI = 25.0

INTRADAY_ALERT_MAX_ATTEMPTS = 3
_ALERT_RETRY_BASE_SECONDS = 60
_ALERT_RETRY_MAX_SECONDS = 300
_ALERT_CLAIM_LEASE_SECONDS = 60
_TIER_PROGRESS_KEY = "__tier_outage_progress__"
_WEBHOOK_ENV = "FEISHU_WEBHOOK_URL"
_push_disabled_logged = False

_LEVEL_RANK = {"": 0, "hit": 1, "escape": 1, "severe": 2, "critical": 3}


# ---------------------------------------------------------------- 纯逻辑（单测入口）

def detect_fund_outflow_ladder(cur: float | None) -> dict | None:
    """返回当日累计主力净额命中的最高流出档。"""
    if cur is None:
        return None
    for tier in reversed(FUND_OUTFLOW_TIERS):
        if float(cur) <= -float(tier["threshold_yi"]):
            return dict(tier)
    return None


def _fund_outflow_alert_key(base_key: str, episode: int) -> str:
    return base_key if episode <= 1 else f"{base_key}_e{episode}"


def derive_fund_outflow_episode(
    series: list[tuple[str, float]],
) -> dict:
    """从全天有效序列推导当前流出 episode 与本轮修复后峰值。"""
    episode = 1
    episode_triggered = False
    recovery_streak = 0
    peak: float | None = None
    peak_bucket: str | None = None
    for bucket, value in series:
        value = float(value)
        if episode_triggered and value >= FUND_OUTFLOW_RECOVERY_NET_YI:
            recovery_streak += 1
            if (
                recovery_streak >= 2
                or value >= FUND_OUTFLOW_STRONG_RECOVERY_NET_YI
            ):
                episode += 1
                episode_triggered = False
                recovery_streak = 0
                peak = value
                peak_bucket = bucket
                continue
        elif episode_triggered:
            recovery_streak = 0

        if peak is None or value > peak:
            peak = value
            peak_bucket = bucket
        if detect_fund_outflow_ladder(value) is not None:
            episode_triggered = True
    return {
        "episode": episode,
        "triggered": episode_triggered,
        "peak": peak,
        "peak_bucket": peak_bucket,
    }


def main_force_net_from_payload(payload: dict) -> float | None:
    """按前后端一致口径提取主力净额：超大单+大单；字段不全则丢弃整档。"""
    market = (payload.get("stock_level") or {}).get("market") or {}
    source = market
    if str(payload.get("trade_date") or "") >= "2026-10-22":
        if str(market.get("tier_method") or "") != "ths_market_v1":
            fallback = payload.get("stock_level_fallback_ths") or {}
            if str(fallback.get("method") or "") != "ths_market_v1":
                return None
            source = fallback
    super_large = source.get("super_large_net_yi")
    large = source.get("large_net_yi")
    if super_large is None or large is None:
        return None
    return float(super_large) + float(large)


def is_tier_bucket_gap(prev: str, cur: str, gap_minutes: int) -> bool:
    """判断两个 HH:MM 档是否为同一交易时段内的精确时间间隔。"""
    try:
        prev_time = datetime.strptime(str(prev)[-5:], "%H:%M")
        cur_time = datetime.strptime(str(cur)[-5:], "%H:%M")
    except ValueError:
        return False
    prev_minute = prev_time.hour * 60 + prev_time.minute
    cur_minute = cur_time.hour * 60 + cur_time.minute
    same_session = (
        570 <= prev_minute <= 690 and 570 <= cur_minute <= 690
    ) or (
        780 <= prev_minute <= 900 and 780 <= cur_minute <= 900
    )
    return same_session and cur_minute - prev_minute == gap_minutes


def is_consecutive_tier_bucket(prev: str, cur: str) -> bool:
    """判断两个 HH:MM 档是否为同一交易时段内的相邻 10 分钟档。"""
    return is_tier_bucket_gap(prev, cur, gap_minutes=10)


def detect_limit_crash(counts: list[int]) -> dict | None:
    """P0-2 炸板潮：家数序列较当日峰值骤降≥30% 且峰值≥8家。"""
    peak = 0
    for count in counts:
        if count > peak:
            peak = count
        if peak >= LIMIT_CRASH_PEAK_MIN and count <= peak * (1 - LIMIT_CRASH_DROP_PCT):
            return {
                "peak": peak,
                "now": count,
                "drop_pct": round((1 - count / peak) * 100, 1),
            }
    return None


def detect_top_break(streak_seqs: list[dict[str, int]]) -> dict | None:
    """P0-3 高度板炸板：最高板≥4 时档间高度回落（下一档确认口径）。"""
    for index in range(1, len(streak_seqs)):
        prev_top = max(streak_seqs[index - 1].values() or [1])
        if prev_top >= TOP_BREAK_MIN_STREAK:
            cur_top = max(streak_seqs[index].values() or [1])
            if cur_top < prev_top:
                return {"prev_top": prev_top, "cur_top": cur_top}
    return None


# ---------------------------------------------------------------- 持久化状态机

def _ensure_alert_state_schema(conn) -> None:
    """独立脚本路径的懒建表兜底；db.init_db() 仍是集中建表所有者。"""
    conn.execute(INTRADAY_ALERT_STATE_CREATE_SQL)
    conn.execute(INTRADAY_ALERT_RETRY_INDEX_SQL)
    conn.commit()


def _now_iso(now: datetime | None = None) -> str:
    value = now or datetime.now()
    return value.replace(microsecond=0).isoformat()


def _retry_delay_seconds(attempts: int) -> int:
    exponent = max(attempts - 1, 0)
    return min(_ALERT_RETRY_BASE_SECONDS * (2 ** exponent), _ALERT_RETRY_MAX_SECONDS)


def _is_due(next_retry_at: str | None, now_iso: str) -> bool:
    return not next_retry_at or str(next_retry_at) <= now_iso


def _webhook_configured() -> bool:
    return bool(os.getenv(_WEBHOOK_ENV, "").strip())


def _log_push_disabled() -> None:
    global _push_disabled_logged
    if not _push_disabled_logged:
        logger.info("feishu_push_disabled %s 未配置，紧急通知只走日志",
                    _WEBHOOK_ENV)
        _push_disabled_logged = True


def _claim_result(action: str, level: str, attempts: int = 0,
                  message: str = "") -> dict:
    return {
        "action": action,
        "level": level,
        "attempts": attempts,
        "message": message,
    }


def _claim_alert(
    trade_date: str,
    alert_key: str,
    level: str,
    event_key: str,
    message: str,
    now: datetime | None = None,
) -> dict:
    """原子领取一条告警；网络发送必须在事务提交后执行。"""
    now_dt = now or datetime.now()
    now_iso = _now_iso(now_dt)
    try:
        with closing(get_conn()) as conn:
            _ensure_alert_state_schema(conn)
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT * FROM intraday_alert_state "
                "WHERE trade_date=? AND alert_key=?",
                (trade_date, alert_key),
            ).fetchone()
            if row is None:
                if not _webhook_configured():
                    conn.execute(
                        "INSERT INTO intraday_alert_state "
                        "(trade_date, alert_key, level, status, event_key, message, "
                        "attempts, next_retry_at, last_error, updated_at) "
                        "VALUES (?, ?, ?, 'disabled', ?, ?, 0, NULL, ?, ?)",
                        (trade_date, alert_key, level, event_key, message,
                         "webhook_not_configured", now_iso),
                    )
                    conn.commit()
                    _log_push_disabled()
                    return _claim_result("disabled", level, 0, message)
                lease_until = _now_iso(
                    now_dt + timedelta(seconds=_ALERT_CLAIM_LEASE_SECONDS))
                conn.execute(
                    "INSERT INTO intraday_alert_state "
                    "(trade_date, alert_key, level, status, event_key, message, "
                    "attempts, next_retry_at, last_error, updated_at) "
                    "VALUES (?, ?, ?, 'sending', ?, ?, 1, ?, '', ?)",
                    (trade_date, alert_key, level, event_key, message,
                     lease_until, now_iso),
                )
                conn.commit()
                return _claim_result("send", level, 1, message)

            current_level = str(row["level"] or "")
            upgraded = _LEVEL_RANK.get(level, 0) > _LEVEL_RANK.get(current_level, 0)
            same_or_higher = _LEVEL_RANK.get(level, 0) >= _LEVEL_RANK.get(current_level, 0)
            status = str(row["status"] or "")
            effective_message = (
                message if (upgraded or (status != "sent" and same_or_higher))
                else str(row["message"] or "")
            )
            if upgraded:
                conn.execute(
                    "UPDATE intraday_alert_state SET level=?, event_key=?, message=?, "
                    "updated_at=? WHERE trade_date=? AND alert_key=?",
                    (level, event_key, effective_message, now_iso,
                     trade_date, alert_key),
                )
            elif status in ("pending", "sending") and same_or_higher:
                conn.execute(
                    "UPDATE intraday_alert_state SET event_key=?, message=?, "
                    "updated_at=? WHERE trade_date=? AND alert_key=?",
                    (event_key, effective_message, now_iso, trade_date, alert_key),
                )

            if status == "sent":
                conn.commit()
                return _claim_result(
                    "upgraded" if upgraded else "sent",
                    level if upgraded else current_level,
                    int(row["attempts"] or 0),
                    effective_message,
                )
            if status in ("disabled", "exhausted", "audit_only", "inactive"):
                conn.commit()
                return _claim_result(status, level if upgraded else current_level, 0)
            if status not in ("pending", "sending"):
                conn.commit()
                return _claim_result("noop", current_level, int(row["attempts"] or 0))
            if not _webhook_configured():
                conn.execute(
                    "UPDATE intraday_alert_state SET status='disabled', "
                    "next_retry_at=NULL, last_error=?, updated_at=? "
                    "WHERE trade_date=? AND alert_key=?",
                    ("webhook_not_configured", now_iso, trade_date, alert_key),
                )
                conn.commit()
                _log_push_disabled()
                return _claim_result("disabled", level, int(row["attempts"] or 0))
            if not _is_due(row["next_retry_at"], now_iso):
                conn.commit()
                return _claim_result("wait", current_level, int(row["attempts"] or 0))

            attempts = int(row["attempts"] or 0)
            if attempts >= INTRADAY_ALERT_MAX_ATTEMPTS:
                conn.execute(
                    "UPDATE intraday_alert_state SET status='exhausted', "
                    "next_retry_at=NULL, updated_at=? "
                    "WHERE trade_date=? AND alert_key=?",
                    (now_iso, trade_date, alert_key),
                )
                conn.commit()
                return _claim_result("exhausted", level, attempts)
            lease_until = _now_iso(
                now_dt + timedelta(seconds=_ALERT_CLAIM_LEASE_SECONDS))
            send_level = level if upgraded else current_level
            attempts += 1
            conn.execute(
                "UPDATE intraday_alert_state SET status='sending', attempts=?, "
                "next_retry_at=?, updated_at=? "
                "WHERE trade_date=? AND alert_key=?",
                (attempts, lease_until, now_iso, trade_date, alert_key),
            )
            conn.commit()
            return _claim_result("send", send_level, attempts, effective_message)
    except Exception:
        logger.warning("intraday_alert_state_claim_failed alert_key=%s",
                       alert_key, exc_info=True)
        return _claim_result("error", level)


def _claim_fund_outflow_alert(
    trade_date: str,
    tier: dict,
    event_key: str,
    message: str,
    now: datetime | None = None,
    episode: int = 1,
) -> dict:
    """原子占位高档并 supersede 未送达低档，再走通用领取/重试状态机。"""
    keys = [
        _fund_outflow_alert_key(str(item["alert_key"]), episode)
        for item in FUND_OUTFLOW_TIERS
    ]
    base_alert_key = str(tier["alert_key"])
    alert_key = _fund_outflow_alert_key(base_alert_key, episode)
    level = str(tier["level"])
    tier_index = keys.index(alert_key)
    higher_keys = keys[tier_index + 1:]
    lower_keys = keys[:tier_index]
    now_iso = _now_iso(now or datetime.now())
    try:
        with closing(get_conn()) as conn:
            _ensure_alert_state_schema(conn)
            conn.execute("BEGIN IMMEDIATE")
            if higher_keys:
                placeholders = ",".join("?" for _key in higher_keys)
                higher = conn.execute(
                    f"SELECT 1 FROM intraday_alert_state "
                    f"WHERE trade_date=? AND alert_key IN ({placeholders}) LIMIT 1",
                    (trade_date, *higher_keys),
                ).fetchone()
            else:
                higher = None
            if higher is None and lower_keys:
                placeholders = ",".join("?" for _key in lower_keys)
                conn.execute(
                    f"UPDATE intraday_alert_state SET status='superseded', "
                    f"next_retry_at=NULL, last_error=?, updated_at=? "
                    f"WHERE trade_date=? AND alert_key IN ({placeholders}) "
                    f"AND status IN ('pending', 'sending')",
                    (f"superseded_by={alert_key}", now_iso,
                     trade_date, *lower_keys),
                )
            if higher is not None:
                conn.commit()
                return _claim_result("noop", level)
            conn.execute(
                "INSERT INTO intraday_alert_state "
                "(trade_date, alert_key, level, status, event_key, message, "
                "attempts, next_retry_at, last_error, updated_at) "
                "VALUES (?, ?, ?, 'pending', ?, ?, 0, NULL, '', ?) "
                "ON CONFLICT(trade_date, alert_key) DO NOTHING",
                (trade_date, alert_key, level, event_key, message, now_iso),
            )
            conn.commit()
    except Exception:
        logger.warning("intraday_fund_outflow_reserve_failed alert_key=%s",
                       alert_key, exc_info=True)
        return _claim_result("error", level)
    return _claim_alert(
        trade_date, alert_key, level, event_key, message, now=now,
    )


def _claim_due_alert(
    trade_date: str,
    alert_key: str,
    now: datetime | None = None,
) -> dict:
    """到期重试专用原子领取；重新读取最新文案，避免覆盖并发升级。"""
    now_dt = now or datetime.now()
    now_iso = _now_iso(now_dt)
    try:
        with closing(get_conn()) as conn:
            _ensure_alert_state_schema(conn)
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT * FROM intraday_alert_state "
                "WHERE trade_date=? AND alert_key=?",
                (trade_date, alert_key),
            ).fetchone()
            if row is None or str(row["status"] or "") not in ("pending", "sending"):
                conn.commit()
                return _claim_result("noop", "")
            level = str(row["level"] or "")
            message = str(row["message"] or "")
            if not _webhook_configured():
                conn.execute(
                    "UPDATE intraday_alert_state SET status='disabled', "
                    "next_retry_at=NULL, last_error=?, updated_at=? "
                    "WHERE trade_date=? AND alert_key=?",
                    ("webhook_not_configured", now_iso, trade_date, alert_key),
                )
                conn.commit()
                _log_push_disabled()
                return _claim_result("disabled", level, int(row["attempts"] or 0))
            if not _is_due(row["next_retry_at"], now_iso):
                conn.commit()
                return _claim_result("wait", level, int(row["attempts"] or 0))
            attempts = int(row["attempts"] or 0)
            if attempts >= INTRADAY_ALERT_MAX_ATTEMPTS:
                conn.execute(
                    "UPDATE intraday_alert_state SET status='exhausted', "
                    "next_retry_at=NULL, updated_at=? "
                    "WHERE trade_date=? AND alert_key=?",
                    (now_iso, trade_date, alert_key),
                )
                conn.commit()
                return _claim_result("exhausted", level, attempts)
            attempts += 1
            lease_until = _now_iso(
                now_dt + timedelta(seconds=_ALERT_CLAIM_LEASE_SECONDS))
            conn.execute(
                "UPDATE intraday_alert_state SET status='sending', attempts=?, "
                "next_retry_at=?, updated_at=? "
                "WHERE trade_date=? AND alert_key=?",
                (attempts, lease_until, now_iso, trade_date, alert_key),
            )
            conn.commit()
            return _claim_result("send", level, attempts, message)
    except Exception:
        logger.warning("intraday_alert_retry_claim_failed alert_key=%s",
                       alert_key, exc_info=True)
        return _claim_result("error", "")


def _record_delivery_result(
    trade_date: str,
    alert_key: str,
    ok: bool,
    error: str = "",
    now: datetime | None = None,
) -> None:
    now_dt = now or datetime.now()
    now_iso = _now_iso(now_dt)
    try:
        with closing(get_conn()) as conn:
            _ensure_alert_state_schema(conn)
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT status, attempts FROM intraday_alert_state "
                "WHERE trade_date=? AND alert_key=?",
                (trade_date, alert_key),
            ).fetchone()
            if row is None or str(row["status"]) != "sending":
                conn.commit()
                return
            if ok:
                conn.execute(
                    "UPDATE intraday_alert_state SET status='sent', sent_at=?, "
                    "next_retry_at=NULL, last_error='', updated_at=? "
                    "WHERE trade_date=? AND alert_key=?",
                    (now_iso, now_iso, trade_date, alert_key),
                )
                conn.commit()
                logger.info("intraday_alert_pushed alert_key=%s", alert_key)
                return

            attempts = int(row["attempts"] or 0)
            if error == "webhook_not_configured":
                conn.execute(
                    "UPDATE intraday_alert_state SET status='disabled', "
                    "next_retry_at=NULL, last_error=?, updated_at=? "
                    "WHERE trade_date=? AND alert_key=?",
                    (error, now_iso, trade_date, alert_key),
                )
                conn.commit()
                _log_push_disabled()
                return

            if attempts >= INTRADAY_ALERT_MAX_ATTEMPTS:
                conn.execute(
                    "UPDATE intraday_alert_state SET status='exhausted', "
                    "next_retry_at=NULL, last_error=?, updated_at=? "
                    "WHERE trade_date=? AND alert_key=?",
                    (error[:300], now_iso, trade_date, alert_key),
                )
                logger.warning(
                    "intraday_alert_exhausted alert_key=%s attempts=%s",
                    alert_key, attempts,
                )
            else:
                retry_at = _now_iso(
                    now_dt + timedelta(seconds=_retry_delay_seconds(attempts)))
                conn.execute(
                    "UPDATE intraday_alert_state SET status='pending', "
                    "next_retry_at=?, last_error=?, updated_at=? "
                    "WHERE trade_date=? AND alert_key=?",
                    (retry_at, error[:300], now_iso, trade_date, alert_key),
                )
                logger.warning(
                    "intraday_alert_retry_scheduled alert_key=%s attempts=%s",
                    alert_key, attempts,
                )
            conn.commit()
    except Exception:
        logger.warning("intraday_alert_state_result_failed alert_key=%s",
                       alert_key, exc_info=True)


def _deliver_claim(
    trade_date: str,
    alert_key: str,
    message: str,
    now: datetime | None = None,
) -> bool:
    try:
        ok, error = _push_feishu_result(message)
    except Exception as exc:
        ok, error = False, type(exc).__name__
    _record_delivery_result(trade_date, alert_key, ok, error, now=now)
    return ok


def _handle_claim(trade_date: str, alert_key: str, claim: dict) -> str:
    action = str(claim.get("action") or "")
    if action == "send":
        _deliver_claim(trade_date, alert_key, str(claim.get("message") or ""))
    elif action == "upgraded":
        logger.info(
            "intraday_alert_upgraded_without_push alert_key=%s level=%s",
            alert_key, claim.get("level"),
        )
    elif action in ("disabled", "exhausted", "error"):
        logger.info(
            "intraday_alert_not_pushed alert_key=%s state=%s",
            alert_key, action,
        )
    return action


def retry_pending(trade_date: str, now: datetime | None = None) -> int:
    """重试当日到期失败事件；无到期记录时不发网络请求。"""
    attempted = 0
    try:
        with closing(get_conn()) as conn:
            _ensure_alert_state_schema(conn)
            rows = conn.execute(
                "SELECT alert_key, level, event_key, message, status, next_retry_at "
                "FROM intraday_alert_state "
                "WHERE trade_date=? AND status IN ('pending', 'sending') "
                "ORDER BY updated_at",
                (trade_date,),
            ).fetchall()
        now_iso = _now_iso(now)
        for row in rows:
            if not _is_due(row["next_retry_at"], now_iso):
                continue
            claim = _claim_due_alert(
                trade_date, str(row["alert_key"]), now=now,
            )
            if claim["action"] == "send":
                attempted += 1
                _deliver_claim(
                    trade_date,
                    str(row["alert_key"]),
                    str(claim.get("message") or ""),
                    now=now,
                )
    except Exception:
        logger.warning("intraday_alert_retry_scan_failed trade_date=%s",
                       trade_date, exc_info=True)
    return attempted


def _claim_audit_only(trade_date: str, alert_key: str) -> str:
    """盘后对账每日只执行一次；区分已占位与临时 DB 故障供调度器重试。"""
    try:
        with closing(get_conn()) as conn:
            _ensure_alert_state_schema(conn)
            conn.execute("BEGIN IMMEDIATE")
            cursor = conn.execute(
                "INSERT INTO intraday_alert_state "
                "(trade_date, alert_key, level, status, event_key, message, "
                "attempts, next_retry_at, last_error, updated_at) "
                "VALUES (?, ?, '', 'audit_only', '', '', 0, NULL, '', ?) "
                "ON CONFLICT(trade_date, alert_key) DO NOTHING",
                (trade_date, alert_key, _now_iso()),
            )
            inserted = cursor.rowcount == 1
            conn.commit()
            return "claimed" if inserted else "exists"
    except Exception:
        logger.warning("intraday_alert_audit_claim_failed alert_key=%s",
                       alert_key, exc_info=True)
        return "error"


def _record_tier_missing(trade_date: str, bucket: str) -> dict | None:
    """推进 THS tier 连续缺失进度；同档重试不重复计数。"""
    now_iso = _now_iso()
    try:
        with closing(get_conn()) as conn:
            _ensure_alert_state_schema(conn)
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT status, event_key, message, attempts "
                "FROM intraday_alert_state WHERE trade_date=? AND alert_key=?",
                (trade_date, _TIER_PROGRESS_KEY),
            ).fetchone()
            if row is None:
                count = 1
                episode = bucket
                conn.execute(
                    "INSERT INTO intraday_alert_state "
                    "(trade_date, alert_key, level, status, event_key, message, "
                    "attempts, next_retry_at, last_error, updated_at) "
                    "VALUES (?, ?, 'active', 'active', ?, ?, 1, NULL, '', ?)",
                    (trade_date, _TIER_PROGRESS_KEY, bucket, episode, now_iso),
                )
            elif str(row["status"] or "") != "active" or int(row["attempts"] or 0) <= 0:
                count = 1
                episode = bucket
                conn.execute(
                    "UPDATE intraday_alert_state SET level='active', status='active', "
                    "event_key=?, message=?, attempts=1, next_retry_at=NULL, "
                    "last_error='', updated_at=? "
                    "WHERE trade_date=? AND alert_key=?",
                    (bucket, episode, now_iso, trade_date, _TIER_PROGRESS_KEY),
                )
            else:
                count = int(row["attempts"] or 0)
                episode = str(row["message"] or bucket)
                if str(row["event_key"] or "") != bucket:
                    count += 1
                    conn.execute(
                        "UPDATE intraday_alert_state SET event_key=?, attempts=?, "
                        "updated_at=? WHERE trade_date=? AND alert_key=?",
                        (bucket, count, now_iso, trade_date, _TIER_PROGRESS_KEY),
                    )
            conn.commit()
            return {"count": count, "episode": episode, "bucket": bucket}
    except Exception:
        logger.warning("intraday_alert_tier_progress_failed bucket=%s",
                       bucket, exc_info=True)
        return None


# ---------------------------------------------------------------- 飞书推送（fail-closed）

def _push_feishu_result(text: str) -> tuple[bool, str]:
    """返回 (是否送达, 脱敏错误码)；绝不记录 webhook URL。"""
    url = os.getenv(_WEBHOOK_ENV, "").strip()
    if not url:
        _log_push_disabled()
        return False, "webhook_not_configured"
    try:
        body = json.dumps({
            "msg_type": "text",
            "content": {"text": text},
        }).encode()
        request = Request(
            url,
            data=body,
            headers={"Content-Type": "application/json"},
        )
        with urlopen(request, timeout=5) as response:
            status = int(response.status)
            response_body = json.loads(response.read().decode("utf-8", "replace"))
        if status != 200:
            error = f"http_status={status}"
            logger.warning("feishu_push_failed %s", error)
            return False, error
        code_value = response_body.get("code")
        if code_value is None:
            code_value = response_body.get("StatusCode")
        if code_value is None:
            logger.warning("feishu_push_rejected missing_code")
            return False, "feishu_missing_code"
        code = int(code_value)
        if code != 0:
            error = f"feishu_code={code}"
            logger.warning("feishu_push_rejected %s", error)
            return False, error
        return True, ""
    except Exception as exc:
        error = f"network_error={type(exc).__name__}"
        logger.warning("feishu_push_failed %s", error)
        return False, error


def push_feishu(text: str) -> bool:
    """FEISHU_WEBHOOK_URL 配置则推，否则 fail-closed 返回 False。"""
    return _push_feishu_result(text)[0]


def _format_alert(tag: str, lines: list[str]) -> str:
    return "【盘中紧急-" + tag + "】\n" + "\n".join(lines)


def _push_alert(tag: str, lines: list[str]) -> None:
    """兼容旧调用的无异常推送封装；生产事件走持久化状态机。"""
    try:
        ok, _ = _push_feishu_result(_format_alert(tag, lines))
        if not ok:
            logger.info("intraday_alert_log_only tag=%s", tag)
    except Exception:
        logger.warning("intraday_alert_push_error tag=%s", tag, exc_info=True)


# ---------------------------------------------------------------- 挂接入口（采集链调用）

def _tier_series_from_db(
    td_iso: str,
    cutoff_hhmm: str | None = None,
) -> list[tuple[str, float]]:
    """当日分层曲线主力净额序列（market_sector_snapshots payload，剔竞价档）。

    cutoff_hhmm 用于盘中 as-of 截断：只读取 snapshot_key <= 当日 cutoff 的档，
    禁止用后续档回看当前时刻。
    """
    query = (
        "SELECT snapshot_key, payload FROM market_sector_snapshots "
        "WHERE trade_date=? AND source='eastmoney_sector_fund_flow' "
        "AND snapshot_key NOT LIKE '%09:2%'"
    )
    params: list[str] = [td_iso]
    if cutoff_hhmm:
        cutoff_key = str(cutoff_hhmm)
        if len(cutoff_key) > 5:
            cutoff_key = cutoff_key[-5:]
        query += " AND snapshot_key <= ?"
        params.append(f"{td_iso} {cutoff_key}")
    query += " ORDER BY snapshot_key"
    with closing(get_conn()) as conn:
        rows = conn.execute(query, tuple(params)).fetchall()
    series = []
    for key, payload in rows:
        try:
            block = json.loads(payload)
            value = main_force_net_from_payload(block)
        except (json.JSONDecodeError, AttributeError, TypeError, ValueError):
            continue
        if value is not None:
            series.append((key.split()[-1], float(value)))
    return series


def on_tier_captured(td_iso: str, bucket: str) -> None:
    """P0-1：按当日累计主力净额四档检测，状态由 SQLite 跨重启去重。"""
    try:
        series = _tier_series_from_db(td_iso)
    except Exception:
        logger.warning("intraday_alert_tier_series_failed bucket=%s",
                       bucket, exc_info=True)
        return
    if not series:
        return
    cur_b, cur = series[-1]
    if cur_b != bucket:
        return
    episode_state = derive_fund_outflow_episode(series)
    episode = int(episode_state["episode"])
    hit = detect_fund_outflow_ladder(cur)
    if not hit:
        return

    lines = [
        f"{hit['title']}：{hit['action']}",
        f"{cur_b} 当日累计主力净额 {cur:+.1f} 亿"
        f"（触发阈值 {hit['threshold_yi']:.0f} 亿）",
    ]
    if len(series) >= 2:
        prev_b, prev = series[-2]
        if is_consecutive_tier_bucket(prev_b, cur_b):
            delta = cur - prev
            if delta <= -200:
                speed = "剧烈撤逃"
            elif delta <= -100:
                speed = "急撤"
            else:
                speed = ""
            if speed:
                lines.append(
                    f"{cur_b} 10分钟净流出 {abs(delta):.1f} 亿（{speed}）"
                )
    if episode >= 2:
        peak = float(episode_state["peak"])
        peak_b = str(episode_state["peak_bucket"])
        lines.insert(0, f"二次触发 / 第 {episode} 轮")
        lines.append(
            f"{peak_b} 峰值 {peak:+.1f}亿 → {cur_b} {cur:+.1f}亿，"
            f"回落 {peak - cur:.1f}亿"
        )
    lines.append("口径: 主力=超大单+大单 / THS 标记档")
    message = _format_alert("主力累计流出", lines)
    claim = _claim_fund_outflow_alert(
        td_iso, hit, cur_b, message, episode=episode,
    )
    _handle_claim(
        td_iso, _fund_outflow_alert_key(str(hit["alert_key"]), episode), claim,
    )


def on_tier_healthy(td_iso: str, bucket: str) -> None:
    """有效 THS tier 档恢复时清零连续缺失进度。"""
    now_iso = _now_iso()
    try:
        with closing(get_conn()) as conn:
            _ensure_alert_state_schema(conn)
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "UPDATE intraday_alert_state SET level='', status='inactive', "
                "event_key='', message='', attempts=0, next_retry_at=NULL, "
                "last_error='', updated_at=? "
                "WHERE trade_date=? AND alert_key=? AND status='active'",
                (now_iso, td_iso, _TIER_PROGRESS_KEY),
            )
            conn.commit()
    except Exception:
        logger.warning("intraday_alert_tier_reset_failed bucket=%s",
                       bucket, exc_info=True)


def on_tier_missing(td_iso: str, bucket: str) -> None:
    """#7：连续两个不同 tier 档缺失才推送一次；恢复后重新武装。"""
    bucket_time = str(bucket).split()[-1]
    progress = _record_tier_missing(td_iso, bucket_time)
    if not progress or progress["count"] < TIER_OUTAGE_BUCKETS:
        return
    message = _format_alert("分层曲线断供", [
        f"已连续 {progress['count']} 个档位分层曲线采空"
        "（同花顺主源断连，游客会话失效已知模式）",
        "盯盘失明风险：补采窗拒收中，恢复前分层曲线将出现缺口",
        f"日期 {td_iso} 最近断档 {bucket_time}",
    ])
    event_key = f"tier_outage:{td_iso} {progress['episode']}"
    claim = _claim_alert(td_iso, event_key, "hit", bucket_time, message)
    _handle_claim(td_iso, event_key, claim)


def on_limit_pool_bucket(td_iso: str, bucket: str) -> None:
    """P0-2/P0-3：仅当前桶 up 主档已落库时检测。"""
    if not bucket or bucket == getattr(on_limit_pool_bucket, "_last", None):
        return
    bucket_key = bucket if " " in bucket else f"{td_iso} {bucket}"
    try:
        with closing(get_conn()) as conn:
            current_up = conn.execute(
                "SELECT 1 FROM market_limit_snapshots "
                "WHERE trade_date=? AND bucket_ts=? AND direction='up' LIMIT 1",
                (td_iso, bucket_key),
            ).fetchone()
            if current_up is None:
                return
            rows = conn.execute(
                "SELECT bucket_ts, streaks FROM market_limit_snapshots "
                "WHERE trade_date=? AND direction='up' AND bucket_ts<=? "
                "ORDER BY bucket_ts",
                (td_iso, bucket_key),
            ).fetchall()
    except Exception:
        logger.warning("intraday_alert_limit_pool_read_failed bucket=%s",
                       bucket, exc_info=True)
        return

    streak_seqs = []
    for _, streaks in rows:
        try:
            streak_seqs.append(json.loads(streaks))
        except (json.JSONDecodeError, TypeError):
            continue
    if not streak_seqs:
        on_limit_pool_bucket._last = bucket  # type: ignore[attr-defined]
        return

    counts = [len(streaks) for streaks in streak_seqs]
    actions: list[str] = []
    crash = detect_limit_crash(counts)
    if crash:
        message = _format_alert("炸板潮", [
            f"涨停家数 {crash['peak']}→{crash['now']}"
            f"（骤降 {crash['drop_pct']}%）",
            f"封板生态恶化（峰值≥{LIMIT_CRASH_PEAK_MIN}家口径） | 档 {bucket}",
        ])
        actions.append(_handle_claim(
            td_iso,
            "limit_crash",
            _claim_alert(td_iso, "limit_crash", "hit", bucket, message),
        ))
    top_break = detect_top_break(streak_seqs)
    if top_break:
        message = _format_alert("高度板炸板", [
            f"空间龙头开板：最高 {top_break['prev_top']} 板→"
            f"{top_break['cur_top']} 板（{bucket} 档确认）",
            "梯队 streak 口径，回封则后续档高度恢复不算误报",
        ])
        actions.append(_handle_claim(
            td_iso,
            "top_break",
            _claim_alert(td_iso, "top_break", "hit", bucket, message),
        ))
    if "error" not in actions:
        on_limit_pool_bucket._last = bucket  # type: ignore[attr-defined]


def on_source_outage(td_iso: str, bucket: str, evidence: dict) -> None:
    """P0-4：三族同刻全断，独立 source_outage 条目跨重启去重。"""
    message = _format_alert("三族全断", [
        f"{bucket} 东财、同花顺、腾讯三族同刻不可用，盘中盯盘失明",
        f"东财: {evidence.get('eastmoney', 'unavailable')}",
        f"同花顺: {evidence.get('ths', 'unavailable')}",
        f"腾讯: {evidence.get('tencent', 'unavailable')}",
    ])
    claim = _claim_alert(
        td_iso, "source_outage", "critical", bucket, message,
    )
    _handle_claim(td_iso, "source_outage", claim)


# ---------------------------------------------------------------- 盘后单源对账
# 只校方向/量级，绝不阻断采集；异常只写 post_close_tier_audit_failed。
_TIER_AUDIT_MAX_DEV = 0.30
_TIER_AUDIT_DEAD_ZONE_YI = 5.0


def _audit_tier_keys() -> tuple:
    return ("super_large_net_yi", "large_net_yi", "mid_net_yi", "small_net_yi")


def post_close_tier_audit(td_iso: str) -> bool:
    """T 日 16:05 校验 T-1 日；返回 False 仅表示占位 DB 故障可重试。"""
    claim = _claim_audit_only(td_iso, "post_close_tier_audit")
    if claim == "error":
        return False
    if claim == "exists":
        return True
    try:
        with closing(get_conn()) as conn:
            row = conn.execute(
                "SELECT trade_date, payload FROM market_sector_snapshots "
                "WHERE trade_date < ? AND source='eastmoney_sector_fund_flow' "
                "AND snapshot_key NOT LIKE '%09:2%' "
                "ORDER BY trade_date DESC, snapshot_key DESC LIMIT 1",
                (td_iso,),
            ).fetchone()
    except Exception:
        logger.warning(
            "post_close_tier_audit_failed phase=read", exc_info=True,
        )
        return True
    if not row:
        return True
    prev_date, payload = row
    try:
        data = json.loads(payload)
    except (json.JSONDecodeError, TypeError):
        logger.warning(
            "post_close_tier_audit_failed phase=parse prev=%s", prev_date,
        )
        return True
    market = (data.get("stock_level") or {}).get("market") or {}
    tier_values = None
    if str(market.get("tier_method") or "") == "ths_market_v1":
        tier_values = {key: market.get(key) for key in _audit_tier_keys()}
    else:
        fallback = data.get("stock_level_fallback_ths") or {}
        if str(fallback.get("method") or "") == "ths_market_v1":
            tier_values = {key: fallback.get(key) for key in _audit_tier_keys()}
    if not tier_values or tier_values.get("super_large_net_yi") is None:
        logger.info("post_close_tier_audit_skipped 无THS值 prev=%s", prev_date)
        return True
    try:
        import tushare_client as tushare
        frame = tushare.pro.moneyflow(trade_date=str(prev_date).replace("-", ""))
        if frame is None or frame.empty:
            raise RuntimeError("moneyflow 空")
    except Exception:
        logger.warning(
            "post_close_tier_audit_tushare_failed prev=%s",
            prev_date,
            exc_info=True,
        )
        return True
    try:
        tushare_elg = float(
            (
                frame["buy_elg_amount"].fillna(0)
                - frame["sell_elg_amount"].fillna(0)
            ).sum()
        ) / 1e4
        ths_elg = float(tier_values["super_large_net_yi"])
    except Exception:
        logger.warning(
            "post_close_tier_audit_failed phase=compute prev=%s",
            prev_date,
            exc_info=True,
        )
        return True
    if (abs(tushare_elg) < _TIER_AUDIT_DEAD_ZONE_YI
            and abs(ths_elg) < _TIER_AUDIT_DEAD_ZONE_YI):
        logger.info(
            "post_close_tier_audit_deadzone prev=%s ths=%.1f tushare=%.1f",
            prev_date, ths_elg, tushare_elg,
        )
        return True
    same_sign = (tushare_elg >= 0) == (ths_elg >= 0)
    deviation = abs(ths_elg - tushare_elg) / max(abs(tushare_elg), 1.0)
    if same_sign and deviation < _TIER_AUDIT_MAX_DEV:
        logger.info(
            "post_close_tier_audit_passed prev=%s ths=%.1f tushare=%.1f dev=%.0f%%",
            prev_date, ths_elg, tushare_elg, deviation * 100,
        )
        return True
    logger.warning(
        "post_close_tier_audit_failed prev=%s ths=%.1f tushare=%.1f "
        "dev=%.0f%% same_sign=%s",
        prev_date, ths_elg, tushare_elg, deviation * 100, same_sign,
    )
    return True
