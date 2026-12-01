"""板块决策状态历史：每日落存各板块的决策判词状态，支撑主线生命周期档案。

状态由前端决策引擎（板块资金验证 × 科技/防守资金 × 低位修复）计算后上报，
后端只负责按 (trade_date, sector) 持久化与按窗口回放，用于推导
「主线第 X 天 / 首次分歧 / 退潮」这类跨日生命周期标签。
"""
import logging
import sqlite3

import db
from db import get_conn as db_get_conn

from config import DB_PATH

logger = logging.getLogger(__name__)

_VALID_STATES = {
    "mainline", "reflow", "repair", "absorption", "watch", "distribution", "retreat",
}


def _ensure_storage() -> None:
    conn = db_get_conn()
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS sector_decision_history (
            trade_date     TEXT NOT NULL,
            sector         TEXT NOT NULL,
            decision_state TEXT NOT NULL,
            decision_label TEXT DEFAULT '',
            camp           TEXT DEFAULT '',
            updated_at     TEXT DEFAULT (datetime('now','localtime')),
            PRIMARY KEY (trade_date, sector)
        )
        """
    )
    conn.commit()
    conn.close()


def record_states(trade_date: str, items: list[dict]) -> int:
    """Upsert 一个交易日的板块状态集合，返回落库条数。

    2026-09-23 全板块审查 P1-A：加 may_persist_trade_date 写闸——此前该入口
    （POST /api/stocks/sector-decision/capture）无任何闸，与 9/18 事故
    「派生写入漏网」同构：任意历史日 + 缺损 items 即可覆盖当日真实档案。
    合法的自动落库走 decision_engine.persist_decision_states（已有三段闸）。
    """
    trade_date = str(trade_date or "").strip()
    if len(trade_date) != 10:
        raise ValueError("trade_date 需要 YYYY-MM-DD 格式")
    import tushare_client as tc

    if not tc.may_persist_trade_date(trade_date):
        logger.warning("sector_decision_capture_blocked_by_gate date=%s", trade_date)
        return 0
    rows = []
    for item in items or []:
        sector = str(item.get("sector") or "").strip()
        state = str(item.get("decision_state") or "").strip()
        if not sector or state not in _VALID_STATES:
            continue
        rows.append((
            trade_date,
            sector,
            state,
            str(item.get("decision_label") or ""),
            str(item.get("camp") or ""),
        ))
    if not rows:
        return 0
    _ensure_storage()
    conn = db_get_conn()
    conn.executemany(
        """
        INSERT INTO sector_decision_history
            (trade_date, sector, decision_state, decision_label, camp, updated_at)
        VALUES (?, ?, ?, ?, ?, datetime('now','localtime'))
        ON CONFLICT(trade_date, sector) DO UPDATE SET
            decision_state=excluded.decision_state,
            decision_label=excluded.decision_label,
            camp=excluded.camp,
            updated_at=excluded.updated_at
        """,
        rows,
    )
    conn.commit()
    conn.close()
    return len(rows)


def get_history(end_date: str, days: int = 40) -> dict:
    """返回截止 end_date 的最近 N 个已记录交易日的板块状态序列。"""
    end_date = str(end_date or "").strip()
    days = max(5, min(int(days or 40), 120))
    _ensure_storage()
    conn = db_get_conn()
    date_rows = conn.execute(
        """
        SELECT DISTINCT trade_date FROM sector_decision_history
        WHERE trade_date <= ?
        ORDER BY trade_date DESC LIMIT ?
        """,
        (end_date, days),
    ).fetchall()
    dates = sorted(row[0] for row in date_rows)
    sectors: dict[str, list[dict]] = {}
    if dates:
        placeholders = ",".join("?" for _ in dates)
        rows = conn.execute(
            f"""
            SELECT trade_date, sector, decision_state FROM sector_decision_history
            WHERE trade_date IN ({placeholders})
            ORDER BY trade_date ASC
            """,
            dates,
        ).fetchall()
        for trade_date, sector, state in rows:
            sectors.setdefault(sector, []).append({
                "trade_date": trade_date,
                "decision_state": state,
            })
    conn.close()
    return {
        "trade_date": end_date,
        "recorded_dates": dates,
        "sectors": sectors,
    }
