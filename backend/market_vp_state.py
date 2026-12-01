"""今日量价状态参考条：只做展示，不参与风控。"""
from __future__ import annotations

import json
import sqlite3
from functools import lru_cache
from pathlib import Path

from db import get_conn
from research.market_volume_price_backtest import (
    EXPANDING_VOLUME,
    SHRINKING_VOLUME,
    VOLUME_WINDOW,
    price_label,
    volume_label,
)


REPORT_PATH = (
    Path(__file__).resolve().parents[1]
    / "docs/research/market-volume-price-backtest-2026-10-24.json"
)
NEAR_THRESHOLD = 0.05
HISTORY_HORIZONS = ("5d", "10d")


def _alt_grids(ratio: float, sh_pct_chg: float) -> list[str]:
    return [
        volume_label(
            ratio,
            expanding=EXPANDING_VOLUME - NEAR_THRESHOLD,
            shrinking=SHRINKING_VOLUME - NEAR_THRESHOLD,
        )
        + price_label(sh_pct_chg),
        volume_label(
            ratio,
            expanding=EXPANDING_VOLUME + NEAR_THRESHOLD,
            shrinking=SHRINKING_VOLUME + NEAR_THRESHOLD,
        )
        + price_label(sh_pct_chg),
    ]


def _unavailable(trade_date_iso: str) -> dict:
    return {
        "status": "unavailable",
        "trade_date": trade_date_iso,
        "grid": None,
        "ratio": None,
        "near_threshold": None,
        "alt_grids": [],
        "history": None,
        "verdict_note": "参考·量价状态暂不可用",
    }


@lru_cache(maxsize=1)
def _load_states() -> dict | None:
    try:
        with REPORT_PATH.open(encoding="utf-8") as handle:
            states = json.load(handle).get("states") or {}
        return states if states else None
    except (OSError, ValueError, TypeError):
        return None


def _normalize_history(states: dict | None, grid: str) -> dict | None:
    if not states:
        return None
    result = {}
    for horizon in HISTORY_HORIZONS:
        stat = states.get(horizon, {}).get(grid)
        if not stat:
            continue
        result[horizon] = {
            "samples": stat.get("samples"),
            "excess_pct": stat.get("excess_pct"),
            "t_stat": stat.get("t_stat"),
            "bonferroni_significant": stat.get("bonferroni_significant"),
        }
    return result or None


def _verdict_note(
    grid: str,
    near_threshold: bool,
    alt_grids: list[str],
    history: dict | None,
) -> str:
    if near_threshold:
        return "参考·量比贴近阈值，两档方向相反，不下结论"
    if history and history.get("10d"):
        stat = history["10d"]
        return (
            f"参考·{grid}：10 年样本 10 日超额 "
            f"{float(stat['excess_pct']):+.2f}%"
            f"（t={float(stat['t_stat']):.1f}，"
            f"{'校正后显著' if stat.get('bonferroni_significant') else '未过校正'}）"
        )
    if history and history.get("5d"):
        stat = history["5d"]
        return (
            f"参考·{grid}：历史偏弱 5 日 "
            f"{float(stat['excess_pct']):+.2f}%"
        )
    return f"参考·{grid}：暂无同格历史统计"


def compute_vp_state(
    trade_date_iso: str,
    amount_yi: float,
    sh_pct_chg: float,
    *,
    conn: sqlite3.Connection | None = None,
) -> dict:
    """按前20个交易日均量计算当日量价九宫格与历史参考。"""
    # 供测试与调用方注入连接；生产路径复用项目统一 SQLite 连接。
    owned_connection = conn is None
    connection = conn or get_conn()
    try:
        if amount_yi is None or sh_pct_chg is None:
            return _unavailable(trade_date_iso)

        rows = connection.execute(
            """
            SELECT amount_yi
            FROM market_pulse_history
            WHERE trade_date < ? AND amount_yi IS NOT NULL
            ORDER BY trade_date DESC
            LIMIT ?
            """,
            (trade_date_iso, VOLUME_WINDOW),
        ).fetchall()
        if owned_connection:
            connection.close()
        if len(rows) != VOLUME_WINDOW:
            return _unavailable(trade_date_iso)
        average = sum(float(row["amount_yi"]) for row in rows) / VOLUME_WINDOW
        ratio = float(amount_yi) / average
        grid = volume_label(ratio) + price_label(float(sh_pct_chg))
        near_threshold = (
            abs(ratio - EXPANDING_VOLUME) <= NEAR_THRESHOLD
            or abs(ratio - SHRINKING_VOLUME) <= NEAR_THRESHOLD
        )
        alt_grids = _alt_grids(float(ratio), float(sh_pct_chg)) if near_threshold else []
        history = _normalize_history(_load_states(), grid)
        return {
            "status": "ok",
            "trade_date": trade_date_iso,
            "grid": grid,
            "ratio": round(ratio, 3),
            "near_threshold": near_threshold,
            "alt_grids": alt_grids,
            "history": history,
            "verdict_note": _verdict_note(grid, near_threshold, alt_grids, history),
        }
    except (sqlite3.Error, OSError, TypeError, ValueError):
        return _unavailable(trade_date_iso)
