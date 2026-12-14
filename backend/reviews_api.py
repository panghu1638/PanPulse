"""复盘记录 CRUD：保存(自动 upsert)、查单条、列表、修改、删除。"""

# PEP 604 注解（X | None）惰性化：线上 venv 3.12 原生支持，系统 python3.9
# 会在定义期求值报 TypeError（2026-10-17 统一根治，3.12 零行为变化）
from __future__ import annotations

import json
import logging
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import closing
from datetime import datetime, timedelta
from typing import Optional, List
from zoneinfo import ZoneInfo
from fastapi import APIRouter, Depends, HTTPException, Query

from db import get_conn
from local_security import require_local_write
from schemas import (
    AutoReviewRequest,
    PoolItemCreate, PoolItemOut, PoolItemUpdate,
    ReviewCreate, ReviewUpdate, ReviewOut, ReviewVersionOut,
    RiskSettingsOut, RiskSettingsUpdate,
    DailyMemoCreate, DailyMemoOut,
    ThemeEventCreate, ThemeEventOut, ThemeEventUpdate,
    ThemeSuggestionOut, ThemeSuggestionRequest,
)
from tushare_client import (
    get_asset_profile,
    get_kline,
    get_market_overview_resilient,
    get_quote,
    list_theme_sectors,
    suggest_theme_sectors,
)
from auto_review import build_auto_review_draft, is_market_repairing

logger = logging.getLogger("reviews_api")

router = APIRouter()


def _optional_float(value):
    try:
        return round(float(value), 2) if value is not None else None
    except (TypeError, ValueError):
        return None


def _raw_float(value):
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _theme_row(row):
    item = dict(row)
    try:
        item["suggested_sectors"] = json.loads(item.get("suggested_sectors") or "[]")
    except (TypeError, json.JSONDecodeError):
        item["suggested_sectors"] = []
    return item


def _validate_theme_event(review_date: str, sector: str, source_level: str, suggestions: list[str]):
    try:
        market = get_market_overview_resilient(review_date)
    except Exception:
        market = {}

    flow = next(
        (
            item for item in (market.get("sector_flow_validation") or [])
            if str(item.get("sector") or "").strip() == sector
        ),
        None,
    )
    flow_signal = str((flow or {}).get("signal") or "insufficient")
    flow_label = str((flow or {}).get("signal_label") or "数据不足")
    sector_pct = _optional_float((flow or {}).get("sector_pct_chg"))
    sector_5d_pct = _optional_float((flow or {}).get("sector_5d_pct_chg"))
    up_ratio = _optional_float((flow or {}).get("sector_up_ratio"))
    amount_change = _optional_float((flow or {}).get("sector_amount_change_pct"))
    etf_flow_5d = _optional_float((flow or {}).get("etf_net_inflow_5d_yi"))

    plan = market.get("tomorrow_plan") or {}
    permission = str(plan.get("permission") or "observe")
    index_risk = (market.get("sh_index_risk") or {}).get("risk_level")
    if permission == "forbidden" or index_risk == "defense":
        risk_status = "blocked"
    elif permission in ("observe", "trial") or index_risk in ("caution", "risk"):
        risk_status = "restricted"
    else:
        risk_status = "normal"

    relay_state = str((market.get("short_term_relay") or {}).get("state") or "")
    clearly_invalid = flow_signal == "funds_retreating" or (
        sector_pct is not None and sector_pct <= -1
        and up_ratio is not None and up_ratio < 40
    )
    overheated = flow_signal == "overheated" or (
        sector_pct is not None and sector_pct >= 4.5
    ) or (
        sector_5d_pct is not None and sector_5d_pct >= 12
    ) or (
        relay_state in ("strengthening", "clustered")
        and sector_pct is not None and sector_pct >= 3
    )
    funds_confirmed = (
        source_level in ("S", "A", "B")
        and flow_signal == "sustained_confirmed"
        and sector_pct is not None and sector_pct > 0
        and up_ratio is not None and up_ratio >= 50
    )
    price_confirmed = (
        sector_pct is not None and sector_pct > 0
        and up_ratio is not None and up_ratio >= 50
    ) or (
        sector_5d_pct is not None and sector_5d_pct > 0
        and sector_pct is not None and sector_pct > 0
    )

    if clearly_invalid:
        status = "invalid"
        summary = f"{sector}价格与资金转弱，原题材暂按失效处理"
    elif overheated:
        status = "overheated"
        summary = f"{sector}短期涨幅或接力热度偏高，禁止追涨，等待分歧后的再次确认"
    elif funds_confirmed:
        status = "funds_confirmed"
        summary = f"{sector}价格上涨、上涨比例过半，且ETF近5日资金持续确认"
    elif price_confirmed:
        status = "price_confirmed"
        summary = f"{sector}已有价格确认，但近5日资金持续性还不够"
    else:
        status = "unconfirmed"
        summary = f"{sector}尚未形成价格与资金共振，只保留观察"

    if source_level == "C":
        summary += "；C级来源只作情绪线索，不能作为买入依据"
    if not flow:
        summary += "；当前板块验证榜没有足够数据"
    if risk_status == "blocked":
        summary += "；市场硬风控禁止新开仓"
    elif risk_status == "restricted":
        summary += "；市场风控限制仓位，不能据此扩大风险"

    return {
        "suggested_sectors": json.dumps(suggestions, ensure_ascii=False),
        "validation_status": status,
        "validation_summary": summary,
        "risk_status": risk_status,
        "market_permission": permission,
        "flow_signal": flow_signal,
        "flow_signal_label": flow_label,
        "sector_pct_chg": sector_pct,
        "sector_5d_pct_chg": sector_5d_pct,
        "sector_up_ratio": up_ratio,
        "sector_amount_change_pct": amount_change,
        "etf_net_inflow_5d_yi": etf_flow_5d,
    }


def _sync_holding_pool(conn, date: str):
    holdings = conn.execute(
        """
        SELECT r.symbol, r.name
        FROM reviews r
        WHERE r.id = (
            SELECT r2.id FROM reviews r2
            WHERE r2.symbol=r.symbol AND r2.review_date<=?
            ORDER BY r2.review_date DESC, r2.id DESC LIMIT 1
        )
        AND r.position_status='holding'
        """,
        (date,),
    ).fetchall()
    for holding in holdings:
        conn.execute(
            """INSERT INTO review_pool (review_date, symbol, name, priority, status)
            VALUES (?, ?, ?, 'holding', 'pending')
            ON CONFLICT(review_date, symbol) DO UPDATE SET
            name=CASE WHEN excluded.name != '' THEN excluded.name ELSE review_pool.name END,
            priority='holding', updated_at=datetime('now','localtime')""",
            (date, holding["symbol"], holding["name"] or ""),
        )
    conn.commit()


def _build_pool_suggestion(item: dict, market: dict):
    logic_status = str(item.get("logic_status") or "")
    risk_score = int(item.get("risk_score") or 0)
    position_status = str(item.get("latest_position_status") or "")
    is_holding = position_status == "holding"
    active_stop = _raw_float(item.get("active_stop_price")) or 0.0
    # 现价兜底链（2026-09-18 二轮审查）：先取池行为持仓注入的当日收盘，
    # 再回落智能复盘价——没跑过智能复盘的持仓 auto_current_price 为空，
    # 破位判断被跳过会落「按计划持有」，与左栏账户风险闸门同屏打架
    current_price = _raw_float(item.get("latest_close"))
    if current_price is None:
        current_price = _raw_float(item.get("auto_current_price"))
    stop_order_confirmed = bool(item.get("stop_order_confirmed"))
    auto_stop_triggered = bool(item.get("auto_stop_triggered"))
    market_repairing = is_market_repairing(market)
    repair_label = str(
        (market or {}).get("market_structure_label")
        or (market or {}).get("suggested_emotion")
        or "市场修复"
    )
    price_not_broken = current_price is None or active_stop <= 0 or current_price > active_stop
    repair_context = market_repairing and price_not_broken and not auto_stop_triggered
    tomorrow_plan = (market or {}).get("tomorrow_plan") or {}
    permission = str(tomorrow_plan.get("permission") or "")
    market_emotion = str((market or {}).get("suggested_emotion") or "")

    if is_holding and auto_stop_triggered:
        return ("sell", "建议清仓", "智能复盘显示已经触发防守价，机械退出优先")
    if is_holding and current_price is not None and active_stop > 0 and current_price <= active_stop:
        return (
            "sell",
            "建议清仓",
            f"当前价{current_price:g}已不高于防守价{active_stop:g}，机械止损优先",
        )
    if is_holding and active_stop <= 0:
        if market_repairing:
            return ("set_stop", "先补止损", f"持仓尚未设置有效防守价；{repair_label}阶段也要先把机械止损补齐")
        return ("set_stop", "先补止损", "持仓尚未设置有效防守价")
    if is_holding and not stop_order_confirmed:
        if market_repairing:
            return ("set_stop", "确认条件单", f"已有防守价；{repair_label}阶段先挂好券商止损条件单，再观察反弹")
        return ("set_stop", "确认条件单", "已有防守价，但今天尚未确认券商止损条件单")

    if is_holding and logic_status == "invalid":
        if repair_context:
            return (
                "reduce",
                "先减不清",
                f"{repair_label}且防守价未破；逻辑失效票先降低风险，不机械清仓、不补仓",
            )
        return ("sell", "建议清仓", "逻辑失效且缺少修复确认，按纪律退出")

    if is_holding and risk_score >= 80:
        if repair_context:
            return (
                "reduce",
                "先减不清",
                f"{repair_label}且防守价未破；风险很高但不追杀，只减不清",
            )
        return ("sell", "建议清仓", "风险分已进入最高优先级，继续持有性价比过低")

    if is_holding and (risk_score >= 60 or logic_status == "weakened"):
        if repair_context:
            return (
                "hold",
                "反弹观察",
                f"{repair_label}且防守价未破；先看反弹持续性，不加仓",
            )
        return ("reduce", "建议减仓", "风险较高或持仓逻辑已经变弱")

    if is_holding:
        if repair_context:
            return ("hold", "反弹观察", f"{repair_label}，持仓未触发退出条件，先看反弹质量")
        if permission in ("forbidden", "observe") or market_emotion == "退潮期":
            return ("hold", "持有不加仓", "当前市场仍偏防守，只守计划，不主动扩大风险")
        return ("hold", "按计划持有", "逻辑有效且暂未触发退出条件")

    if logic_status == "invalid" or risk_score >= 80:
        return ("observe", "回避观察", "非持仓标的逻辑失效或风险过高，暂不参与")
    return ("observe", "继续观察", "尚未出现符合纪律的交易动作")


def _account_gate_state(conn, date: str, settings: dict, market: dict):
    holdings = conn.execute(
        """
        SELECT r.* FROM reviews r
        WHERE r.id=(
            SELECT r2.id FROM reviews r2
            WHERE r2.symbol=r.symbol AND r2.review_date<=?
            ORDER BY r2.review_date DESC, r2.id DESC LIMIT 1
        ) AND r.position_status='holding'
        """,
        (date,),
    ).fetchall()
    invested_pct = 0.0
    stop_risk = 0.0
    missing_stops = 0
    for row in holdings:
        unit = float(row["position_unit_amount"] or 100000)
        position_pct = max(float(row["current_position"] or 0), 0)
        capital = unit * position_pct / 100
        invested_pct += position_pct
        cost = float(row["holding_cost"] or 0)
        stop = float(row["stop_price"] or row["initial_stop_price"] or 0)
        if stop <= 0:
            missing_stops += 1
        elif cost > stop:
            stop_risk += capital * (cost - stop) / cost

    equity = float(settings.get("account_equity_yuan") or 0)
    emotion = str(market.get("suggested_emotion") or "")
    exposure_limit = {"退潮期": 20, "混沌期": 40, "修复期": 60, "主升期": 80}.get(emotion, 40)
    reasons = []
    # 单股上限模式：账户总资产留空不再关闸门——仓位口径本来就是「单票满仓金额
    # （默认10万=100%）」，总仓位敞口按各持仓 current_position% 直接加总比较，
    # 不需要总资产做分母。账户级熔断（止损风险/当日亏损）仅在填了总资产时生效。
    if missing_stops:
        reasons.append(f"{missing_stops}只持仓缺少防守价")
    if invested_pct > exposure_limit + 0.01:
        reasons.append(f"总仓位{invested_pct:g}%超过{emotion or '当前环境'}{exposure_limit}%上限")
    if equity > 0 and stop_risk / equity * 100 > float(settings.get("max_portfolio_stop_loss_pct") or 2):
        reasons.append("账户止损风险超过上限")
    if settings.get("status_date") == date and equity > 0:
        daily_limit = float(settings.get("daily_loss_limit_pct") or 2)
        if float(settings.get("daily_pnl_yuan") or 0) <= -equity * daily_limit / 100:
            reasons.append(f"当日亏损触发{daily_limit:g}%熔断")
    if float(settings.get("weekly_drawdown_pct") or 0) >= float(settings.get("weekly_drawdown_limit_pct") or 5):
        reasons.append("周回撤触发熔断")
    return bool(reasons), reasons

REVIEW_FIELDS = [
    "symbol", "name", "review_date", "trend_summary", "reason",
    "technical_analysis", "market_position", "risks", "next_day_plan", "tags",
    "position_status", "setup_type", "thesis", "evidence", "trigger_price",
    "stop_price", "target_price", "planned_position", "invalidation",
    "strong_scenario", "neutral_scenario", "weak_scenario", "confidence",
    "execution_score", "result_r", "mistake_tags",
    "emotion_cycle", "volume_environment", "operation_score", "sector_name",
    "sector_stage", "counter_evidence", "counter_status", "counter_action",
    "strong_index_min", "strong_amount_min", "strong_extra_condition",
    "neutral_index_range", "neutral_extra_condition", "weak_index_max",
    "weak_limit_down_min", "weak_extra_condition", "quick_summary",
    "next_action", "trigger_condition", "execution_plan",
    "holding_cost", "current_position", "position_unit_amount", "holding_shares", "entry_date",
    "initial_stop_price", "max_holding_days", "risk_budget_pct",
    "logic_status", "smart_summary", "smart_risk_score",
    "exit_date", "exit_price", "exit_reason", "discipline_violations",
    "discipline_override_reason", "tomorrow_permission", "tomorrow_action",
    "tomorrow_max_position", "tomorrow_plan_reasons",
    "plan_triggered", "execution_status", "deviation_reason", "plan_checked_at",
]


def _clean_values(model):
    raw = model.model_dump()
    data = {key: raw.get(key) for key in REVIEW_FIELDS if key in raw}
    if data.get("position_status") == "exited" and data.get("result_r") is None:
        entry = data.get("holding_cost")
        initial_stop = data.get("initial_stop_price")
        exit_price = data.get("exit_price")
        if entry and initial_stop is not None and exit_price is not None and entry > initial_stop:
            data["result_r"] = round((exit_price - entry) / (entry - initial_stop), 2)
    return data


def _changed_review_fields(previous: dict | None, current: dict) -> list[str]:
    if previous is None:
        return [key for key in REVIEW_FIELDS if current.get(key) not in (None, "")]
    return [key for key in REVIEW_FIELDS if previous.get(key) != current.get(key)]


def _record_review_version(conn, row: dict, reason: str, changed_fields: list[str]) -> None:
    review_id = int(row["id"])
    version_no = int(conn.execute(
        "SELECT COALESCE(MAX(version_no), 0) + 1 FROM review_versions WHERE review_id=?",
        (review_id,),
    ).fetchone()[0])
    snapshot = {
        key: row.get(key)
        for key in ["id", *REVIEW_FIELDS, "created_at", "updated_at"]
        if key in row
    }
    conn.execute(
        """INSERT INTO review_versions
        (review_id, symbol, review_date, version_no, reason, changed_fields, snapshot_json)
        VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (
            review_id,
            row.get("symbol") or "",
            row.get("review_date") or "",
            version_no,
            (reason or "更新复盘").strip()[:200],
            json.dumps(changed_fields, ensure_ascii=False),
            json.dumps(snapshot, ensure_ascii=False),
        ),
    )


def _ensure_review_baseline(conn, row: dict) -> None:
    count = conn.execute(
        "SELECT COUNT(*) FROM review_versions WHERE review_id=?",
        (row["id"],),
    ).fetchone()[0]
    if count == 0:
        _record_review_version(conn, row, "历史基线", [])


def _validate_hard_risk_rules(data):
    action = data.get("next_action") or "observe"
    # 明日权限已改由服务端自取（_server_buy_permission，2026-11-03 护栏
    # 补强建议1）：请求体里的 tomorrow_permission 不可信（不传/伪造都
    # 绕得过），这里不再读它
    if data.get("logic_status") == "invalid":
        # 持仓逻辑失效只许减/清；观察票逻辑失效的合理动作是 observe（回避+跟踪），
        # 不该死锁成对无持仓票毫无意义的减仓/清仓
        allowed = ("reduce", "sell") if data.get("position_status") == "holding" else ("observe", "reduce", "sell")
        if action not in allowed:
            raise HTTPException(status_code=400, detail="逻辑失效后持仓只允许减仓或清仓，观察票只允许观察")
    if data.get("logic_status") == "weakened" and action == "add":
        raise HTTPException(status_code=400, detail="逻辑变弱时禁止加仓（只允许在原逻辑有效且价格确认后加仓）")
    if data.get("position_status") == "holding" and action in ("buy", "add", "hold", "observe"):
        stop = float(data.get("stop_price") or data.get("initial_stop_price") or 0)
        if stop <= 0:
            raise HTTPException(status_code=400, detail="持仓没有有效防守价，只允许减仓或清仓")


def _effective_max_holding_days(value) -> int:
    """持有上限有效值：与前端 discipline.ts `Math.max(max_holding_days || 2, 1)` 同口径。"""
    try:
        return max(int(value or 2), 1)
    except (TypeError, ValueError):
        return 2


def _weekday_span(start_iso: str, end_iso: str) -> int:
    """[start, end] 含两端的工作日数——个股持有交易日数的上界，用于免取数短路。"""
    start = datetime.strptime(start_iso, "%Y-%m-%d").date()
    end = datetime.strptime(end_iso, "%Y-%m-%d").date()
    return sum(
        1 for offset in range((end - start).days + 1)
        if (start + timedelta(days=offset)).weekday() < 5
    )


def _symbol_core(symbol: str) -> str:
    """剥离空白与 .SH/.SZ/.BJ 后缀，得到稳定标的核（防 600519 与 600519.SH 断基线）。"""
    clean = str(symbol or "").strip().upper()
    if "." in clean:
        head, tail = clean.rsplit(".", 1)
        if tail in ("SH", "SZ", "BJ") and head.isdigit() and len(head) == 6:
            return head
    return clean


def _symbol_variants(symbol: str) -> tuple[str, ...]:
    """返回同标的可能落库的代码变体集合（兼容裸 6 位与带市场后缀历史记录）。"""
    raw = str(symbol or "").strip()
    core = _symbol_core(raw)
    variants: list[str] = []
    for item in (raw, raw.upper(), core):
        if item and item not in variants:
            variants.append(item)
    if core.isdigit() and len(core) == 6:
        for suffix in (".SH", ".SZ", ".BJ"):
            v = f"{core}{suffix}"
            if v not in variants:
                variants.append(v)
    return tuple(variants) or (raw,)


def _active_holding_baselines(conn, symbol: str, review_date: str) -> list[dict]:
    """取本笔连续持仓期间（严格晚于最近一次 exited）的全部 holding 基线行。

    2026-12-08 进化审 Wave 2：
    - 同时匹配 6 位代码与带后缀变体（堵 symbol 加/去 .SH 断基线绕过）；
    - 以 position_status='exited' 作为一笔交易终结标志，穿插的 watch 行不洗白前日 holding 基线。
    """
    variants = _symbol_variants(symbol)
    placeholders = ",".join("?" for _ in variants)
    rows = conn.execute(
        f"""SELECT id, review_date, position_status, stop_price, initial_stop_price,
                   max_holding_days, entry_date, holding_cost
            FROM reviews
            WHERE symbol IN ({placeholders}) AND review_date <= ?
            ORDER BY review_date DESC, id DESC""",
        (*variants, review_date),
    ).fetchall()
    baselines: list[dict] = []
    for row in rows:
        status = row["position_status"]
        if status == "exited":
            break
        if status == "holding":
            baselines.append(dict(row))
    return baselines


def _server_holding_bars(symbol: str, review_date: str, span: int) -> list[dict]:
    """服务端自取个股日 K（≤ 复盘日）：现价=复盘当日收盘，持有交易日按 K 线日计。

    取数异常/空档/缺少复盘当日收盘一律 400（fail-closed），不信任请求体任何价格字段，
    且严禁拿前一日收盘价冒充当日现价。"""
    try:
        bars = get_kline(symbol, days=max(span, 1) + 5, date_iso=review_date) or []
    except Exception:
        logger.exception("holding_gate_kline_unavailable symbol=%s date=%s", symbol, review_date)
        bars = []
    bars = [bar for bar in bars if str(bar.get("date") or "") <= review_date]
    if not bars or _raw_float(bars[-1].get("close")) is None:
        raise HTTPException(
            status_code=400,
            detail="行情数据不可用，无法核验持仓纪律（止损/补仓/时间止损），暂不放行（fail-closed）",
        )
    last_bar_date = str(bars[-1].get("date") or "")
    if last_bar_date != review_date:
        raise HTTPException(
            status_code=400,
            detail=(
                f"尚未获取到 {review_date} 当日收盘 K 线（最新仅到 {last_bar_date}），"
                "严禁借前日收盘核验持仓纪律，暂不放行（fail-closed）"
            ),
        )
    return bars


def _validate_holding_discipline(conn, data: dict, symbol: str, review_date: str) -> None:
    """持仓纪律服务端闸（宪法第 1 节，POST/PUT 同链调用，2026-12-08 Wave 2 加固）：

    1. 连续持仓基线只紧不松（跨同日/历史且兼容 symbol 后缀，仅 exited 可终结旧交易）：
       - 防守价只许上移不许放宽，且不低于本单初始止损；
       - 持有上限只许缩短不许延长；
       - 入场日期不可延后；
       - 连续持仓期间成本价不可下调（防改低成本绕过向下补仓/5%止损/时间止损）。
    2. 破防守价、5% 最大亏损止损、向下补仓、时间止损（对 hold/add/buy/observe 全生效）：
       - 仅「买入当日（span <= 1）且 action 为 hold/observe」免取数；
       - 其余情况一律服务端自取复盘当日 K 线，缺当日 K 线/缺入场日/缺成本一律 400（fail-closed）；
       - discipline_override_reason 等备注字段永不参与判断。"""
    if data.get("position_status") != "holding":
        return
    explicit_stop = _raw_float(data.get("stop_price")) or 0.0
    explicit_initial = _raw_float(data.get("initial_stop_price")) or 0.0
    if explicit_stop > 0 and explicit_initial > 0 and explicit_stop < explicit_initial - 1e-6:
        raise HTTPException(
            status_code=400,
            detail=f"防守价只许上移不许放宽：当前防守价 {explicit_stop:g} 低于初始止损 {explicit_initial:g}",
        )
    baselines = _active_holding_baselines(conn, symbol, review_date)
    next_stop = float(data.get("stop_price") or data.get("initial_stop_price") or 0)
    next_max = _effective_max_holding_days(data.get("max_holding_days"))
    next_entry_date = str(data.get("entry_date") or "").strip()
    next_cost = _raw_float(data.get("holding_cost"))
    for baseline in baselines:
        previous_stop = float(baseline["stop_price"] or baseline["initial_stop_price"] or 0)
        if previous_stop > 0 and next_stop < previous_stop - 1e-6:
            raise HTTPException(
                status_code=400,
                detail=f"防守价只许上移不许放宽：上一条 {previous_stop:g}，本次 {next_stop:g}",
            )
        previous_max = _effective_max_holding_days(baseline["max_holding_days"])
        if next_max > previous_max:
            raise HTTPException(
                status_code=400,
                detail=f"持有上限只许缩短不许延长：上一条 {previous_max} 日，本次 {next_max} 日",
            )
        previous_entry = str(baseline.get("entry_date") or "").strip()
        if previous_entry and next_entry_date and next_entry_date > previous_entry:
            raise HTTPException(
                status_code=400,
                detail=f"连续持仓期间入场日期不可延后：基线 {previous_entry}，本次 {next_entry_date}",
            )
        previous_cost = _raw_float(baseline.get("holding_cost"))
        if previous_cost is not None and previous_cost > 0 and next_cost is not None and next_cost < previous_cost - 1e-6:
            raise HTTPException(
                status_code=400,
                detail=f"连续持仓期间成本价不可下调：基线 {previous_cost:g}，本次 {next_cost:g}",
            )

    action = data.get("next_action") or "observe"
    if action not in ("hold", "add", "buy", "observe"):
        return
    try:
        span = _weekday_span(next_entry_date, review_date)
    except ValueError:
        span = -1
    if not next_entry_date or span <= 0:
        raise HTTPException(
            status_code=400,
            detail="持仓缺少有效入场日期（须不晚于复盘日），无法核验时间止损，只允许减仓或清仓",
        )
    max_days = _effective_max_holding_days(data.get("max_holding_days"))
    if action in ("hold", "observe") and span < max_days and span <= 1:
        return  # 买入当日（1 个工作日且非加仓）免取数；持有第 2 日起必须核验破位/5%止损/时间止损
    if next_cost is None or next_cost <= 0:
        raise HTTPException(
            status_code=400,
            detail="持仓缺少有效成本价，无法核验止损与补仓纪律，只允许减仓或清仓",
        )
    bars = _server_holding_bars(symbol, review_date, span)
    close = _raw_float(bars[-1].get("close"))
    if next_stop > 0 and close <= next_stop + 1e-9:
        raise HTTPException(
            status_code=400,
            detail=f"收盘价 {close:g} 已跌破防守价 {next_stop:g}（服务端口径），只允许减仓或清仓",
        )
    if close <= next_cost * 0.95 + 1e-9:
        raise HTTPException(
            status_code=400,
            detail=f"亏损已达 5% 最大价格止损红线（现价 {close:g} ≤ 成本 {next_cost:g}×0.95），只允许减仓或清仓",
        )
    if action in ("add", "buy") and close < next_cost:
        raise HTTPException(
            status_code=400,
            detail=f"禁止向下补仓：现价 {close:g} 低于成本 {next_cost:g}（服务端口径）",
        )
    holding_days = len({bar["date"] for bar in bars if str(bar["date"]) >= next_entry_date})
    if holding_days >= max_days and close <= next_cost:
        raise HTTPException(
            status_code=400,
            detail=(
                f"已触发时间止损：持有 {holding_days} 个交易日（上限 {max_days}）"
                f"且现价 {close:g} 未站上成本 {next_cost:g}，只允许减仓或清仓"
            ),
        )


def _require_trade_date(date_iso: str) -> None:
    """复盘/备忘录落库闸（2026-09-18 二轮审查）：非交易日（周末/节假日/
    行情失败兜底把周六留在 date 上）直接 400——首轮 P2-7 只盖了
    GET /pool 与 POST /pool，POST /api/reviews 与 PUT /daily-memo 两条
    写路径仍可写出周末复盘行。与池闸共用 _resolve_pool_trade_date；
    日历不可用（返回 None）放行——用户主动保存不因数据源故障被堵。"""
    resolved = _resolve_pool_trade_date(date_iso)
    if resolved is not None and resolved != date_iso:
        raise HTTPException(
            status_code=400,
            detail=f"{date_iso} 非交易日，复盘与备忘录只落交易日（请选择最近交易日）",
        )


# 情绪期仓位上限表（P0-1，2026-11-03 全局优化路线图）：与 frontend/lib/
# portfolioRisk.ts 的 EXPOSURE_LIMITS 逐键同值——服务端是仓位上限唯一事实源，
# 前端只是镜像；双表漂移由 tests/test_review_server_gates.py
# ExposureLimitsParityTests 锁死（改阈值必须两边同步改）。
EXPOSURE_LIMITS = {"退潮期": 20, "混沌期": 40, "修复期": 60, "主升期": 80}
_DEFAULT_EXPOSURE_LIMIT = 40


def _load_intraday_reversal_unlock(review_date: str) -> dict | None:
    """2026-12-08 拍板：退潮日盘中真反转 5 闸试错解禁通道取数封装（供单测 patch）。

    严格服务端自取、仅当日实盘有效、任一异常 fail-closed 返回 None。"""
    import intraday_reversal_unlock

    return intraday_reversal_unlock.get_live_trial_unlock_for_gate(review_date)


def _server_buy_permission(conn, review_date: str) -> tuple[str, float]:
    """买入/加仓的服务端权限闸（2026-11-03 护栏补强建议1）。

    权限/退潮相位/账户风险闸门全部由服务端自取，不再信任请求体的
    tomorrow_permission——此前前端不传或伪造就能绕过 _validate_hard_
    risk_rules 的权限检查。手动保存复盘（新建+修改）只要下单动作是
    买入/加仓都必须过本闸；行情取不到时 fail-closed 一律拦下
    （买入闸宁误拦不误放，与 _require_trade_date 的放行口径不同——
    那是“保存”路径，这是“开仓”路径）。非买入动作完全不经过本函数，
    保存速度不受影响。

    P0-1（2026-11-03 全局优化路线图 G6）：返回值改为 (permission, cap_pct)，
    cap_pct = min(情绪期仓位上限表 EXPOSURE_LIMITS, tomorrow_plan.
    max_position_pct)——服务端成为仓位上限唯一事实源，前端 discipline.ts
    只是镜像；max_position_pct 缺失/非数同样 fail-closed（能走到这里的
    只有 trial/normal 权限，_build_tomorrow_plan 对这两档恒写该字段，
    缺失即数据链异常）。

    2026-12-08 拍板：退潮日盘中真反转 5 闸试错解禁通道——仅当当日实盘
    服务端自取 5 闸全通（stage=unlocked）且账户风险闸门未关闭时，允许
    从退潮禁止临时解锁为 trial（上限严格锁死 1/6=16.7%），证伪即撤回。"""
    try:
        market = get_market_overview_resilient(review_date) or {}
    except Exception:
        logger.exception("server_buy_gate_market_unavailable date=%s", review_date)
        raise HTTPException(
            status_code=400,
            detail="行情数据不可用，无法确认明日交易权限，买入/加仓暂不放行（fail-closed）",
        )
    settings_row = conn.execute("SELECT * FROM risk_settings WHERE id=1").fetchone()
    settings = dict(settings_row) if settings_row else {}

    def _try_intraday_reversal_trial() -> tuple[str, float] | None:
        unlock = _load_intraday_reversal_unlock(review_date)
        if not (
            isinstance(unlock, dict)
            and unlock.get("trade_date") == review_date
            and unlock.get("is_today_live") is True
            and unlock.get("stage") == "unlocked"
            and unlock.get("unlocked") is True
        ):
            return None
        # 账户风险闸门优先级绝对高于盘中试错解禁：亏超红线/缺止损照样拦死
        gate_closed, gate_reasons = _account_gate_state(conn, review_date, settings, market)
        if gate_closed:
            raise HTTPException(
                status_code=400,
                detail="账户风险闸门关闭，禁止新开仓：" + "；".join(gate_reasons),
            )
        trial_cap = min(float(unlock.get("trial_cap_pct") or 16.7), 16.7)
        return "trial", trial_cap

    market_trade_date = str(market.get("trade_date") or "").strip()
    if market_trade_date and market_trade_date != review_date:
        trial_res = _try_intraday_reversal_trial()
        if trial_res is not None:
            return trial_res
        raise HTTPException(
            status_code=400,
            detail=(
                f"行情数据日期（{market_trade_date}）与复盘日（{review_date}）不一致，"
                "严禁借用前日大盘权限开仓（fail-closed）"
            ),
        )
    permission = str((market.get("tomorrow_plan") or {}).get("permission") or "")
    if permission in ("forbidden", "observe"):
        trial_res = _try_intraday_reversal_trial()
        if trial_res is not None:
            return trial_res
        raise HTTPException(
            status_code=400,
            detail=f"当前明日交易权限禁止买入或加仓（{permission}，服务端口径）",
        )
    if permission not in ("trial", "normal"):
        # 空/未知权限视同禁：fail-closed，不团行情残缺放行
        raise HTTPException(
            status_code=400,
            detail="明日交易权限未知，买入/加仓暂不放行（fail-closed）",
        )
    emotion = str(market.get("suggested_emotion") or "")
    if emotion == "退潮期":
        trial_res = _try_intraday_reversal_trial()
        if trial_res is not None:
            return trial_res
        raise HTTPException(
            status_code=400,
            detail="退潮期禁止开仓（服务端拦截，与前端 blockedActions 同口径）",
        )
    raw_cap = _raw_float((market.get("tomorrow_plan") or {}).get("max_position_pct"))
    if raw_cap is None or raw_cap <= 0:
        raise HTTPException(
            status_code=400,
            detail="明日限仓未知（max_position_pct 缺失），买入/加仓暂不放行（fail-closed）",
        )
    cap_pct = min(EXPOSURE_LIMITS.get(emotion, _DEFAULT_EXPOSURE_LIMIT), raw_cap)
    gate_closed, gate_reasons = _account_gate_state(conn, review_date, settings, market)
    if gate_closed:
        raise HTTPException(
            status_code=400,
            detail="账户风险闸门关闭，禁止新开仓：" + "；".join(gate_reasons),
        )
    return permission, cap_pct


def _load_cycle_sentiment(review_date: str) -> dict:
    """P1-1：情绪周期快照取数封装（单独成函数供测试 patch）。

    包一层 get_opening_dashboard：它返回的是 <=review_date 的最新有档日，
    trade_date 可能早于复盘日（周末/缺档）——由 cycle_cap_factor 的
    日期一致性校验拦下。取数失败地抛 Exception，由闸链统一处理。"""
    import sentiment_cycle

    return sentiment_cycle.get_opening_dashboard(review_date)


def _server_entry_gates(
    conn, review_date: str, symbol: str, cap_pct: float,
    *, strict_http_400: bool = True,
) -> tuple[float, list[str]]:
    """P1-1：开仓子闸链骨架（只挂情绪周期闸，后续子闸依次接入）。

    契约（GLOBAL_ROADMAP P1）：每个子闸只能拒绝（转 400）或下调 cap，
    不许上调；返回 (cap, reasons) 给 _validate_position_cap。快照缺失/
    日期不一致（ValueError）→ 400 拦下（买入闸 fail-closed）；写路径下
    其他取数异常（strict_http_400=True）同样转 400 而不泄露 500，只读
    预览端点（strict_http_400=False）透出给外层标注 permission='unavailable'。"""
    del conn, symbol  # 本号子闸不用；后续子闸（板块档位/资金反证）会用
    from sentiment_cycle import cycle_cap_factor

    try:
        factor, gate_reasons = cycle_cap_factor(
            _load_cycle_sentiment(review_date), review_date,
        )
    except HTTPException:
        raise
    except ValueError as exc:
        # 2026-12-08 拍板：盘中当日尚未收盘归档情绪日档时，若退潮盘中 5 闸全通
        # （且 cap_pct 已锁死 ≤ 16.7%），允许通过轻仓试错通道，绝不上调 cap。
        unlock = _load_intraday_reversal_unlock(review_date)
        if (
            isinstance(unlock, dict)
            and unlock.get("trade_date") == review_date
            and unlock.get("is_today_live") is True
            and unlock.get("stage") == "unlocked"
            and unlock.get("unlocked") is True
            and float(cap_pct) <= 16.7 + 1e-6
        ):
            return min(float(cap_pct), 16.7), [
                "退潮日盘中真反转5闸试错通道（上限1/6，实证积累中）"
            ]
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:  # noqa: BLE001
        if not strict_http_400:
            raise
        logger.warning("entry_gate_sentiment_unavailable date=%s err=%s", review_date, exc)
        raise HTTPException(
            status_code=400,
            detail=f"情绪周期数据不可用（{type(exc).__name__}），买入/加仓暂不放行（fail-closed）",
        )
    cap = float(cap_pct) * factor
    if cap > float(cap_pct) + 1e-9:
        # 子闸只许调低不许调高：违反即引擎级 bug，不静默放过
        raise RuntimeError(
            f"entry_gate_raised_cap: {cap} > base {cap_pct}（子闸违规上调）"
        )
    if cap <= 0:
        raise HTTPException(
            status_code=400,
            detail="情绪周期闸禁止开仓：" + "；".join(gate_reasons),
        )
    return cap, gate_reasons


def _other_holdings_exposure_pct(conn, review_date: str, symbol: str) -> float:
    """统计除当前标的（含其代码后缀变体）外，截至复盘日现役持仓的总仓位占比%。"""
    excluded_cores = {_symbol_core(symbol)}
    rows = conn.execute(
        """
        SELECT r.symbol, r.current_position, r.position_status
        FROM reviews r
        WHERE r.id=(
            SELECT r2.id FROM reviews r2
            WHERE r2.symbol=r.symbol AND r2.review_date<=?
            ORDER BY r2.review_date DESC, r2.id DESC LIMIT 1
        ) AND r.position_status='holding'
        """,
        (review_date,),
    ).fetchall()
    seen_cores: set[str] = set()
    total = 0.0
    for row in rows:
        core = _symbol_core(str(row["symbol"] or ""))
        if core in excluded_cores or core in seen_cores:
            continue
        seen_cores.add(core)
        total += max(float(row["current_position"] or 0), 0.0)
    return total


def _validate_position_cap(
    data: dict,
    cap_pct: float,
    *,
    conn=None,
    symbol: str = "",
    review_date: str = "",
    exposure_limit: float | None = None,
) -> None:
    """服务端仓位上限闸（P0-1 + 2026-12-08 Wave 2 总仓位增量校验）。

    只作用于下单动作 buy/add（调用点已限定）：
    1. 单票 planned_position 超过 cap_pct 一律 400；
    2. 传入 conn/exposure_limit 时，除本票外其余现役持仓 + 本次 planned_position
       超过环境总仓位上限同样 400（堵连续新建多只 buy 突破总仓位上限）。"""
    action = data.get("next_action") or "observe"
    if action not in ("buy", "add"):
        return
    planned = _raw_float(data.get("planned_position"))
    if planned is None or planned <= 0:
        raise HTTPException(
            status_code=400,
            detail="买入或加仓前必须确定单票仓位（planned_position）",
        )
    if planned > float(cap_pct) + 0.01:
        raise HTTPException(
            status_code=400,
            detail=(
                f"计划仓位 {planned:.0f}% 超过服务端限仓 {cap_pct:.0f}%"
                "（情绪期仓位表×明日计划取小，服务端口径）"
            ),
        )
    if conn is not None and review_date and exposure_limit is not None:
        other_pct = _other_holdings_exposure_pct(conn, review_date, symbol)
        projected = other_pct + planned
        if projected > float(exposure_limit) + 0.01:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"加上本次计划仓位后预计总仓位 {projected:.0f}%（已有其他持仓 {other_pct:.0f}% + 本次 {planned:.0f}%）"
                    f"超过服务端总仓位上限 {float(exposure_limit):.0f}%"
                ),
            )


def _entry_gate_sentiment(review_date: str) -> dict:
    """P1-2/C2（2026-11-03 联审拍板）：entry-gate 的情绪输入摘要。

    只读展示闸依据（pool/top_streak/broken_rate/streak_delta + factor），
    前端只渲染不重算。任何取数/评估异常 → {available: False}，不抛、
    不臆造（宽容展示，fail-closed 语义由主链 cap=0 表达）。"""
    from sentiment_cycle import cycle_cap_factor

    try:
        snapshot = _load_cycle_sentiment(review_date)
        factor, factor_reasons = cycle_cap_factor(snapshot, review_date)
    except Exception:  # noqa: BLE001 —— 展示层摘要，任何失败都降为不可用
        return {"available": False, "reason": "情绪日档缺失或未收档"}
    sentiment = (snapshot or {}).get("sentiment") or {}
    return {
        "available": True,
        "trade_date": str((snapshot or {}).get("trade_date") or ""),
        "pool": sentiment.get("pool"),
        "top_streak": sentiment.get("top_streak"),
        "lianban": sentiment.get("lianban"),
        "broken_rate": sentiment.get("broken_rate"),
        "streak_delta": sentiment.get("streak_delta"),
        "factor": factor,
        "factor_reasons": factor_reasons,
    }


@router.get("/entry-gate")
def get_entry_gate(date: str = Query(..., description="复盘日 YYYY-MM-DD")):
    """P1-1 只读闸链预览：{permission, base_cap_pct, cap_pct, reasons, sentiment}。

    与保存路径同一条闸链（权限闸 + 情绪子闸），但被拦时也返回 200——
    cap_pct=0 并把拒因放进 reasons，前端可提前展示「明日闸门状态」
    不必撞 400 才知道。P2-3/C2 追加 sentiment 摘要（闸输入展示，
    前端不重算）；任何内部异常都转 200「闸状态不可用」（fail-closed
    展示：宁可显示不可用，绝不显示为可开仓）。"""
    conn = None
    try:
        conn = get_conn()
        try:
            permission, base_cap = _server_buy_permission(conn, date)
        except HTTPException as exc:
            return {
                "permission": "blocked",
                "base_cap_pct": None,
                "cap_pct": 0.0,
                "reasons": [str(exc.detail)],
                "sentiment": _entry_gate_sentiment(date),
            }
        try:
            cap, reasons = _server_entry_gates(conn, date, "", base_cap, strict_http_400=False)
        except HTTPException as exc:
            return {
                "permission": permission,
                "base_cap_pct": base_cap,
                "cap_pct": 0.0,
                "reasons": [str(exc.detail)],
                "sentiment": _entry_gate_sentiment(date),
            }
        return {
            "permission": permission,
            "base_cap_pct": base_cap,
            "cap_pct": cap,
            "reasons": reasons,
            "sentiment": _entry_gate_sentiment(date),
        }
    except Exception as exc:  # noqa: BLE001 —— 宽容端点：内部任何异常都不 500（含取连失败）
        logger.warning("entry_gate_unavailable date=%s err=%s", date, exc)
        return {
            "permission": "unavailable",
            "base_cap_pct": None,
            "cap_pct": 0.0,
            "reasons": [f"闸状态不可用（{exc.__class__.__name__}），按不可开仓处理"],
            "sentiment": {"available": False, "reason": "闸状态不可用"},
        }
    finally:
        if conn is not None:
            conn.close()


@router.post("", response_model=ReviewOut, dependencies=[Depends(require_local_write)])
def save_review(
    review: ReviewCreate,
    version_reason: str = Query("", max_length=200),
):
    """保存复盘。同一只股票同一日期重复保存会覆盖更新。"""
    _require_trade_date(review.review_date)
    with closing(get_conn()) as conn:
        data = _clean_values(review)
        if (data.get("next_action") or "observe") in ("buy", "add"):
            # 护栏补强建议1（2026-11-03）：买入/加仓的服务端硬闸——权限/退潮/
            # 账户闸门自取，落库以后端取的 tomorrow_permission 为准；
            # P0-1：仓位上限闸同链接入——权限闸 → 仓位闸 → 硬规则；
            # P1-1：情绪周期子闸接入（只许调低 cap）——权限闸 → 子闸链 → 仓位闸
            buy_permission, cap_pct = _server_buy_permission(conn, review.review_date)
            data["tomorrow_permission"] = buy_permission
            gated_cap, _gate_reasons = _server_entry_gates(
                conn, review.review_date, review.symbol, cap_pct,
            )
            _validate_position_cap(
                data, gated_cap,
                conn=conn, symbol=review.symbol, review_date=review.review_date,
                exposure_limit=cap_pct,
            )
        _validate_hard_risk_rules(data)
        _validate_holding_discipline(conn, data, review.symbol, review.review_date)
        previous_row = conn.execute(
            "SELECT * FROM reviews WHERE symbol=? AND review_date=?",
            (review.symbol, review.review_date),
        ).fetchone()
        previous = dict(previous_row) if previous_row else None
        previous_stop = 0
        if previous:
            previous_stop = float(previous["stop_price"] or previous["initial_stop_price"] or 0)
        next_stop = float(data.get("stop_price") or data.get("initial_stop_price") or 0)
        reset_stop_confirmation = review.position_status == "holding" and (
            previous is None or abs(previous_stop - next_stop) > 0.000001
        )
        columns = list(data.keys())
        placeholders = ",".join("?" for _ in columns)
        updates = ",".join(
            f"{column}=excluded.{column}" for column in columns
            if column not in ("symbol", "review_date")
        )
        conn.execute(
            f"""INSERT INTO reviews ({','.join(columns)}) VALUES ({placeholders})
            ON CONFLICT(symbol, review_date) DO UPDATE SET
            {updates}, updated_at=datetime('now','localtime')""",
            [data[column] for column in columns],
        )
        conn.execute(
            """INSERT INTO review_pool (review_date, symbol, name, priority, status)
            VALUES (?, ?, ?, ?, 'done')
            ON CONFLICT(review_date, symbol) DO UPDATE SET
            name=CASE WHEN excluded.name != '' THEN excluded.name ELSE review_pool.name END,
            priority=CASE WHEN excluded.priority='holding' THEN 'holding' ELSE review_pool.priority END,
            status='done',
            stop_order_confirmed=CASE WHEN ? THEN 0 ELSE review_pool.stop_order_confirmed END,
            updated_at=datetime('now','localtime')""",
            (
                review.review_date, review.symbol, review.name or "",
                "holding" if review.position_status == "holding" else "normal",
                1 if reset_stop_confirmation else 0,
            ),
        )
        if review.position_status != "holding":
            # 不再持仓：只把 holding 降回 normal，用户手动标的 focus 必须保留——
            # 无差别抹成 normal 会把观察重点票的标记静默清掉
            conn.execute(
                """UPDATE review_pool SET priority=CASE WHEN priority='holding' THEN 'normal' ELSE priority END,
                stop_order_confirmed=0,
                updated_at=datetime('now','localtime') WHERE review_date=? AND symbol=?""",
                (review.review_date, review.symbol),
            )
        row = conn.execute(
            "SELECT * FROM reviews WHERE symbol=? AND review_date=?",
            (review.symbol, review.review_date),
        ).fetchone()
        saved = dict(row)
        changed_fields = _changed_review_fields(previous, saved)
        if previous is not None and changed_fields:
            _ensure_review_baseline(conn, previous)
        if changed_fields:
            _record_review_version(
                conn,
                saved,
                "首次保存" if previous is None else version_reason or "更新复盘",
                changed_fields,
            )
        conn.commit()
        return saved


@router.get("/by/{symbol}/{date}", response_model=ReviewOut)
def get_one(symbol: str, date: str):
    with closing(get_conn()) as conn:
        row = conn.execute(
            "SELECT * FROM reviews WHERE symbol=? AND review_date=?", (symbol, date)
        ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="未找到该复盘记录")
    return dict(row)


@router.get("/risk-settings", response_model=RiskSettingsOut)
def get_risk_settings():
    with closing(get_conn()) as conn:
        row = conn.execute("SELECT * FROM risk_settings WHERE id=1").fetchone()
    return dict(row)


@router.put("/risk-settings", response_model=RiskSettingsOut, dependencies=[Depends(require_local_write)])
def update_risk_settings(settings: RiskSettingsUpdate):
    with closing(get_conn()) as conn:
        data = settings.model_dump()
        assignments = ",".join(f"{key}=?" for key in data)
        conn.execute(
            f"UPDATE risk_settings SET {assignments}, updated_at=datetime('now','localtime') WHERE id=1",
            list(data.values()),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM risk_settings WHERE id=1").fetchone()
    return dict(row)


@router.get("/daily-memo/{date}", response_model=DailyMemoOut)
def get_daily_memo(date: str):
    with closing(get_conn()) as conn:
        # 当日行必须非空才算数：存过空备忘（textarea 空着点了保存）的日期若
        # 直接返回空行，沿用分支永远走不到，用户会看到空备忘以为内容被删
        # （2026-10-14 实锤：10-09/10-12/10-13 三行空备忘遮住了 9-22 的教训
        # 沿用，时有时无）。空行自然穿透到下方沿用分支——用户想彻底清空当天
        # 备忘是做不到的，保存空内容 = 显示时沿用最近一条非空历史备忘
        row = conn.execute(
            "SELECT * FROM daily_memos WHERE review_date=? AND trim(content) != ''",
            (date,),
        ).fetchone()
        if row:
            result = dict(row)
            result["source_date"] = row["review_date"]
            result["is_carried"] = False
            return result
        row = conn.execute(
            """SELECT * FROM daily_memos
            WHERE review_date < ? AND trim(content) != ''
            ORDER BY review_date DESC LIMIT 1""",
            (date,),
        ).fetchone()
    if not row:
        return {"review_date": date, "content": "", "source_date": None, "is_carried": False}
    result = dict(row)
    result["source_date"] = row["review_date"]
    result["review_date"] = date
    result["is_carried"] = True
    return result


@router.put("/daily-memo/{date}", response_model=DailyMemoOut, dependencies=[Depends(require_local_write)])
def save_daily_memo(date: str, memo: DailyMemoCreate):
    if memo.review_date != date:
        raise HTTPException(status_code=400, detail="备忘录日期不一致")
    _require_trade_date(date)
    with closing(get_conn()) as conn:
        conn.execute(
            """INSERT INTO daily_memos (review_date, content)
            VALUES (?, ?)
            ON CONFLICT(review_date) DO UPDATE SET
            content=excluded.content, updated_at=datetime('now','localtime')""",
            (date, memo.content),
        )
        conn.commit()
        row = conn.execute(
            "SELECT * FROM daily_memos WHERE review_date=?", (date,)
        ).fetchone()
    return dict(row)


@router.post("/theme-events/suggest", response_model=ThemeSuggestionOut)
def suggest_theme_event_sectors(request: ThemeSuggestionRequest):
    return {
        "suggestions": suggest_theme_sectors(request.text),
        "sectors": list_theme_sectors(),
    }


@router.get("/theme-events/{date}", response_model=List[ThemeEventOut])
def list_theme_events(date: str):
    with closing(get_conn()) as conn:
        rows = conn.execute(
            "SELECT * FROM theme_events WHERE review_date=? ORDER BY id DESC",
            (date,),
        ).fetchall()
    return [_theme_row(row) for row in rows]


@router.post("/theme-events", response_model=ThemeEventOut, dependencies=[Depends(require_local_write)])
def create_theme_event(event: ThemeEventCreate):
    title = event.title.strip()
    content = event.content.strip()
    suggestions = suggest_theme_sectors(f"{title}\n{content}")
    sector = event.sector.strip() or (suggestions[0] if suggestions else "")
    if not sector:
        raise HTTPException(status_code=400, detail="未识别到板块，请先手动选择关联板块")
    validation = _validate_theme_event(
        event.review_date, sector, event.source_level, suggestions,
    )
    data = {
        **event.model_dump(),
        "title": title,
        "content": content,
        "source_name": event.source_name.strip(),
        "source_url": event.source_url.strip(),
        "sector": sector,
        **validation,
    }
    with closing(get_conn()) as conn:
        count = conn.execute(
            "SELECT COUNT(*) FROM theme_events WHERE review_date=?",
            (event.review_date,),
        ).fetchone()[0]
        if count >= 5:
            raise HTTPException(status_code=400, detail="每天最多保留5条题材线索，请先删除低价值线索")
        columns = list(data.keys())
        conn.execute(
            f"INSERT INTO theme_events ({','.join(columns)}) VALUES ({','.join('?' for _ in columns)})",
            [data[column] for column in columns],
        )
        conn.commit()
        row = conn.execute("SELECT * FROM theme_events WHERE id=last_insert_rowid()").fetchone()
    return _theme_row(row)


@router.patch("/theme-events/{event_id}", response_model=ThemeEventOut, dependencies=[Depends(require_local_write)])
def update_theme_event(event_id: int, event: ThemeEventUpdate):
    with closing(get_conn()) as conn:
        row = conn.execute("SELECT * FROM theme_events WHERE id=?", (event_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="题材线索不存在")
        current = dict(row)
        patch = event.model_dump(exclude_unset=True)
        merged = {**current, **patch}
        title = str(merged.get("title") or "").strip()
        content = str(merged.get("content") or "").strip()
        sector = str(merged.get("sector") or "").strip()
        if not title or not sector:
            raise HTTPException(status_code=400, detail="事件标题和关联板块不能为空")
        suggestions = suggest_theme_sectors(f"{title}\n{content}")
        validation = _validate_theme_event(
            str(current["review_date"]), sector, str(merged.get("source_level") or "B"), suggestions,
        )
        data = {
            **patch,
            "title": title,
            "content": content,
            "source_name": str(merged.get("source_name") or "").strip(),
            "source_url": str(merged.get("source_url") or "").strip(),
            "sector": sector,
            **validation,
        }
        assignments = ",".join(f"{key}=?" for key in data)
        conn.execute(
            f"UPDATE theme_events SET {assignments}, updated_at=datetime('now','localtime') WHERE id=?",
            [*data.values(), event_id],
        )
        conn.commit()
        row = conn.execute("SELECT * FROM theme_events WHERE id=?", (event_id,)).fetchone()
    return _theme_row(row)


@router.post("/theme-events/{event_id}/revalidate", response_model=ThemeEventOut, dependencies=[Depends(require_local_write)])
def revalidate_theme_event(event_id: int):
    with closing(get_conn()) as conn:
        row = conn.execute("SELECT * FROM theme_events WHERE id=?", (event_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="题材线索不存在")
        current = dict(row)
        suggestions = suggest_theme_sectors(f"{current['title']}\n{current['content']}")
        validation = _validate_theme_event(
            current["review_date"], current["sector"], current["source_level"], suggestions,
        )
        assignments = ",".join(f"{key}=?" for key in validation)
        conn.execute(
            f"UPDATE theme_events SET {assignments}, updated_at=datetime('now','localtime') WHERE id=?",
            [*validation.values(), event_id],
        )
        conn.commit()
        row = conn.execute("SELECT * FROM theme_events WHERE id=?", (event_id,)).fetchone()
    return _theme_row(row)


@router.delete("/theme-events/{event_id}", dependencies=[Depends(require_local_write)])
def delete_theme_event(event_id: int):
    with closing(get_conn()) as conn:
        deleted = conn.execute("DELETE FROM theme_events WHERE id=?", (event_id,)).rowcount
        conn.commit()
    if not deleted:
        raise HTTPException(status_code=404, detail="题材线索不存在")
    return {"deleted": event_id}


@router.get("", response_model=List[ReviewOut])
def list_reviews(
    symbol: Optional[str] = Query(None), limit: int = Query(50, le=500)
):
    with closing(get_conn()) as conn:
        if symbol:
            rows = conn.execute(
                "SELECT * FROM reviews WHERE symbol=? ORDER BY review_date DESC LIMIT ?",
                (symbol, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM reviews ORDER BY review_date DESC, id DESC LIMIT ?", (limit,)
            ).fetchall()
    return [dict(r) for r in rows]


def _build_pool_draft(symbol: str, review_date: str, market: dict, latest: dict | None,
                      settings: dict, account_gate_closed: bool, account_gate_reasons: list) -> dict:
    """Network fetch + pure computation for one pool symbol. No DB access."""
    profile = get_asset_profile(symbol)
    quote = get_quote(symbol, review_date)
    kline = get_kline(symbol, 80, review_date)
    return build_auto_review_draft(
        quote=quote,
        kline=kline,
        market=market,
        review=latest,
        risk_settings=settings,
        profile=profile,
        account_gate_closed=account_gate_closed,
        account_gate_reasons=account_gate_reasons,
    )


def _run_pool_tasks_with_deadline(tasks, runner, timeout_seconds: float = 45):
    """Run pool tasks without waiting for overdue network workers on return."""
    if not tasks:
        return []

    executor = ThreadPoolExecutor(max_workers=min(4, len(tasks)))
    futures = {}
    not_done = set()
    try:
        futures = {executor.submit(runner, task): task for task in tasks}
        _, not_done = wait(futures, timeout=timeout_seconds)
        outcomes = []
        for future, task in futures.items():
            if future in not_done:
                outcomes.append((task[0], None, "行情抓取超时（外连卡死），请稍后重试智能复盘"))
                continue
            try:
                outcomes.append(future.result())
            except Exception as exc:
                outcomes.append((task[0], None, str(exc)[:240]))
        return outcomes
    finally:
        for future in not_done:
            future.cancel()
        executor.shutdown(wait=False, cancel_futures=True)


def _recover_stale_pool_analysis(conn, review_date: str) -> None:
    """Release rows left in analyzing after a previous interrupted batch."""
    conn.execute(
        """UPDATE review_pool SET auto_review_status='error',
           auto_error='上次智能复盘未完成，请重试', updated_at=datetime('now','localtime')
           WHERE review_date=? AND auto_review_status='analyzing'
           AND updated_at < datetime('now','localtime','-2 minutes')""",
        (review_date,),
    )


@router.post("/pool/auto-review", response_model=List[PoolItemOut], dependencies=[Depends(require_local_write)])
def auto_review_pool(request: AutoReviewRequest):
    from tushare_client import _format_date, resolve_trade_date

    # 判词冻结（对齐选股器口径纪律）：auto_action 会进判词验收的分子，
    # 允许对历史日期重跑就等于事后改写已公布的命中率——只有最新已发布
    # 交易日可以生成/更新智能复盘
    latest_published = _format_date(resolve_trade_date(None))
    if request.review_date != latest_published:
        raise HTTPException(
            status_code=409,
            detail=f"判词已冻结：只能为最新已发布交易日（{latest_published}）生成智能复盘，历史日期保持原判",
        )
    market = get_market_overview_resilient(request.review_date)

    # 第一段短事务：同步持仓池、读取风控设置与待复盘行，并标记 analyzing。
    conn = get_conn()
    try:
        _sync_holding_pool(conn, request.review_date)
        settings = dict(conn.execute("SELECT * FROM risk_settings WHERE id=1").fetchone())
        account_gate_closed, account_gate_reasons = _account_gate_state(
            conn, request.review_date, settings, market,
        )
        _recover_stale_pool_analysis(conn, request.review_date)
        if request.symbols:
            symbols = list(dict.fromkeys(str(symbol).strip() for symbol in request.symbols if str(symbol).strip()))
            placeholders = ",".join("?" for _ in symbols)
            pool_rows = conn.execute(
                f"SELECT * FROM review_pool WHERE review_date=? AND symbol IN ({placeholders}) ORDER BY id",
                [request.review_date, *symbols],
            ).fetchall() if symbols else []
        else:
            pool_rows = conn.execute(
                "SELECT * FROM review_pool WHERE review_date=? ORDER BY id",
                (request.review_date,),
            ).fetchall()
        if not pool_rows:
            raise HTTPException(status_code=404, detail="复盘池中没有可自动复盘的股票")
        tasks = []
        for pool_row in pool_rows:
            pool_id = int(pool_row["id"])
            symbol = str(pool_row["symbol"])
            latest = conn.execute(
                """SELECT * FROM reviews WHERE symbol=? AND review_date<=?
                ORDER BY review_date DESC, id DESC LIMIT 1""",
                (symbol, request.review_date),
            ).fetchone()
            tasks.append((pool_id, symbol, dict(latest) if latest else None))
            conn.execute(
                "UPDATE review_pool SET auto_review_status='analyzing', auto_error='', updated_at=datetime('now','localtime') WHERE id=?",
                (pool_id,),
            )
        conn.commit()
    finally:
        conn.close()

    # 网络抓取阶段：不持有数据库连接，适度并发（上限4）。
    def run_task(task):
        pool_id, symbol, latest = task
        try:
            return pool_id, _build_pool_draft(
                symbol, request.review_date, market, latest,
                settings, account_gate_closed, account_gate_reasons,
            ), None
        except Exception as exc:
            return pool_id, None, str(exc)[:240]

    # 卡死保护：requests 的读超时可被逐字节响应重置（代理黑洞连接），
    # executor.map 会无限等最慢线程。整体截止兜底，超时票标 error 可重试，
    # 慢线程即使日后返回也不落库，不覆盖已写入的超时状态。
    outcomes = _run_pool_tasks_with_deadline(tasks, run_task)

    # 第二段短事务：批量落库。
    conn = get_conn()
    try:
        for pool_id, draft, error in outcomes:
            if draft is not None:
                assignments = ",".join(f"{key}=?" for key in draft)
                conn.execute(
                    f"UPDATE review_pool SET {assignments}, updated_at=datetime('now','localtime') WHERE id=?",
                    [*draft.values(), pool_id],
                )
            else:
                conn.execute(
                    """UPDATE review_pool SET auto_review_status='error', auto_error=?,
                    auto_generated_at=datetime('now','localtime'), updated_at=datetime('now','localtime')
                    WHERE id=?""",
                    (error, pool_id),
                )
        conn.commit()
    finally:
        conn.close()
    return list_pool(request.review_date)


@router.get("/pool-verdict-audit/{date}")
def pool_verdict_audit(date: str):
    """个股判词验收：昨日复盘池操作建议 vs 今日实际涨跌。

    与板块判词验收同一模式：防守类（清仓/减仓）命中=次日跌、进攻类（持有）
    命中=次日涨；±0.5% 噪声带记平不计分母；观察无方向不计。命中率对照
    当日被验股票的自然涨/跌占比基准——建议值不值钱由数据持续作证。
    """
    import logging as _logging

    from tushare_client import (
        _format_date, get_daily_pct_map, resolve_calendar_trade_date, resolve_trade_date,
    )

    logger = _logging.getLogger("pool_verdict_audit")
    try:
        td = resolve_trade_date(date)
        today_iso = f"{td[:4]}-{td[4:6]}-{td[6:8]}"
    except Exception:
        raise HTTPException(status_code=400, detail="交易日解析失败")

    conn = get_conn()
    try:
        previous_date = conn.execute(
            """SELECT MAX(review_date) FROM review_pool
               WHERE review_date < ? AND auto_action != ''""",
            (today_iso,),
        ).fetchone()[0]
        if not previous_date:
            return {
                "review_date": today_iso, "previous_date": None, "rows": [],
                "by_action": [], "hit_count": 0, "total": 0, "hit_rate_pct": None,
                "neutral_count": 0, "observe_count": 0,
                "baseline_up_pct": None, "baseline_down_pct": None,
                "adjacent": True, "gap_note": "",
            }
        # T+1 验收只在相邻交易日成立：MAX(review_date) 拿到的可能是很久以前的旧判词
        # （用户不是每天跑智能复盘），隔 N 日的涨跌去验收"T+1 建议"完全失真。
        # 非相邻时不出验收行，改为返回间隔说明
        day_before = (
            datetime.strptime(today_iso, "%Y-%m-%d") - timedelta(days=1)
        ).strftime("%Y-%m-%d")
        try:
            prev_trading_compact = resolve_calendar_trade_date(day_before)
            prev_trading_iso = _format_date(prev_trading_compact)
        except Exception:
            prev_trading_iso = None
        if prev_trading_iso and previous_date != prev_trading_iso:
            return {
                "review_date": today_iso, "previous_date": previous_date, "rows": [],
                "by_action": [], "hit_count": 0, "total": 0, "hit_rate_pct": None,
                "neutral_count": 0, "observe_count": 0,
                "baseline_up_pct": None, "baseline_down_pct": None,
                "adjacent": False,
                "gap_note": (
                    f"最近一次判词在 {previous_date}（非上一交易日 {prev_trading_iso}），"
                    "隔日验收口径不成立，本次不出验收行；每个交易日收盘后跑一次智能复盘即可恢复"
                ),
            }
        pool_rows = conn.execute(
            """SELECT symbol, name, auto_action, auto_action_label, auto_sector,
                      auto_sector_label, priority
               FROM review_pool
               WHERE review_date = ? AND auto_action != ''""",
            (previous_date,),
        ).fetchall()
    finally:
        conn.close()
    if not pool_rows:
        return {
            "review_date": today_iso, "previous_date": previous_date, "rows": [],
            "by_action": [], "hit_count": 0, "total": 0, "hit_rate_pct": None,
            "neutral_count": 0, "observe_count": 0,
            "baseline_up_pct": None, "baseline_down_pct": None,
            "adjacent": True, "gap_note": "",
        }

    try:
        pct_map = get_daily_pct_map(td)
    except Exception:
        logger.warning("个股验收取日线失败", exc_info=True)
        pct_map = {}

    def _ts_code(symbol: str) -> str:
        if symbol.startswith(("4", "8", "92")):
            return f"{symbol}.BJ"
        return f"{symbol}.SH" if symbol.startswith(("5", "6", "9")) else f"{symbol}.SZ"

    _NEUTRAL_BAND = 0.5
    _DIRECTION = {"sell": "bearish", "reduce": "bearish", "hold": "bullish"}
    rows = []
    for item in pool_rows:
        symbol = str(item["symbol"] or "")
        action = str(item["auto_action"] or "")
        today_pct = pct_map.get(_ts_code(symbol))
        today_pct = round(float(today_pct), 2) if today_pct is not None else None
        direction = _DIRECTION.get(action)
        if direction is None or today_pct is None:
            outcome = "observe" if direction is None else "pending"
            hit = None
        elif abs(today_pct) <= _NEUTRAL_BAND:
            outcome, hit = "flat", None
        else:
            hit = today_pct > 0 if direction == "bullish" else today_pct < 0
            outcome = "hit" if hit else "miss"
        rows.append({
            "symbol": symbol,
            "name": str(item["name"] or ""),
            "action": action,
            "action_label": str(item["auto_action_label"] or action),
            "direction": direction,
            "sector": str(item["auto_sector"] or ""),
            "sector_label": str(item["auto_sector_label"] or ""),
            "today_pct": today_pct,
            "hit": hit,
            "outcome": outcome,
            "board_display": str(item["auto_sector"] or ""),
        })

    # 概念闸门修复前入库的旧池条目 sector 仍是壳行业（澳洋健康·医疗）：
    # 出口按概念改判尽力洗一遍。peek 只读缓存且按日键控——概念成分是慢变量，
    # 前一日缓存未命中时回退用当日缓存（判词表仍按前一日对齐）
    try:
        import concept_overlay
        import decision_engine

        _pcts, _members = decision_engine._family_tables(previous_date)
        if _pcts:
            for row in rows:
                concepts = concept_overlay.peek_stock_concepts(
                    row["symbol"], previous_date,
                ) or concept_overlay.peek_stock_concepts(
                    row["symbol"], today_iso,
                )
                if not concepts:
                    continue

                def _provider(symbol, trade_date, _c=concepts):
                    return _c

                _family, concept = concept_overlay.effective_family(
                    row["symbol"], row["sector"], row["today_pct"],
                    _pcts, previous_date,
                    concepts_provider=_provider,
                    family_members=_members,
                )
                if concept:
                    row["board_display"] = concept
    except Exception:
        pass

    scored = [row for row in rows if row["outcome"] in ("hit", "miss")]

    def _split_rate(direction: str) -> dict:
        subset = [row for row in scored if row["direction"] == direction]
        hits = sum(1 for row in subset if row["outcome"] == "hit")
        return {
            "scored": len(subset), "hits": hits,
            "hit_rate_pct": round(hits / len(subset) * 100, 1) if subset else None,
        }

    by_action = []
    for action, label in (("sell", "清仓"), ("reduce", "减仓"), ("hold", "持有")):
        subset = [row for row in scored if row["action"] == action]
        if not subset:
            continue
        hits = sum(1 for row in subset if row["outcome"] == "hit")
        by_action.append({
            "action": action, "action_label": label,
            "direction": _DIRECTION[action],
            "scored": len(subset), "hits": hits,
            "hit_rate_pct": round(hits / len(subset) * 100, 1),
        })

    pct_values = [row["today_pct"] for row in rows if row["today_pct"] is not None]
    baseline_count = len(pct_values)
    hit_count = sum(1 for row in scored if row["outcome"] == "hit")
    rows.sort(key=lambda row: (row["hit"] is not True, -(row["today_pct"] if row["today_pct"] is not None else -9999.0)))
    return {
        "review_date": today_iso,
        "previous_date": previous_date,
        "rows": rows,
        "by_action": by_action,
        "hit_count": hit_count,
        "total": len(scored),
        "hit_rate_pct": round(hit_count / len(scored) * 100, 1) if scored else None,
        "bull": _split_rate("bullish"),
        "bear": _split_rate("bearish"),
        "neutral_count": sum(1 for row in rows if row["outcome"] == "flat"),
        "observe_count": sum(1 for row in rows if row["outcome"] == "observe"),
        "baseline_count": baseline_count,
        "baseline_up_pct": round(sum(1 for v in pct_values if v > 0) / baseline_count * 100, 1) if baseline_count else None,
        "baseline_down_pct": round(sum(1 for v in pct_values if v < 0) / baseline_count * 100, 1) if baseline_count else None,
        "adjacent": True,
        "gap_note": "",
    }


def _resolve_pool_trade_date(date_iso: str) -> str | None:
    """复盘池日期归一到交易日（2026-09-18 P2-7）：GET /pool 是写接口（首行
    就同步持仓入池），非交易日（周末/节假日/自然日首拉）原样进 _sync_
    holding_pool 会写出幽灵行——库内 5 条周末行实锤。归一到 ≤ 该日的最近
    交易日；日历解析失败返回 None，调用方跳过同步只读（宁可不写不写脏）。"""
    try:
        import tushare_client as tc

        return tc._format_date(tc.resolve_calendar_trade_date(date_iso))
    except Exception:
        return None


@router.get("/pool/{date}", response_model=List[PoolItemOut])
def list_pool(date: str):
    with closing(get_conn()) as conn:
        resolved = _resolve_pool_trade_date(date)
        if resolved is not None:
            # 非交易日归一到上一交易日（周末打开页面=看周五池）；
            # 解析失败（resolved=None）保留原日期但跳过持仓同步，杜绝脏写
            date = resolved
            _sync_holding_pool(conn, date)
        rows = conn.execute(
            """SELECT p.*,
            COALESCE((
                SELECT r.smart_risk_score FROM reviews r
                WHERE r.symbol=p.symbol AND r.review_date<=p.review_date
                ORDER BY r.review_date DESC, r.id DESC LIMIT 1
            ), 0) AS risk_score,
            COALESCE((
                SELECT r.logic_status FROM reviews r
                WHERE r.symbol=p.symbol AND r.review_date<=p.review_date
                ORDER BY r.review_date DESC, r.id DESC LIMIT 1
            ), '') AS logic_status,
            COALESCE((
                SELECT r.position_status FROM reviews r
                WHERE r.symbol=p.symbol AND r.review_date<=p.review_date
                ORDER BY r.review_date DESC, r.id DESC LIMIT 1
            ), '') AS latest_position_status,
            COALESCE((
                SELECT CASE
                    WHEN COALESCE(r.stop_price, 0) > 0 THEN r.stop_price
                    WHEN COALESCE(r.initial_stop_price, 0) > 0 THEN r.initial_stop_price
                    ELSE 0 END
                FROM reviews r
                WHERE r.symbol=p.symbol AND r.review_date<=p.review_date
                ORDER BY r.review_date DESC, r.id DESC LIMIT 1
            ), 0) AS active_stop_price,
            COALESCE((
                SELECT r.emotion_cycle FROM reviews r
                WHERE r.symbol=p.symbol AND r.review_date<=p.review_date
                ORDER BY r.review_date DESC, r.id DESC LIMIT 1
            ), '') AS latest_emotion_cycle
            FROM review_pool p WHERE p.review_date=?
            ORDER BY risk_score DESC,
            CASE p.priority WHEN 'holding' THEN 0 WHEN 'focus' THEN 1 ELSE 2 END,
            p.sort_order, p.id""",
            (date,),
        ).fetchall()
    try:
        market = get_market_overview_resilient(date)
    except Exception:
        market = {}
    # 持仓行的当日收盘价：破位检测不能只依赖 auto_current_price（没跑过智能复盘
    # 的持仓会漏检破位、闸门漏关）。共用日线帧缓存，一个交易日只拉一次
    close_map = {}
    if any(row["latest_position_status"] == "holding" for row in rows):
        try:
            from tushare_client import get_daily_close_map

            td_compact = date.replace("-", "")
            close_map = get_daily_close_map(td_compact)
        except Exception:
            close_map = {}

    def _ts_code(symbol: str) -> str:
        if symbol.startswith(("4", "8", "92")):
            return f"{symbol}.BJ"
        return f"{symbol}.SH" if symbol.startswith(("5", "6", "9")) else f"{symbol}.SZ"

    result = []
    for row in rows:
        item = dict(row)
        if item.get("latest_position_status") == "holding":
            close = close_map.get(_ts_code(str(item["symbol"])))
            item["latest_close"] = round(float(close), 3) if close is not None else None
        else:
            item["latest_close"] = None
        suggestion = _build_pool_suggestion(item, market)
        item["suggested_action"] = suggestion[0]
        item["suggested_action_label"] = suggestion[1]
        item["suggested_action_reason"] = suggestion[2]
        result.append(item)
    return result


@router.post("/pool", response_model=PoolItemOut, dependencies=[Depends(require_local_write)])
def add_pool_item(item: PoolItemCreate):
    with closing(get_conn()) as conn:
        resolved = _resolve_pool_trade_date(item.review_date)
        if resolved is None or resolved != item.review_date:
            raise HTTPException(
                status_code=400,
                detail=f"{item.review_date} 非交易日，复盘池以交易日记账（请选择最近交易日）",
            )
        conn.execute(
            """INSERT INTO review_pool (review_date, symbol, name, priority)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(review_date, symbol) DO UPDATE SET
            name=CASE WHEN excluded.name != '' THEN excluded.name ELSE review_pool.name END,
            updated_at=datetime('now','localtime')""",
            (item.review_date, item.symbol, item.name or "", item.priority),
        )
        conn.commit()
        row = conn.execute(
            "SELECT * FROM review_pool WHERE review_date=? AND symbol=?",
            (item.review_date, item.symbol),
        ).fetchone()
    return dict(row)


@router.patch("/pool/{pool_id}", response_model=PoolItemOut, dependencies=[Depends(require_local_write)])
def update_pool_item(pool_id: int, item: PoolItemUpdate):
    with closing(get_conn()) as conn:
        row = conn.execute("SELECT * FROM review_pool WHERE id=?", (pool_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="复盘池项目不存在")
        data = item.model_dump(exclude_unset=True)
        if data.get("stop_order_confirmed"):
            latest = conn.execute(
                """SELECT position_status,
                CASE WHEN COALESCE(stop_price, 0) > 0 THEN stop_price
                     WHEN COALESCE(initial_stop_price, 0) > 0 THEN initial_stop_price
                     ELSE 0 END AS active_stop_price
                FROM reviews WHERE symbol=? AND review_date<=?
                ORDER BY review_date DESC, id DESC LIMIT 1""",
                (row["symbol"], row["review_date"]),
            ).fetchone()
            if not latest or latest["position_status"] != "holding" or float(latest["active_stop_price"] or 0) <= 0:
                raise HTTPException(status_code=400, detail="持仓缺少有效防守价，不能确认止损条件单")
        if data:
            assignments = ",".join(f"{key}=?" for key in data)
            conn.execute(
                f"UPDATE review_pool SET {assignments}, updated_at=datetime('now','localtime') WHERE id=?",
                [*data.values(), pool_id],
            )
            conn.commit()
        row = conn.execute("SELECT * FROM review_pool WHERE id=?", (pool_id,)).fetchone()
    return dict(row)


@router.delete("/pool/{pool_id}", dependencies=[Depends(require_local_write)])
def delete_pool_item(pool_id: int):
    with closing(get_conn()) as conn:
        row = conn.execute("SELECT * FROM review_pool WHERE id=?", (pool_id,)).fetchone()
        if row:
            latest = conn.execute(
                """SELECT position_status FROM reviews WHERE symbol=? AND review_date<=?
                   ORDER BY review_date DESC, id DESC LIMIT 1""",
                (row["symbol"], row["review_date"]),
            ).fetchone()
            if latest and latest["position_status"] == "holding":
                raise HTTPException(
                    status_code=409,
                    detail="持仓票不可移出复盘池（先在复盘表单了结持仓）；直接删除会被持仓同步自动加回且丢失全部智能草稿",
                )
        conn.execute("DELETE FROM review_pool WHERE id=?", (pool_id,))
        conn.commit()
    return {"deleted": pool_id}


@router.put("/{review_id}", response_model=ReviewOut, dependencies=[Depends(require_local_write)])
def update_review(
    review_id: int,
    review: ReviewUpdate,
    version_reason: str = Query("", max_length=200),
):
    with closing(get_conn()) as conn:
        row = conn.execute("SELECT * FROM reviews WHERE id=?", (review_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="记录不存在")
        previous = dict(row)
        data = review.model_dump(exclude_unset=True)
        data = {key: value for key, value in data.items() if key in REVIEW_FIELDS}
        if any(key in data for key in ("plan_triggered", "execution_status", "deviation_reason")):
            data["plan_checked_at"] = datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d %H:%M:%S")
        merged = {**previous, **data}
        if (merged.get("next_action") or "observe") in ("buy", "add"):
            # 护栏补强建议1（2026-11-03）：修改路径与新建同闸——把动作改成
            # 买入/加仓也必须过服务端权限硬闸，落库以后端值为准；
            # P0-1：仓位上限闸同链接入，与 POST 同一口径；
            # P1-1：情绪周期子闸同链（PUT 与 POST 完全同一道闸）
            buy_permission, cap_pct = _server_buy_permission(conn, previous["review_date"])
            data["tomorrow_permission"] = buy_permission
            merged["tomorrow_permission"] = buy_permission
            gated_cap, _gate_reasons = _server_entry_gates(
                conn, previous["review_date"], previous["symbol"], cap_pct,
            )
            _validate_position_cap(
                merged, gated_cap,
                conn=conn, symbol=previous["symbol"], review_date=previous["review_date"],
                exposure_limit=cap_pct,
            )
        if data:
            # 2026-12-08 进化审 Wave 2：堵「改历史/前日 holding 为 watch/exited 洗白持仓基线」漏洞
            if previous.get("position_status") == "holding" and merged.get("position_status") != "holding":
                if merged.get("position_status") == "watch":
                    raise HTTPException(
                        status_code=400,
                        detail="已建仓持仓记录不可改为 watch（防止洗白防守价与持有上限基准）；清仓请改为 exited 正常了结",
                    )
                variants = _symbol_variants(previous["symbol"])
                placeholders = ",".join("?" for _ in variants)
                later_holding = conn.execute(
                    f"""SELECT id, review_date FROM reviews
                        WHERE symbol IN ({placeholders}) AND review_date > ? AND position_status='holding'
                        LIMIT 1""",
                    (*variants, previous["review_date"]),
                ).fetchone()
                if later_holding is not None:
                    raise HTTPException(
                        status_code=400,
                        detail=(
                            f"该票在更晚日期（{later_holding['review_date']}）仍有持仓记录，"
                            "禁止修改历史持仓状态洗白基线"
                        ),
                    )
            # PUT 与 POST 同一套纪律硬规则：这里不拦的话，绕开表单直接 PUT
            # 可以把 next_action 改成任何被禁动作
            _validate_hard_risk_rules(merged)
            _validate_holding_discipline(conn, merged, previous["symbol"], previous["review_date"])
            assignments = ",".join(f"{key}=?" for key in data)
            conn.execute(
                f"UPDATE reviews SET {assignments}, updated_at=datetime('now','localtime') WHERE id=?",
                [*data.values(), review_id],
            )
        row = conn.execute("SELECT * FROM reviews WHERE id=?", (review_id,)).fetchone()
        saved = dict(row)
        changed_fields = _changed_review_fields(previous, saved)
        if changed_fields:
            _ensure_review_baseline(conn, previous)
            _record_review_version(conn, saved, version_reason or "更新复盘", changed_fields)
        conn.commit()
        return saved


@router.get("/{review_id}/versions", response_model=List[ReviewVersionOut])
def list_review_versions(review_id: int):
    with closing(get_conn()) as conn:
        rows = conn.execute(
            "SELECT * FROM review_versions WHERE review_id=? ORDER BY version_no DESC",
            (review_id,),
        ).fetchall()
    return [
        {
            **dict(row),
            "changed_fields": json.loads(row["changed_fields"] or "[]"),
            "snapshot": json.loads(row["snapshot_json"] or "{}"),
        }
        for row in rows
    ]


@router.delete("/{review_id}", dependencies=[Depends(require_local_write)])
def delete_review(review_id: int):
    with closing(get_conn()) as conn:
        row = conn.execute(
            "SELECT id, symbol, review_date, position_status FROM reviews WHERE id=?",
            (review_id,),
        ).fetchone()
        if row and row["position_status"] == "holding":
            # 2026-12-08 进化审 Wave 2：与 delete_pool_item 同口径，严禁直接删持仓行销毁止损基线与审计版本
            raise HTTPException(
                status_code=409,
                detail="持仓复盘不可直接删除（请将状态改为 exited 正常了结并保留审计记录）",
            )
        conn.execute("DELETE FROM review_versions WHERE review_id=?", (review_id,))
        conn.execute("DELETE FROM reviews WHERE id=?", (review_id,))
        conn.commit()
    return {"deleted": review_id}
