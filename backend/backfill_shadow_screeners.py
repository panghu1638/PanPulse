#!/usr/bin/env python3
"""Dry-run/apply the always-shadow historical note backfill."""
from __future__ import annotations

import argparse
import sqlite3
from collections import defaultdict
from datetime import datetime
from pathlib import Path


SHADOW_SCREENER_IDS = (12, 17, 22, 23)


def load_changes(conn: sqlite3.Connection, screener_ids=SHADOW_SCREENER_IDS) -> dict[int, list[dict]]:
    placeholders = ",".join("?" for _ in screener_ids)
    rows = conn.execute(
        f"""
        SELECT id, screener_id, symbol, pick_date, note
          FROM screener_picks
         WHERE screener_id IN ({placeholders})
         ORDER BY screener_id, pick_date, id
        """,
        tuple(screener_ids),
    ).fetchall()
    changes: dict[int, list[dict]] = defaultdict(list)
    for row in rows:
        old_note = str(row["note"] or "")
        if old_note.startswith("影子·"):
            continue
        changes[int(row["screener_id"])].append({
            "id": int(row["id"]),
            "symbol": str(row["symbol"]),
            "pick_date": str(row["pick_date"]),
            "old_note": old_note,
            "new_note": f"影子·{old_note}",
        })
    return changes


def apply_changes(conn: sqlite3.Connection, changes: dict[int, list[dict]]) -> None:
    values = [
        (item["new_note"], item["id"])
        for items in changes.values()
        for item in items
    ]
    with conn:
        conn.executemany("UPDATE screener_picks SET note=? WHERE id=?", values)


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
    parser.add_argument("--backup-dir", default=str(Path(__file__).with_name("backups")))
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()

    db_path = Path(args.db)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    changes = load_changes(conn)
    for sid in SHADOW_SCREENER_IDS:
        for item in changes.get(sid, []):
            print(
                f"#{item['id']} sid={sid} {item['pick_date']} {item['symbol']}: "
                f"note '{item['old_note']}' -> '{item['new_note']}'"
            )
        print(f"screener_id={sid} change_count={len(changes.get(sid, []))}")

    if not args.apply:
        print("dry_run=1 (add --apply after review)")
        conn.close()
        return 0

    backup_dir = Path(args.backup_dir)
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_path = backup_dir / f"reviews-before-shadow-backfill-{stamp}.db"
    backup_database(db_path, backup_path)
    apply_changes(conn, changes)
    conn.close()
    print(f"backup={backup_path}")
    print("apply=1")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
