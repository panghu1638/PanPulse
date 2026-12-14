"""涨停池明细逐日存档：收盘后把当日三池最终态全量落库。

东财 push2ex 池接口对历史日期的回看窗口不承诺（2026-08-22 实测近一周
可回看，更早未知）。存档让「历史日期梯队明细回看」不再依赖接口留存量：
/market/limit-pool 在显式历史日期拉取失败或空池时回退读这里的存档。

口径：与接口响应同构（每票一行 JSON payload，含 up 池概念富化后的
board_display/concept/concept_count），(trade_date, direction) 整组全量
替换——盘中池间漂移（炸板回封等）以收盘终态为准，不做增量合并。
"""
from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
from contextlib import closing
from datetime import datetime
from zoneinfo import ZoneInfo

from db import get_conn
import scheduler_health  # P0-4：调度链健康账本（静默失败可观测）
from pyutil import scheduler_may_run

logger = logging.getLogger(__name__)

_CN_TZ = ZoneInfo("Asia/Shanghai")
_DIRECTIONS = ("up", "down", "broken")

_CREATE_SQL = """
CREATE TABLE IF NOT EXISTS market_limit_pool_details (
  trade_date TEXT NOT NULL,
  direction TEXT NOT NULL,
  ts_code TEXT NOT NULL,
  payload TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  PRIMARY KEY (trade_date, direction, ts_code)
)
"""


def _ensure_table(conn) -> None:
    conn.execute(_CREATE_SQL)
    conn.commit()


def archive_pool(trade_date_iso: str, direction: str, stocks: list[dict]) -> int:
    """(trade_date, direction) 全量替换存档，返回落库家数。

    空列表也落（清掉旧存档），保证重跑/重放以最新终态为准。
    """
    if direction not in _DIRECTIONS:
        return 0
    rows = [
        (trade_date_iso, direction, str(stock.get("ts_code") or ""),
         json.dumps(stock, ensure_ascii=False))
        for stock in stocks
        if stock.get("ts_code")
    ]
    with closing(get_conn()) as conn:
        _ensure_table(conn)
        conn.execute(
            "DELETE FROM market_limit_pool_details WHERE trade_date=? AND direction=?",
            (trade_date_iso, direction),
        )
        conn.executemany(
            """
            INSERT INTO market_limit_pool_details (trade_date, direction, ts_code, payload, updated_at)
            VALUES (?, ?, ?, ?, datetime('now','localtime'))
            """,
            rows,
        )
        conn.commit()
    return len(rows)


def load_pool(trade_date_iso: str, direction: str) -> list[dict] | None:
    """读存档；该 (日期, 方向) 无任何记录返回 None（与空池存档区分）。

    排序复刻接口口径：连板数降序、成交额降序。行业名过认知归一
    （cognitive_industry）：老存档的截断名（汽车零部）与Ⅱ后缀（中药Ⅱ）、
    煤炭/钢铁归并在读取时统一补齐，board_display 与旧行业同值时同步改写
    （概念富化改判过的 board_display 不动）。
    """
    with closing(get_conn()) as conn:
        try:
            cursor = conn.execute(
                "SELECT payload FROM market_limit_pool_details WHERE trade_date=? AND direction=?",
                (trade_date_iso, direction),
            )
        except sqlite3.OperationalError:
            return None  # 表未建（存档任务从未跑过）
        payloads = cursor.fetchall()
    if not payloads:
        return None
    # 位置索引：兼容生产 Row factory 与裸 tuple 连接
    stocks = [json.loads(row[0]) for row in payloads]
    import tushare_client as tc

    for stock in stocks:
        old = str(stock.get("industry") or "")
        new = tc.cognitive_industry(
            str(stock.get("symbol") or stock.get("ts_code") or ""), old, trade_date_iso,
        )
        if new != old:
            if stock.get("board_display") == old:
                stock["board_display"] = new
            stock["industry"] = new
    stocks.sort(key=lambda s: (-int(s.get("streak") or 1), -float(s.get("amount_yi") or 0)))
    return stocks


def sync_archive_day(trade_date_compact: str) -> dict[str, int]:
    """拉取某交易日三池明细并落存档（up 池走接口同款概念富化）。

    调度器与回填脚本共用。东财断供的日期抛 ValueError，由调用方决定跳过/重试。
    """
    import tushare_client as tc
    from stocks_api import _assign_digest_boards, _overlay_limit_pool_boards

    td_iso = f"{trade_date_compact[:4]}-{trade_date_compact[4:6]}-{trade_date_compact[6:]}"
    counts: dict[str, int] = {}
    for direction in _DIRECTIONS:
        pool = tc.get_market_limit_pool(td_iso, direction, 1000)
        if direction == "up":
            _overlay_limit_pool_boards(pool)
        _assign_digest_boards(pool, direction)  # 定格分组随收盘终态落档
        counts[direction] = archive_pool(td_iso, direction, pool.get("stocks") or [])
    logger.info("limit_pool_detail_archived date=%s up=%s down=%s broken=%s",
                td_iso, counts.get("up"), counts.get("down"), counts.get("broken"))
    return counts


# ---------------- 收盘后调度 ----------------

ARCHIVE_START_MINUTE = 16 * 60 + 5   # 16:05 起可跑（15:00 后池终态早已定格）
ARCHIVE_TIMEOUT_SECONDS = 300        # 三池拉取 + 富化 + 落库上限


def _run_grouping_audit_report(td_iso: str) -> str | None:
    """收盘后跑分组自适配审查（含同花顺对照）并写报告；供调度线程调用。"""
    import audit_digest_grouping

    return audit_digest_grouping.run_and_report(td_iso, with_ths=True)

_last_run_compact = ""               # 进程内存记账；重启后重跑一次幂等无害


def _scheduler_may_run(now: datetime) -> bool:
    # 周末随时可跑（compact=周五，已记账则跳过）
    return scheduler_may_run(now, ARCHIVE_START_MINUTE)


async def run_limit_pool_archive_scheduler(stop_event: asyncio.Event) -> None:
    """每个新交易日收盘后把涨停池明细终态存档一次；失败 5 分钟后重试。

    awaiting_today_bar 不单独拦：日线未发布时 compact 停在上一日，
    上一日已记账直接跳过，发布后自然切到当日——与选股器错峰链同语义。
    """
    global _last_run_compact
    try:
        await asyncio.wait_for(stop_event.wait(), timeout=55)
        return
    except asyncio.TimeoutError:
        pass
    while not stop_event.is_set():
        try:
            now = datetime.now(_CN_TZ)
            if _scheduler_may_run(now):
                import tushare_client as tc

                compact = tc.resolve_trade_date(None, force=True)
                if compact and _last_run_compact != compact and not tc.awaiting_today_bar(now, compact):
                    result = await asyncio.wait_for(
                        asyncio.to_thread(sync_archive_day, compact),
                        timeout=ARCHIVE_TIMEOUT_SECONDS,
                    )
                    _last_run_compact = compact
                    logger.info("limit_pool_detail_archive_done date=%s result=%s", compact, result)
                    # 分组自适配审查（同花顺对照）：收盘存档完成后自动跑、落
                    # 报告文件，晚间复盘会话读报告决定要不要加认知表；失败不阻断
                    try:
                        td_iso = f"{compact[:4]}-{compact[4:6]}-{compact[6:]}"
                        report = await asyncio.to_thread(
                            _run_grouping_audit_report, td_iso,
                        )
                        if report:
                            logger.info("digest_grouping_audit_report=%s", report)
                    except Exception:
                        logger.exception("digest_grouping_audit_report_failed date=%s", compact)
                await asyncio.to_thread(scheduler_health.record_success, "limit_pool_archive")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("limit_pool_detail_archive_failed")
            await asyncio.to_thread(scheduler_health.record_failure, "limit_pool_archive", exc)
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=300)
        except asyncio.TimeoutError:
            continue
