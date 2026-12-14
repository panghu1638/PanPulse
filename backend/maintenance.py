"""数据库维护：启动时做保留期清理，防止快照/龙虎榜等可再生数据无限膨胀。

reviews.db 里两类数据的保留策略不同：
- 复盘记录（reviews / review_pool / radar_signals 等）是用户的不可再生数据，永不清理；
- 行情快照与抓取记录（盘中板块快照、涨停池、龙虎榜等）可由调度器重新抓取，
  只需保留功能回看窗口所需的历史，过期即删。
"""
from __future__ import annotations

import logging
import sqlite3
from contextlib import closing

from config import DB_PATH

logger = logging.getLogger(__name__)

# --- 保留窗口参数（集中定义；改窗口只动这里的常量） -----------------------
# 天眼流（10-01-skyeye-feed，docs/工作台2.0愿景-2026-10）要做可回放的全市场
# 异动时间线：竞价明细（market_sector_snapshots 里 source=thsdk_auction_wencai
# 行，~4000 只个股/日）与盘中板块快照（eastmoney_sector_fund_flow 检查点）是
# 唯一的历史源，滚动清理蒸发一天就永久缺档一天。12 → 180 交易日（约 8 个月
# 回放窗）。磁盘代价实测见任务 notes：稳态约 +0.45GB（SQLite 可接受）。
SECTOR_SNAPSHOT_KEEP_TRADE_DATES = 180
# 三池 5 分钟桶：天眼流的涨停/炸板/回封事件明细在这套桶里逐日计算（封单流水
# 2026-08 起入库），同样要可回放 → 15 → 60 交易日（每日约 0.3MB，60 日约 17MB）。
LIMIT_SNAPSHOT_KEEP_TRADE_DATES = 60
# 涨停池收盘终态明细：消费方只回看近 10 日（mainline_pullback LIMIT 1200≈10
# 日），天眼流事件来自上面的盘中桶而非终态档，维持 15 日现状。
LIMIT_POOL_DETAIL_KEEP_TRADE_DATES = 15
# 同花顺行业收盘快照：降级兜底只取最近一份（watchlist_monitor / market_sources
# 的 THS fallback），无回放需求，维持 15 日现状。
SECTOR_SCREENER_SNAPSHOT_KEEP_TRADE_DATES = 15
# 龙虎榜原始记录 14.5 万行是最大行数来源，战绩统计只需近一年。席位显微镜
# （10-01-seat-scope）的查询窗口上限引用此常量（seat_scope.MAX_WINDOW_DAYS），
# 改这里两个消费方一起走，不在读者侧复制数字。
DRAGON_TIGER_KEEP_DAYS = 365

# (表, 日期列, 保留的最近交易日个数)。按「表中实际出现过的交易日」倒序保留，
# 节假日空档不占名额；天数留足功能回看窗口的余量。
_KEEP_TRADE_DATES = [
    # 盘中节奏读当前日全部检查点 + 前 10 个交易日的收盘快照（market_sources）；
    # 窗口见上方常量注释（180 = 天眼流回放窗）
    ("market_sector_snapshots", "trade_date", SECTOR_SNAPSHOT_KEEP_TRADE_DATES),
    # 涨停池 5 分钟桶，前端只做当日与隔日对比（limitPoolDiff）；60 = 天眼流回放窗
    ("market_limit_snapshots", "trade_date", LIMIT_SNAPSHOT_KEEP_TRADE_DATES),
    ("market_limit_pool_details", "trade_date", LIMIT_POOL_DETAIL_KEEP_TRADE_DATES),
    # 板块异动选股器的当日快照（sector_screener）
    ("sector_snapshots", "trade_date", SECTOR_SCREENER_SNAPSHOT_KEEP_TRADE_DATES),
]

# (表, 日期列, 保留自然日数)。按日期字符串截断，简单直接。
_KEEP_DAYS = [
    # 龙虎榜原始记录（席位级明细/个股汇总/采集账）共用一个保留窗，见上方常量注释
    ("dragon_tiger_records", "trade_date", DRAGON_TIGER_KEEP_DAYS),
    ("dragon_tiger_stocks", "trade_date", DRAGON_TIGER_KEEP_DAYS),
    ("dragon_tiger_capture_log", "trade_date", DRAGON_TIGER_KEEP_DAYS),
    # 板块雷达历史 payload 每行约 200KB，回测/对比用近两个月足够
    ("sector_radar_history", "trade_date", 60),
    # 2026-12-08 Wave 4：淘股吧盘中题材每分钟快照已膨胀至 120MB/26万行，补齐 30 自然日保留窗
    ("tgb_intraday_themes", "trade_date", 30),
]

_VACUUM_ROW_THRESHOLD = 1000


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=? LIMIT 1",
        (table,),
    ).fetchone()
    return row is not None


def _delete_keep_trade_dates(conn: sqlite3.Connection, table: str, date_col: str, keep: int) -> int:
    if not _table_exists(conn, table):
        return 0
    dates = [
        row[0] for row in conn.execute(
            f"SELECT DISTINCT [{date_col}] FROM [{table}] ORDER BY [{date_col}] DESC"
        )
    ]
    if len(dates) <= keep:
        return 0
    # dates 降序：第 keep 个（dates[keep-1]）是保留窗口里最旧的一天，删严格更早的
    cutoff = dates[keep - 1]
    cursor = conn.execute(
        f"DELETE FROM [{table}] WHERE [{date_col}] < ?", (cutoff,)
    )
    return cursor.rowcount


def _delete_keep_days(conn: sqlite3.Connection, table: str, date_col: str, days: int) -> int:
    if not _table_exists(conn, table):
        return 0
    from datetime import date, timedelta

    cutoff = (date.today() - timedelta(days=days)).isoformat()
    cursor = conn.execute(
        f"DELETE FROM [{table}] WHERE [{date_col}] < ?", (cutoff,)
    )
    return cursor.rowcount


def run_retention_cleanup() -> dict[str, int]:
    """按保留期删除过期快照；删除量超过阈值时顺带 VACUUM 回收磁盘空间。

    在 main.lifespan 里、后台调度器启动之前调用——此刻没有并发写入，
    VACUUM 不会与业务写事务互相阻塞。
    """
    deleted: dict[str, int] = {}
    total = 0
    with closing(sqlite3.connect(DB_PATH)) as conn:
        conn.execute("PRAGMA busy_timeout=10000")
        for table, date_col, keep in _KEEP_TRADE_DATES:
            removed = _delete_keep_trade_dates(conn, table, date_col, keep)
            if removed:
                deleted[table] = removed
                total += removed
        for table, date_col, days in _KEEP_DAYS:
            removed = _delete_keep_days(conn, table, date_col, days)
            if removed:
                deleted[table] = removed
                total += removed
        conn.commit()
        if total >= _VACUUM_ROW_THRESHOLD:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            conn.execute("VACUUM")
    if deleted:
        logger.info("retention_cleanup removed=%s vacuum=%s", deleted, total >= _VACUUM_ROW_THRESHOLD)
    return deleted
