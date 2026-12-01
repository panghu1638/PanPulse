"""开盘决策仪表盘：情绪周期四数 + 题材聚集轮动 + 断板高危名单。

盘面总览首屏的「明天盯盘看什么」聚合（2026-08-29 规划，四模块之一三四）：
- ① 情绪周期：涨停池量 / 最高板 / 连板数 / 炸板率 + 近 12 日趋势——
  一眼看出周期位置（3→4→5→6→7 修复上行 vs 9→8→7 衰减段）；
- ③ 题材聚集轮动：近 5 日各行业涨停聚集数，标记 连续聚集/新起/消散——
  「科技高位跑了、资金切农药种业」这种切换直接可见；
- ④ 断板高危名单：连板≥2 且换手/开板超标的票——次日竞价要盯的名单。

数据全部来自本地库（market_limit_tushare 日档 + 东财涨停池明细），无网络
依赖、毫秒级；口径与 #18 连板梯队 / sentiment_gate / 4板经验规律一致：
断板信号=末板换手>20%（30~60亿盘）或 >15%（60亿+ 盘）或 开板≥5 次。
"""
from __future__ import annotations

import json
import logging
from contextlib import closing

from db import get_conn

logger = logging.getLogger(__name__)

WINDOW_DAYS = 12            # ① 情绪周期趋势窗口
ROTATION_DAYS = 5           # ③ 行业聚集轮动窗口
ROTATION_MIN_CLUSTER = 3    # 主线聚集阈值（与 #12/#16 涨停聚集≥3 同口径）
ROTATION_MAX_ROWS = 14      # 轮动表行数上限（按今日聚集降序）
HIGH_RISK_TURNOVER_SMALL = 20.0   # ④ 30~60亿盘 末板换手断板阈值
HIGH_RISK_TURNOVER_LARGE = 15.0   # 60亿+ 盘（盘越大阈值越低）
HIGH_RISK_SMALL_MV_YI = 60.0
HIGH_RISK_OPEN_COUNT = 5

# P1-1（2026-11-03 全局优化路线图）：情绪周期开仓闸阈值（判官拟初值，
# 未经历史回测——改闻值只动这四个常量，测试按边界值锁定会跟着改）。
ICE_POOL_MAX = 20              # 冰点：涨停池 < 20 家且最高板 <= 2
ICE_TOP_STREAK_MAX = 2
BROKEN_RATE_HALVE = 40.0       # 炸板率 >= 40% → 仓位减半
STREAK_DECAY_HALVE = -2        # 最高板较前日降 >= 2 板 → 仓位减半


# ---------------- 纯规则（单测入口） ----------------

def build_daily_stats(
    day_rows: list[dict], pool_counts: dict[str, dict[str, int]],
) -> list[dict]:
    """day_rows=[{date(iso), pool, top_streak, lianban}]（旧→新），
    pool_counts={date_iso: {"up": n, "broken": m}}（东财口径，可能缺日）。
    炸板率 = broken/(up+broken)，东财缺档的日期置 None 不臆造。"""
    days: list[dict] = []
    for row in day_rows:
        counts = pool_counts.get(row["date"]) or {}
        up, broken = counts.get("up"), counts.get("broken")
        if up and broken is not None and (up + broken) > 0:
            broken_rate = round(broken / (up + broken) * 100, 1)
        else:
            broken_rate = None
        days.append({
            "date": row["date"], "pool": row["pool"],
            "top_streak": row["top_streak"], "lianban": row["lianban"],
            "broken": broken, "broken_rate": broken_rate,
        })
    return days


def rotation_tag(today: int | None, yesterday: int | None,
                 min_cluster: int = ROTATION_MIN_CLUSTER) -> str:
    """sustained=连续两日≥阈值（主线确认）；emerging=今日新达阈值；
    fading=昨日达阈值今日跌回（高位跑了/散伙）。空串=无信号。"""
    t = today or 0
    y = yesterday or 0
    if t >= min_cluster and y >= min_cluster:
        return "sustained"
    if t >= min_cluster and y < min_cluster:
        return "emerging"
    if t < min_cluster and y >= min_cluster:
        return "fading"
    return ""


def build_rotation(
    counts_by_industry: dict[str, dict[str, int]], dates: list[str],
    max_rows: int = ROTATION_MAX_ROWS,
) -> dict:
    """counts_by_industry={industry: {date_iso: cnt}}，dates=窗口日期（旧→新）。
    行排序：今日聚集降序 → 窗口最大值降序 → 名称；只保留窗口内 ≥2 家的行业。"""
    latest, prev = dates[-1], dates[-2] if len(dates) >= 2 else ""
    rows = []
    for industry, by_date in counts_by_industry.items():
        series = [by_date.get(d) for d in dates]
        if all((c or 0) < 2 for c in series):
            continue  # 从未聚起 2 家的行业不入表（控制噪音）
        rows.append({
            "industry": industry,
            "counts": series,
            "today": by_date.get(latest) or 0,
            "peak": max((c or 0) for c in series),
            "tag": rotation_tag(by_date.get(latest), by_date.get(prev)),
        })
    rows.sort(key=lambda r: (-r["today"], -r["peak"], r["industry"]))
    ordered = [
        {"industry": r["industry"], "counts": r["counts"], "tag": r["tag"]}
        for r in rows[:max_rows]
    ]
    return {"dates": dates, "rows": ordered}


def turnover_threshold(circ_mv_yi: float | None) -> float:
    """断板换手阈值：60亿+ 盘 15%，更小盘 20%（4板经验规律）。"""
    if circ_mv_yi is not None and circ_mv_yi >= HIGH_RISK_SMALL_MV_YI:
        return HIGH_RISK_TURNOVER_LARGE
    return HIGH_RISK_TURNOVER_SMALL


def build_high_risk(ladder_rows: list[dict],
                    detail_by_code: dict[str, dict]) -> list[dict]:
    """ladder_rows=当日连板≥2 票（tushare 口径），detail_by_code=东财 up 池
    payload 提取的 {ts_code: {open_count, first_limit_time}}。
    命中任一断板信号才入名单：换手超阈值 / 开板≥5 次。"""
    out: list[dict] = []
    for row in ladder_rows:
        detail = detail_by_code.get(row["ts_code"]) or {}
        open_count = detail.get("open_count")
        mv = row.get("circ_mv_yi")
        threshold = turnover_threshold(mv)
        turnover = row.get("turnover_rate")
        reasons: list[str] = []
        if turnover is not None and turnover > threshold:
            reasons.append(f"换手{turnover:.0f}%>{threshold:.0f}%")
        if open_count is not None and open_count >= HIGH_RISK_OPEN_COUNT:
            reasons.append(f"开板{open_count}次")
        if not reasons:
            continue
        out.append({
            "ts_code": row["ts_code"], "name": row.get("name") or "",
            "industry": row.get("industry") or "", "streak": row.get("streak") or 0,
            "turnover_rate": turnover, "circ_mv_yi": mv,
            "open_count": open_count,
            "first_limit_time": detail.get("first_limit_time"),
            "reasons": reasons,
        })
    out.sort(key=lambda r: (-r["streak"], -(r.get("turnover_rate") or 0)))
    return out


def cycle_cap_factor(snapshot: dict, review_date: str) -> tuple[float, list[str]]:
    """情绪周期开仓闸纯函数（P1-1）：快照 → (仓位因子, 原因列表)。

    factor 只取 0.0 / 0.5 / 1.0：
    - 冰点（pool < ICE_POOL_MAX 且 top_streak <= ICE_TOP_STREAK_MAX）
      → 0.0 当日不许开仓；
    - 退潮信号（炸板率 >= BROKEN_RATE_HALVE 或 最高板较前日降
      >= -STREAK_DECAY_HALVE 板）→ 0.5，两条同时命中也只减半一次；
    - 炸板率缺档（None）→ 0.5「保守减半」——东财池经常缺档，整拦会让
      缺档日完全没法开仓（判官拍板）；
    - 其余 → 1.0。
    快照不可用（sentiment 日档缺失，或快照 trade_date != 复盘日）→
    ValueError，由调用方转 400 拦下（买入闸 fail-closed）。
    """
    if not isinstance(snapshot, dict) or not snapshot.get("sentiment"):
        raise ValueError("情绪周期日档缺失，无法评估开仓闸（fail-closed）")
    trade_date = str(snapshot.get("trade_date") or "")
    if not review_date or trade_date != review_date:
        raise ValueError(
            f"情绪周期日档日期（{trade_date or '空'}）与复盘日（{review_date}）"
            "不一致，开仓闸不放行（fail-closed）"
        )
    sentiment = snapshot["sentiment"]
    pool = sentiment.get("pool")
    top_streak = sentiment.get("top_streak")
    if pool is None or top_streak is None:
        raise ValueError("情绪周期日档缺池量/最高板，开仓闸不放行（fail-closed）")
    if int(pool) < ICE_POOL_MAX and int(top_streak) <= ICE_TOP_STREAK_MAX:
        return 0.0, [
            f"冰点：涨停池 {int(pool)} 家（<{ICE_POOL_MAX}）且最高板 "
            f"{int(top_streak)}（<={ICE_TOP_STREAK_MAX}），当日禁止开仓",
        ]
    reasons: list[str] = []
    broken_rate = sentiment.get("broken_rate")
    streak_delta = sentiment.get("streak_delta")
    if broken_rate is None:
        reasons.append("炸板率缺档，保守减半")
    elif float(broken_rate) >= BROKEN_RATE_HALVE:
        reasons.append(f"炸板率 {float(broken_rate):.1f}%≥{BROKEN_RATE_HALVE:g}%，仓位减半")
    if streak_delta is not None and int(streak_delta) <= STREAK_DECAY_HALVE:
        reasons.append(
            f"最高板较前日降 {abs(int(streak_delta))} 板（>= {-STREAK_DECAY_HALVE}），仓位减半"
        )
    return (0.5, reasons) if reasons else (1.0, [])


# ---------------- 聚合 ----------------

def _compact_to_iso(d: str) -> str:
    return f"{d[0:4]}-{d[4:6]}-{d[6:8]}" if len(d) == 8 and "-" not in d else d


def _iso_to_compact(d: str) -> str:
    return d.replace("-", "") if "-" in d else d


def get_opening_dashboard(date_iso: str | None = None) -> dict:
    """读本地库聚合①③④。date_iso 可选（默认最新有档日，回看历史日也支持）。"""
    with closing(get_conn()) as conn:
        cap = _iso_to_compact(date_iso) if date_iso else "99999999"
        latest = conn.execute(
            "SELECT MAX(trade_date) d FROM market_limit_tushare WHERE trade_date<=?",
            (cap,),
        ).fetchone()["d"]
        if not latest:
            return {"trade_date": date_iso or "", "sentiment": None,
                    "rotation": None, "high_risk": [],
                    "reason": "本地涨停日档为空（等待 tushare 收档）"}

        day_rows = conn.execute("""
            SELECT trade_date, COUNT(*) pool, MAX(streak) top_streak,
                   SUM(CASE WHEN streak>=2 THEN 1 ELSE 0 END) lianban
            FROM market_limit_tushare
            WHERE trade_date<=? GROUP BY trade_date
            ORDER BY trade_date DESC LIMIT ?
        """, (latest, WINDOW_DAYS)).fetchall()
        stats_rows = [
            {"date": _compact_to_iso(r["trade_date"]), "pool": r["pool"],
             "top_streak": r["top_streak"], "lianban": r["lianban"]}
            for r in reversed(day_rows)
        ]
        window_isos = [r["date"] for r in stats_rows]

        pool_counts: dict[str, dict[str, int]] = {}
        # market_limit_pool_details.trade_date 是 ISO、tushare 日档是 compact，
        # 两表上界须各自换算（P2-1 顺手补：此查询此前同样无上界）
        for r in conn.execute("""
            SELECT trade_date, direction, COUNT(*) cnt FROM market_limit_pool_details
            WHERE trade_date >= ? AND trade_date <= ? GROUP BY trade_date, direction
        """, (window_isos[0], _compact_to_iso(latest))):
            pool_counts.setdefault(r["trade_date"], {})[r["direction"]] = r["cnt"]
        days = build_daily_stats(stats_rows, pool_counts)

        rot_start = window_isos[-ROTATION_DAYS]
        # 上界=latest（2026-09-18 P2-1）：看历史日时库内已有更新的交易日，
        # 无上界会把「未来」列进矩阵，聚集/消散标签按今天而非查看日计算
        rot_rows = conn.execute("""
            SELECT trade_date, industry, COUNT(*) cnt FROM market_limit_tushare
            WHERE trade_date >= ? AND trade_date <= ? GROUP BY trade_date, industry
        """, (_iso_to_compact(rot_start), latest)).fetchall()
        rot_dates = sorted({_compact_to_iso(r["trade_date"]) for r in rot_rows})
        counts_by_industry: dict[str, dict[str, int]] = {}
        for r in rot_rows:
            iso = _compact_to_iso(r["trade_date"])
            counts_by_industry.setdefault(r["industry"] or "未知", {})[iso] = r["cnt"]
        rotation = build_rotation(counts_by_industry, rot_dates)

        ladder_rows = [
            dict(r) for r in conn.execute("""
                SELECT ts_code, name, industry, streak, turnover_rate, circ_mv_yi
                FROM market_limit_tushare WHERE trade_date=? AND streak>=2
            """, (latest,))
        ]
        detail_by_code: dict[str, dict] = {}
        latest_iso = _compact_to_iso(latest)
        for r in conn.execute("""
            SELECT ts_code, payload FROM market_limit_pool_details
            WHERE direction='up' AND trade_date=?
        """, (latest_iso,)):
            try:
                payload = json.loads(r["payload"] or "{}")
            except (TypeError, ValueError):
                continue
            detail_by_code[r["ts_code"]] = {
                "open_count": payload.get("open_count"),
                "first_limit_time": payload.get("first_limit_time"),
            }
        high_risk = build_high_risk(ladder_rows, detail_by_code)

    last, prev_day = days[-1], (days[-2] if len(days) >= 2 else None)
    streak_delta = (last["top_streak"] - prev_day["top_streak"]) if prev_day else None
    return {
        "trade_date": latest_iso,
        "sentiment": {
            "pool": last["pool"], "top_streak": last["top_streak"],
            "lianban": last["lianban"], "broken": last["broken"],
            "broken_rate": last["broken_rate"], "streak_delta": streak_delta,
            "days": days,
            "source_note": "池量/高度/连板=tushare 日档；炸板率=东财池（缺档日为空）",
        },
        "rotation": rotation,
        "high_risk": high_risk,
    }


if __name__ == "__main__":
    import json as _json
    import sys

    print(_json.dumps(get_opening_dashboard(sys.argv[1] if len(sys.argv) > 1 else None),
                      ensure_ascii=False, indent=2))
