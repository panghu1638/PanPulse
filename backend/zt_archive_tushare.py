"""tushare 涨停日档：stk_limit 涨停价 + daily 收盘 + daily_basic 换手/流通市值。

东财涨停池(push2ex)回看窗口只有约两周，limit_pool_details 的 16:05 存档一旦
断供（服务当晚不在场、接口抽风）当天数据就永久缺失——2026-08-26 实证缺口。
本模块用 tushare 全量日线按交易所涨停价精确判定（close == up_limit），承担：
1. 每日收盘第二份独立存档（17:30，防东财断供）；
2. 调度循环自动补漏：发现 BACKFILL_START 起的历史缺口逐日回填，
   服务晚间不在场错过的日子重启后自动补上（连板数随回填链式续算）；
3. CLI 一次性回填入口：python zt_archive_tushare.py backfill [起始日compact]。

口径：close == up_limit 判定收盘涨停（交易所口径，ST 5%/主板 10%/创科 20%/
北交 30% 全兼容）；上市首日等无涨跌幅限制日 up_limit 为空自然排除。
字段比东财池少（无首封时间/开板数/封单/概念），定位是数据备份与连板复盘，
选股器运行时仍读 limit_pool_details，两边互不依赖。
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from contextlib import closing
from datetime import datetime
from zoneinfo import ZoneInfo

from db import get_conn
import scheduler_health  # P0-4：调度链健康账本（静默失败可观测）
from pyutil import scheduler_may_run

logger = logging.getLogger(__name__)

_CN_TZ = ZoneInfo("Asia/Shanghai")
START_MINUTE = 17 * 60 + 30       # 17:30 起可跑（tushare 日线此时必已发布）
DAY_SLEEP_SECONDS = 0.22          # tushare 限流间隔
BACKFILL_START = "20260701"       # 历史回填/补漏扫描起点（7 月缺口实证补齐）
STREAK_LOOKBACK_DAYS = 40         # 连板回看窗口（超过 30 连板不存在）

_CREATE_SQL = """
CREATE TABLE IF NOT EXISTS market_limit_tushare (
  trade_date TEXT NOT NULL,
  ts_code TEXT NOT NULL,
  name TEXT,
  industry TEXT,
  close REAL,
  pct_chg REAL,
  amount_yi REAL,
  turnover_rate REAL,
  circ_mv_yi REAL,
  streak INTEGER NOT NULL DEFAULT 1,
  updated_at TEXT NOT NULL,
  PRIMARY KEY (trade_date, ts_code)
)
"""

_stock_basic_cache: list | None = None


# ---------------- 纯规则（单测入口） ----------------

def is_limit_close(close: float, up_limit: float | None) -> bool:
    """收盘价 == 当日涨停价（交易所精确口径，0.001 容差）。up_limit 空/0 排除。"""
    if not up_limit or up_limit <= 0 or not close:
        return False
    return abs(close - up_limit) < 0.001


def streak_from_history(ts_code: str, prior_days_desc: list[str],
                        codes_by_date: dict[str, set[str]]) -> int:
    """从历史档期数连续涨停天数：从最近一个 prior 日往回逐日查该码是否在档。

    prior_days_desc=按降序的此前交易日列表；codes_by_date=各交易日已档代码集合。
    """
    streak = 1
    for d in prior_days_desc:
        if ts_code in codes_by_date.get(d, set()):
            streak += 1
        else:
            break
    return streak


# ---------------- 数据访问 ----------------

def _ensure_table(conn) -> None:
    conn.execute(_CREATE_SQL)
    conn.commit()


def _stock_basic():
    global _stock_basic_cache
    if _stock_basic_cache is None:
        import tushare_client as tc

        df = tc.pro.stock_basic(exchange="", list_status="L",
                                fields="ts_code,name,industry")
        _stock_basic_cache = {
            str(r.ts_code): (str(r.name or ""), str(r.industry or ""))
            for r in df.itertuples()
        }
    return _stock_basic_cache


def _prior_trade_days(compact: str, limit: int = STREAK_LOOKBACK_DAYS) -> list[str]:
    import tushare_client as tc

    cal = tc.pro.trade_cal(exchange="SSE", is_open="1",
                           end_date=compact, limit=limit + 1)
    days = sorted(cal["cal_date"].astype(str).tolist())
    return [d for d in days if d < compact][-limit:]


def _archived_codes_by_date(days: list[str]) -> dict[str, set[str]]:
    if not days:
        return {}
    with closing(get_conn()) as conn:
        _ensure_table(conn)
        ph = ",".join("?" * len(days))
        rows = conn.execute(
            f"SELECT trade_date, ts_code FROM market_limit_tushare WHERE trade_date IN ({ph})",
            days,
        ).fetchall()
    by_date: dict[str, set[str]] = {d: set() for d in days}
    for r in rows:
        by_date.setdefault(r["trade_date"], set()).add(r["ts_code"])
    return by_date


def fetch_tushare_day(compact: str) -> list[dict]:
    """拉单日三接口并判定收盘涨停，返回待入库行（不含 streak）。"""
    import tushare_client as tc

    lim = tc.pro.stk_limit(trade_date=compact)[["ts_code", "up_limit"]]
    daily = tc.pro.daily(trade_date=compact)[["ts_code", "close", "pct_chg", "amount"]]
    basic = tc.pro.daily_basic(trade_date=compact)[["ts_code", "turnover_rate", "circ_mv"]]
    up = dict(zip(lim.ts_code, lim.up_limit))
    tr = dict(zip(basic.ts_code, basic.turnover_rate))
    mv = dict(zip(basic.ts_code, basic.circ_mv))
    names = _stock_basic()
    rows = []
    for r in daily.itertuples():
        code = str(r.ts_code)
        ul = up.get(code)
        if not is_limit_close(float(r.close), float(ul) if ul is not None else None):
            continue
        name, industry = names.get(code, ("", ""))
        rows.append({
            "ts_code": code, "name": name, "industry": industry,
            "close": float(r.close), "pct_chg": round(float(r.pct_chg or 0), 2),
            "amount_yi": round(float(r.amount or 0) / 1e5, 2),
            "turnover_rate": round(float(tr.get(code) or 0), 2),
            "circ_mv_yi": round(float(mv.get(code) or 0) / 1e4, 1),
        })
    return rows


def archive_tushare_day(compact: str) -> dict:
    """单日全量替换存档（含连板数），返回落库家数等摘要。幂等可重跑。

    注意：若回改历史日期，其后各日的 streak 会失真——应从该日起重跑 backfill。
    """
    rows = fetch_tushare_day(compact)
    prior_days = _prior_trade_days(compact)
    history = _archived_codes_by_date(prior_days)
    prior_days_desc = list(reversed(prior_days))
    with closing(get_conn()) as conn:
        _ensure_table(conn)
        conn.execute("DELETE FROM market_limit_tushare WHERE trade_date=?", (compact,))
        for r in rows:
            streak = streak_from_history(r["ts_code"], prior_days_desc, history)
            conn.execute(
                """INSERT INTO market_limit_tushare
                   (trade_date, ts_code, name, industry, close, pct_chg, amount_yi,
                    turnover_rate, circ_mv_yi, streak, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,datetime('now','localtime'))""",
                (compact, r["ts_code"], r["name"], r["industry"], r["close"],
                 r["pct_chg"], r["amount_yi"], r["turnover_rate"], r["circ_mv_yi"],
                 streak),
            )
        conn.commit()
    return {"date": compact, "archived": len(rows)}


def missing_days(start_compact: str = BACKFILL_START,
                 end_compact: str | None = None) -> list[str]:
    """档期内无存档的交易日（升序）。end 缺省=今天。"""
    import tushare_client as tc

    end = end_compact or datetime.now(_CN_TZ).strftime("%Y%m%d")
    cal = tc.pro.trade_cal(exchange="SSE", is_open="1",
                           start_date=start_compact, end_date=end)
    days = sorted(cal["cal_date"].astype(str).tolist())
    with closing(get_conn()) as conn:
        _ensure_table(conn)
        ph = ",".join("?" * len(days)) if days else "''"
        rows = conn.execute(
            f"SELECT DISTINCT trade_date FROM market_limit_tushare WHERE trade_date IN ({ph})",
            days,
        ).fetchall()
    have = {r["trade_date"] for r in rows}
    return [d for d in days if d not in have]


def backfill(start_compact: str = BACKFILL_START, end_compact: str | None = None) -> dict:
    """逐日回填缺口（升序，幂等跳过已有档），返回摘要。"""
    days = missing_days(start_compact, end_compact)
    done, failed = [], []
    for i, d in enumerate(days, 1):
        for attempt in range(3):
            try:
                result = archive_tushare_day(d)
                done.append(d)
                logger.info("zt_tushare_backfilled date=%s archived=%s (%s/%s)",
                            d, result["archived"], i, len(days))
                break
            except Exception as exc:
                logger.warning("zt_tushare_backfill_retry date=%s attempt=%s err=%s",
                               d, attempt + 1, str(exc)[:80])
                time.sleep(1.5 * (attempt + 1))
        else:
            failed.append(d)
        time.sleep(DAY_SLEEP_SECONDS)
    return {"missing": len(days), "done": len(done), "failed": failed}


# ---------------- 调度 ----------------

_last_run_compact = ""


def _scheduler_may_run(now: datetime) -> bool:
    return scheduler_may_run(now, START_MINUTE)


async def run_zt_tushare_scheduler(stop_event: asyncio.Event) -> None:
    """17:30 起每个交易日存档一次；启动时先补漏（服务晚间缺席错过的日子）。"""
    global _last_run_compact
    try:
        await asyncio.wait_for(stop_event.wait(), timeout=30)
        return
    except asyncio.TimeoutError:
        pass
    # 启动补漏：BACKFILL_START 起的缺口（含昨天服务缺席的），失败不阻塞调度循环
    try:
        summary = await asyncio.wait_for(
            asyncio.to_thread(backfill), timeout=1800,
        )
        if summary["missing"]:
            logger.info("zt_tushare_startup_backfill=%s", json.dumps(summary, ensure_ascii=False))
    except Exception:
        logger.exception("zt_tushare_startup_backfill_failed")
    while not stop_event.is_set():
        try:
            now = datetime.now(_CN_TZ)
            if _scheduler_may_run(now):
                import tushare_client as tc

                compact = tc.resolve_trade_date(None, force=True)
                # 不看当天是否已有档：盘后过早的启动补漏可能写入不全（11-04 16:11 写 115 家，
                # 17:31 重跑 123 家），全量替换幂等，且后续回填和结算都依赖这一步
                if compact and _last_run_compact != compact \
                        and not tc.awaiting_today_bar(now, compact):
                    result = await asyncio.wait_for(
                        asyncio.to_thread(archive_tushare_day, compact),
                        timeout=600,
                    )
                    if not result["archived"]:
                        raise RuntimeError(f"zt_tushare_empty_archive date={compact}")
                    _last_run_compact = compact
                    logger.info("zt_tushare_archive_done date=%s result=%s", compact, result)
                    # 推送台账次日表现回填（2026-10-09）：tushare 日线刚落库正是
                    # 数据源就绪时刻；缺次日档的行（今日推送）留空，明日调度自动补
                    try:
                        import watchlist_push
                        import json as _json

                        summary = await asyncio.wait_for(
                            asyncio.to_thread(watchlist_push.backfill_next_day_returns),
                            timeout=300,
                        )
                        if summary.get("filled"):
                            logger.info("push_ledger_backfill=%s", _json.dumps(summary))
                    except Exception:
                        logger.exception("push_ledger_backfill_failed")
                    # 盘中判词台账 T+1 开盘口径结算（2026-11-03）：同一时刻日线就绪；
                    # 未到 T+1/停牌的行留空，下次调度自动补
                    try:
                        import pull_trap_verdict
                        from db import get_conn as _get_conn

                        verdict_summary = await asyncio.wait_for(
                            asyncio.to_thread(pull_trap_verdict.settle_verdicts, _get_conn),
                            timeout=300,
                        )
                        if verdict_summary.get("settled"):
                            logger.info("verdict_ledger_settle=%s", verdict_summary)
                    except Exception:
                        logger.exception("verdict_ledger_settle_failed")
                    # 持仓结论台账 T+1/T+3 开盘口径结算（2026-11-11 P3）：同上，未到期留空下次补
                    try:
                        import position_verdict
                        from db import get_conn as _get_conn

                        position_summary = await asyncio.wait_for(
                            asyncio.to_thread(position_verdict.settle_conclusions, _get_conn),
                            timeout=300,
                        )
                        if position_summary.get("settled"):
                            logger.info("position_ledger_settle=%s", position_summary)
                    except Exception:
                        logger.exception("position_ledger_settle_failed")
                    # 持仓主力撤退提醒台账 T+1 开盘口径结算（2026-11-10）：同上，未到期留空下次补
                    try:
                        import watch_outflow_alert
                        from db import get_conn as _get_conn

                        outflow_summary = await asyncio.wait_for(
                            asyncio.to_thread(watch_outflow_alert.settle_ledger, _get_conn),
                            timeout=300,
                        )
                        if outflow_summary.get("settled"):
                            logger.info("outflow_ledger_settle=%s", outflow_summary)
                    except Exception:
                        logger.exception("outflow_ledger_settle_failed")
                    # 板块资金生命周期台账 T+1 开盘口径结算（2026-11-22）：同上，未到期留空下次补
                    try:
                        import sector_fund_lifecycle
                        from db import get_conn as _get_conn

                        lifecycle_summary = await asyncio.wait_for(
                            asyncio.to_thread(sector_fund_lifecycle.settle_ledger, _get_conn),
                            timeout=300,
                        )
                        if lifecycle_summary.get("settled"):
                            logger.info("sector_lifecycle_ledger_settle=%s", lifecycle_summary)
                    except Exception:
                        logger.exception("sector_lifecycle_ledger_settle_failed")
                    # 弱市·止跌吸筹影子台账（2026-11-23）：T+10 走完才结算，未到期留空下次补
                    try:
                        import weak_market_accumulation_screener as _wma

                        weak_settled = await asyncio.wait_for(
                            asyncio.to_thread(_wma.settle_ledger), timeout=300,
                        )
                        if weak_settled:
                            logger.info("weak_accum_ledger_settle=%s", weak_settled)
                    except Exception:
                        logger.exception("weak_accum_ledger_settle_failed")
                await asyncio.to_thread(scheduler_health.record_success, "zt_tushare")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("zt_tushare_archive_failed")
            await asyncio.to_thread(scheduler_health.record_failure, "zt_tushare", exc)
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=600)
        except asyncio.TimeoutError:
            continue


if __name__ == "__main__":
    import sys

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    arg = sys.argv[1] if len(sys.argv) > 1 else "backfill"
    if arg == "backfill":
        start = sys.argv[2] if len(sys.argv) > 2 else BACKFILL_START
        print(json.dumps(backfill(start), ensure_ascii=False))
    else:
        print(json.dumps(archive_tushare_day(arg), ensure_ascii=False))
