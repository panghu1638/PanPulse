"""Mechanical batch-review drafts for review-pool items."""

# PEP 604 注解（X | None）惰性化：线上 venv 3.12 原生支持，系统 python3.9
# 会在定义期求值报 TypeError（2026-10-17 统一根治，3.12 零行为变化）
from __future__ import annotations

import json
import math
from datetime import datetime


def _number(value):
    try:
        result = float(value)
        return None if math.isnan(result) else result
    except (TypeError, ValueError):
        return None


def _mean(values):
    clean = [value for value in values if value is not None]
    return sum(clean) / len(clean) if clean else None


def _price(value: float | None, asset_type: str):
    if value is None:
        return None
    return round(value, 3 if asset_type == "etf" else 2)


def _floor_lot(value: float):
    return max(0, math.floor(value / 100) * 100)


def is_market_repairing(market: dict):
    emotion = str((market or {}).get("suggested_emotion") or "")
    structure = " ".join(
        str((market or {}).get(key) or "")
        for key in ("market_structure_label", "market_structure_detail")
    )
    return emotion in ("修复期", "主升期") or "右侧修复" in structure or "修复" in structure


def calculate_atr(kline: list[dict], days: int = 14):
    ranges = []
    previous_close = None
    for item in kline:
        high = _number(item.get("high"))
        low = _number(item.get("low"))
        close = _number(item.get("close"))
        if high is None or low is None or close is None:
            previous_close = close if close is not None else previous_close
            continue
        true_range = high - low
        if previous_close is not None:
            true_range = max(
                true_range,
                abs(high - previous_close),
                abs(low - previous_close),
            )
        ranges.append(true_range)
        previous_close = close
    return _mean(ranges[-days:]) if len(ranges) >= days else None


def calculate_technical_stop(close: float, kline: list[dict], asset_type: str):
    if close <= 0 or len(kline) < 20:
        raise ValueError("至少需要20个交易日才能计算机械防守价")
    closes = [_number(item.get("close")) for item in kline]
    lows = [_number(item.get("low")) for item in kline]
    ma10 = _mean(closes[-10:])
    ma20 = _mean(closes[-20:])
    atr14 = calculate_atr(kline)
    if atr14 is None or atr14 <= 0:
        raise ValueError("ATR数据不足，不能生成机械防守价")

    candidates = [("2倍ATR", close - 2 * atr14)]
    # 「10日结构低点」= 排除当日的最近 10 个交易日低点：lows[-10:-1] 只有 9 根
    recent_lows = [value for value in lows[-11:-1] if value is not None]
    if recent_lows:
        candidates.append(("10日结构低点", min(recent_lows) - 0.2 * atr14))
    if ma10 is not None and 0 < ma10 < close:
        candidates.append(("10日均线", ma10 - 0.5 * atr14))
    if ma20 is not None and 0 < ma20 < close:
        candidates.append(("20日均线", ma20 - 0.5 * atr14))

    minimum_buffer = max(close * (0.012 if asset_type == "etf" else 0.015), atr14 * 0.8)
    maximum_stop = close - minimum_buffer
    valid = [(label, value) for label, value in candidates if 0 < value < close]
    if not valid:
        raise ValueError("没有可用的技术支撑，不能生成机械防守价")
    label, stop = max(valid, key=lambda item: item[1])
    stop = min(stop, maximum_stop)
    return {
        "stop": _price(stop, asset_type),
        "basis": f"{label}+ATR波动缓冲",
        "ma10": _price(ma10, asset_type),
        "ma20": _price(ma20, asset_type),
        "atr14": _price(atr14, asset_type),
    }


def _concept_sector_gate(
    symbol: str,
    industry: str,
    pct_chg,
    trade_date_iso: str,
    validation_rows: list[dict],
) -> tuple[dict | None, str | None]:
    """壳行业票的确认榜对齐：按概念改判后的家族找验证行（莲花·食品壳→通信算力）。

    返回 (同家族最优验证行, 改判概念名)；无改判/无同族行/判词未落库返回 (None, None)，
    调用方回退行业名称精确匹配的旧行为。
    """
    if not symbol or not trade_date_iso or not validation_rows:
        return None, None
    try:
        import concept_overlay
        import decision_engine
        from sector_family import family_of

        family_pcts, family_members = decision_engine._family_tables(trade_date_iso)
        if not family_pcts:
            return None, None
        _family, concept = concept_overlay.effective_family(
            symbol, industry, pct_chg, family_pcts, trade_date_iso,
            family_members=family_members,
        )
        if not concept:
            return None, None
        same_family = [
            row for row in validation_rows
            if family_of(str(row.get("sector") or "")) == family_of(concept)
        ]
        if not same_family:
            return None, None
        group_rank = {"confirmed": 0, "watch": 1, "avoid": 2}
        best = min(
            same_family,
            key=lambda row: group_rank.get(str(row.get("validation_group") or ""), 3),
        )
        return best, concept
    except Exception:
        return None, None


def build_auto_review_draft(
    *,
    quote: dict,
    kline: list[dict],
    market: dict,
    review: dict | None,
    risk_settings: dict,
    profile: dict,
    account_gate_closed: bool,
    account_gate_reasons: list[str],
):
    close = _number(quote.get("close"))
    if close is None or close <= 0:
        raise ValueError("当前收盘价不可用")
    if len(kline) < 20:
        raise ValueError("K线不足20日，暂不生成止盈止损")

    asset_type = str(quote.get("asset_type") or profile.get("asset_type") or "stock")
    technical = calculate_technical_stop(close, kline, asset_type)
    latest = review or {}
    position_status = str(latest.get("position_status") or "watch")
    shares = max(_number(latest.get("holding_shares")) or 0, 0)
    # 2026-09-18 二轮审查 P1：持仓身份只认 position_status——库内唯一持仓行
    # holding_shares 即为 NULL，此前 shares 缺失会把持仓当观察票：防守价被
    # 自动下调、破位不触发清仓、动作恒「观察」。股数缺失只降级股数类建议。
    is_holding = position_status == "holding"
    has_shares = is_holding and shares > 0
    cost = _number(latest.get("holding_cost"))
    previous_stop = _number(latest.get("stop_price")) or _number(latest.get("initial_stop_price")) or 0
    technical_stop = float(technical["stop"])
    effective_stop = max(previous_stop, technical_stop) if is_holding else technical_stop
    effective_stop = _price(effective_stop, asset_type)
    stop_basis = technical["basis"]
    if is_holding and previous_stop >= technical_stop:
        stop_basis = "沿用历史防守价，禁止自动下调"
    elif is_holding and previous_stop > 0:
        stop_basis = f"防守价只上移；{technical['basis']}"

    stop_triggered = bool(is_holding and previous_stop > 0 and close <= previous_stop)
    # 强制卖出（2026-11-03 护栏补强建议3）：与前端 discipline.ts 完全同口径
    # ① 最大价格止损：close <= cost*0.95；② 时间止损：持有交易日数
    # >= max_holding_days 且 close <= cost（天数按 K线在 [entry_date,
    # trade_date] 区间内的交易日计数，同 countHoldingTradingDays）。
    # 两条优先级高于修复期「先减不清」：触发即清仓，修复期也不例外。
    entry_date = str(latest.get("entry_date") or "")
    max_holding_days = max(_number(latest.get("max_holding_days")) or 2, 1)
    quote_trade_date = str(quote.get("trade_date") or "")
    holding_trading_days = None
    if entry_date:
        kline_dates = {
            str(item.get("date") or "") for item in kline
            if entry_date <= str(item.get("date") or "")
            and (not quote_trade_date or str(item.get("date") or "") <= quote_trade_date)
        }
        holding_trading_days = len(kline_dates) or None
    five_pct_loss = bool(is_holding and cost and cost > 0 and close <= cost * 0.95)
    time_stop = bool(
        is_holding and cost and cost > 0 and close <= cost
        and holding_trading_days is not None and holding_trading_days >= max_holding_days
    )
    risk_per_share = max(close - float(effective_stop), 0)
    risk_budget_pct = _number(latest.get("risk_budget_pct")) or 0.5
    equity = max(_number(risk_settings.get("account_equity_yuan")) or 0, 0)
    unit_amount = max(_number(latest.get("position_unit_amount")) or 100000, 1)
    risk_budget_yuan = (
        equity * risk_budget_pct / 100
        if equity > 0 else unit_amount * risk_budget_pct / 100
    )
    risk_capacity_shares = (
        _floor_lot(risk_budget_yuan / risk_per_share)
        if risk_per_share > 0 and not stop_triggered else 0
    )
    remaining_risk_yuan = round(risk_per_share * shares, 2) if has_shares else 0

    plan = market.get("tomorrow_plan") or {}
    market_permission = str(plan.get("permission") or "observe")
    market_label = str(plan.get("label") or "只观察")
    max_position_pct = max(_number(plan.get("max_position_pct")) or 0, 0)
    if account_gate_closed:
        market_permission = "forbidden"
        market_label = "账户风险闸门关闭"

    sector = str(profile.get("sector") or "")
    sector_row = next((
        item for item in (market.get("sector_flow_validation") or [])
        if str(item.get("sector") or "") == sector
    ), None)
    sector_concept = None
    sector_shell = ""
    if str((sector_row or {}).get("validation_group") or "watch") != "confirmed":
        # 壳行业票（食品壳跟算力）按概念改判后的家族对确认榜，
        # 否则主线壳票会被壳行业的 watch/avoid 闸门错误压制
        gate_row, sector_concept = _concept_sector_gate(
            str(profile.get("symbol") or ""),
            str(profile.get("industry") or ""),
            _number(quote.get("pct_chg")),
            str(market.get("trade_date") or ""),
            list(market.get("sector_flow_validation") or []),
        )
        if gate_row is not None:
            sector_shell = sector
            sector_row = gate_row
            sector = str(gate_row.get("sector") or sector)
    sector_group = str((sector_row or {}).get("validation_group") or "watch")
    sector_label = str((sector_row or {}).get("signal_label") or ("未覆盖" if not sector else "数据不足"))

    available_cash = max(_number(risk_settings.get("available_cash_yuan")) or 0, 0)
    market_cap_yuan = unit_amount * max_position_pct / 100
    # 单股上限模式（未填账户资金）：买入上限就是单票仓位帽本身，不能被 0 压成 0 股。
    # 只填 equity 不填 available_cash 视同信息不完整，同样回退单票帽——
    # 否则 min(帽, 0)=0 会把所有非持仓票的最大股数锁死 0
    cash_cap_yuan = (
        market_cap_yuan
        if equity <= 0 or available_cash <= 0
        else min(value for value in (market_cap_yuan, available_cash) if value >= 0)
    )
    entry_cap_shares = _floor_lot(cash_cap_yuan / close) if close > 0 else 0
    max_shares = risk_capacity_shares if is_holding else min(risk_capacity_shares, entry_cap_shares)
    if not is_holding and (
        market_permission in ("forbidden", "observe")
        or sector_group != "confirmed"
    ):
        max_shares = 0
    excess_shares = max(shares - max_shares, 0) if has_shares else 0

    initial_stop = _number(latest.get("initial_stop_price"))
    if is_holding and cost and initial_stop and cost > initial_stop:
        risk_unit = cost - initial_stop
        target_base = cost
        target_basis = "按原始风险单位R计算"
    else:
        risk_unit = risk_per_share
        target_base = close
        target_basis = "按当前防守距离计算"
    target_1r = _price(target_base + risk_unit, asset_type) if risk_unit > 0 else None
    target_2r = _price(target_base + 2 * risk_unit, asset_type) if risk_unit > 0 else None

    highs = [_number(item.get("high")) for item in kline[-20:-1]]
    resistance_values = [value for value in highs if value is not None and value > close]
    # 阻力位取「现价上方最近的压力」：min 才是先要消化的阻力，max 是离现价
    # 最远的 20 日高点，拿它当目标会显著高估空间
    resistance = _price(min(resistance_values), asset_type) if resistance_values else None
    logic_status = str(latest.get("logic_status") or "valid")
    ma20 = _number(technical.get("ma20"))
    repair_context = is_market_repairing(market) and not stop_triggered and (
        previous_stop <= 0 or close > previous_stop
    )

    if is_holding:
        if stop_triggered:
            action, action_label = "sell", "清仓"
        elif five_pct_loss:
            # 优先级高于修复期先减不清：-5% 是最大价格止损，不因市场修复豁免
            action, action_label = "sell", "清仓"
        elif time_stop:
            action, action_label = "sell", "清仓"
        elif logic_status == "invalid" and repair_context:
            action, action_label = "reduce", "减仓"
        elif logic_status == "invalid":
            action, action_label = "sell", "清仓"
        elif excess_shares > 0 or sector_group == "avoid":
            action, action_label = "reduce", "减仓"
        elif market_permission == "forbidden" and ma20 is not None and close < ma20:
            action, action_label = "reduce", "减仓"
        else:
            action, action_label = "hold", "持有"
    else:
        action, action_label = "observe", "观察"

    if stop_triggered:
        summary = f"收盘{_price(close, asset_type)}已跌破历史防守价{_price(previous_stop, asset_type)}，机械退出，不等待反弹"
    elif is_holding and five_pct_loss:
        summary = (
            f"收盘{_price(close, asset_type)}已低于成本{_price(cost, asset_type)}的95%，"
            "触发最大价格止损，机械清仓，修复期也不例外"
        )
    elif is_holding and time_stop:
        summary = (
            f"已持有{holding_trading_days}个交易日仍未站上成本{_price(cost, asset_type)}，"
            f"触发{max_holding_days}日时间止损，机械清仓"
        )
    elif is_holding and logic_status == "invalid" and repair_context:
        summary = "持仓逻辑已标记失效，但市场进入修复段且防守价未破，先减不清"
    elif is_holding and logic_status == "invalid":
        summary = "持仓逻辑已标记失效，系统动作清仓；止盈位仅保留为复盘参考"
    elif is_holding and excess_shares > 0:
        summary = f"剩余风险{remaining_risk_yuan:.0f}元超过单票预算{risk_budget_yuan:.0f}元，建议至少减少{int(excess_shares)}股"
    elif is_holding and sector_group == "avoid":
        summary = f"{sector or '关联板块'}处于回避榜，禁止补仓并优先降低风险"
    elif is_holding and not has_shares:
        summary = f"防守价{effective_stop}，未录股数：已按持仓口径保护防守价与动作，剩余风险暂无法核算，请补录股数"
    elif is_holding:
        summary = f"防守价{effective_stop}，剩余风险{remaining_risk_yuan:.0f}元，按计划持有"
    elif market_permission in ("forbidden", "observe"):
        summary = f"{market_label}，只保留观察价位，建议最大股数为0"
    elif sector_group != "confirmed":
        summary = f"{sector or '关联板块'}尚未进入确认榜，只观察不买入"
    else:
        summary = f"板块与市场允许观察候选，最大{int(max_shares)}股，仍需人工确认触发条件"

    if is_holding:
        trigger_condition = (
            f"跌破{effective_stop}执行退出；任何情况下不得下调防守价"
        )
    elif market_permission in ("forbidden", "observe"):
        trigger_condition = "市场和账户解除禁止开仓后重新计算，不提前买入"
    else:
        trigger_condition = f"{sector or '关联板块'}保持确认榜，且价格重新站稳10日线后人工确认"

    if action == "sell":
        trailing_plan = "清仓动作优先，1R/2R仅作复盘参考，不得作为等待反弹的理由"
        execution_plan = f"{action_label}；{trigger_condition}"
    elif action == "reduce" and logic_status == "invalid" and repair_context:
        trailing_plan = "只减不清，修复未失效前先观察反弹质量，不补仓"
        execution_plan = f"{action_label}；{trigger_condition}；{trailing_plan}"
    else:
        trailing_plan = (
            f"到达1R {target_1r}后将防守价提高至成本附近；到达2R {target_2r}后按5日线跟踪"
            if target_1r is not None and target_2r is not None
            else "未形成有效风险单位，不设置自动止盈"
        )
        execution_plan = f"{action_label}；{trigger_condition}；{trailing_plan}"
    if account_gate_reasons:
        market_label += f"：{'；'.join(account_gate_reasons)}"

    auto_warnings: list[str] = []
    if is_holding and not has_shares:
        auto_warnings.append("持仓未录股数：已按持仓口径保护防守价与动作，股数类建议不可用，请补录 holding_shares")
    if is_holding and previous_stop <= 0:
        auto_warnings.append("持仓缺防守价：请先补录初始止损，破位清仓判定才有依据")

    return {
        "auto_review_status": "ready",
        "auto_data_date": str(quote.get("trade_date") or ""),
        "auto_asset_type": asset_type,
        "auto_action": action,
        "auto_action_label": action_label,
        "auto_summary": summary,
        "auto_current_price": _price(close, asset_type),
        "auto_stop_price": effective_stop,
        "auto_stop_basis": stop_basis,
        "auto_stop_triggered": 1 if stop_triggered else 0,
        "auto_risk_per_share": _price(risk_per_share, asset_type),
        "auto_remaining_risk_yuan": remaining_risk_yuan,
        "auto_risk_budget_yuan": round(risk_budget_yuan, 2),
        "auto_max_shares": float(max_shares),
        "auto_excess_shares": float(excess_shares),
        "auto_target_1r": target_1r,
        "auto_target_2r": target_2r,
        "auto_resistance_price": resistance,
        "auto_target_basis": target_basis,
        "auto_trailing_plan": trailing_plan,
        "auto_sector": sector,
        "auto_sector_group": sector_group,
        "auto_sector_label": sector_label,
        "auto_sector_concept": sector_concept,
        "auto_sector_shell": sector_shell,
        "auto_market_permission": market_permission,
        "auto_market_label": market_label,
        "auto_trigger_condition": trigger_condition,
        "auto_execution_plan": execution_plan,
        "auto_ma10": technical["ma10"],
        "auto_ma20": technical["ma20"],
        "auto_atr14": technical["atr14"],
        "auto_generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "auto_warnings": json.dumps(auto_warnings, ensure_ascii=False),
        "auto_error": "",
    }
