"""调度链健康账本（P0-4，2026-11-03 全局优化路线图：静默失败可观测）。

背景：main.py lifespan 拉起 10 个常驻调度循环（+1 个一次性 warmup），全部
except-continue——设计上「不中断调度」，但归档链/判词链连续失败数日无人
知晓（intraday_alerts 只覆盖行情三族断供，scan_state_store 只覆盖选股
错峰链）。本模块把「每轮跑没跑成」落库成可观测账本：

- scheduler_runs 表：每链 last_ok_at / last_fail_at / consecutive_failures /
  last_error（截断 500 字）；
- 连败 ≥3 → 只对盘中链复用 intraday_alerts 持久化告警通道推飞书（同链同日
  只一次，由 intraday_alert_state 的 (trade_date, alert_key) 唯一键保证）；
  盘后归档/判词链失败不推——收盘后上游数据没发布、没提取成功属正常状态
  （2026-11-18 用户拍板），账本照记、页面照显示，不打扰；
- record_* 自身任何异常吞掉只记日志——健康账本绝不让调度循环崩；
- GET /api/health/schedulers：全部链快照 + stale（last_ok_at 超过预期
  周期 2 倍；周期表为本模块单源常量）。
"""
from __future__ import annotations

import logging
from contextlib import closing
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi import APIRouter

from db import get_conn

logger = logging.getLogger(__name__)

router = APIRouter()

_CN_TZ = ZoneInfo("Asia/Shanghai")
ALERT_THRESHOLD = 3          # 连败 ≥3 推飞书
# 只报警盘中链（2026-11-18 用户拍板：盘后数据未发布/未提取成功属正常，不推）
ALERT_CHAINS = frozenset({
    "intraday_snapshot",
    "limit_pool_self_capture",
    "watch_outflow_alert",
    "watch_feishu_alerts",
    "smart_money_buy_watch",
})
# 2026-12-09 L2 进化审 P0-1：仅在盘中交易窗运行的调度链集合；
# 非交易时段末次正常收工且无连败时置 state="idle"（休眠），不计入 stale 停摆。
INTRADAY_ONLY_CHAINS = frozenset({
    "intraday_snapshot",
    "limit_pool_self_capture",
    "watch_outflow_alert",
    "watch_feishu_alerts",
    "smart_money_buy_watch",
    "sector_fund_lifecycle",
})
IDLE_MAX_AGE_HOURS = 96      # 覆盖周末+缓冲，超 4 天无 ok 仍视为停摆
ERROR_TEXT_CAP = 500         # last_error 截断
SUCCESS_WRITE_THROTTLE = 30  # 成功记账节流（秒）：循环 tick 密集不写放大

# 各链预期周期（分钟）——stale 判定 = last_ok_at 距今超过 2×周期。
# 拍板依据（2026-11-03 读各调度器源码）：错峰/归档链为收盘后 30 分钟级
# 重试节奏；盘中检查点 10 分钟档（盘后空转一轮仍算 ok tick）；判词/脉冲
# 链收盘后跑一轮 + 长休眠；龙虎榜盘后一次。
EXPECTED_PERIOD_MINUTES = {
    "close_snapshot": 35,
    "intraday_snapshot": 30,
    "limit_pool_self_capture": 35,
    "dragon_tiger": 120,
    "decision_state": 65,
    "market_verdict": 65,
    "signal_screener": 65,
    "limit_pool_archive": 35,
    "zt_tushare": 65,
    "watchlist_pool_sync": 65,
    "watch_outflow_alert": 65,
    "watch_feishu_alerts": 1,
    "smart_money_buy_watch": 10,
    "sector_fund_lifecycle": 10,
    # 2026-12-08 进化审 Wave 1：补齐 minute_archive（盘后每日归档，此前在快照中隐身）
    "minute_archive": 1440,
    # 2026-12-09 L2 进化审 P1-8：财经快讯后台轻轮询（工作日 5 分钟/夜间周末 15 分钟）
    "news_poll": 20,
}

_CREATE_SQL = """
CREATE TABLE IF NOT EXISTS scheduler_runs (
    chain               TEXT PRIMARY KEY,
    last_ok_at          TEXT,
    last_fail_at        TEXT,
    consecutive_failures INTEGER DEFAULT 0,
    last_error          TEXT DEFAULT '',
    updated_at          TEXT NOT NULL
)
"""


def _now_iso() -> str:
    return datetime.now(_CN_TZ).replace(microsecond=0).isoformat()


def _ensure_table(conn) -> None:
    conn.execute(_CREATE_SQL)


def record_success(chain: str) -> None:
    """一轮成功：清零连败 + 记 last_ok_at（30s 节流防写放大）。自身异常吞掉。"""
    try:
        with closing(get_conn()) as conn:
            _ensure_table(conn)
            row = conn.execute(
                "SELECT last_ok_at, consecutive_failures FROM scheduler_runs WHERE chain=?",
                (chain,),
            ).fetchone()
            now = _now_iso()
            if row and not int(row["consecutive_failures"] or 0):
                try:
                    last = datetime.fromisoformat(str(row["last_ok_at"] or ""))
                    if (datetime.now(_CN_TZ) - last).total_seconds() < SUCCESS_WRITE_THROTTLE:
                        return  # 连续成功且刚记过：跳过
                except ValueError:
                    pass
            conn.execute(
                """INSERT INTO scheduler_runs
                   (chain, last_ok_at, last_fail_at, consecutive_failures, last_error, updated_at)
                   VALUES (?, ?, NULL, 0, '', ?)
                   ON CONFLICT(chain) DO UPDATE SET
                     last_ok_at=excluded.last_ok_at,
                     consecutive_failures=0, last_error='',
                     updated_at=excluded.updated_at""",
                (chain, now, now),
            )
            conn.commit()
    except Exception:
        logger.exception("scheduler_health_record_success_failed chain=%s", chain)


def record_failure(chain: str, exc: BaseException) -> int:
    """一轮失败：连败 +1（返回连败数）；连败≥阈值走 intraday_alerts 告警
    落账通道（同链同日只推一次）。自身异常吞掉——调度循环绝不因健康账本崩溃。"""
    failures = 0
    try:
        with closing(get_conn()) as conn:
            _ensure_table(conn)
            row = conn.execute(
                "SELECT consecutive_failures FROM scheduler_runs WHERE chain=?",
                (chain,),
            ).fetchone()
            failures = (int(row["consecutive_failures"]) if row else 0) + 1
            now = _now_iso()
            conn.execute(
                """INSERT INTO scheduler_runs
                   (chain, last_ok_at, last_fail_at, consecutive_failures, last_error, updated_at)
                   VALUES (?, NULL, ?, ?, ?, ?)
                   ON CONFLICT(chain) DO UPDATE SET
                     last_fail_at=excluded.last_fail_at,
                     consecutive_failures=excluded.consecutive_failures,
                     last_error=excluded.last_error,
                     updated_at=excluded.updated_at""",
                (chain, now, failures,
                 f"{type(exc).__name__}: {exc}"[:ERROR_TEXT_CAP], now),
            )
            conn.commit()
    except Exception:
        logger.exception("scheduler_health_record_failure_failed chain=%s", chain)
        return failures
    if failures >= ALERT_THRESHOLD and chain in ALERT_CHAINS:
        _maybe_alert(chain, failures)
    return failures


def _maybe_alert(chain: str, failures: int) -> None:
    """连败达标 → 复用 intraday_alerts 持久化告警（不新建推送渠道）。

    同链同日只一次由 intraday_alert_state 的 (trade_date, alert_key)
    唯一键 + 状态机保证（已 sent/disabled 的 claim 直接幂等返回）。
    """
    try:
        import intraday_alerts

        today = datetime.now(_CN_TZ).date().isoformat()
        alert_key = f"scheduler_fail:{chain}"
        message = (
            f"【调度链连败】{chain} 已连续失败 {failures} 轮，"
            f"last_error 见 /api/health/schedulers —— 盘中链静默失败需人工核查"
        )
        claim = intraday_alerts._claim_alert(
            today, alert_key, level="severe", event_key=alert_key, message=message,
        )
        intraday_alerts._handle_claim(today, alert_key, claim)
    except Exception:
        logger.exception("scheduler_health_alert_failed chain=%s", chain)


def _is_trading_window(now: datetime) -> bool:
    if now.weekday() >= 5:
        return False
    minute = now.hour * 60 + now.minute
    return (9 * 60 + 20) <= minute < (15 * 60 + 15)


def _is_intraday_chain_active(chain: str, now: datetime) -> bool:
    if now.weekday() >= 5:
        return False
    minute = now.hour * 60 + now.minute
    if chain == "smart_money_buy_watch":
        return (10 * 60 + 20) <= minute < (14 * 60 + 5)
    return (9 * 60 + 20) <= minute < (15 * 60 + 15)


def scheduler_health_snapshot(now: datetime | None = None) -> dict:
    """全部链快照 + stale/idle/failing 名单。

    2026-12-09 L2 进化审 P0-1：盘中专属链在非交易时段且无连败时标记 state="idle"
    （休眠）并移出 stale，消除每日 15:00 后与周末的「6 条停摆」假告警。
    """
    current = (now or datetime.now(_CN_TZ))
    if current.tzinfo is None:
        current = current.replace(tzinfo=_CN_TZ)
    else:
        current = current.astimezone(_CN_TZ)
    trading_window = _is_trading_window(current)
    chains: list[dict] = []
    stale: list[str] = []
    idle: list[str] = []
    failing: list[str] = []
    try:
        with closing(get_conn()) as conn:
            _ensure_table(conn)
            rows = conn.execute(
                "SELECT chain, last_ok_at, last_fail_at, consecutive_failures, "
                "last_error, updated_at FROM scheduler_runs"
            ).fetchall()
    except Exception:
        logger.exception("scheduler_health_snapshot_failed")
        rows = []
    by_chain = {str(row["chain"]): row for row in rows}
    for chain, period_minutes in EXPECTED_PERIOD_MINUTES.items():
        row = by_chain.get(chain)
        is_intraday = chain in INTRADAY_ONLY_CHAINS
        failures = int(row["consecutive_failures"]) if row else 0
        entry = {
            "chain": chain,
            "expected_period_minutes": period_minutes,
            "schedule_mode": "intraday" if is_intraday else "continuous",
            "last_ok_at": str(row["last_ok_at"]) if row and row["last_ok_at"] else None,
            "last_fail_at": str(row["last_fail_at"]) if row and row["last_fail_at"] else None,
            "consecutive_failures": failures,
            "last_error": str(row["last_error"] or "") if row else "",
            "tracked": row is not None,
        }
        if failures > 0:
            failing.append(chain)
        if row and row["last_ok_at"]:
            try:
                last_ok = datetime.fromisoformat(str(row["last_ok_at"]))
                if last_ok.tzinfo is None:
                    last_ok = last_ok.replace(tzinfo=_CN_TZ)
                age = current - last_ok
                if is_intraday and not _is_intraday_chain_active(chain, current):
                    if failures == 0 and age <= timedelta(hours=IDLE_MAX_AGE_HOURS):
                        entry["stale"] = False
                        entry["state"] = "idle"
                        idle.append(chain)
                    else:
                        is_stale = age > timedelta(hours=IDLE_MAX_AGE_HOURS)
                        entry["stale"] = is_stale
                        entry["state"] = "failing" if failures > 0 else ("stale" if is_stale else "ok")
                        if is_stale:
                            stale.append(chain)
                else:
                    is_stale = age > timedelta(minutes=period_minutes * 2)
                    entry["stale"] = is_stale
                    entry["state"] = "failing" if failures > 0 else ("stale" if is_stale else "ok")
                    if is_stale:
                        stale.append(chain)
            except ValueError:
                entry["stale"] = None
                entry["state"] = "failing" if failures > 0 else "untracked"
        else:
            entry["stale"] = None
            entry["state"] = "failing" if failures > 0 else "untracked"
        chains.append(entry)
    return {
        "generated_at": current.replace(microsecond=0).isoformat(),
        "chains": chains,
        "stale": stale,
        "idle": idle,
        "failing": failing,
        "is_trading_window": trading_window,
        "alert_threshold": ALERT_THRESHOLD,
        "alert_chains": sorted(ALERT_CHAINS),
        "note": "盘中链在非交易时段无连败置 idle（休眠）不计 stale；活跃窗内超预期周期2倍置 stale",
    }


@router.get("/api/health/schedulers")
def get_scheduler_health():
    """部署/巡检端点：昨晚跑没跑一眼可见（P0-4 静默失败可观测）。"""
    return scheduler_health_snapshot()
