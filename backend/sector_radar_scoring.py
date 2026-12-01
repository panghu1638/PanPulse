"""板块主线雷达的评分与分桶（从 market_sources.py 拆出的纯计算簇）。

不做网络/缓存 IO；sector_radar_v3 回测与相关单测直接消费。
"""
from __future__ import annotations


_DECISION_LABELS = {
    "insufficient": "数据不足",
    "risk": "风险观察",
    "new_entry": "新启动",
    "mainline": "主线确认",
    "watch": "持续观察",
}


def _clamp(value: float, lower: float = 0.0, upper: float = 100.0) -> float:
    return max(lower, min(upper, value))


# 绝对分与截面百分位分共用的分项权重（单一事实源）
_COMPONENT_WEIGHTS = {
    "flow_rate": 0.25, "flow_delta": 0.20, "price": 0.15,
    "breadth": 0.15, "continuity": 0.15, "turnover": 0.10,
}


def _continuity_raw(five_day_yi, ten_day_yi) -> float | None:
    if five_day_yi is None and ten_day_yi is None:
        return None
    value = 50.0
    if five_day_yi is not None:
        value += 22 if five_day_yi > 0 else -22 if five_day_yi < 0 else 0
    if ten_day_yi is not None:
        value += 13 if ten_day_yi > 0 else -13 if ten_day_yi < 0 else 0
    return value


def _with_decision_semantics(item: dict) -> dict:
    eligible = item.get("eligible_for_spotlight")
    if eligible is None:
        eligible = item.get("state") != "insufficient"
    state = item.get("state")
    lifecycle = item.get("lifecycle")
    score = float(item.get("score") or 0)
    positive_state = state in ("active_reflow", "sustained_inflow")
    risk_candidate = bool(
        eligible and item.get("structure_state") != "localized_lead" and (
            lifecycle in ("retreat", "divergence")
            or state in ("active_retreat", "persistent_outflow", "profit_taking")
        )
    )
    mainline_candidate = bool(
        eligible and positive_state and score >= 58
        and item.get("structure_state") not in ("localized_lead", "divergent")
    )
    new_candidate = bool(
        eligible and item.get("is_dynamic") and item.get("daily_new")
        and positive_state and score >= 56
    )
    reentry_candidate = bool(
        eligible and item.get("is_dynamic") and item.get("re_entry")
        and positive_state and score >= 56
    )
    tags = [f"lifecycle:{lifecycle or 'dormant'}"]
    if mainline_candidate:
        tags.append("mainline")
    if new_candidate:
        tags.extend(("daily_new", "new_entry"))
    if reentry_candidate:
        tags.append("re_entry")
    if risk_candidate:
        tags.append("risk")
    if not eligible:
        tags.append("partial_data")

    if not eligible:
        decision_state, spotlight_bucket = "insufficient", None
    elif risk_candidate:
        decision_state, spotlight_bucket = "risk", "risks"
    elif new_candidate:
        decision_state, spotlight_bucket = "new_entry", "new_entries"
    elif mainline_candidate:
        decision_state, spotlight_bucket = "mainline", "mainlines"
    else:
        decision_state, spotlight_bucket = "watch", None
    return {
        **item,
        "eligible_for_spotlight": bool(eligible),
        "is_new_entry": new_candidate,
        "is_reentry": bool(item.get("re_entry")),
        "reentry_confirmed": reentry_candidate,
        "decision_state": decision_state,
        "decision_label": _DECISION_LABELS[decision_state],
        "decision_tags": tags,
        "spotlight_bucket": spotlight_bucket,
    }


def _score_direct_sector_item(
    item: dict,
    previous: dict | None = None,
    appearance: dict | None = None,
) -> dict:
    today_yi = item.get("today_net_yi")
    amount_yi = item.get("amount_yi")
    pct_chg = item.get("pct_chg")
    up_ratio = item.get("up_ratio")
    turnover_pct = item.get("turnover_pct")
    five_day_yi = item.get("five_day_net_yi")
    ten_day_yi = item.get("ten_day_net_yi")
    previous_today = previous.get("today_net_yi") if previous else None

    flow_rate_pct = (
        round(float(today_yi) / float(amount_yi) * 100, 2)
        if today_yi is not None and amount_yi not in (None, 0)
        else None
    )
    flow_delta_yi = (
        round(float(today_yi) - float(previous_today), 2)
        if today_yi is not None and previous_today is not None
        else None
    )
    delta_rate_pct = (
        flow_delta_yi / float(amount_yi) * 100
        if flow_delta_yi is not None and amount_yi not in (None, 0)
        else None
    )
    components: list[tuple[str, str, float, float]] = []
    w = _COMPONENT_WEIGHTS
    if flow_rate_pct is not None:
        components.append(("flow_rate", "资金强度", _clamp(50 + flow_rate_pct * 12), w["flow_rate"]))
    if delta_rate_pct is not None:
        components.append(("flow_delta", "边际变化", _clamp(50 + delta_rate_pct * 20), w["flow_delta"]))
    if pct_chg is not None:
        components.append(("price", "价格", _clamp(50 + float(pct_chg) * 10), w["price"]))
    if up_ratio is not None:
        components.append(("breadth", "广度", _clamp(float(up_ratio)), w["breadth"]))
    continuity_score = _continuity_raw(five_day_yi, ten_day_yi)
    if continuity_score is not None:
        components.append(("continuity", "持续性", _clamp(continuity_score), w["continuity"]))
    if turnover_pct is not None:
        components.append(("turnover", "换手", _clamp(float(turnover_pct) * 8), w["turnover"]))
    total_weight = sum(weight for *_, weight in components)
    score = (
        round(sum(value * weight for _, _, value, weight in components) / total_weight)
        if total_weight else 0
    )
    score_breakdown = [
        {
            "key": key, "label": label, "value": round(value, 1), "weight": weight,
            "contribution": round(value * weight / total_weight, 1),
        }
        for key, label, value, weight in components
    ] if total_weight else []

    coverage_values = (
        today_yi, amount_yi, pct_chg, up_ratio, five_day_yi, ten_day_yi, turnover_pct,
    )
    coverage = round(sum(value is not None for value in coverage_values) / len(coverage_values) * 100, 1)
    required_complete = (
        today_yi is not None and amount_yi not in (None, 0)
        and pct_chg is not None and up_ratio is not None
        and item.get("state") != "insufficient"
    )
    confidence_score = round(coverage if required_complete else coverage * 0.55, 1)
    confidence = "high" if confidence_score >= 85 else "medium" if confidence_score >= 60 else "low"

    previous_score = previous.get("score") if previous else None
    state = item.get("state")
    if not required_complete:
        lifecycle, lifecycle_label = "dormant", "数据待补"
    elif state in ("active_retreat", "persistent_outflow") or score < 35:
        lifecycle, lifecycle_label = "retreat", "退潮"
    elif state in ("profit_taking", "passive_absorption"):
        lifecycle, lifecycle_label = "divergence", "分歧承接" if state == "passive_absorption" else "分歧兑现"
    elif score >= 78 and (previous_score is None or float(previous_score) < 60):
        lifecycle, lifecycle_label = "launch", "启动"
    elif score >= 72 or (previous_score is not None and score - float(previous_score) >= 6):
        lifecycle, lifecycle_label = "strengthening", "加强"
    elif score >= 56:
        lifecycle, lifecycle_label = "warming", "异动"
    else:
        lifecycle, lifecycle_label = "dormant", "潜伏"

    scored = {
        **item,
        **(appearance or {
            "first_seen": None,
            "daily_new": False,
            "re_entry": False,
            "is_reentry": False,
            "entry_type": "unknown",
            "consecutive_appearances": 1,
            "consecutive_days": 1,
        }),
        "flow_rate_pct": flow_rate_pct,
        "flow_delta_yi": flow_delta_yi,
        "score": score,
        "score_breakdown": score_breakdown,
        "lifecycle": lifecycle,
        "lifecycle_label": lifecycle_label,
        "coverage": coverage,
        "coverage_pct": coverage,
        "confidence": confidence,
        "confidence_score": confidence_score,
        "eligible_for_spotlight": required_complete,
        "is_new_entry": False,
    }
    return _with_decision_semantics(scored)


def _raw_components(item: dict) -> dict[str, float]:
    """截断前原始分项值（缺失项不出现）。"""
    raw: dict[str, float] = {}
    amount_yi = item.get("amount_yi")
    if item.get("flow_rate_pct") is not None:
        raw["flow_rate"] = float(item["flow_rate_pct"])
    if item.get("flow_delta_yi") is not None and amount_yi not in (None, 0):
        raw["flow_delta"] = float(item["flow_delta_yi"]) / float(amount_yi) * 100
    if item.get("pct_chg") is not None:
        raw["price"] = float(item["pct_chg"])
    if item.get("up_ratio") is not None:
        raw["breadth"] = float(item["up_ratio"])
    continuity = _continuity_raw(item.get("five_day_net_yi"), item.get("ten_day_net_yi"))
    if continuity is not None:
        raw["continuity"] = continuity
    if item.get("turnover_pct") is not None:
        raw["turnover"] = float(item["turnover_pct"])
    return raw


def attach_score_pctile(snapshot: dict) -> dict:
    """给快照 items 挂 score_pctile：截断前原始分项各自截面百分位 × 原权重，缺失项不摊权重。

    2026-11-04（03 证据区子任务 3）：绝对分各分项 clamp 0-100，大涨日大面积顶格失去排序；
    本字段只服务 03 展示，score 与其下游（02/作战计划/生命周期/领涨阈值）不变（D5）。
    纯函数：返回浅拷贝，幂等，不就地修改入参。
    """
    items = (snapshot or {}).get("items")
    if not items:
        return snapshot
    from linkage_fund_radar import _percentile_scores  # 函数内导入：linkage→tushare_client→market_sources 成环

    raws = [_raw_components(item) for item in items]
    pct_by_component = {
        key: _percentile_scores({str(i): raw[key] for i, raw in enumerate(raws) if key in raw})
        for key in _COMPONENT_WEIGHTS
    }
    out_items = []
    for i, (item, raw) in enumerate(zip(items, raws)):
        weighted = [
            (pct_by_component[key][str(i)], _COMPONENT_WEIGHTS[key]) for key in raw
        ]
        total_weight = sum(weight for _, weight in weighted)
        value = round(sum(p * weight for p, weight in weighted) / total_weight) if total_weight else None
        out_items.append({**item, "score_pctile": value})
    return {**snapshot, "items": out_items}


def _overlap_weights(members: list[dict], key: str) -> list[tuple[dict, float]]:
    """Per-member rank-discount weights, ranked by |key| descending.

    The first (largest) member counts in full; later ranks are discounted so
    overlapping board universes are not double counted.
    """
    values = [
        (item, float(item.get(key)))
        for item in members
        if item.get(key) is not None
    ]
    values.sort(key=lambda entry: abs(entry[1]), reverse=True)
    weighted = []
    for index, (item, _value) in enumerate(values):
        weight = 1.0 if index == 0 else max(0.22, 1 / (1 + 0.55 * index))
        if index > 0 and item.get("is_dynamic"):
            weight *= 0.85
        weighted.append((item, weight))
    return weighted


def _weighted_overlap_values(members: list[dict], key: str) -> list[tuple[dict, float, float]]:
    return [
        (item, float(item.get(key)), float(item.get(key)) * weight)
        for item, weight in _overlap_weights(members, key)
    ]


def _conservative_overlap_aggregate(members: list[dict], key: str) -> dict:
    weighted = _weighted_overlap_values(members, key)
    if not weighted:
        return {
            "raw": 0.0,
            "adjusted": 0.0,
            "discount_ratio": 1.0,
            "method": "conservative_rank_discount_v1",
        }
    raw = sum(value for _, value, _ in weighted)
    adjusted = sum(value for _, _, value in weighted)
    gross = sum(abs(value) for _, value, _ in weighted)
    return {
        "raw": round(raw, 2),
        "adjusted": round(adjusted, 2),
        "discount_ratio": round(abs(adjusted) / gross, 3) if gross else 1.0,
        "method": "conservative_rank_discount_v1",
    }


def _build_sector_radar(items: list[dict]) -> dict:
    normalized_items = [_with_decision_semantics(item) for item in items]
    mainlines = sorted(
        (item for item in normalized_items if item.get("spotlight_bucket") == "mainlines"),
        key=lambda item: (item.get("score", 0), item.get("today_net_yi") or 0),
        reverse=True,
    )[:10]
    new_entries = sorted(
        (item for item in normalized_items if item.get("spotlight_bucket") == "new_entries"),
        key=lambda item: (item.get("score", 0), item.get("today_net_yi") or 0),
        reverse=True,
    )[:6]
    risks = sorted(
        (item for item in normalized_items if item.get("spotlight_bucket") == "risks"),
        key=lambda item: (item.get("score", 0), item.get("flow_delta_yi") or 0),
    )[:6]

    cluster_groups: dict[tuple[str, str], list[dict]] = {}
    re_entries = sorted(
        (item for item in normalized_items if item.get("reentry_confirmed")),
        key=lambda item: (item.get("score", 0), item.get("today_net_yi") or 0),
        reverse=True,
    )[:6]

    for item in normalized_items:
        key = (str(item.get("side") or "emerging"), str(item.get("cluster") or "其他"))
        cluster_groups.setdefault(key, []).append(item)
    clusters = []
    for (side, cluster), members in cluster_groups.items():
        ranked = sorted(members, key=lambda item: item.get("score", 0), reverse=True)
        top_members = ranked[:3]
        score_weights = [1.0, 0.70, 0.50][:len(top_members)]
        normalized_score = round(
            sum(float(item.get("score") or 0) * weight for item, weight in zip(top_members, score_weights))
            / max(sum(score_weights), 1),
        )
        flow_stats = _conservative_overlap_aggregate(members, "today_net_yi")
        cluster_coverage = round(
            sum(float(item.get("coverage") or 0) for item in members) / max(len(members), 1), 1,
        )
        clusters.append({
            "side": side,
            "cluster": cluster,
            "score": normalized_score,
            "normalized_score": normalized_score,
            "today_net_yi": flow_stats["adjusted"],
            "raw_today_net_yi": flow_stats["raw"],
            "overlap_discount_ratio": flow_stats["discount_ratio"],
            "overlap_method": flow_stats["method"],
            "coverage": cluster_coverage,
            "confidence": "high" if cluster_coverage >= 85 else "medium" if cluster_coverage >= 60 else "low",
            "leaders": [item.get("sector") for item in top_members],
            "item_count": len(members),
            "lifecycle": top_members[0].get("lifecycle") if top_members else "dormant",
            "lifecycle_label": top_members[0].get("lifecycle_label") if top_members else "潜伏",
        })
    clusters.sort(key=lambda item: (item["score"], item["today_net_yi"]), reverse=True)
    headline = (
        f"{mainlines[0].get('cluster') or '板块'}领跑，{mainlines[0]['sector']}强度{mainlines[0]['score']}分"
        if mainlines
        else "暂未发现获得价格、广度与资金共同确认的主线"
    )
    return {
        "headline": headline,
        "mainlines": mainlines,
        "new_entries": new_entries,
        "re_entries": re_entries,
        "entry_events": [*new_entries, *re_entries],
        "risks": risks,
        "clusters": clusters[:12],
        "fixed_count": sum(1 for item in normalized_items if not item.get("is_dynamic")),
        "dynamic_count": sum(1 for item in normalized_items if item.get("is_dynamic")),
        "bucket_policy": "exclusive:risk>daily_new>mainline>watch; re_entry is an explicit tag",
        "overlap_method": "conservative_rank_discount_v1",
    }
