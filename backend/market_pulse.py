"""市场脉搏历史：把每个交易日的核心情绪指标持久化，供脉搏时间轴与判词验收使用。

数据分两种来源：
- overview：当日市场概览生成时同步落库，字段与页面展示完全一致；
- backfill：历史日期按可获得的行情与涨停池数据回溯估算，预案不含指数
  与杠杆风控覆盖，仅用于趋势与命中率参考。
"""

# PEP 604 注解（X | None）惰性化：线上 venv 3.12 原生支持，系统 python3.9
# 会在定义期求值报 TypeError（2026-10-17 统一根治，3.12 零行为变化）
from __future__ import annotations

import logging
import sqlite3

import db
from db import get_conn as db_get_conn
from datetime import datetime, time as dtime
from zoneinfo import ZoneInfo

from config import DB_PATH

logger = logging.getLogger(__name__)

_PULSE_FIELDS = (
    "trade_date", "up", "flat", "down", "amount_yi", "amount_percentile",
    "limit_up", "limit_down", "highest_board", "multi_board_count",
    "previous_limit_up_count", "promoted_count", "promotion_rate",
    "next_day_premium_pct", "premium_sample_count",
    "lianban_premium_pct", "lianban_sample_count",
    "operation_score",
    "phase", "phase_source", "plan_permission", "plan_label",
    "plan_max_position_pct", "plan_source", "data_source",
)


def _ensure_storage() -> None:
    conn = db_get_conn()
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS market_pulse_history (
            trade_date              TEXT PRIMARY KEY,
            up                      INTEGER NOT NULL DEFAULT 0,
            flat                    INTEGER NOT NULL DEFAULT 0,
            down                    INTEGER NOT NULL DEFAULT 0,
            amount_yi               REAL,
            amount_percentile       REAL,
            limit_up                INTEGER,
            limit_down              INTEGER,
            highest_board           INTEGER,
            multi_board_count       INTEGER,
            previous_limit_up_count INTEGER,
            promoted_count          INTEGER,
            promotion_rate          REAL,
            next_day_premium_pct    REAL,
            premium_sample_count    INTEGER NOT NULL DEFAULT 0,
            lianban_premium_pct     REAL,
            lianban_sample_count    INTEGER NOT NULL DEFAULT 0,
            operation_score         INTEGER,
            phase                   TEXT DEFAULT '',
            phase_source            TEXT DEFAULT '',
            plan_permission         TEXT DEFAULT '',
            plan_label              TEXT DEFAULT '',
            plan_max_position_pct   INTEGER,
            plan_source             TEXT DEFAULT '',
            data_source             TEXT DEFAULT '',
            updated_at              TEXT DEFAULT (datetime('now','localtime'))
        )
        """
    )
    # 老表迁移（2026-10-17 连板溢价细分）：CREATE IF NOT EXISTS 不会给已有表加列，
    # 缺列时 ALTER 补上，历史行保持 NULL（回填或重算时自然填充）
    existing_cols = {
        row[1] for row in conn.execute("PRAGMA table_info(market_pulse_history)")
    }
    for col, ddl in (
        ("lianban_premium_pct", "REAL"),
        ("lianban_sample_count", "INTEGER NOT NULL DEFAULT 0"),
    ):
        if col not in existing_cols:
            conn.execute(
                f"ALTER TABLE market_pulse_history ADD COLUMN {col} {ddl}"
            )
    conn.commit()
    conn.close()


def _row_to_dict(row) -> dict:
    return dict(zip(_PULSE_FIELDS, row))


def _read_rows(trade_dates: list[str]) -> dict[str, dict]:
    if not trade_dates:
        return {}
    _ensure_storage()
    conn = db_get_conn()
    placeholders = ",".join("?" for _ in trade_dates)
    rows = conn.execute(
        f"SELECT {', '.join(_PULSE_FIELDS)} FROM market_pulse_history "
        f"WHERE trade_date IN ({placeholders})",
        trade_dates,
    ).fetchall()
    conn.close()
    return {row[0]: _row_to_dict(row) for row in rows}


def _upsert_row(row: dict) -> None:
    _ensure_storage()
    conn = db_get_conn()
    assignments = ", ".join(
        f"{field}=excluded.{field}" for field in _PULSE_FIELDS if field != "trade_date"
    )
    conn.execute(
        f"""
        INSERT INTO market_pulse_history ({', '.join(_PULSE_FIELDS)}, updated_at)
        VALUES ({', '.join('?' for _ in _PULSE_FIELDS)}, datetime('now','localtime'))
        ON CONFLICT(trade_date) DO UPDATE SET {assignments},
            updated_at=excluded.updated_at
        """,
        [row.get(field) for field in _PULSE_FIELDS],
    )
    conn.commit()
    conn.close()


def _read_recorded_phase(trade_date_iso: str) -> str | None:
    try:
        conn = db_get_conn()
        row = conn.execute(
            "SELECT phase FROM market_phase_history WHERE trade_date = ?",
            (trade_date_iso,),
        ).fetchone()
        conn.close()
        return str(row[0]) if row and row[0] else None
    except Exception:
        return None


def _estimate_phase(operation_score: int | None) -> str:
    if operation_score is None:
        return ""
    if operation_score < 42:
        return "退潮期"
    if operation_score < 58:
        return "混沌期"
    return "修复期"


def upsert_from_overview(result: dict) -> None:
    """市场概览生成后同步落库，保证当日脉搏数据与页面展示一致。"""
    relay = result.get("short_term_relay") or {}
    plan = result.get("tomorrow_plan") or {}
    _upsert_row({
        "trade_date": str(result.get("trade_date") or ""),
        "up": int(result.get("up") or 0),
        "flat": int(result.get("flat") or 0),
        "down": int(result.get("down") or 0),
        "amount_yi": result.get("amount_yi"),
        "amount_percentile": result.get("amount_percentile"),
        "limit_up": result.get("limit_up"),
        "limit_down": result.get("limit_down"),
        "highest_board": relay.get("highest_board"),
        "multi_board_count": relay.get("multi_board_count"),
        "previous_limit_up_count": relay.get("previous_limit_up_count"),
        "promoted_count": relay.get("promoted_count"),
        "promotion_rate": relay.get("promotion_rate"),
        "next_day_premium_pct": relay.get("next_day_premium_pct"),
        "premium_sample_count": int(relay.get("premium_sample_count") or 0),
        "lianban_premium_pct": relay.get("lianban_premium_pct"),
        "lianban_sample_count": int(relay.get("lianban_sample_count") or 0),
        "operation_score": result.get("operation_score"),
        "phase": str(result.get("suggested_emotion") or ""),
        "phase_source": "recorded",
        "plan_permission": str(plan.get("permission") or ""),
        "plan_label": str(plan.get("label") or ""),
        "plan_max_position_pct": plan.get("max_position_pct"),
        "plan_source": "overview",
        "data_source": "overview",
    })
    try:
        import market_verdict

        market_verdict.persist_live_verdict(result)
    except Exception:
        logger.exception("大盘判词落库失败")


def _compute_backfill_row(td: str, previous_td: str | None, prior_amounts: list[float]) -> dict:
    """按历史行情回溯一个交易日的脉搏指标。td/previous_td 为 YYYYMMDD。"""
    import tushare_client as tc

    daily = tc._get_stock_daily_frame(td)
    if daily is None or len(daily) == 0:
        raise ValueError(f"{td} 没有市场行情")
    pct = daily["pct_chg"].fillna(0)
    amount = daily["amount"].fillna(0)
    up = int((pct > 0).sum())
    flat = int((pct == 0).sum())
    down = int((pct < 0).sum())
    amount_yi = round(float(amount.sum()) / 100000.0, 2)
    breadth_metrics = tc._build_market_breadth_metrics(up, flat, down, pct)

    # 选源守卫（2026-09-18 二轮审查）：东财池对超回看窗的历史日返回双零
    # 且不抛错，直接采信会把 limit_up=0 脏行写进档案（首轮 P1-1 只盖了
    # get_market_overview，这条回填漏斗漏网）。统一走 _resolve_limit_counts：
    # 双零非最新=源不可用 → market_limit_tushare 日档真值 → 行情估算。
    limit_up, limit_down, _limit_source = tc._resolve_limit_counts(td, daily)

    relay = None
    if previous_td:
        try:
            relay = tc._get_short_term_relay(td, previous_td, daily, limit_down)
        except Exception as e:
            logger.warning("脉搏回溯接力数据缺失(%s): %s", td, e)

    amount_percentile = None
    if len(prior_amounts) >= 10:
        window = prior_amounts[-20:]
        amount_percentile = round(
            sum(value <= amount_yi for value in window) / len(window) * 100, 1
        )

    operation_score, _ = tc._calculate_operation_score(
        up=up,
        flat=flat,
        down=down,
        limit_up=limit_up,
        median_pct_chg=breadth_metrics.get("median_pct_chg"),
        gain_2_count=breadth_metrics.get("gain_2_count") or 0,
        loss_2_count=breadth_metrics.get("loss_2_count") or 0,
        previous_limit_up_count=(relay or {}).get("previous_limit_up_count"),
        promotion_rate=(relay or {}).get("promotion_rate"),
        next_day_premium_pct=(relay or {}).get("next_day_premium_pct"),
        amount_percentile=amount_percentile,
    )

    trade_date_iso = tc._format_date(td)
    recorded_phase = _read_recorded_phase(trade_date_iso)
    plan = tc._build_tomorrow_plan({
        "limit_down": limit_down,
        "operation_score": operation_score,
        "up": up,
        "down": down,
        "amount_percentile": amount_percentile,
        "etf_flows": [],
    })
    return {
        "trade_date": trade_date_iso,
        "up": up,
        "flat": flat,
        "down": down,
        "amount_yi": amount_yi,
        "amount_percentile": amount_percentile,
        "limit_up": limit_up,
        "limit_down": limit_down,
        "highest_board": (relay or {}).get("highest_board"),
        "multi_board_count": (relay or {}).get("multi_board_count"),
        "previous_limit_up_count": (relay or {}).get("previous_limit_up_count"),
        "promoted_count": (relay or {}).get("promoted_count"),
        "promotion_rate": (relay or {}).get("promotion_rate"),
        "next_day_premium_pct": (relay or {}).get("next_day_premium_pct"),
        "premium_sample_count": int((relay or {}).get("premium_sample_count") or 0),
        "lianban_premium_pct": (relay or {}).get("lianban_premium_pct"),
        "lianban_sample_count": int((relay or {}).get("lianban_sample_count") or 0),
        "operation_score": operation_score,
        "phase": recorded_phase or _estimate_phase(operation_score),
        "phase_source": "recorded" if recorded_phase else "estimated",
        "plan_permission": str(plan.get("permission") or ""),
        "plan_label": str(plan.get("label") or ""),
        "plan_max_position_pct": plan.get("max_position_pct"),
        "plan_source": "backfill",
        "data_source": "backfill",
    }


def _backfill_may_write_today(td_iso: str) -> bool:
    """回填路径对「今天」的显式收盘闸（2026-09-23 审查 P1-C）。

    may_persist_trade_date 盘中 9:25 后即对今天放行，此前回填不写脏靠的
    是日线源约 15:35 才发布的外部时序——是数据源行为在挡，不是代码闸。
    源行为一变（提前给半日快照、缓存异常命中）盘中值就进档案。规则：
    回填只在 15:10 后才允许写「今天」（收盘正式档仍由 upsert_from_overview
    负责）；历史日继续交给 may_persist_trade_date（仅最新可写交易日）。
    """
    now = datetime.now(ZoneInfo("Asia/Shanghai"))
    if td_iso == now.date().isoformat():
        return now.time() >= dtime(15, 10)
    return True


def get_market_pulse(date_iso: str | None = None, days: int = 20) -> dict:
    """返回截止指定日期的近 N 个交易日脉搏序列，缺失日期按需回溯并落库。"""
    import tushare_client as tc

    days = max(5, min(int(days or 20), 60))
    end_td = tc.resolve_trade_date(date_iso)
    all_dates = tc._get_recent_trade_dates(end_td, days + 1)
    if not all_dates:
        raise ValueError("交易日历不可用")
    window = all_dates[-days:]
    window_iso = [tc._format_date(td) for td in window]
    previous_by_date = {
        current: previous for previous, current in zip(all_dates, all_dates[1:])
    }

    existing = _read_rows(window_iso)
    missing_dates = []
    rows: dict[str, dict] = {}
    for td, td_iso in zip(window, window_iso):
        row = existing.get(td_iso)
        if row is not None:
            rows[td_iso] = row
        else:
            missing_dates.append(td)

    failed: list[str] = []
    if missing_dates:
        known_amounts = {
            iso: float(row["amount_yi"])
            for iso, row in rows.items()
            if row.get("amount_yi")
        }
        for td in missing_dates:
            td_iso = tc._format_date(td)
            prior_amounts = [
                amount for iso, amount in sorted(known_amounts.items())
                if iso < td_iso
            ]
            try:
                row = _compute_backfill_row(td, previous_by_date.get(td), prior_amounts)
            except Exception as e:
                logger.warning("脉搏回溯失败(%s): %s", td, e)
                failed.append(td_iso)
                continue
            # 全局写闸（2026-09-18 二轮审查）：GET 浏览触发的缺失日回填只对
            # 最新可写交易日落库；历史缺失日现算即返不落档（与首轮 P1-1
            # 「仅最新可写交易日放行」同口径），历史补档走显式修复脚本
            # 2026-09-23 P1-C：当日回填叠加显式收盘闸，不再依赖日线源
            # 发布时序做隐性防线
            if tc.may_persist_trade_date(td) and _backfill_may_write_today(td_iso):
                _upsert_row(row)
            rows[td_iso] = row
            if row.get("amount_yi"):
                known_amounts[td_iso] = float(row["amount_yi"])

    ordered = [rows[iso] for iso in window_iso if iso in rows]
    return {
        "trade_date": window_iso[-1],
        "requested_days": days,
        "days": ordered,
        "failed_dates": failed,
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
    }
