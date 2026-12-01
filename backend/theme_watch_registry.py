"""自动题材候选确认后的本地登记表。

候选只是观察建议；只有本机用户显式确认后才写入这里。登记表与内置手写
题材合并进 `sector_linkage.build_theme_watch`，但不进入 60 日传导统计。
"""
from __future__ import annotations

import json
import logging
from contextlib import closing
from datetime import date

from db import get_conn

logger = logging.getLogger("theme_watch_registry")

_MAX_NAME_LENGTH = 40
_MAX_TRIGGER_LENGTH = 240
_MAX_PROXIES = 12
_MAX_HORIZON_LENGTH = 60


def ensure_theme_watch_table(conn) -> None:
    conn.execute(
        """CREATE TABLE IF NOT EXISTS theme_watch_registry (
            name        TEXT PRIMARY KEY,
            trigger     TEXT NOT NULL,
            since       TEXT NOT NULL,
            proxies     TEXT NOT NULL,
            source      TEXT NOT NULL DEFAULT 'auto',
            horizon     TEXT NOT NULL DEFAULT '',
            created_at  TEXT NOT NULL DEFAULT (datetime('now','localtime')),
            updated_at  TEXT NOT NULL DEFAULT (datetime('now','localtime'))
        )"""
    )
    # 老库迁移：horizon 列（预期型题材的叙事兑现时点，2026-10-11）。
    # SQLite 无 ADD COLUMN IF NOT EXISTS，重复迁移吞 OperationalError 即可。
    try:
        conn.execute("ALTER TABLE theme_watch_registry ADD COLUMN horizon TEXT NOT NULL DEFAULT ''")
    except Exception:
        pass


def _ensure_table() -> None:
    with closing(get_conn()) as conn:
        ensure_theme_watch_table(conn)
        conn.commit()


def _normalize_candidate(candidate: dict) -> dict:
    name = str(candidate.get("name") or "").strip()
    trigger = str(candidate.get("trigger") or "").strip() or f"{name} 自动异动"
    since = str(candidate.get("since") or "").strip()
    proxies_raw = candidate.get("proxies") or []
    if not isinstance(proxies_raw, list):
        raise ValueError("proxies 必须是列表")
    proxies = [str(item).strip() for item in proxies_raw if str(item).strip()]

    if not name or len(name) > _MAX_NAME_LENGTH:
        raise ValueError("题材名不能为空且不能超过40字符")
    if len(trigger) > _MAX_TRIGGER_LENGTH:
        raise ValueError("触发说明不能超过240字符")
    if not proxies or len(proxies) > _MAX_PROXIES:
        raise ValueError("代理板块不能为空且最多12个")
    try:
        date.fromisoformat(since)
    except ValueError as exc:
        raise ValueError("since 必须是 YYYY-MM-DD") from exc

    horizon = str(candidate.get("horizon") or "").strip()
    if len(horizon) > _MAX_HORIZON_LENGTH:
        raise ValueError("叙事兑现时点不能超过60字符")

    return {
        "name": name,
        "trigger": trigger,
        "since": since,
        "proxies": proxies,
        "source": "auto",
        "horizon": horizon,
    }


def confirm_theme_candidate(candidate: dict) -> dict:
    """幂等确认候选；重复确认不重复建档。"""
    item = _normalize_candidate(candidate)
    _ensure_table()
    with closing(get_conn()) as conn:
        before = conn.total_changes
        conn.execute(
            """INSERT INTO theme_watch_registry
               (name, trigger, since, proxies, source, horizon)
               VALUES (?, ?, ?, ?, 'auto', ?)
               ON CONFLICT(name) DO NOTHING""",
            (
                item["name"],
                item["trigger"],
                item["since"],
                json.dumps(item["proxies"], ensure_ascii=False, separators=(",", ":")),
                item["horizon"],
            ),
        )
        created = conn.total_changes - before > 0
        conn.commit()
    return {"ok": True, "name": item["name"], "created": created}


def list_theme_watches() -> list[dict]:
    _ensure_table()
    with closing(get_conn()) as conn:
        rows = conn.execute(
            "SELECT name, trigger, since, proxies, source, horizon FROM theme_watch_registry ORDER BY created_at DESC, name DESC"
        ).fetchall()
    output = []
    for row in rows:
        try:
            proxies = json.loads(row["proxies"])
        except (TypeError, json.JSONDecodeError):
            logger.warning("题材登记表 proxies 解析失败 name=%s", row["name"])
            continue
        output.append({
            "name": str(row["name"]),
            "trigger": str(row["trigger"]),
            "since": str(row["since"]),
            "proxies": proxies,
            "source": str(row["source"]),
            "horizon": str(row["horizon"] or ""),
        })
    return output
