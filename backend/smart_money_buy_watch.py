"""聪明钱买进观察提醒（2026-11-23）。

市场腿复用 fund_feedback 的 ``inflow_confirm``；个股腿只扫当前自选快照。
这是观察信号：不接交易闸门、不给买入指令，推送文案固定带失效条件。
"""
from __future__ import annotations

import asyncio
import logging
from contextlib import closing
from datetime import datetime
from zoneinfo import ZoneInfo

import intraday_alerts
from db import get_conn
from fund_feedback import build_fund_feedback
from watchlist_monitor import get_watchlist_snapshot

logger = logging.getLogger(__name__)

CN_TZ = ZoneInfo("Asia/Shanghai")
ALERT_KEY = "smart_money_buy_watch"
TICK_SECONDS = 30
RUN_TIMEOUT_SECONDS = 120
MIN_MAIN_NET_YUAN = 50_000_000.0
MIN_MAIN_NET_PCT = 5.0
MIN_XLARGE_SHARE = 0.5
MIN_FLOW_DAYS = 3
MAX_PCT_CHG = 7.0
DISCLAIMER = "风险提示：观察提醒，不是交易指令"


def market_gate_open(feedback: dict | None) -> bool:
    return bool(feedback) and str(feedback.get("stage")) == "inflow_confirm"


def select_buy_watch(rows: list[dict]) -> list[dict]:
    out: list[dict] = []
    for raw in rows or []:
        row = raw if isinstance(raw, dict) else {}
        if row.get("suspended") or row.get("price") is None:
            continue
        main_net = row.get("main_net")
        main_net_pct = row.get("main_net_pct")
        xlarge_net = row.get("super_large_net")
        small_net = row.get("small_net")
        pct_chg = row.get("pct_chg")
        avg_dev_pct = row.get("avg_dev_pct")
        board_flow = row.get("board_flow_window_yi")
        flow_days = [d for d in row.get("flow_days") or [] if d.get("main_net") is not None]
        if (
            main_net is None
            or main_net < MIN_MAIN_NET_YUAN
            or main_net_pct is None
            or main_net_pct < MIN_MAIN_NET_PCT
            or xlarge_net is None
            or xlarge_net / main_net < MIN_XLARGE_SHARE
            or small_net is None
            or small_net >= 0
            or board_flow is None
            or board_flow <= 0
            or pct_chg is None
            or pct_chg >= MAX_PCT_CHG
            or avg_dev_pct is None
            or avg_dev_pct < 0
            or len(flow_days) < MIN_FLOW_DAYS
            or sum(1 for d in flow_days[-MIN_FLOW_DAYS:] if d["main_net"] > 0)
            < MIN_FLOW_DAYS
        ):
            continue
        out.append(row)
    return sorted(out, key=lambda row: -float(row["main_net"]))


def format_message(trade_date: str, rows: list[dict]) -> str:
    lines = [f"【BUY_WATCH｜聪明钱共振】{trade_date}", f"候选 {len(rows)} 只"]
    for row in rows[:5]:
        lines.append(
            f"- {row.get('name') or '--'} {row.get('code')} | "
            f"涨幅 {row.get('pct_chg'):+.2f}% | 主力 "
            f"{row['main_net'] / 1e8:+.2f}亿（占成交 {row['main_net_pct']:.1f}%）| "
            f"板块窗 {row.get('board_flow_window_yi'):+.2f}亿"
        )
    if len(rows) > 5:
        lines.append(f"另有 {len(rows) - 5} 只未展开")
    lines.extend([
        "动作：等回踩确认，不追高",
        "失效：跌破分时均价 / 板块窗转流出 / 市场正反馈消失",
        DISCLAIMER,
    ])
    return "\n".join(lines)


def run_check(now: datetime | None = None) -> dict:
    current = now or datetime.now(CN_TZ)
    trade_date = current.date().isoformat()
    feedback = build_fund_feedback(trade_date=trade_date, now=current)
    if not market_gate_open(feedback):
        return {"candidates": 0, "pushed": "market_gate_closed"}

    snapshot = get_watchlist_snapshot()
    rows = select_buy_watch(snapshot.get("stocks") or [])
    if not rows:
        return {"candidates": 0, "pushed": "no_candidate"}

    try:
        with closing(get_conn()) as conn:
            state = conn.execute(
                "SELECT status FROM intraday_alert_state "
                "WHERE trade_date=? AND alert_key=?",
                (trade_date, ALERT_KEY),
            ).fetchone()
        if state and str(state["status"]) == "sent":
            return {"candidates": len(rows), "pushed": "noop"}
    except Exception:
        logger.warning("smart_money_buy_watch_state_read_failed", exc_info=True)

    message = format_message(trade_date, rows)
    claim = intraday_alerts._claim_alert(
        trade_date,
        ALERT_KEY,
        level="hit",
        event_key=ALERT_KEY,
        message=message,
        now=current,
    )
    action = intraday_alerts._handle_claim(trade_date, ALERT_KEY, claim)
    return {"candidates": len(rows), "pushed": action}


def _due(now: datetime) -> bool:
    if now.weekday() >= 5:
        return False
    minute = now.hour * 60 + now.minute
    # 2026-12-14 L2 审查修复：剔除午休 11:31–12:59，避免休市 90 分钟空烧指数分时上游
    return (10 * 60 + 20 <= minute <= 11 * 60 + 30) or (13 * 60 <= minute < 14 * 60)


async def run_smart_money_buy_watch_scheduler(stop_event: asyncio.Event) -> None:
    import market_sources
    import scheduler_health

    while not stop_event.is_set():
        try:
            now = datetime.now(CN_TZ)
            if not _due(now):
                await asyncio.sleep(60)
                continue
            if await asyncio.to_thread(
                market_sources._is_calendar_trading_day, now
            ):
                await asyncio.wait_for(
                    asyncio.to_thread(run_check, now),
                    timeout=RUN_TIMEOUT_SECONDS,
                )
                await asyncio.to_thread(
                    scheduler_health.record_success, "smart_money_buy_watch"
                )
            else:
                await asyncio.to_thread(
                    scheduler_health.record_success, "smart_money_buy_watch"
                )
                await asyncio.sleep(60)
                continue
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("smart_money_buy_watch_failed")
            await asyncio.to_thread(
                scheduler_health.record_failure, "smart_money_buy_watch", exc
            )
        try:
            await asyncio.wait_for(
                stop_event.wait(), timeout=TICK_SECONDS
            )
        except asyncio.TimeoutError:
            continue
