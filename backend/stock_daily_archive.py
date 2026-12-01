"""全市场日线日档存档：stock_daily_archive（trade_date × ts_code 的裸 high/low/close + adj_factor）。

为什么需要：V形反转·右坡确认器(#23)的形状判据要「120日峰 × 40日谷 × 峰前
60日身份」≈ 200 根 K 线的全市场面板——逐日现拉 400 次 tushare 调用会撞错峰
链单套 600s 上限，且次日全量重拉纯浪费。本模块按日增量入库（每个新交易日
2 次调用：daily + adj_factor），扫描时整窗读出、在内存按个股最新因子归一成
qfq 口径；价格或因子缺失时抛错重试，不使用裸价替代复权价。

模式同 market_limit_tushare 日档（时点数据资产，可回看）。保留窗口
KEEP_WINDOW=205 个交易日，超出自动裁剪，稳态规模 ≈ 110 万行。
日档未发布完整（<MIN_DAY_ROWS）时抛 RuntimeError——错峰链不记账、下轮
重试（#22 moneyflow 半份守卫同语义：拿半份数据记账是静默漏票）。
"""
from __future__ import annotations

import logging
from contextlib import closing

import pandas as pd

import tushare_client as tc
from db import get_conn
from screener_base import ScanDataUnavailable

logger = logging.getLogger(__name__)

KEEP_WINDOW = 205        # 保留交易日数（判据窗口 120+60+缓冲）
MIN_DAY_ROWS = 4000      # 全市场日档发布完整性下限（整市场 ~5400 行，<4000=发布中）

_DAILY_FIELDS = "ts_code,trade_date,high,low,close"
_ADJ_FIELDS = "ts_code,adj_factor"


def _ensure_table(conn) -> None:
    conn.execute(
        """CREATE TABLE IF NOT EXISTS stock_daily_archive (
            trade_date TEXT NOT NULL,
            ts_code    TEXT NOT NULL,
            high REAL, low REAL, close REAL, adj_factor REAL,
            PRIMARY KEY (trade_date, ts_code)
        )"""
    )
    conn.commit()


def archived_dates(*, complete_only: bool = False) -> list[str]:
    """已入库交易日；同步时仅把行数、价格和因子均有效的日期视为已完成。"""
    having = ""
    params = ()
    if complete_only:
        valid = " AND ".join(f"{c} > 0 AND {c} < ?" for c in ("high", "low", "close", "adj_factor"))
        having = f"HAVING COUNT(*) >= ? AND SUM(CASE WHEN {valid} THEN 1 ELSE 0 END) = COUNT(*)"
        params = (MIN_DAY_ROWS, *(float("inf"),) * 4)
    with closing(get_conn()) as conn:
        _ensure_table(conn)
        rows = conn.execute(
            f"SELECT trade_date FROM stock_daily_archive GROUP BY trade_date {having} ORDER BY trade_date",
            params,
        ).fetchall()
    return [str(r["trade_date"]) for r in rows]


def _fetch_day(td_compact: str) -> pd.DataFrame:
    """单日全市场 daily × adj_factor 合并帧（列：ts_code/trade_date/high/low/close/adj_factor）。"""
    daily = tc.pro.daily(trade_date=td_compact, fields=_DAILY_FIELDS)
    if daily is None or len(daily) < MIN_DAY_ROWS:
        count = 0 if daily is None else len(daily)
        raise ScanDataUnavailable(f"全市场日线未发布完整（{td_compact} 仅 {count} 行），等待重试")
    if daily["ts_code"].isna().any() or daily["ts_code"].duplicated().any():
        raise ScanDataUnavailable(f"日线股票代码缺失或重复（{td_compact}），等待重试")
    if not daily["trade_date"].astype(str).eq(td_compact).all():
        raise ScanDataUnavailable(f"日线日期与目标日不符（{td_compact}），等待重试")
    try:
        adj = tc.pro.adj_factor(trade_date=td_compact, fields=_ADJ_FIELDS)
    except Exception as exc:
        raise ScanDataUnavailable(f"复权因子获取失败（{td_compact}），等待重试") from exc
    if adj is None or adj.empty:
        raise ScanDataUnavailable(f"复权因子未发布（{td_compact}），等待重试")
    frame = daily.astype({"ts_code": str, "trade_date": str})
    try:
        frame = frame.merge(
            adj.astype({"ts_code": str})[["ts_code", "adj_factor"]],
            on="ts_code", how="left", validate="one_to_one",
        )
    except (KeyError, ValueError) as exc:
        raise ScanDataUnavailable(f"复权因子格式异常（{td_compact}），等待重试") from exc
    columns = ["high", "low", "close", "adj_factor"]
    values = frame[columns].apply(pd.to_numeric, errors="coerce")
    if not (values.gt(0) & values.lt(float("inf"))).all().all():
        raise ScanDataUnavailable(f"日线价格或复权因子缺失/无效（{td_compact}），等待重试")
    frame[columns] = values
    return frame


def sync_archive_through(td_compact: str, *, full_backfill_days: int = KEEP_WINDOW) -> dict:
    """把 (已有档期, td_compact] 缺失的交易日逐日入库并裁剪窗口。

    表为空时按 full_backfill_days 全量回填（一次性，装机/重建场景）。
    历史日和当日均须通过行数、价格及复权因子校验；已有不完整日档重新获取。
    任一天不可用都抛错，由错峰链不记账重试，避免把缺失历史当作无信号。
    """
    cal = tc.pro.trade_cal(exchange="SSE", end_date=td_compact, limit=full_backfill_days * 3)
    if cal is None or cal.empty:
        raise ScanDataUnavailable(f"交易日历不可用（{td_compact}），等待重试")
    open_days = sorted(
        set(cal[(cal["is_open"] == 1) & (cal["cal_date"] <= td_compact)]["cal_date"].astype(str))
    )[-full_backfill_days:]
    if len(open_days) != full_backfill_days or open_days[-1] != td_compact:
        raise ScanDataUnavailable(f"交易日历未覆盖目标窗口（{td_compact}），等待重试")
    have = set(archived_dates(complete_only=True))
    missing = [d for d in open_days if d not in have]
    if not missing:
        return {"added_days": 0, "rows": 0}

    total_rows = 0
    with closing(get_conn()) as conn:
        _ensure_table(conn)
        for d in missing:
            frame = _fetch_day(d)
            conn.execute("DELETE FROM stock_daily_archive WHERE trade_date = ?", (d,))
            conn.executemany(
                """INSERT OR REPLACE INTO stock_daily_archive
                   (trade_date, ts_code, high, low, close, adj_factor)
                   VALUES (?,?,?,?,?,?)""",
                [
                    (d, str(r.ts_code), float(r.high), float(r.low),
                     float(r.close), float(r.adj_factor))
                    for r in frame.itertuples()
                ],
            )
            total_rows += len(frame)
        if missing:
            cutoff = open_days[0]
            conn.execute(
                "DELETE FROM stock_daily_archive WHERE trade_date < ?", (cutoff,)
            )
        conn.commit()
    logger.info("daily_archive_synced through=%s added_days=%d rows=%d",
                td_compact, len(missing), total_rows)
    return {"added_days": len(missing), "rows": total_rows}


def load_panel(last_n_days: int = KEEP_WINDOW, *, end_date: str | None = None) -> pd.DataFrame:
    """截至 end_date 最近 last_n_days 个已入库交易日；缺省读取最新窗口。"""
    dates = archived_dates()
    if end_date is not None:
        dates = [d for d in dates if d <= end_date]
    if not dates:
        return pd.DataFrame(columns=["trade_date", "ts_code", "high", "low", "close", "adj_factor"])
    cutoff = dates[-min(last_n_days, len(dates))]
    with closing(get_conn()) as conn:
        _ensure_table(conn)
        rows = conn.execute(
            """SELECT trade_date, ts_code, high, low, close, adj_factor
               FROM stock_daily_archive WHERE trade_date >= ? AND trade_date <= ? ORDER BY trade_date""",
            (cutoff, dates[-1]),
        ).fetchall()
    return pd.DataFrame(
        [tuple(r) for r in rows],
        columns=["trade_date", "ts_code", "high", "low", "close", "adj_factor"],
    )


if __name__ == "__main__":
    import sys, json as _json

    date = sys.argv[1] if len(sys.argv) > 1 else tc.resolve_trade_date(None, force=True)
    print(_json.dumps(sync_archive_through(str(date)), ensure_ascii=False))
