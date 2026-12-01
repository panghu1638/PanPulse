"""转折窗口首板观察池（2026-10-17 立项，rule_version=1）。

大佬依据：淘股吧语料（偶特慢慢 43 交易日统计等）——新龙首板/二板诞生在
情绪转折窗口（冰转暖/二冰/共振强阳）；混沌期首板高度大打折扣。

数据全部来自既有源（market_pulse_history + 东财涨跌停池），零新上游。
"""
from __future__ import annotations

import json
import logging
from contextlib import closing
from datetime import datetime, timedelta

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from db import get_conn

logger = logging.getLogger("turning_point_pool")

router = APIRouter()

# ---------------- 规则常量（design.md §2 固化，改动必须升版本重算） ----------------
RULE_VERSION = 1
ICE_UP_RATIO_MAX = 0.35       # 冰点：红盘占比 ≤ 0.35
WARM_UP_RATIO_MIN = 0.50      # 冰转暖：冰点次日红盘占比 ≥ 0.50
RESONANT_UP_RATIO_MIN = 0.65  # 共振强阳：红盘占比 ≥ 0.65
BROKEN_RATE_MAX = 0.30        # 炸板率 < 0.30 才算转折窗口
MIN_STAT_DAYS = 20            # 攒样本期门槛：转折日累计 ≥ 20 才出统计结论
HISTORY_LIMIT = 10

TURN_TYPE_LABELS = {
    "ice_warm": "冰转暖",
    "two_ice": "二冰",
    "resonant_up": "共振强阳",
}


# ---------------- 存储 ----------------

def _ensure_tables(conn) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS turning_point_days (
          trade_date TEXT PRIMARY KEY,
          is_turning INTEGER NOT NULL,
          turn_type TEXT NOT NULL DEFAULT '',
          rule_version INTEGER NOT NULL,
          factors TEXT NOT NULL DEFAULT '{}',
          created_at TEXT DEFAULT (datetime('now','localtime'))
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS turning_point_pool (
          trade_date TEXT NOT NULL,
          ts_code TEXT NOT NULL,
          name TEXT NOT NULL DEFAULT '',
          industry TEXT NOT NULL DEFAULT '',
          first_limit_time TEXT,
          open_pct REAL,
          outcome TEXT NOT NULL DEFAULT 'pending',
          next_date TEXT,
          next_streak INTEGER,
          updated_at TEXT DEFAULT (datetime('now','localtime')),
          PRIMARY KEY (trade_date, ts_code)
        )
        """
    )
    conn.commit()


# ---------------- 因子计算 ----------------

def _up_ratio(row: dict) -> float | None:
    total = (row.get("up") or 0) + (row.get("flat") or 0) + (row.get("down") or 0)
    if total <= 0:
        return None
    return (row.get("up") or 0) / total


def _broken_rate(trade_date_compact: str) -> float | None:
    """炸板率 = broken / (涨停 + 炸板)。东财 broken 池计数（带既有缓存）。"""
    try:
        import tushare_client as tc

        up_count = tc._get_eastmoney_limit_pool(trade_date_compact, "up")["count"]
        broken_count = tc._get_eastmoney_limit_pool(trade_date_compact, "broken")["count"]
    except Exception:
        logger.warning("炸板率原料获取失败 %s", trade_date_compact, exc_info=True)
        return None
    denom = up_count + broken_count
    if denom <= 0:
        return None
    return broken_count / denom


def _classify_turn(today: dict, prev: dict, broken_rate: float | None) -> tuple[bool, str, dict]:
    """design.md §2 规则 v1。返回 (is_turning, turn_type, factors)。"""
    u_t, u_p = _up_ratio(today), _up_ratio(prev)
    h_t = today.get("highest_board")
    h_p = prev.get("highest_board")
    factors = {
        "up_ratio": round(u_t, 4) if u_t is not None else None,
        "up_ratio_prev": round(u_p, 4) if u_p is not None else None,
        "highest_board": h_t,
        "highest_board_prev": h_p,
        "broken_rate": round(broken_rate, 4) if broken_rate is not None else None,
        "thresholds": {
            "ice_up_ratio_max": ICE_UP_RATIO_MAX,
            "warm_up_ratio_min": WARM_UP_RATIO_MIN,
            "resonant_up_ratio_min": RESONANT_UP_RATIO_MIN,
            "broken_rate_max": BROKEN_RATE_MAX,
        },
    }
    if u_t is None or u_p is None:
        factors["skip_reason"] = "breadth_missing"
        return False, "", factors
    if h_t is None or h_p is None:
        factors["skip_reason"] = "height_missing"
        return False, "", factors
    if broken_rate is None:
        factors["skip_reason"] = "broken_rate_missing"
        return False, "", factors

    is_ice_today = u_t <= ICE_UP_RATIO_MAX
    is_ice_prev = u_p <= ICE_UP_RATIO_MAX
    if is_ice_prev and u_t >= WARM_UP_RATIO_MIN:
        turn_type = "ice_warm"
    elif is_ice_today and is_ice_prev:
        turn_type = "two_ice"
    elif u_t >= RESONANT_UP_RATIO_MIN and (h_t or 0) >= (h_p or 0):
        turn_type = "resonant_up"
    else:
        turn_type = ""
    is_turning = bool(turn_type) and broken_rate < BROKEN_RATE_MAX
    factors["turn_type_matched"] = turn_type
    factors["broken_gate_passed"] = broken_rate < BROKEN_RATE_MAX
    return is_turning, (turn_type if is_turning else ""), factors


# ---------------- 判定 + 入池 ----------------

def _pulse_rows(trade_dates_iso: list[str]) -> dict[str, dict]:
    try:
        import market_pulse

        return market_pulse._read_rows(trade_dates_iso)
    except Exception:
        logger.warning("market_pulse 读取失败", exc_info=True)
        return {}


def _record_day(conn, trade_date_iso: str, is_turning: bool, turn_type: str, factors: dict) -> None:
    conn.execute(
        """
        INSERT INTO turning_point_days (trade_date, is_turning, turn_type, rule_version, factors)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(trade_date) DO UPDATE SET
          is_turning=excluded.is_turning,
          turn_type=excluded.turn_type,
          rule_version=excluded.rule_version,
          factors=excluded.factors
        """,
        (trade_date_iso, int(is_turning), turn_type, RULE_VERSION,
         json.dumps(factors, ensure_ascii=False)),
    )


def _fill_pool(conn, trade_date_iso: str) -> int:
    """转折日首板入池（up 池 streak==1 全量）。返回入池行数，非转折日返回 -1。"""
    import tushare_client as tc

    trade_date_compact = trade_date_iso.replace("-", "")
    pool = tc.get_market_limit_pool(trade_date_iso, direction="up", limit=1000)
    first_boards = [s for s in pool.get("stocks", []) if (s.get("streak") or 1) == 1]
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    for stock in first_boards:
        conn.execute(
            """
            INSERT INTO turning_point_pool
              (trade_date, ts_code, name, industry, first_limit_time, open_pct, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(trade_date, ts_code) DO UPDATE SET
              name=excluded.name,
              industry=excluded.industry,
              first_limit_time=excluded.first_limit_time,
              open_pct=excluded.open_pct,
              updated_at=excluded.updated_at
            """,
            (trade_date_iso, stock.get("ts_code") or "", stock.get("name") or "",
             stock.get("industry") or "", stock.get("first_limit_time"),
             stock.get("open_pct"), now),
        )
    return len(first_boards)


def refresh_day(trade_date_iso: str) -> dict:
    """判定某交易日是否转折窗口并落库；转折日同步入池首板。幂等。"""
    import tushare_client as tc

    trade_date_compact = trade_date_iso.replace("-", "")
    dates = tc._get_recent_trade_dates(trade_date_compact, 4)
    if not dates:
        return {"status": "degraded", "reason": "trade_calendar_unavailable"}
    iso_dates = [tc._format_date(td) for td in dates]
    target_iso = iso_dates[-1]
    if target_iso != trade_date_iso:
        return {"status": "degraded", "reason": "not_a_trade_date"}
    rows = _pulse_rows(iso_dates[-2:] if len(iso_dates) >= 2 else [])
    if len(rows) < 2:
        return {"status": "degraded", "reason": "pulse_history_missing"}
    today, prev = rows[iso_dates[-1]], rows[iso_dates[-2]]
    broken = _broken_rate(trade_date_compact)
    is_turning, turn_type, factors = _classify_turn(today, prev, broken)
    with closing(get_conn()) as conn:
        _ensure_tables(conn)
        _record_day(conn, target_iso, is_turning, turn_type, factors)
        pool_size = _fill_pool(conn, target_iso) if is_turning else -1
        conn.commit()
    return {
        "status": "ok",
        "trade_date": target_iso,
        "is_turning": is_turning,
        "turn_type": turn_type,
        "factors": factors,
        "pool_size": pool_size,
    }


# ---------------- 结算 ----------------

def _settle_pending(conn) -> int:
    """历史 pending 池的次日结算：对齐交易日历，缺数据即停（宁缺毋滥）。"""
    import tushare_client as tc

    pending = conn.execute(
        "SELECT DISTINCT trade_date FROM turning_point_pool WHERE outcome='pending'"
    ).fetchall()
    settled = 0
    for (trade_date_iso,) in pending:
        # 对齐交易日历：目标日之后最近的一个交易日（东财日历口径）
        try:
            following = tc._get_recent_trade_dates(
                (datetime.strptime(trade_date_iso, "%Y-%m-%d") + timedelta(days=10)).strftime("%Y%m%d"),
                30,
            )
            next_candidates = [d for d in following if d > trade_date_iso.replace("-", "")]
            next_td = next_candidates[0] if next_candidates else None
        except Exception:
            next_td = None
        if not next_td:
            continue
        next_iso = tc._format_date(next_td)
        try:
            next_pool = tc.get_market_limit_pool(next_iso, direction="up", limit=1000)
        except Exception:
            logger.warning("次日涨停池获取失败 %s", next_iso, exc_info=True)
            continue  # 数据缺失：保持 pending，下次再试
        streak_map = {
            str(s.get("ts_code")): int(s.get("streak") or 1)
            for s in next_pool.get("stocks", [])
        }
        if not streak_map:
            continue  # 空池=数据未就绪（如请求日即次日盘前），不动
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        rows = conn.execute(
            "SELECT ts_code FROM turning_point_pool WHERE trade_date=? AND outcome='pending'",
            (trade_date_iso,),
        ).fetchall()
        for (ts_code,) in rows:
            if ts_code in streak_map:
                streak = streak_map[ts_code]
                outcome = "promoted" if streak >= 2 else "failed"
                conn.execute(
                    "UPDATE turning_point_pool SET outcome=?, next_date=?, next_streak=?, updated_at=? "
                    "WHERE trade_date=? AND ts_code=?",
                    (outcome, next_iso, streak, now, trade_date_iso, ts_code),
                )
                settled += 1
            else:
                # 次日池非空但该票不在 → 未晋级（含炸板/断板情形）
                conn.execute(
                    "UPDATE turning_point_pool SET outcome='failed', next_date=?, updated_at=? "
                    "WHERE trade_date=? AND ts_code=?",
                    (next_iso, now, trade_date_iso, ts_code),
                )
                settled += 1
    return settled


# ---------------- 视图 ----------------

def get_pool_view(date_iso: str | None = None) -> dict:
    import tushare_client as tc

    try:
        target_compact = tc.resolve_calendar_trade_date(date_iso or None)
    except Exception:
        target_compact = tc.resolve_trade_date(date_iso or None)
    target_iso = tc._format_date(target_compact)

    with closing(get_conn()) as conn:
        _ensure_tables(conn)
        # 目标日未判定过（或规则升级）→ 先判定（幂等）
        day_row = conn.execute(
            "SELECT is_turning, turn_type, rule_version, factors FROM turning_point_days "
            "WHERE trade_date=?",
            (target_iso,),
        ).fetchone()
        if day_row is None or day_row[2] != RULE_VERSION:
            refresh_day(target_iso)
            day_row = conn.execute(
                "SELECT is_turning, turn_type, rule_version, factors FROM turning_point_days "
                "WHERE trade_date=?",
                (target_iso,),
            ).fetchone()
        settled = _settle_pending(conn)
        conn.commit()

        turning_count = int(conn.execute(
            "SELECT COUNT(*) FROM turning_point_days WHERE is_turning=1 AND rule_version=?",
            (RULE_VERSION,),
        ).fetchone()[0])
        phase = "collecting" if turning_count < MIN_STAT_DAYS else "statistical"

        rows_raw = conn.execute(
            "SELECT ts_code, name, industry, first_limit_time, open_pct, outcome, next_streak "
            "FROM turning_point_pool WHERE trade_date=? ORDER BY first_limit_time",
            (target_iso,),
        ).fetchall()
        rows = [
            {
                "ts_code": r[0], "name": r[1], "industry": r[2],
                "first_limit_time": r[3], "open_pct": r[4],
                "outcome": r[5], "next_streak": r[6],
            }
            for r in rows_raw
        ]
        # 池总体晋级率 = 全部转折日累计口径（design.md §4-3），非单日
        agg = conn.execute(
            "SELECT SUM(CASE WHEN outcome='promoted' THEN 1 ELSE 0 END), "
            "SUM(CASE WHEN outcome IN ('promoted','failed') THEN 1 ELSE 0 END) "
            "FROM turning_point_pool"
        ).fetchone()
        promoted_all, evaluated_all = int(agg[0] or 0), int(agg[1] or 0)
        pool_pct = round(promoted_all / evaluated_all * 100, 1) if evaluated_all >= MIN_STAT_DAYS else None

        baseline = None
        if phase == "statistical":
            turning_dates = [r[0] for r in conn.execute(
                "SELECT trade_date FROM turning_point_days WHERE is_turning=1 "
                "AND rule_version=? ORDER BY trade_date DESC LIMIT ?",
                (RULE_VERSION, MIN_STAT_DAYS),
            ).fetchall()]
            if turning_dates:
                pulse_rows = _pulse_rows(turning_dates)
                rates = [float(p["promotion_rate"]) for p in pulse_rows.values()
                         if p.get("promotion_rate") is not None]
                if rates:
                    baseline = round(sum(rates) / len(rates), 1)

        history_raw = conn.execute(
            "SELECT d.trade_date, d.turn_type, "
            "SUM(CASE WHEN p.outcome='promoted' THEN 1 ELSE 0 END), "
            "SUM(CASE WHEN p.outcome='failed' THEN 1 ELSE 0 END), "
            "SUM(CASE WHEN p.outcome='pending' THEN 1 ELSE 0 END) "
            "FROM turning_point_days d LEFT JOIN turning_point_pool p "
            "ON p.trade_date=d.trade_date "
            "WHERE d.is_turning=1 AND d.rule_version=? "
            "GROUP BY d.trade_date ORDER BY d.trade_date DESC LIMIT ?",
            (RULE_VERSION, HISTORY_LIMIT),
        ).fetchall()
        history = [
            {"trade_date": h[0], "turn_type": h[1], "turn_type_label": TURN_TYPE_LABELS.get(h[1], h[1]),
             "promoted": int(h[2] or 0), "failed": int(h[3] or 0), "pending": int(h[4] or 0),
             "pool_size": int(h[2] or 0) + int(h[3] or 0) + int(h[4] or 0)}
            for h in history_raw
        ]

        is_turning = bool(day_row[0]) if day_row else False
        turn_type = str(day_row[1]) if day_row else ""
        try:
            factors = json.loads(day_row[3]) if day_row else {}
        except Exception:
            factors = {}

    return {
        "trade_date": target_iso,
        "rule_version": RULE_VERSION,
        "is_turning": is_turning,
        "turn_type": turn_type,
        "turn_type_label": TURN_TYPE_LABELS.get(turn_type, ""),
        "factors": factors,
        "phase": phase,
        "turning_day_count": turning_count,
        "min_stat_days": MIN_STAT_DAYS,
        "settled_this_call": settled,
        # collecting 期恒 null——修正案3：小样本不出统计结论
        "pool_promotion_pct": pool_pct if phase == "statistical" else None,
        "baseline_promotion_pct": baseline,
        "rows": rows,
        "history": history,
        "status": "ok",
    }


@router.get("/turning-point-pool")
def turning_point_pool_endpoint(
    date: str = Query(None, description="YYYY-MM-DD，默认最近交易日"),
):
    """转折窗口首板观察池视图（懒判定+懒结算，幂等）。"""
    try:
        return get_pool_view(date)
    except Exception:
        logger.exception("转折窗口观察池读取失败")
        return JSONResponse(
            status_code=200,
            content={"status": "degraded", "reason": "internal_error",
                     "rows": [], "history": [], "phase": "collecting",
                     "turning_day_count": 0},
        )


if __name__ == "__main__":  # 手动运维入口
    import sys

    target = sys.argv[1] if len(sys.argv) > 1 else None
    print(json.dumps(get_pool_view(target), ensure_ascii=False, indent=1))
