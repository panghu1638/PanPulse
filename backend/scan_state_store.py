# -*- coding: utf-8 -*-
"""调度链状态快照持久化：重启后 scan-status 仍能回答「昨晚跑没跑」。

2026-09-02 全线审查 F7：链状态原本是进程内存口径，重启即清零（叠加启动
脚本每次清日志），事后无法审计错峰链/判词链是否运行——#8 qfq 断链窗口
取证难即源于此。落一张小表；读取方在内存快照为空（本进程从未记录）时
用库内快照回填，内存一旦有新记录永远以内存为准。
"""
from __future__ import annotations

import json
import logging
from contextlib import closing

from db import get_conn

logger = logging.getLogger(__name__)

_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS scan_chain_state (
    chain      TEXT PRIMARY KEY,
    snapshot   TEXT NOT NULL,
    updated_at TEXT NOT NULL
)
"""


def save_chain_state(chain: str, snapshot: dict) -> None:
    """尽力而为落库：失败只记日志，绝不让调度链因状态持久化而中断。"""
    try:
        with closing(get_conn()) as conn:
            conn.execute(_TABLE_SQL)
            conn.execute(
                "INSERT INTO scan_chain_state(chain, snapshot, updated_at) VALUES(?,?,?) "
                "ON CONFLICT(chain) DO UPDATE SET snapshot=excluded.snapshot, "
                "updated_at=excluded.updated_at",
                (chain, json.dumps(snapshot, ensure_ascii=False),
                 str(snapshot.get("updated_at") or "")),
            )
            conn.commit()
    except Exception:
        logger.exception("save_chain_state failed chain=%s", chain)


def load_chain_state(chain: str) -> dict | None:
    try:
        with closing(get_conn()) as conn:
            row = conn.execute(
                "SELECT snapshot FROM scan_chain_state WHERE chain=?", (chain,)
            ).fetchone()
        if row and row[0]:
            data = json.loads(row[0])
            return data if isinstance(data, dict) else None
        return None
    except Exception:
        return None


def seed_chain_state(state_dict: dict, chain: str) -> dict:
    """内存快照尚未记录过（updated_at 为空）时用库内快照回填，返回可直接展示的 dict。"""
    snapshot = dict(state_dict)
    if not snapshot.get("updated_at"):
        persisted = load_chain_state(chain)
        if persisted:
            persisted["last_runs"] = dict(persisted.get("last_runs") or {})
            return persisted
    snapshot["last_runs"] = dict(snapshot.get("last_runs") or {})
    return snapshot


def reseed_runs_from_snapshot(
    chain: str, today_iso: str, scan_target_iso: str = "",
) -> dict[str, str]:
    """当天重启后回填调度门控账（2026-09-10 审查：last_runs 只在内存，重启即清，
    当天已扫的器被先删后插重放一遍——pick id 全换、手工 note 丢失，9/9 全靠
    深夜重启重放才补上当日数据）。仅当快照记账日是今天、或恰为「现在会扫
    的目标交易日」（周末/盘前重启 resolve 仍指上一交易日——2026-09-18
    二轮审查：9/13 周日重启曾把 9/11 六器批次全部重放）时才回填，且只回
    填值恰为目标日的记账（更早的记账对当前门控无效）；失败返回空 dict，
    宁可保守重放也不因状态读取异常卡死调度。"""
    target_iso = str(scan_target_iso or today_iso)
    try:
        persisted = load_chain_state(chain)
    except Exception:
        logger.exception("reseed_runs_load_failed chain=%s", chain)
        return {}
    snap_today = str(persisted.get("today") or "")
    if not persisted or snap_today not in (today_iso, target_iso):
        return {}
    runs = persisted.get("last_runs") or {}
    seeded = {str(k): str(v) for k, v in runs.items() if str(v) == target_iso}
    if seeded:
        logger.info("chain_runs_reseeded chain=%s today=%s target=%s keys=%s",
                    chain, today_iso, target_iso, sorted(seeded))
    return seeded
