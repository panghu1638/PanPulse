"""全市场主力资金 7/20/60 日（2026-11-13 用户拍板用 Tushare）。

口径：
- 单一源 Tushare moneyflow(trade_date) 全市场逐股加总（单位亿）。主力=特大单+大单，
  散户=中单+小单；成交额=四档买入合计（同源自洽，不混其它成交额口径）。
- 与盘中节奏「全天资金分层曲线」(THS 四档) 方向一致、数值不同（分档阈值不同），
  两者不拼接：本模块只统计已收盘并已发布的交易日，盘中显示最新完整日。
- 一日一档 fail-closed：取数异常/半截档 → 只记 failed，绝不写 0；已 ready 的日不被失败重拉覆盖。
- 窗口内含缺档日 → 窗口值 null 并列出缺档；不跨缺档拼接。
- 只展示：不进闸链、不进信号账本；净占比另作市场 GPS 相似日的一维（参考用，net_ratio_by_date）
  与判词「主力资金确认离场」佐证文案（只增益文案，read_day）。
"""
from __future__ import annotations

import logging
import sqlite3
import time
from contextlib import closing
from datetime import datetime
from zoneinfo import ZoneInfo

import pandas as pd
from fastapi import APIRouter, Query

import db
import screener_base
import tushare_client as tc

logger = logging.getLogger(__name__)
router = APIRouter()

MIN_DAY_ROWS = 5000          # 全市场约 5580 只；15:30~17:00 逐批发布，低于此视为半截档
LOOKBACK = 60                # 补档与展示的交易日跨度
WINDOWS = (7, 20, 60)
PCTILE_MIN_SAMPLES = 20      # 分位样本不足 20 日不给分位
REQUEST_INTERVAL = 0.35
SYNC_DEADLINE_SECONDS = 300
SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")
_TIERS = ("elg", "lg", "md", "sm")


def _iso(compact: str) -> str:
    return f"{compact[:4]}-{compact[4:6]}-{compact[6:]}"


# ---------------- 存储 ----------------

def ensure_tables(conn) -> None:
    conn.execute(
        """CREATE TABLE IF NOT EXISTS market_main_fund_daily (
            trade_date TEXT PRIMARY KEY,
            status TEXT NOT NULL,
            rows INTEGER,
            elg_buy REAL, elg_sell REAL,
            lg_buy REAL, lg_sell REAL,
            md_buy REAL, md_sell REAL,
            sm_buy REAL, sm_sell REAL,
            reason TEXT,
            as_of TEXT NOT NULL
        )"""
    )


def _now() -> str:
    return datetime.now(SHANGHAI_TZ).isoformat(timespec="seconds")


def _fetch_moneyflow(trade_date: str) -> pd.DataFrame | None:
    return tc.pro.moneyflow(trade_date=trade_date)


def _trade_days(end: str, count: int) -> list[str]:
    return tc._get_recent_trade_dates(end, count)


def archive_day(trade_date: str) -> dict:
    """落一日全市场主力/散户四档买卖合计；任何缺陷只记 failed 并抛 ScanDataUnavailable。"""
    try:
        frame = _fetch_moneyflow(trade_date)
        rows = 0 if frame is None else len(frame)
        if rows < MIN_DAY_ROWS:
            raise ValueError(f"moneyflow 行数不足 {rows}（<{MIN_DAY_ROWS}，未发布或半截档）")
        sums = {}
        for tier in _TIERS:
            for side in ("buy", "sell"):
                col = f"{side}_{tier}_amount"
                sums[f"{tier}_{side}"] = round(float(pd.to_numeric(frame[col], errors="coerce").sum()) / 1e4, 4)
    except Exception as exc:
        with closing(db.get_conn()) as c, c:
            ensure_tables(c)
            # 已 ready 的日不被失败重拉覆盖（只在无档或原本 failed 时记 failed）
            c.execute(
                """INSERT INTO market_main_fund_daily (trade_date, status, rows, reason, as_of)
                   VALUES (?, 'failed', 0, ?, ?)
                   ON CONFLICT(trade_date) DO UPDATE SET reason=excluded.reason, as_of=excluded.as_of
                   WHERE market_main_fund_daily.status != 'ready'""",
                (trade_date, str(exc)[:200], _now()),
            )
        raise screener_base.ScanDataUnavailable(f"主力资金 {trade_date} 未就绪：{exc}") from exc

    with closing(db.get_conn()) as c, c:
        ensure_tables(c)
        c.execute(
            "INSERT OR REPLACE INTO market_main_fund_daily VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (trade_date, "ready", rows, *(sums[f"{t}_{s}"] for t in _TIERS for s in ("buy", "sell")), None, _now()),
        )
    # 2026-12-08 Wave 4：主力资金 17:25 落库后失效判词与 GPS 缓存，防止 15:15 预热的假 repair 缓存固化
    try:
        import market_gps
        import market_verdict

        market_verdict.invalidate_verdict_cache()
        market_gps.invalidate_gps_cache()
    except Exception:
        logger.debug("main_fund_cache_invalidation_skipped", exc_info=True)
    return {"trade_date": trade_date, "rows": rows}


def _ready_days(conn) -> set[str]:
    ensure_tables(conn)
    return {r[0] for r in conn.execute("SELECT trade_date FROM market_main_fund_daily WHERE status='ready'")}


def sync_main_fund_today(compact: str) -> dict:
    """收盘调度链入口：先试当日，再在时限内由新到旧补最近 LOOKBACK 交易日缺档；
    当日未就绪时补档照跑，最后再抛错让链下轮重试。"""
    start = time.monotonic()
    calendar = _trade_days(compact, LOOKBACK)
    with closing(db.get_conn()) as c:
        ready = _ready_days(c)
    added = 0
    today_error: screener_base.ScanDataUnavailable | None = None
    if compact not in ready:
        try:
            archive_day(compact)
            ready.add(compact)
            added += 1
        except screener_base.ScanDataUnavailable as exc:
            today_error = exc
    for td in reversed([d for d in calendar if d not in ready and d != compact]):
        if time.monotonic() - start > SYNC_DEADLINE_SECONDS:
            break
        try:
            time.sleep(REQUEST_INTERVAL)
            archive_day(td)
            ready.add(td)
            added += 1
        except Exception:
            logger.warning("main_fund_backfill_failed date=%s", td, exc_info=True)
    if today_error is not None:
        raise today_error
    return {
        "date": _iso(compact), "added": added,
        "missing": sum(1 for d in calendar if d not in ready),
    }


# ---------------- 读取（只读） ----------------

def _day_view(compact: str, row) -> dict:
    if row is None:
        return {"date": _iso(compact), "main_buy": None, "main_sell": None, "main_net": None,
                "elg_net": None, "lg_net": None, "retail_net": None, "turnover": None, "net_ratio_pct": None}
    main_buy = row["elg_buy"] + row["lg_buy"]
    main_sell = row["elg_sell"] + row["lg_sell"]
    main_net = main_buy - main_sell
    turnover = main_buy + row["md_buy"] + row["sm_buy"]
    return {
        "date": _iso(compact),
        "main_buy": round(main_buy, 2), "main_sell": round(main_sell, 2), "main_net": round(main_net, 2),
        "elg_net": round(row["elg_buy"] - row["elg_sell"], 2),
        "lg_net": round(row["lg_buy"] - row["lg_sell"], 2),
        "retail_net": round(row["md_buy"] + row["sm_buy"] - row["md_sell"] - row["sm_sell"], 2),
        "turnover": round(turnover, 2),
        "net_ratio_pct": round(100 * main_net / turnover, 2) if turnover > 0 else None,
    }


_TIER_COLS = tuple(f"{t}_{side}" for t in _TIERS for side in ("buy", "sell"))


def net_ratio_by_date(conn) -> dict[str, float]:
    """市场 GPS 主力维的单点口径（2026-11-13）：{YYYY-MM-DD: 主力净占比%}，只取 ready 行；
    表不存在返回空（GPS 按缺维降级）。口径与 _day_view.net_ratio_pct 同一函数。"""
    try:
        rows = conn.execute(
            f"SELECT trade_date, {', '.join(_TIER_COLS)} FROM market_main_fund_daily WHERE status='ready'"
        ).fetchall()
    except sqlite3.OperationalError:
        return {}
    out: dict[str, float] = {}
    for row in rows:
        view = _day_view(str(row[0]), dict(zip(_TIER_COLS, tuple(row)[1:])))
        if view["net_ratio_pct"] is not None:
            out[view["date"]] = view["net_ratio_pct"]
    return out


def read_day(date_iso: str) -> dict | None:
    """单日 ready 档视图（判词「主力资金确认离场」佐证用）；无档 / failed / 无表返回 None。"""
    compact = date_iso.replace("-", "")
    try:
        with closing(db.get_conn()) as conn:
            row = conn.execute(
                f"SELECT {', '.join(_TIER_COLS)} FROM market_main_fund_daily WHERE trade_date=? AND status='ready'",
                (compact,),
            ).fetchone()
    except sqlite3.OperationalError:
        return None
    return None if row is None else _day_view(compact, dict(zip(_TIER_COLS, tuple(row))))


def _window(days: list[dict], n: int) -> dict:
    span = days[-n:]
    gaps = [d["date"] for d in span if d["main_net"] is None]
    if len(span) < n or gaps:
        return {"days": n, "net": None, "buy": None, "sell": None, "ratio_pct": None, "gaps": gaps}
    net = sum(d["main_net"] for d in span)
    turnover = sum(d["turnover"] for d in span)
    return {
        "days": n,
        "net": round(net, 2),
        "buy": round(sum(d["main_buy"] for d in span), 2),
        "sell": round(sum(d["main_sell"] for d in span), 2),
        "ratio_pct": round(100 * net / turnover, 2) if turnover > 0 else None,
        "gaps": [],
    }


def build_flow(requested: str) -> dict:
    """requested: YYYYMMDD。只读归档表；窗口终点=不晚于 requested 的最新完整日。"""
    calendar = [d for d in _trade_days(requested, LOOKBACK + 10) if d <= requested]
    with closing(db.get_conn()) as c:
        ensure_tables(c)
        rows = {
            r["trade_date"]: r for r in c.execute(
                "SELECT * FROM market_main_fund_daily WHERE status='ready' AND trade_date<=?", (requested,),
            )
        }
    base = {"requested_date": _iso(requested), "source": "tushare_moneyflow", "unit": "亿"}
    end = max((d for d in calendar if d in rows), default=None)
    if end is None:
        return {**base, "status": "unavailable", "trade_date": None,
                "detail": "主力资金档为空，等待收盘调度回填"}

    span = [d for d in calendar if d <= end][-LOOKBACK:]
    days = [_day_view(d, rows.get(d)) for d in span]
    gaps = [d["date"] for d in days if d["main_net"] is None]
    nets = [d["main_net"] for d in days if d["main_net"] is not None]
    latest = days[-1]["main_net"]
    pctile = (
        round(100 * sum(1 for v in nets if v <= latest) / len(nets), 1)
        if len(nets) >= PCTILE_MIN_SAMPLES else None
    )
    stale = end != requested
    return {
        **base,
        "status": "partial" if stale or gaps or len(days) < LOOKBACK else "ready",
        "trade_date": _iso(end),
        "stale": stale,
        "gaps": gaps,
        "days": days,
        "windows": {str(n): _window(days, n) for n in WINDOWS},
        "pctile_60": pctile,
        "pctile_samples": len(nets),
    }


@router.get("/market/main-fund-flow")
def main_fund_flow_endpoint(date: str = Query(None, description="YYYY-MM-DD，默认最近交易日")):
    try:
        requested = date.replace("-", "") if date else tc.resolve_trade_date(None)
        return build_flow(requested)
    except Exception:
        logger.exception("全市场主力资金读取失败")
        return {"status": "unavailable", "trade_date": None, "detail": "全市场主力资金暂不可用"}
