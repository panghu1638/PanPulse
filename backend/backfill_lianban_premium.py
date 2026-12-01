#!/usr/bin/env python3
"""回填 market_pulse_history.lianban_premium_pct（连板溢价细分，10-17 #1 增量）。

对 lianban_premium_pct IS NULL 的历史日：
  昨日 up 池（东财，lbc≥2 子集）→ 当日全市场涨跌幅（tushare pro.daily）
  → 子集均值即连板股溢价。

数据边界（自然停）：
  - 东财涨停池回看窗口外的旧日 → 停
  - tushare 日线缺失日 → 跳过不写（宁缺毋滥，与 pulse 主表同口径）

用法：python3 backend/backfill_lianban_premium.py [--limit 60] [--dry-run]
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import tushare_client as tc
from db import get_conn


def backfill(limit: int | None = None, dry_run: bool = False) -> int:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT trade_date FROM market_pulse_history "
            "WHERE lianban_premium_pct IS NULL ORDER BY trade_date DESC"
        ).fetchall()
    dates = [r[0] for r in rows]
    if limit:
        dates = dates[:limit]
    print(f"待回填 {len(dates)} 天（含边界失败自动停）")

    done = skipped = 0
    for i, date_iso in enumerate(dates, 1):
        try:
            td = date_iso.replace("-", "")
            prev_dates = tc._get_recent_trade_dates(td, 2)
            prev_td = prev_dates[0] if len(prev_dates) >= 2 and prev_dates[0] < td else None
            if not prev_td:
                print(f"  {date_iso}: 无昨日交易日，跳过")
                skipped += 1
                continue
            prev_pool = tc._get_eastmoney_limit_pool(prev_td, "up")
            prev_stocks = prev_pool.get("pool") or []
            if not prev_stocks:
                # 东财池回看窗口外/数据缺失：不写库（宁缺毋滥，与主表口径一致）——
                # 区到于「昨日真无连板」：那要 pool 非空且 lbc≥2 子集为空才写 None+0
                print(f"  {date_iso}: 昨日池为空（东财窗口外），停于此")
                break
            prev_lianban = {}
            for item in prev_stocks:
                code = str(item.get("c") or "").zfill(6)
                lbc = max(1, int(item.get("lbc") or 1))
                if lbc >= 2:
                    prev_lianban[code] = lbc
            pct_map = tc.get_daily_pct_map(td)
            if not pct_map:
                print(f"  {date_iso}: 当日日线缺失，跳过")
                skipped += 1
                continue
            values = [
                pct for ts, pct in pct_map.items()
                if ts.split(".")[0] in prev_lianban
            ]
            value = round(sum(values) / len(values), 2) if values else None
            sample = len(values)
            if not prev_lianban:
                # 昨日无连板股：细分口径无样本——写 0 样本标记（区别于未回填）
                value, sample = None, 0
            if dry_run:
                print(f"  {date_iso}: lianban={value} ({sample}只) [dry-run]")
                done += 1
                continue
            with get_conn() as conn:
                conn.execute(
                    "UPDATE market_pulse_history SET lianban_premium_pct=?, "
                    "lianban_sample_count=? WHERE trade_date=?",
                    (value, sample, date_iso),
                )
                conn.commit()
            done += 1
            if i % 10 == 0:
                print(f"  进度 {i}/{len(dates)}（回填 {done} 跳过 {skipped}）")
        except Exception as exc:  # noqa: BLE001
            print(f"  {date_iso}: 失败 {exc}（东财池窗口边界则自然停）")
            skipped += 1
            continue
    print(f"完成：回填 {done} · 跳过/失败 {skipped}")
    return done


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--limit", type=int, default=None, help="最多回填最近 N 天")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    backfill(args.limit, args.dry_run)
