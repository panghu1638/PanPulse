#!/usr/bin/env python3
"""盘中紧急通知信号历史回测（docs/intraday-alert-spec-2026-10-20.md 附套件）。

用途：阈值调整后重跑，验证各信号日均触发频率，防拍脑袋定阈值。
数据源：backend/reviews.db
  - market_sector_snapshots (source=eastmoney_sector_fund_flow) → 分层曲线四档净额
  - market_limit_snapshots (direction=up) → 涨停梯队 streaks

用法：cd backend && .venv/bin/python ../scripts/backtest_intraday_alerts.py
"""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from intraday_alerts import (  # noqa: E402
    FUND_OUTFLOW_TIERS,
    derive_fund_outflow_episode,
    detect_fund_outflow_ladder,
    main_force_net_from_payload,
)

DB = Path(__file__).resolve().parent.parent / "backend" / "reviews.db"

# 其他信号阈值（docs/intraday-alert-spec-2026-10-20.md）——调参改这里后重跑
LIMIT_DROP_PCT = 0.30          # P0-2：家数较当日峰值骤降≥30%
LIMIT_PEAK_MIN = 8             # P0-2：峰值≥8家
TOP_BREAK_MIN_STREAK = 4       # P0-3：最高板≥4板时高度回落


def tier_curve_days() -> dict[str, dict[str, float]]:
    """trade_date → {bucket HH:MM → 主力净额}（剔竞价档）。"""
    conn = sqlite3.connect(DB)
    rows = conn.execute(
        "SELECT trade_date, snapshot_key, payload FROM market_sector_snapshots "
        "WHERE source='eastmoney_sector_fund_flow' AND snapshot_key NOT LIKE '%09:2%' "
        "ORDER BY trade_date, snapshot_key"
    ).fetchall()
    conn.close()
    days: dict[str, dict[str, float]] = {}
    for td, key, payload in rows:
        try:
            value = main_force_net_from_payload(json.loads(payload))
        except (json.JSONDecodeError, AttributeError, TypeError, ValueError):
            continue
        if value is not None:
            days.setdefault(td, {})[key.split()[-1]] = value
    return days


def ladder_days() -> dict[str, list[tuple[str, dict[str, int]]]]:
    """trade_date → [(bucket, {code: streak})] 时间序。"""
    conn = sqlite3.connect(DB)
    rows = conn.execute(
        "SELECT trade_date, bucket_ts, streaks FROM market_limit_snapshots "
        "WHERE direction='up' ORDER BY trade_date, bucket_ts"
    ).fetchall()
    conn.close()
    days: dict[str, list[tuple[str, dict[str, int]]]] = {}
    for td, ts, s in rows:
        try:
            st = json.loads(s)
        except json.JSONDecodeError:
            continue
        days.setdefault(td, []).append((ts.split()[-1], st))
    for seq in days.values():
        seq.sort()
    return days


def backtest_tier(days: dict[str, dict[str, float]]) -> tuple[dict, list[dict]]:
    """区分阈值可达档与 episode 重武装后实际会推送的档。"""
    message_counts = {str(tier["level"]): 0 for tier in FUND_OUTFLOW_TIERS}
    threshold_counts = {str(tier["level"]): 0 for tier in FUND_OUTFLOW_TIERS}
    levels = [str(tier["level"]) for tier in FUND_OUTFLOW_TIERS]
    n_eligible = 0
    first_hits: list[dict] = []
    for td, pts in days.items():
        buckets = sorted(pts)
        if not buckets:
            continue
        n_eligible += 1
        message_reached: set[str] = set()
        highest_message_rank = -1
        episode = 0
        threshold_reached: set[str] = set()
        for index, bucket in enumerate(buckets):
            state = derive_fund_outflow_episode(
                [(point, pts[point]) for point in buckets[:index + 1]],
            )
            hit = detect_fund_outflow_ladder(pts[bucket])
            if not hit:
                continue
            if int(state["episode"]) != episode:
                episode = int(state["episode"])
                message_reached.clear()
                highest_message_rank = -1
            level = str(hit["level"])
            rank = levels.index(level)
            for tier in FUND_OUTFLOW_TIERS[:rank + 1]:
                threshold_level = str(tier["level"])
                if threshold_level not in threshold_reached:
                    threshold_reached.add(threshold_level)
                    threshold_counts[threshold_level] += 1
            if rank > highest_message_rank and level not in message_reached:
                message_reached.add(level)
                highest_message_rank = rank
                message_counts[level] += 1
                first_hits.append({
                    "date": td,
                    "bucket": bucket,
                    "level": level,
                    "episode": episode,
                    "title": str(hit["title"]),
                    "net_yi": pts[bucket],
                })
    message_count = sum(message_counts.values())
    n = n_eligible or 1
    result = {
        f"{str(tier['level']).upper()}预估消息档": (
            message_counts[str(tier["level"])],
            message_counts[str(tier["level"])] / n,
        )
        for tier in FUND_OUTFLOW_TIERS
    }
    result.update({
        f"{str(tier['level']).upper()}阈值可达日": (
            threshold_counts[str(tier["level"])],
            threshold_counts[str(tier["level"])] / n,
        )
        for tier in FUND_OUTFLOW_TIERS
    })
    result["预估消息数"] = message_count
    result["日均消息数"] = message_count / n
    return result, first_hits


def backtest_ladder(days: dict[str, list[tuple[str, dict[str, int]]]]) -> dict:
    n_drop = n_break = 0
    for seq in days.values():
        peak = 0
        hit_drop = False
        for _, st in seq:
            cnt = len(st)
            if cnt > peak:
                peak = cnt
            if (not hit_drop and peak >= LIMIT_PEAK_MIN
                    and cnt <= peak * (1 - LIMIT_DROP_PCT)):
                n_drop += 1
                hit_drop = True
        for i in range(1, len(seq)):
            prev_top = max(seq[i - 1][1].values() or [1])
            if prev_top >= TOP_BREAK_MIN_STREAK:
                cur_top = max(seq[i][1].values() or [1])
                if cur_top < prev_top:
                    n_break += 1
                    break
    n = len(days) or 1
    return {"家数骤降≥%.0f%%(峰≥%d)" % (LIMIT_DROP_PCT * 100, LIMIT_PEAK_MIN): (n_drop, n_drop / n),
            "高度板(≥%d)盘中回落" % TOP_BREAK_MIN_STREAK: (n_break, n_break / n)}


def main() -> int:
    tier = tier_curve_days()
    ladder = ladder_days()
    fund_result, first_hits = backtest_tier(tier)
    ladder_result = backtest_ladder(ladder)
    print(f"分层曲线 {len(tier)} 交易日, 涨停梯队 {len(ladder)} 交易日 "
          f"(数据自 2026-09-14 起)\n")
    print("主力口径：THS 标记档当日累计净额；首档即可触发，缺档不影响累计判定。\n")
    print("信号                          次数   日均")
    for _label, res in (("P0-1 主力累计流出", fund_result),
                        ("P0-2/3 情绪类", ladder_result)):
        for key, value in res.items():
            if key == "日均消息数":
                continue
            if isinstance(value, tuple):
                cnt, per_day = value
                print(f"  {key:<26} {cnt:>4}   {per_day:.2f}")
            else:
                print(
                    f"  {key:<26} {value:>4}   "
                    f"{fund_result['日均消息数']:.2f}"
                )
    print("\nP0-1 主力预警触发")
    print("日期        时间   级别  轮次  累计净额(亿)")
    for hit in first_hits:
        print(
            f"{hit['date']}  {hit['bucket']}  "
            f"{hit['level'].upper():<4}  E{hit['episode']:<3}  {hit['net_yi']:+.1f}"
        )
    print("\nP0-4 三族全断/tier断供≥2档: 系统态信号，无市场回测（本就不该发生）")
    print("P0 预估合计 ≈{:.2f} 条/日（目标 ≤5）".format(
        fund_result["日均消息数"]
        + sum(v[1] for v in ladder_result.values())))
    return 0


if __name__ == "__main__":
    sys.exit(main())
