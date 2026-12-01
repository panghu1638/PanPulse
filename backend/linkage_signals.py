"""联动图谱 T+1 传导信号账本。

`sector_linkage` 负责解释结构，本模块负责让结构产生可审计信号：
入账幂等、满三个后置交易日结算、按 phase/机制输出战绩。信号只来自
最新 ready 收盘档，历史回放不写账本。
"""
from __future__ import annotations

import json
import logging
from contextlib import closing
from typing import Iterable

from db import get_conn

logger = logging.getLogger("linkage_signals")

SETTLEMENT_SESSIONS = 3


def ensure_linkage_signal_table(conn) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS linkage_signals (
            id                INTEGER PRIMARY KEY AUTOINCREMENT,
            trigger_date      TEXT NOT NULL,
            leader            TEXT NOT NULL,
            follower          TEXT NOT NULL,
            lag               INTEGER NOT NULL,
            leader_pct_today  REAL,
            follow_prob       REAL,
            baseline_prob     REAL,
            lift_prob         REAL,
            phase             TEXT DEFAULT '',
            mechanism         TEXT DEFAULT '{}',
            settled           INTEGER NOT NULL DEFAULT 0,
            hit               INTEGER,
            follow_pcts       TEXT DEFAULT '[]',
            max_follow_pct    REAL,
            settled_at        TEXT DEFAULT '',
            created_at        TEXT DEFAULT (datetime('now','localtime')),
            updated_at        TEXT DEFAULT (datetime('now','localtime')),
            UNIQUE(trigger_date, leader, follower, lag)
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_linkage_signals_date "
        "ON linkage_signals(trigger_date, settled)"
    )


def _ensure_table() -> None:
    with closing(get_conn()) as conn:
        ensure_linkage_signal_table(conn)
        conn.commit()


def capture_linkage_signals(trade_date: str | None = None, graph: dict | None = None) -> dict:
    """把最新图谱的 T+1 候选写入信号账本；重复执行不重复入账。

    图谱层有 30 分钟 TTL 缓存——用户收盘前浏览 /linkage 会灌入 D-1 档，
    收盘档 15:05 落库后缓存未过期时取到的是陈旧档。陈旧档不得按
    mismatch 直接丢弃（当日信号会被静默吞掉）：失效缓存重取一次，
    仍不匹配才返回 mismatch（此时 ran=False，调度器下轮重试）。
    """
    import sector_linkage

    if graph is None:
        graph = sector_linkage.get_linkage_graph()
    actual_date = str(graph.get("trade_date") or "")
    requested_date = str(trade_date or actual_date)
    if not actual_date or actual_date != requested_date:
        if trade_date is None:
            return {"trade_date": requested_date, "captured": 0, "reason": "graph_date_mismatch"}
        # 显式指定日期：缓存档陈旧时失效重取一次（防调度链路被 TTL 缓存吞信号）
        sector_linkage._graph_cache.clear()
        sector_linkage._linkage_cache.clear()
        graph = sector_linkage.get_linkage_graph()
        actual_date = str(graph.get("trade_date") or "")
        if not actual_date or actual_date != requested_date:
            return {"trade_date": requested_date, "captured": 0, "reason": "graph_date_mismatch"}

    phase = str(
        ((graph.get("conduction") or {}).get("phase_context") or {}).get("current_phase")
        or ""
    )
    values = []
    for item in graph.get("t1_watch") or []:
        prob = item.get("follow_prob")
        baseline = item.get("baseline_prob")
        values.append(
            (
                actual_date,
                str(item.get("leader") or ""),
                str(item.get("follower") or ""),
                int(item.get("lag") or 0),
                item.get("leader_pct_today"),
                prob,
                baseline,
                None if prob is None or baseline is None else round(prob - baseline, 3),
                phase,
                json.dumps(item.get("mechanism") or {}, ensure_ascii=False, separators=(",", ":")),
            )
        )
    values = [row for row in values if row[1] and row[2] and row[3] > 0]

    with closing(get_conn()) as conn:
        ensure_linkage_signal_table(conn)
        before = conn.total_changes
        conn.executemany(
            """INSERT INTO linkage_signals
               (trigger_date, leader, follower, lag, leader_pct_today,
                follow_prob, baseline_prob, lift_prob, phase, mechanism)
               VALUES (?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(trigger_date, leader, follower, lag) DO NOTHING""",
            values,
        )
        captured = conn.total_changes - before
        conn.commit()
    return {"trade_date": actual_date, "captured": captured}


def _field(row, name, default=None):
    try:
        return row[name]
    except (KeyError, TypeError, IndexError):
        return getattr(row, name, default)


def settle_linkage_signal_rows(
    rows: Iterable, ready_dates: list[str], pct_by_sector: dict[tuple[str, str], float]
) -> list[dict]:
    """纯结算：三个 trigger 后置 ready 快照齐才结算， follower 缺日按缺值处理。"""
    import sector_linkage

    updates: list[dict] = []
    dates = sorted(str(d) for d in ready_dates)
    for row in rows:
        trigger_date = str(_field(row, "trigger_date", "") or "")
        follower = str(_field(row, "follower", "") or "")
        future = [d for d in dates if d > trigger_date][:SETTLEMENT_SESSIONS]
        if len(future) < SETTLEMENT_SESSIONS:
            continue
        pcts: list[float] = []
        for date in future:
            value = pct_by_sector.get((date, follower))
            if value is not None:
                try:
                    pcts.append(round(float(value), 3))
                except (TypeError, ValueError):
                    continue
        hit = int(any(v >= sector_linkage.LEAD_THRESHOLD_PCT for v in pcts))
        updates.append(
            {
                "id": int(_field(row, "id", 0) or 0),
                "hit": hit,
                "follow_pcts": pcts,
                "max_follow_pct": max(pcts) if pcts else None,
            }
        )
    return updates


def _load_ready_sector_pcts() -> tuple[list[str], dict[tuple[str, str], float]]:
    dates: list[str] = []
    pct: dict[tuple[str, str], float] = {}
    with closing(get_conn()) as conn:
        rows = conn.execute(
            """SELECT trade_date, payload FROM sector_radar_history
               WHERE snapshot_key='close' AND status='ready'
               ORDER BY trade_date DESC LIMIT 120"""
        ).fetchall()
    for trade_date, payload in reversed(rows):
        dates.append(str(trade_date))
        try:
            snapshot = json.loads(payload)
        except (TypeError, json.JSONDecodeError):
            continue
        for item in snapshot.get("items") or []:
            sector = str(item.get("sector") or "")
            value = item.get("pct_chg")
            if not sector or value is None:
                continue
            try:
                pct[(str(trade_date), sector)] = float(value)
            except (TypeError, ValueError):
                continue
    return dates, pct


def settle_linkage_signals(
    ready_dates: list[str] | None = None,
    pct_by_sector: dict[tuple[str, str], float] | None = None,
) -> dict:
    """结算待决信号；已结算行永不重写。"""
    _ensure_table()
    if ready_dates is None or pct_by_sector is None:
        loaded_dates, loaded_pct = _load_ready_sector_pcts()
        ready_dates = loaded_dates if ready_dates is None else ready_dates
        pct_by_sector = loaded_pct if pct_by_sector is None else pct_by_sector

    with closing(get_conn()) as conn:
        pending = conn.execute(
            "SELECT * FROM linkage_signals WHERE settled=0 ORDER BY trigger_date, id"
        ).fetchall()
        updates = settle_linkage_signal_rows(pending, ready_dates, pct_by_sector)
        for update in updates:
            conn.execute(
                """UPDATE linkage_signals
                   SET settled=1, hit=?, follow_pcts=?, max_follow_pct=?,
                       settled_at=datetime('now','localtime'),
                       updated_at=datetime('now','localtime')
                   WHERE id=? AND settled=0""",
                (
                    update["hit"],
                    json.dumps(update["follow_pcts"], separators=(",", ":")),
                    update["max_follow_pct"],
                    update["id"],
                ),
            )
        settled = conn.total_changes
        conn.commit()
    return {"settled": settled, "pending": max(0, len(pending) - len(updates))}


def settlement_progress_for_signal(
    trigger_date: str, ready_dates: list[str]
) -> dict:
    """Read-only settlement progress for a pending signal.

    A signal still settles only when `SETTLEMENT_SESSIONS` ready dates exist;
    this field merely makes that progress visible in the API/UI.
    """
    future = [str(date) for date in ready_dates if str(date) > str(trigger_date)][
        :SETTLEMENT_SESSIONS
    ]
    return {
        "ready_dates_after_trigger": future,
        "settled_sessions": len(future),
        "required_sessions": SETTLEMENT_SESSIONS,
        "missing_sessions": max(0, SETTLEMENT_SESSIONS - len(future)),
    }


def _row_dict(row) -> dict:
    item = dict(row)
    try:
        item["mechanism"] = json.loads(item.get("mechanism") or "{}")
    except (TypeError, json.JSONDecodeError):
        item["mechanism"] = {}
    try:
        item["follow_pcts"] = json.loads(item.get("follow_pcts") or "[]")
    except (TypeError, json.JSONDecodeError):
        item["follow_pcts"] = []
    return item


def list_linkage_signals(limit: int = 100, only_pending: bool = False) -> list[dict]:
    _ensure_table()
    where = "WHERE settled=0" if only_pending else ""
    with closing(get_conn()) as conn:
        rows = conn.execute(
            f"""SELECT * FROM linkage_signals {where}
                ORDER BY trigger_date DESC, id DESC LIMIT ?""",
            (limit,),
        ).fetchall()
    return [_row_dict(row) for row in rows]


def _group_stats(rows: list[dict], key: str) -> list[dict]:
    groups: dict[str, list[dict]] = {}
    for row in rows:
        if not row.get("settled"):
            continue
        if key == "mechanism":
            name = str((row.get("mechanism") or {}).get("type") or "other")
        else:
            name = str(row.get(key) or "unknown")
        groups.setdefault(name, []).append(row)
    output = []
    for name, group in groups.items():
        hits = sum(int(row.get("hit") or 0) for row in group)
        pcts = [row["max_follow_pct"] for row in group if row.get("max_follow_pct") is not None]
        output.append(
            {
                key: name,
                "settled": len(group),
                "hits": hits,
                "hit_rate": round(hits / len(group), 3) if group else None,
                "avg_max_follow_pct": round(sum(pcts) / len(pcts), 3) if pcts else None,
            }
        )
    output.sort(key=lambda item: (-item["settled"], item[key]))
    return output


def get_linkage_signal_view(limit: int = 50) -> dict:
    rows = list_linkage_signals(limit=limit)
    if any(not row.get("settled") for row in rows):
        ready_dates, _ = _load_ready_sector_pcts()
        for row in rows:
            if not row.get("settled"):
                row["settlement_progress"] = settlement_progress_for_signal(
                    str(row.get("trigger_date") or ""), ready_dates
                )
    settled_rows = [row for row in rows if row.get("settled")]
    hits = sum(int(row.get("hit") or 0) for row in settled_rows)
    pcts = [row["max_follow_pct"] for row in settled_rows if row.get("max_follow_pct") is not None]
    return {
        "trade_date": rows[0]["trigger_date"] if rows else "",
        "pending": [row for row in rows if not row.get("settled")],
        "recent": settled_rows,
        "stats": {
            "total": len(rows),
            "pending": sum(1 for row in rows if not row.get("settled")),
            "settled": len(settled_rows),
            "hits": hits,
            "hit_rate": round(hits / len(settled_rows), 3) if settled_rows else None,
            "avg_max_follow_pct": round(sum(pcts) / len(pcts), 3) if pcts else None,
        },
        "by_phase": _group_stats(rows, "phase"),
        "by_mechanism": _group_stats(rows, "mechanism"),
    }
