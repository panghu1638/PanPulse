#!/usr/bin/env python3
"""Dry-run/apply one-off #19 T+1 settlement and non-defensive shadow backfills."""
from __future__ import annotations

import argparse
import json
import sqlite3
from datetime import datetime
from pathlib import Path


SCREENER_ID = 19


def _first_value(raw: str | None):
    if not raw:
        return None
    try:
        values = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return None
    return values[0] if values and values[0] is not None else None


def _is_defensive_pick(row: sqlite3.Row) -> bool:
    from screener_base import _screener_posture

    return _screener_posture(str(row["pick_date"])) == "defend"


def load_changes(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        """
        SELECT id, symbol, pick_date, end_return_pct, max_return_pct,
               end_excess_pct, max_excess_pct, day_returns, day_excess
        FROM screener_picks
        WHERE screener_id=? AND settled=1 AND unbuyable=0
        ORDER BY pick_date, id
        """,
        (SCREENER_ID,),
    ).fetchall()
    changes = []
    for row in rows:
        end_ret = _first_value(row["day_returns"])
        end_exc = _first_value(row["day_excess"])
        if end_ret is None and end_exc is None:
            continue
        changes.append({
            "id": int(row["id"]),
            "symbol": str(row["symbol"]),
            "pick_date": str(row["pick_date"]),
            "old_end_return": row["end_return_pct"],
            "new_end_return": end_ret,
            "old_max_return": row["max_return_pct"],
            "new_max_return": end_ret,
            "old_end_excess": row["end_excess_pct"],
            "new_end_excess": end_exc,
            "old_max_excess": row["max_excess_pct"],
            "new_max_excess": end_exc,
        })
    return changes


def apply_changes(conn: sqlite3.Connection, changes: list[dict]) -> None:
    with conn:
        conn.executemany(
            """
            UPDATE screener_picks
               SET end_return_pct=?, max_return_pct=?,
                   end_excess_pct=?, max_excess_pct=?
             WHERE id=?
            """,
            [
                (
                    item["new_end_return"], item["new_max_return"],
                    item["new_end_excess"], item["new_max_excess"], item["id"],
                )
                for item in changes
            ],
        )
        conn.execute("UPDATE screeners SET hold_days=1 WHERE id=?", (SCREENER_ID,))


def load_shadow_changes(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        """
        SELECT id, symbol, pick_date, note
          FROM screener_picks
         WHERE screener_id=?
         ORDER BY pick_date, id
        """,
        (SCREENER_ID,),
    ).fetchall()
    changes = []
    for row in rows:
        old_note = str(row["note"] or "")
        if old_note.startswith("影子·") or _is_defensive_pick(row):
            continue
        changes.append({
            "id": int(row["id"]),
            "symbol": str(row["symbol"]),
            "pick_date": str(row["pick_date"]),
            "old_note": old_note,
            "new_note": f"影子·{old_note}",
        })
    return changes


def apply_shadow_changes(conn: sqlite3.Connection, changes: list[dict]) -> None:
    with conn:
        conn.executemany(
            "UPDATE screener_picks SET note=? WHERE id=?",
            [(item["new_note"], item["id"]) for item in changes],
        )


def backup_database(db_path: Path, backup_path: Path) -> None:
    source = sqlite3.connect(db_path)
    target = sqlite3.connect(backup_path)
    with target:
        source.backup(target)
    target.close()
    source.close()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", default=Path(__file__).with_name("reviews.db"))
    parser.add_argument(
        "--backup-dir", default=str(Path(__file__).with_name("backups"))
    )
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()

    db_path = Path(args.db)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    settlement_changes = load_changes(conn)
    for item in settlement_changes:
        print(
            f"#{item['id']} {item['pick_date']} {item['symbol']}: "
            f"return {item['old_end_return']}->{item['new_end_return']}, "
            f"excess {item['old_end_excess']}->{item['new_end_excess']}"
        )
    print(f"settlement_change_count={len(settlement_changes)}")

    shadow_changes = load_shadow_changes(conn)
    for item in shadow_changes:
        print(
            f"#{item['id']} {item['pick_date']} {item['symbol']}: "
            f"note '{item['old_note']}' -> '{item['new_note']}'"
        )
    print(f"shadow_change_count={len(shadow_changes)}")

    if not args.apply:
        print("dry_run=1 (add --apply after review)")
        conn.close()
        return 0

    backup_dir = Path(args.backup_dir)
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_path = backup_dir / f"reviews-before-screener-19-hold1-{stamp}.db"
    backup_database(db_path, backup_path)
    apply_changes(conn, settlement_changes)
    apply_shadow_changes(conn, shadow_changes)
    conn.close()
    print(f"backup={backup_path}")
    print("apply=1")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
