"""风格轮动引擎（科技/价值侧 + 风险偏好指数 + 九类阵营分布）。

2026-10-15 升级（联审拍板）：
- 「防守篮子」更名「价值侧」：电力/煤炭/石油/黄金/消费本就不是避险资产，
  系统性退潮期它与科技同步走弱，「防守」命名误导仓位决策；真防守=仓位，
  由风险偏好指数（risk_appetite，-100~+100 连续读数）承担。
- 状态机加滞后（hysteresis）：raw 分类为 mixed 时延续前序状态直到明确失效，
  防止单日抖动（升级前近20日切换10次/平均持续1.8天）。
- 第三出口分流退役：确认条件实践中从未触发、groups 前端不渲染；其职责由
  九类互斥行业阵营分布（camp_distribution）承接，回答「钱往哪去」。

输入是已备好的行情/资金帧，不做任何网络与缓存 IO；篮子口径常量以此处为
单一来源，tushare_client 反向 import 保持旧名可用。
"""
from __future__ import annotations

import math


TECHNOLOGY_FLOW_SECTORS = (
    "半导体",
    "人工智能",
    "通信",
    "机器人",
    "计算机",
    "消费电子",
)

DEFENSE_FLOW_SECTORS = (
    "电力",
    "煤炭",
    "石油",
    "黄金",
    "银行",
    "保险",
    "红利",
    "消费",
    "白酒",
)

_ROTATION_FLOW_SECTORS = TECHNOLOGY_FLOW_SECTORS + DEFENSE_FLOW_SECTORS

_STYLE_SCORE_WEIGHTS = {
    "price": 0.30,
    "breadth": 0.25,
    "active_flow": 0.35,
    "leadership": 0.10,
}



_STYLE_STATE_LABELS = {
    "technology_rotation": "科技接管",
    "defense_rotation": "价值侧接管",
    "joint_risk_on": "科技/价值 · 同步走强",
    "joint_risk_off": "科技/价值 · 同步走弱",
    "mixed": "均衡震荡 · 方向未确认",
}


def _format_date(td) -> str:
    td = str(td)
    return f"{td[:4]}-{td[4:6]}-{td[6:8]}"


def _clamp_rotation_score(value: float | None) -> float | None:
    if value is None or math.isnan(float(value)):
        return None
    return round(max(-100.0, min(100.0, float(value))), 1)


def _mean_available(values: list[float | None]) -> float | None:
    valid = [float(value) for value in values if value is not None]
    return sum(valid) / len(valid) if valid else None


def _compound_return(values: list[float | None]) -> float | None:
    if not values or any(value is None for value in values):
        return None
    compounded = 1.0
    for value in values:
        compounded *= 1 + float(value) / 100.0
    return round((compounded - 1) * 100, 2)


def _window_compound(values: list[float | None], end_index: int, size: int) -> float | None:
    start = end_index - size + 1
    if start < 0:
        return None
    return _compound_return(values[start:end_index + 1])


def _normalized_component(value: float | None, scale: float) -> float | None:
    if value is None or scale <= 0:
        return None
    return _clamp_rotation_score(float(value) / scale * 100.0)


def _percentile_component(values: list[float | None], current: float | None) -> float | None:
    if current is None:
        return None
    valid = sorted(float(value) for value in values if value is not None)
    if len(valid) < 4:
        return _normalized_component(current, 1.5)
    less = sum(value < float(current) for value in valid)
    equal = sum(value == float(current) for value in valid)
    percentile = (less + equal * 0.5) / len(valid)
    rank_score = (percentile - 0.5) * 200.0
    sign_score = _normalized_component(current, 1.5) or 0.0
    return _clamp_rotation_score(rank_score * 0.45 + sign_score * 0.55)


def _classify_style_scores(
    technology_score: float,
    defense_score: float,
    confidence: float,
) -> tuple[str, str]:
    if confidence < 45:
        return "mixed", "数据可信度不足"
    spread = technology_score - defense_score
    if technology_score >= 20 and defense_score >= 20:
        return "joint_risk_on", _STYLE_STATE_LABELS["joint_risk_on"]
    if technology_score <= -20 and defense_score <= -20:
        return "joint_risk_off", _STYLE_STATE_LABELS["joint_risk_off"]
    if technology_score >= 15 and spread >= 25:
        return "technology_rotation", _STYLE_STATE_LABELS["technology_rotation"]
    if defense_score >= 15 and spread <= -25:
        return "defense_rotation", _STYLE_STATE_LABELS["defense_rotation"]
    return "mixed", _STYLE_STATE_LABELS["mixed"]


# 状态滞后（2026-10-15）：进入仍用原阈值；raw 分类落回 mixed 时，只要前序
# 状态尚未明确失效就延续，失效条件与 _style_state_plan 的失效口径对齐——
# 科技接管：强度跌破0或差值收窄到10以内；价值侧接管对称；同步走弱：两侧
# 同时回到-12以上；同步走强：两侧同时跌回12以下。
def _apply_state_hysteresis(score_days: list[dict]) -> None:
    previous_state: str | None = None
    for day in score_days:
        technology = day["technology_score"]
        defense = day["defense_score"]
        spread = day["spread"]
        state = day["state"]
        if state == "mixed" and previous_state is not None:
            if previous_state == "technology_rotation" and technology >= 0 and spread >= 10:
                state = "technology_rotation"
            elif previous_state == "defense_rotation" and defense >= 0 and spread <= -10:
                state = "defense_rotation"
            elif previous_state == "joint_risk_off" and (technology <= -12 or defense <= -12):
                state = "joint_risk_off"
            elif previous_state == "joint_risk_on" and (technology >= 12 or defense >= 12):
                state = "joint_risk_on"
        if state != day["state"]:
            day["state"] = state
            day["state_label"] = _STYLE_STATE_LABELS[state]
        previous_state = state


def _risk_appetite_zone(value: float) -> tuple[str, str]:
    if value <= -50:
        return "deep_risk_off", "深度收缩"
    if value <= -20:
        return "risk_off", "收缩"
    if value < 20:
        return "neutral", "中性"
    if value < 50:
        return "risk_on", "扩张"
    return "deep_risk_on", "亢奋"


def _side_lifecycle(
    score: float,
    previous_score: float | None,
    components: dict[str, float | None],
) -> tuple[str, str]:
    delta = score - previous_score if previous_score is not None else 0.0
    price = components.get("price")
    active = components.get("active_flow")
    etf = components.get("etf_flow")
    if score >= 40:
        return "confirmed_reflow", "回流确认"
    if score >= 20:
        return "attempted_reflow", "尝试回流"
    if score > 0 and (active or 0) > 0 and (etf or 0) > 0 and (price or 0) <= 10:
        return "latent_absorption", "潜伏承接"
    if score <= -45:
        return "active_retreat", "主动撤退"
    if score <= -20:
        return "persistent_outflow", "持续退潮"
    if (price or 0) > 15 and (active or 0) < -10:
        return "distribution_risk", "高位兑现"
    if delta <= -12:
        return "inflow_weakening", "流入衰减"
    return "mixed", "方向反复"


def _style_state_plan(state: str, winner: str) -> tuple[str, str]:
    if state == "technology_rotation":
        return (
            "科技强度继续高于20，轮动差值保持25以上，且大单资金率与上涨广度不转弱。",
            "科技强度跌破0，或轮动差值收窄至10以内。",
        )
    if state == "defense_rotation":
        return (
            "价值侧强度继续高于20，轮动差值保持-25以下，且价值侧大单资金率维持正值。",
            "价值侧强度跌破0，或科技强度快速追平。",
        )
    if state == "joint_risk_on":
        return (
            "科技与价值侧强度同时维持20以上，市场广度继续扩散。",
            "任一侧跌破0且全A广度明显收缩。",
        )
    if state == "joint_risk_off":
        return (
            f"等待{winner}一侧强度率先回到0以上，并获得价格、广度和主动资金共同确认；风险偏好指数连续回升是前提。",
            "两侧继续低于-20，且风险偏好指数仍在收缩区未见回升。",
        )
    return (
        f"观察{winner}一侧能否把轮动差值扩大到25以上，并将综合强度推升至20以上。",
        "两侧分数继续围绕0反复，暂不据此提高仓位。",
    )


def _build_camp_distribution(core_rotation: dict) -> dict:
    """九类互斥行业阵营分布（承接退役的第三出口）：回答「钱往哪去」。

    输入是 get_technology_flow_7d 已算好的 core_industry_rotation；每阵营
    按当日大单主动率/涨跌/广度三成分等权打分（-100~+100），另给 3 日均分
    防单日噪声。证据层：不产生接管判词，不替代主线判词。
    """
    def day_score(day: dict) -> float | None:
        up_ratio = day.get("up_ratio")
        return _mean_available([
            _normalized_component(day.get("flow_ratio"), 2.0),
            _normalized_component(day.get("sector_pct"), 2.0),
            _normalized_component(
                float(up_ratio) - 50 if up_ratio is not None else None,
                25.0,
            ),
        ])

    camps = []
    for group in core_rotation.get("groups") or []:
        days = group.get("days") or []
        if not days:
            continue
        scores = [day_score(day) for day in days]
        latest = days[-1]
        mean_3d = _mean_available(scores[-3:])
        camps.append({
            "key": group.get("key"),
            "label": group.get("label"),
            "score": round(scores[-1] or 0.0, 1),
            "score_3d": round(mean_3d, 1) if mean_3d is not None else None,
            "flow_yi": latest.get("flow_yi"),
            "flow_3d_yi": group.get("flow_3d_yi"),
            "flow_7d_yi": group.get("flow_7d_yi"),
            "sector_pct": latest.get("sector_pct"),
            "up_ratio": latest.get("up_ratio"),
            "trend": group.get("trend"),
            "trend_label": group.get("trend_label"),
            "stock_count": group.get("stock_count"),
        })
    camps.sort(key=lambda camp: camp["score"], reverse=True)
    return {
        "available": bool(camps),
        "camps": camps,
        "dominant_label": camps[0]["label"] if camps else None,
        "method": (
            "九类互斥行业口径（含未分类兤底）+大单主动率/当日涨跌/上涨广度三成分等权，"
            "评分-100~+100；回答资金去向，不替代主线判词"
        ),
    }


def _build_style_rotation_engine(
    history_dates: list[str],
    sector_stats_by_date: dict[str, dict],
    active_flow_by_date: dict[str, dict],
    flow_lookup: dict[tuple[str, str], dict],
    sector_etf_counts: dict[str, int],
) -> dict:
    side_configs = {
        "technology": (TECHNOLOGY_FLOW_SECTORS, "__technology__"),
        "defense": (DEFENSE_FLOW_SECTORS, "__defense__"),
    }

    def build_side_daily(side: str) -> list[dict]:
        sectors, group = side_configs[side]
        expected_etfs = sum(sector_etf_counts.get(sector, 0) for sector in sectors)
        rows = []
        for date in history_dates:
            daily_stats = sector_stats_by_date.get(date, {})
            all_a = daily_stats.get("__all_a__", {})
            member_stats = [
                daily_stats.get(sector) for sector in sectors
                if daily_stats.get(sector) is not None
            ]
            sector_pct = _mean_available([
                stats.get("sector_pct_chg") for stats in member_stats
            ])
            up_ratio = _mean_available([
                stats.get("sector_up_ratio") for stats in member_stats
            ])
            all_a_pct = all_a.get("sector_pct_chg")
            leadership_values = []
            for stats in member_stats:
                member_pct = stats.get("sector_pct_chg")
                member_breadth = stats.get("sector_up_ratio")
                if member_pct is None or all_a_pct is None or member_breadth is None:
                    continue
                leadership_values.append(
                    float(member_pct) > float(all_a_pct) and float(member_breadth) >= 50
                )
            active = active_flow_by_date.get(date, {}).get(group, {})
            etf_values = [
                flow_lookup.get((sector, date), {}).get("flow") for sector in sectors
            ]
            valid_etf_values = [float(value) for value in etf_values if value is not None]
            valid_etf_count = sum(
                flow_lookup.get((sector, date), {}).get("valid_etf_count", 0)
                for sector in sectors
            )
            rows.append({
                "trade_date": date,
                "sector_pct": sector_pct,
                "all_a_pct": all_a_pct,
                "up_ratio": up_ratio,
                "large_order_net_yi": active.get("large_order_net_yi"),
                "large_order_net_ratio": active.get("large_order_net_ratio"),
                "large_order_coverage": active.get("large_order_coverage"),
                "etf_flow_yi": round(sum(valid_etf_values), 2) if valid_etf_values else None,
                "valid_etf_count": valid_etf_count,
                "expected_etf_count": expected_etfs,
                "leadership_ratio": (
                    round(sum(leadership_values) / len(leadership_values) * 100, 1)
                    if leadership_values else None
                ),
            })
        return rows

    side_rows = {side: build_side_daily(side) for side in side_configs}

    def score_side(rows: list[dict]) -> list[dict]:
        sector_returns = [row["sector_pct"] for row in rows]
        all_a_returns = [row["all_a_pct"] for row in rows]
        large_ratios = [row["large_order_net_ratio"] for row in rows]
        etf_per_fund = [
            row["etf_flow_yi"] / row["valid_etf_count"]
            if row["etf_flow_yi"] is not None and row["valid_etf_count"] > 0 else None
            for row in rows
        ]
        scored = []
        for index, row in enumerate(rows):
            relative_1d = (
                float(row["sector_pct"]) - float(row["all_a_pct"])
                if row["sector_pct"] is not None and row["all_a_pct"] is not None else None
            )
            sector_3d = _window_compound(sector_returns, index, 3)
            all_a_3d = _window_compound(all_a_returns, index, 3)
            relative_3d = (
                sector_3d - all_a_3d
                if sector_3d is not None and all_a_3d is not None else None
            )
            sector_7d = _window_compound(sector_returns, index, 7)
            all_a_7d = _window_compound(all_a_returns, index, 7)
            relative_7d = (
                sector_7d - all_a_7d
                if sector_7d is not None and all_a_7d is not None else None
            )
            sector_20d = _window_compound(sector_returns, index, 20)
            all_a_20d = _window_compound(all_a_returns, index, 20)
            relative_20d = (
                sector_20d - all_a_20d
                if sector_20d is not None and all_a_20d is not None else None
            )
            price_parts = [
                (_normalized_component(relative_1d, 2.0), 0.40),
                (_normalized_component(relative_3d, 4.0), 0.30),
                (_normalized_component(relative_7d, 8.0), 0.20),
                (_normalized_component(relative_20d, 12.0), 0.10),
            ]
            price_available = [(value, weight) for value, weight in price_parts if value is not None]
            price_score = (
                sum(value * weight for value, weight in price_available)
                / sum(weight for _, weight in price_available)
                if price_available else None
            )
            breadth_3d = _mean_available([
                item["up_ratio"] for item in rows[max(0, index - 2):index + 1]
            ])
            breadth_score = _mean_available([
                _normalized_component(
                    float(row["up_ratio"]) - 50 if row["up_ratio"] is not None else None,
                    25.0,
                ),
                _normalized_component(
                    float(breadth_3d) - 50 if breadth_3d is not None else None,
                    20.0,
                ),
            ])
            large_3d = _mean_available(large_ratios[max(0, index - 2):index + 1])
            active_score = _mean_available([
                _normalized_component(row["large_order_net_ratio"], 2.0),
                _normalized_component(large_3d, 1.5),
            ])
            if active_score is not None and row["large_order_coverage"] is not None:
                active_score *= max(0.35, min(1.0, float(row["large_order_coverage"]) / 100.0))
            current_etf = etf_per_fund[index]
            etf_3d = _mean_available(etf_per_fund[max(0, index - 2):index + 1])
            etf_absolute = _mean_available([
                _normalized_component(current_etf, 1.5),
                _normalized_component(etf_3d, 1.0),
            ])
            etf_rank = _percentile_component(etf_per_fund[max(0, index - 19):index + 1], current_etf)
            etf_score = _mean_available([etf_absolute, etf_rank])
            leadership_score = _normalized_component(
                float(row["leadership_ratio"]) - 50
                if row["leadership_ratio"] is not None else None,
                30.0,
            )
            components = {
                "price": _clamp_rotation_score(price_score),
                "breadth": _clamp_rotation_score(breadth_score),
                "active_flow": _clamp_rotation_score(active_score),
                "etf_flow": _clamp_rotation_score(etf_score),
                "leadership": _clamp_rotation_score(leadership_score),
            }
            available = [
                (components[key], weight)
                for key, weight in _STYLE_SCORE_WEIGHTS.items()
                if components[key] is not None
            ]
            score = (
                sum(float(value) * weight for value, weight in available)
                / sum(weight for _, weight in available)
                if available else 0.0
            )
            completeness = sum(weight for _, weight in available) * 100.0
            source_quality = _mean_available([
                row["large_order_coverage"],
                (
                    min(100.0, row["valid_etf_count"] / row["expected_etf_count"] * 100.0)
                    if row["expected_etf_count"] > 0 else None
                ),
            ])
            confidence = completeness * 0.65 + (source_quality or 0.0) * 0.35
            scored.append({
                **row,
                "score": round(score, 1),
                "confidence": round(max(0.0, min(100.0, confidence)), 1),
                "components": components,
                "relative_1d": round(relative_1d, 2) if relative_1d is not None else None,
                "relative_3d": round(relative_3d, 2) if relative_3d is not None else None,
                "relative_7d": round(relative_7d, 2) if relative_7d is not None else None,
                "relative_20d": round(relative_20d, 2) if relative_20d is not None else None,
            })
        return scored

    scored_sides = {side: score_side(rows) for side, rows in side_rows.items()}
    score_days = []
    for index, date in enumerate(history_dates):
        technology = scored_sides["technology"][index]
        defense = scored_sides["defense"][index]
        confidence = (technology["confidence"] + defense["confidence"]) / 2.0
        state, label = _classify_style_scores(
            technology["score"], defense["score"], confidence,
        )
        score_days.append({
            "trade_date": _format_date(date),
            "technology_score": technology["score"],
            "defense_score": defense["score"],
            "spread": round(technology["score"] - defense["score"], 1),
            "confidence": round(confidence, 1),
            "state": state,
            "state_label": label,
            "technology_relative_1d": technology["relative_1d"],
            "defense_relative_1d": defense["relative_1d"],
            "technology_breadth": technology["up_ratio"],
            "defense_breadth": defense["up_ratio"],
            "technology_large_order_ratio": technology["large_order_net_ratio"],
            "defense_large_order_ratio": defense["large_order_net_ratio"],
            "technology_etf_flow_yi": technology["etf_flow_yi"],
            "defense_etf_flow_yi": defense["etf_flow_yi"],
        })

    # 状态滞后：mixed 兼容区延续未失效的前序状态（防单日抖动），
    # 持续天数/切换频率基于平滑后的序列统计
    _apply_state_hysteresis(score_days)

    # 风险偏好指数（-100~+100 连续读数）：全A广度 0.40 + 两篮子绝对强度均值
    # 0.30 + 两篮子大单主动率 0.30；成分缺失时权重重归一。不设二元标签，
    # 由读者按数值自判仓位，五档区划仅用于着色。
    risk_values: list[float | None] = []
    for index, date in enumerate(history_dates):
        breadth = (
            sector_stats_by_date.get(date, {})
            .get("__all_a__", {})
            .get("sector_up_ratio")
        )
        day = score_days[index]
        parts = [
            (
                _normalized_component(
                    float(breadth) - 50 if breadth is not None else None,
                    25.0,
                ),
                0.40,
            ),
            ((day["technology_score"] + day["defense_score"]) / 2.0, 0.30),
            (
                _mean_available([
                    _normalized_component(day.get("technology_large_order_ratio"), 2.0),
                    _normalized_component(day.get("defense_large_order_ratio"), 2.0),
                ]),
                0.30,
            ),
        ]
        available = [
            (value, weight) for value, weight in parts if value is not None
        ]
        weighted = (
            sum(value * weight for value, weight in available)
            / sum(weight for _, weight in available)
            if available else None
        )
        risk = _clamp_rotation_score(weighted) if weighted is not None else None
        day["risk_appetite"] = risk
        risk_values.append(risk)

    current_day = score_days[-1]
    previous_day = score_days[-2] if len(score_days) > 1 else None
    duration = 1
    for day in reversed(score_days[:-1]):
        if day["state"] != current_day["state"]:
            break
        duration += 1
    # 全窗口状态切换频率：频繁切换=风格混乱期，信号应降权
    switch_count = 0
    run_lengths: list[int] = []
    run_state = score_days[0]["state"]
    run_length = 1
    for day in score_days[1:]:
        if day["state"] == run_state:
            run_length += 1
        else:
            run_lengths.append(run_length)
            run_state = day["state"]
            run_length = 1
            switch_count += 1
    run_lengths.append(run_length)
    avg_state_duration_days = round(sum(run_lengths) / len(run_lengths), 1) if run_lengths else 0.0
    technology_current = scored_sides["technology"][-1]
    defense_current = scored_sides["defense"][-1]
    technology_previous = scored_sides["technology"][-2] if len(history_dates) > 1 else None
    defense_previous = scored_sides["defense"][-2] if len(history_dates) > 1 else None
    technology_lifecycle = _side_lifecycle(
        technology_current["score"],
        technology_previous["score"] if technology_previous else None,
        technology_current["components"],
    )
    defense_lifecycle = _side_lifecycle(
        defense_current["score"],
        defense_previous["score"] if defense_previous else None,
        defense_current["components"],
    )
    relative_winner = (
        "科技" if current_day["spread"] >= 0 else "价值侧"
    )
    if current_day["state"] in ("technology_rotation", "defense_rotation"):
        strength = abs(current_day["spread"])
    else:
        strength = (abs(current_day["technology_score"]) + abs(current_day["defense_score"])) / 2
    confirmation, invalidation = _style_state_plan(current_day["state"], relative_winner)
    trend_delta = current_day["spread"] - (previous_day["spread"] if previous_day else 0.0)
    trend_label = (
        "科技增强" if trend_delta >= 8
        else "价值侧增强" if trend_delta <= -8
        else "变化不大"
    )
    current_risk = risk_values[-1] if risk_values else None
    previous_risk = risk_values[-2] if len(risk_values) > 1 else None
    risk_zone, risk_zone_label = (
        _risk_appetite_zone(current_risk)
        if current_risk is not None else ("neutral", "数据不足")
    )
    risk_trend = (
        "回升" if current_risk is not None and previous_risk is not None and current_risk - previous_risk >= 3
        else "回落" if current_risk is not None and previous_risk is not None and current_risk - previous_risk <= -3
        else "走平"
    )
    conclusion = (
        f"科技强度{current_day['technology_score']:+.0f}、价值侧强度{current_day['defense_score']:+.0f}，"
        f"轮动差值{current_day['spread']:+.0f}；{current_day['state_label']}。"
        f"当前相对占优为{relative_winner}，信号可信度{current_day['confidence']:.0f}%。"
    )
    if current_risk is not None:
        conclusion += f"风险偏好{current_risk:+.0f}（{risk_zone_label}区，较昨日{risk_trend}）。"
    return {
        "version": "2.1",
        "history_start": _format_date(history_dates[0]),
        "history_days": len(history_dates),
        "current_state": current_day["state"],
        "current_state_label": current_day["state_label"],
        "previous_state": previous_day["state"] if previous_day else None,
        "previous_state_label": previous_day["state_label"] if previous_day else None,
        "state_duration_days": duration,
        "switch_count": switch_count,
        "avg_state_duration_days": avg_state_duration_days,
        "trend_label": trend_label,
        "relative_winner": relative_winner,
        "rotation_strength": round(min(100.0, strength), 1),
        "confidence": current_day["confidence"],
        "risk_appetite": {
            "value": current_risk,
            "zone": risk_zone,
            "zone_label": risk_zone_label,
            "prev_value": previous_risk,
            "trend": risk_trend,
            "method": "全A广度×0.40 + 两篮子强度均值×0.30 + 大单主动率×0.30，-100~+100连续读数",
        },
        "conclusion": conclusion,
        "confirmation": confirmation,
        "invalidation": invalidation,
        "technology": {
            **technology_current,
            "lifecycle_state": technology_lifecycle[0],
            "lifecycle_label": technology_lifecycle[1],
        },
        "defense": {
            **defense_current,
            "lifecycle_state": defense_lifecycle[0],
            "lifecycle_label": defense_lifecycle[1],
        },
        "score_days": score_days,
    }
