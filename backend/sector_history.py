"""Durable closing snapshots for the sector-mainline radar."""
from __future__ import annotations

import asyncio
import json
import logging
import time
from contextlib import closing
from datetime import datetime
from zoneinfo import ZoneInfo

from db import get_conn
import scheduler_health  # P0-4：调度链健康账本（静默失败可观测）
from linkage_signals import capture_linkage_signals, settle_linkage_signals
from pyutil import scheduler_may_run


logger = logging.getLogger("sector_history")
_READY_QUALITY = {"unavailable": 0, "partial": 1, "ready": 2}


def _snapshot_coverage(snapshot: dict) -> float:
    value = snapshot.get("coverage")
    try:
        if value is not None:
            return max(0.0, min(100.0, float(value)))
    except (TypeError, ValueError):
        pass
    items = snapshot.get("items") or []
    if not items:
        return 0.0
    complete = sum(1 for item in items if item.get("state") != "insufficient")
    return round(complete / len(items) * 100, 1)


def _snapshot_quality_key(snapshot: dict, fallback_generated_at: str = "") -> tuple[int, str, float]:
    """Order historical candidates by status, then recency, then completeness.

    时间优先（2026-11-04）：同状态下越晚越接近收盘，15:00 档不得被更早但覆盖率
    略高的盘中桶压掉（曾致 16/37 日收盘档停在 14:3x-14:5x）。
    """
    status = str(snapshot.get("status") or "unavailable")
    return (
        _READY_QUALITY.get(status, 0),
        str(snapshot.get("generated_at") or fallback_generated_at or ""),
        _snapshot_coverage(snapshot),
    )


def persist_sector_close_snapshot(snapshot: dict) -> bool:
    """Upsert a close snapshot: higher status wins, same status the later one wins."""
    trade_date = str(snapshot.get("trade_date") or "")
    items = snapshot.get("items") or []
    status = str(snapshot.get("status") or "unavailable")
    if not trade_date or not items or status not in ("ready", "partial"):
        return False
    coverage = _snapshot_coverage(snapshot)
    quality = _READY_QUALITY.get(status, 0) * 1000 + coverage
    with closing(get_conn()) as conn:
        conn.execute(
            """INSERT INTO sector_radar_history
            (trade_date, snapshot_key, schema_version, status, coverage, quality,
             generated_at, payload, captured_at)
            VALUES (?, 'close', ?, ?, ?, ?, ?, ?, datetime('now','localtime'))
            ON CONFLICT(trade_date, snapshot_key) DO UPDATE SET
              schema_version=excluded.schema_version,
              status=excluded.status,
              coverage=excluded.coverage,
              quality=excluded.quality,
              generated_at=excluded.generated_at,
              payload=excluded.payload,
              captured_at=datetime('now','localtime')
            WHERE CAST(excluded.quality / 1000 AS INTEGER)
                    > CAST(sector_radar_history.quality / 1000 AS INTEGER)
               OR (CAST(excluded.quality / 1000 AS INTEGER)
                    = CAST(sector_radar_history.quality / 1000 AS INTEGER)
               AND excluded.generated_at > sector_radar_history.generated_at)""",
            (
                trade_date,
                int(snapshot.get("schema_version") or 0),
                status,
                coverage,
                quality,
                str(snapshot.get("generated_at") or ""),
                json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")),
            ),
        )
        changed = conn.total_changes > 0
        conn.commit()
    if changed:
        try:
            import linkage_fund_radar

            linkage_fund_radar.invalidate_cache(trade_date)
        except Exception:
            logger.debug("linkage_fund_radar_invalidate_skipped", exc_info=True)
    return changed


def has_sector_close_snapshot(trade_date: str) -> bool:
    if not trade_date:
        return False
    with closing(get_conn()) as conn:
        row = conn.execute(
            "SELECT 1 FROM sector_radar_history WHERE trade_date=? AND snapshot_key='close'",
            (trade_date,),
        ).fetchone()
    return row is not None


def _repair_close_payload(payload: dict) -> dict:
    """Repair an all-insufficient legacy close row without rewriting storage."""
    items = payload.get("items") or []
    if not items or not all(
        item.get("state") == "insufficient"
        for item in items
        if isinstance(item, dict)
    ):
        return payload
    try:
        import market_sources

        return market_sources._repair_persisted_snapshot_quotes(payload, None)
    except Exception:
        logger.warning("sector_close_quote_repair_failed", exc_info=True)
        return payload


def has_ready_sector_close_snapshot(trade_date: str, min_coverage: float = 80.0) -> bool:
    if not trade_date:
        return False
    with closing(get_conn()) as conn:
        row = conn.execute(
            """SELECT payload FROM sector_radar_history
               WHERE trade_date=? AND snapshot_key='close'""",
            (trade_date,),
        ).fetchone()
    if not row:
        return False
    try:
        payload = json.loads(row["payload"])
    except (TypeError, json.JSONDecodeError):
        return False
    payload = _repair_close_payload(payload)
    return bool(
        payload.get("status") == "ready"
        and _snapshot_coverage(payload) >= min_coverage
    )


def list_sector_close_snapshots(start: str = "", end: str = "") -> list[dict]:
    clauses = ["snapshot_key='close'"]
    params: list[str] = []
    if start:
        clauses.append("trade_date>=?")
        params.append(start)
    if end:
        clauses.append("trade_date<=?")
        params.append(end)
    with closing(get_conn()) as conn:
        rows = conn.execute(
            f"SELECT * FROM sector_radar_history WHERE {' AND '.join(clauses)} ORDER BY trade_date",
            params,
        ).fetchall()
    result = []
    for row in rows:
        try:
            payload = json.loads(row["payload"])
        except (TypeError, json.JSONDecodeError):
            continue
        payload = _repair_close_payload(payload)
        result.append(payload)
    return result


def get_close_snapshot(trade_date: str) -> dict | None:
    """精确取 T 日（YYYY-MM-DD）close 档；没有返回 None，绝不邻近日顶包。"""
    for payload in list_sector_close_snapshots(start=trade_date, end=trade_date):
        if payload.get("trade_date") == trade_date:
            return payload
    return None


def migrate_intraday_close_snapshots(now: datetime | None = None) -> int:
    """Seed missing close rows from the best historical 14:30/15:00 intraday rows.

    只补缺档、不改写已有收盘档；当日未过收盘采集窗口（15:05）不补，
    避免盘中重启抢写当日收盘档、挤掉 15:05 正式采集。
    """
    now = now or datetime.now(ZoneInfo("Asia/Shanghai"))
    today = now.date().isoformat()
    session_open = not _scheduler_may_capture(now)
    with closing(get_conn()) as conn:
        table = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='market_sector_snapshots'"
        ).fetchone()
        if not table:
            return 0
        rows = conn.execute(
            """SELECT trade_date, snapshot_key, payload
               FROM market_sector_snapshots
               WHERE source='eastmoney_sector_fund_flow'
                 AND substr(snapshot_key, 12, 5) >= '14:30'
               ORDER BY trade_date, snapshot_key"""
        ).fetchall()
    best_by_date: dict[str, tuple[tuple[int, float, str], dict]] = {}
    for row in rows:
        trade_date = str(row["trade_date"] or "")
        if not trade_date or (session_open and trade_date >= today):
            continue
        try:
            payload = json.loads(row["payload"])
        except (TypeError, json.JSONDecodeError):
            continue
        if not isinstance(payload, dict):
            continue
        if not payload.get("trade_date"):
            payload = {**payload, "trade_date": trade_date}
        quality_key = _snapshot_quality_key(payload, str(row["snapshot_key"] or ""))
        current = best_by_date.get(trade_date)
        if current is None or quality_key > current[0]:
            best_by_date[trade_date] = (quality_key, payload)
    migrated = 0
    for trade_date, (_, payload) in best_by_date.items():
        if has_sector_close_snapshot(trade_date):
            continue
        migrated += 1 if persist_sector_close_snapshot(payload) else 0
    return migrated


def capture_sector_close_snapshot(date_iso: str | None = None) -> dict:
    """Build the current radar through the production path and persist its close view."""
    import tushare_client as tc

    overview = tc.get_technology_flow_7d(date_iso)
    snapshot = overview.get("direct_sector_funds") or {}
    persisted = persist_sector_close_snapshot(snapshot)
    captured = 0
    try:
        from radar_ledger import record_sector_mainline_signals

        captured = record_sector_mainline_signals(
            snapshot,
            str(snapshot.get("trade_date") or overview.get("trade_date") or ""),
        )
    except Exception:
        logger.exception("sector_mainline_signal_capture_failed")
    return {
        "trade_date": snapshot.get("trade_date") or overview.get("trade_date") or "",
        "status": snapshot.get("status") or "unavailable",
        "coverage": _snapshot_coverage(snapshot),
        "persisted": persisted,
        "signals_captured": captured,
        "snapshot": snapshot,
    }


def _scheduler_may_capture(now: datetime) -> bool:
    """Avoid treating a still-open session as a closing snapshot."""
    return scheduler_may_run(now, 15 * 60 + 5)


def maintain_linkage_signals(trade_date: str) -> dict:
    """Generate linkage signals only after the day's ready close snapshot exists.

    P1（2026-10-10 审查）：mismatch（图谱缓存陈旧且重取后仍不匹配）时
    ran=False——调度器据此不标记 last_linkage_signal_date，下轮重试，
    当日信号不会被静默吞掉。
    """
    if not trade_date or not has_ready_sector_close_snapshot(trade_date):
        return {"ran": False, "trade_date": trade_date}
    captured = capture_linkage_signals(trade_date)
    if captured.get("reason") == "graph_date_mismatch":
        return {"ran": False, "trade_date": trade_date, **captured}
    settled = settle_linkage_signals()
    return {"ran": True, **captured, "settlement": settled}


def _pool_auto_review_stamp(trade_date: str) -> str:
    """当日复盘池内容签名：行数+最大 updated_at——池加票/重跑刷新都会变。"""
    if not trade_date:
        return ""
    try:
        with closing(get_conn()) as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS n, COALESCE(MAX(updated_at), '') AS stamp "
                "FROM review_pool WHERE review_date=?",
                (trade_date,),
            ).fetchone()
            return f"{int(row['n'])}:{row['stamp']}"
    except Exception:
        return ""


def maintain_pool_auto_review(trade_date: str, state: dict) -> dict:
    """收盘就绪后对当日复盘池跑智能复盘（修活「昨日操作对账」判词链，2026-10 联审）。

    - 只在当日收盘快照就绪后触发（调度方沿用 _scheduler_may_capture 窗口）
    - 去重：state={"date","stamp"}；当日同池签名跑过一次（无论成功失败、
      池空/全空判词）不再跑——auto_review_pool 自带「仅最新已发布交易日」
      判词冻结闸与池空 404
    - 池后来加票（签名变化）允许重跑；auto 流程自身会刷新 updated_at，
      跑完重读签名落 state 防自触发循环
    - 异常只记日志不上抛（不阻塞调度循环）；HTTPException 归类 skipped
    """
    if not trade_date or not has_ready_sector_close_snapshot(trade_date):
        return {"ran": False, "trade_date": trade_date, "reason": "close_snapshot_not_ready"}
    stamp = _pool_auto_review_stamp(trade_date)
    if not stamp:
        return {"ran": False, "trade_date": trade_date, "reason": "pool_stamp_unavailable"}
    if state.get("date") == trade_date and state.get("stamp") == stamp:
        return {"ran": False, "trade_date": trade_date, "reason": "already_ran"}
    ran = False
    skipped: str | None = None
    reviewed: int | None = None
    try:
        import reviews_api
        from schemas import AutoReviewRequest

        result = reviews_api.auto_review_pool(AutoReviewRequest(review_date=trade_date))
        reviewed = len(result) if isinstance(result, list) else None
        ran = True
    except Exception as exc:
        try:
            from fastapi import HTTPException

            if isinstance(exc, HTTPException):
                skipped = f"http_{exc.status_code}"
                logger.info(
                    "pool_auto_review_skipped trade_date=%s status=%s detail=%s",
                    trade_date, exc.status_code, exc.detail,
                )
            else:
                raise
        except Exception:
            logger.exception("pool_auto_review_failed trade_date=%s", trade_date)
    finally:
        # 无论成败记日期（任务书：跑过一次就记，池空也不例外）；跑后重读
        # 签名——auto 流程刷新 updated_at 后的新签名入 state 防自触发，
        # 池此后再加票（签名再变）才会重跑
        state["date"] = trade_date
        state["stamp"] = _pool_auto_review_stamp(trade_date) or stamp
    return {"ran": ran, "trade_date": trade_date, "reviewed": reviewed, "skipped": skipped}


async def run_close_snapshot_scheduler(stop_event: asyncio.Event) -> None:
    """Catch up the latest missing close snapshot while the API stays running."""
    try:
        migrated = await asyncio.to_thread(migrate_intraday_close_snapshots)
        if migrated:
            logger.info("sector_close_snapshot_migrated count=%s", migrated)
    except Exception:
        logger.exception("sector_close_snapshot_migration_failed")
    try:
        await asyncio.wait_for(stop_event.wait(), timeout=15)
        return
    except asyncio.TimeoutError:
        pass
    last_attempt_at: dict[str, float] = {}
    last_evaluated_date = ""
    last_linkage_signal_date = ""
    pool_auto_review_state: dict = {"date": "", "stamp": ""}
    while not stop_event.is_set():
        try:
            now = datetime.now(ZoneInfo("Asia/Shanghai"))
            if _scheduler_may_capture(now):
                import tushare_client as tc

                # Published-bar semantics prevent Monday pre-open from being
                # mistaken for a completed Monday session. Force-refresh this
                # small lookup so the scheduler notices newly published closes.
                compact = tc.resolve_trade_date(None, force=True)
                trade_date = (
                    f"{compact[:4]}-{compact[4:6]}-{compact[6:8]}"
                    if compact and len(compact) == 8 else ""
                )
                last_attempt = last_attempt_at.get(trade_date, 0.0)
                retry_due = time.monotonic() - last_attempt >= 30 * 60
                if trade_date and not has_ready_sector_close_snapshot(trade_date) and retry_due:
                    last_attempt_at[trade_date] = time.monotonic()
                    result = await asyncio.to_thread(capture_sector_close_snapshot, trade_date)
                    logger.info(
                        "sector_close_snapshot trade_date=%s status=%s coverage=%s persisted=%s",
                        result.get("trade_date"), result.get("status"),
                        result.get("coverage"), result.get("persisted"),
                    )
                if trade_date and trade_date != last_evaluated_date:
                    from radar_ledger import (
                        backfill_sector_mainline_signals,
                        evaluate_sector_mainline_signals,
                        refresh_pending_signal_evaluations,
                    )

                    evaluated = await asyncio.to_thread(refresh_pending_signal_evaluations, False)
                    rebuilt = await asyncio.to_thread(backfill_sector_mainline_signals)
                    mainline_evaluated = await asyncio.to_thread(evaluate_sector_mainline_signals)
                    last_evaluated_date = trade_date
                    logger.info(
                        "radar_signal_evaluation trade_date=%s rows=%s mainline_backfilled=%s mainline_evaluated=%s",
                        trade_date, evaluated, rebuilt, mainline_evaluated,
                    )
                if (
                    trade_date
                    and trade_date != last_linkage_signal_date
                    and has_ready_sector_close_snapshot(trade_date)
                ):
                    linkage_result = await asyncio.to_thread(
                        maintain_linkage_signals, trade_date
                    )
                    if linkage_result.get("ran"):
                        last_linkage_signal_date = trade_date
                        logger.info(
                            "linkage_signal_maintenance trade_date=%s captured=%s settled=%s pending=%s",
                            trade_date,
                            linkage_result.get("captured"),
                            (linkage_result.get("settlement") or {}).get("settled"),
                            (linkage_result.get("settlement") or {}).get("pending"),
                        )
                # 收盘就绪后对当日复盘池跑智能复盘（修活昨日操作对账链，
                # 2026-10 联审）：去重与失败语义见 maintain_pool_auto_review
                if trade_date and has_ready_sector_close_snapshot(trade_date):
                    pool_review = await asyncio.to_thread(
                        maintain_pool_auto_review, trade_date, pool_auto_review_state
                    )
                    if pool_review.get("ran") or pool_review.get("skipped"):
                        logger.info(
                            "pool_auto_review trade_date=%s ran=%s reviewed=%s skipped=%s",
                            trade_date, pool_review.get("ran"),
                            pool_review.get("reviewed"), pool_review.get("skipped"),
                        )
            await asyncio.to_thread(scheduler_health.record_success, "close_snapshot")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("sector_close_snapshot_failed")
            await asyncio.to_thread(scheduler_health.record_failure, "close_snapshot", exc)
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=300)
        except asyncio.TimeoutError:
            continue
