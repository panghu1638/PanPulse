"""Deterministic mapping from focused financial news to theme candidates.

The mapper is intentionally rule-based: no model inference, embeddings, or network
access happens here.  A news candidate is still display-only; official theme
registration remains the explicit confirmation API in ``theme_watch_registry``.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

CN_TZ = timezone(timedelta(hours=8))
THEME_RULE_VERSION = "news_theme_rules_v2"

# Hand-authored, bounded rules.  Exact proxy names take precedence; only when no
# exact name exists in the radar universe does the selected family provide a
# fallback.  Keeping selectors in code makes a replay reproducible and versioned.
THEME_RULES: tuple[dict[str, Any], ...] = (
    {
        "id": "ai_compute",
        "name": "AI算力",
        "categories": ("AI算力", "前沿AI"),
        "entities": ("HBM", "NVIDIA", "英伟达", "台积电", "TSMC", "数据中心", "算力"),
        "exact": ("CPO", "人工智能", "光通信模块", "算力", "服务器", "液冷服务器", "数据中心"),
        "family": "通信算力",
    },
    {
        "id": "semiconductor_localization",
        "name": "半导体国产链",
        "categories": (),
        "entities": ("半导体大基金", "大基金三期", "ASML", "阿斯麦", "出口管制"),
        "exact": ("半导体", "半导体设备", "国产芯片", "存储芯片", "集成电路封测"),
        "family": "半导体电子",
    },
    {
        "id": "robotics",
        "name": "机器人",
        "categories": ("机器人",),
        "entities": ("宇树", "宇树科技", "Figure AI", "Optimus", "人形机器人"),
        "exact": ("机器人",),
        "family": None,
    },
    {
        "id": "glp1",
        "name": "GLP-1医药",
        "categories": ("医药",),
        "entities": ("礼来", "诺和诺德", "司美格鲁肽", "GLP-1", "减肥药"),
        "exact": ("化学制药", "医疗器械"),
        "family": "医药医疗",
    },
    {
        "id": "solid_state_battery",
        "name": "固态电池",
        "categories": ("前沿产业",),
        "entities": ("固态电池",),
        "exact": ("固态电池", "电池"),
        "family": "新能源电力",
    },
    {
        "id": "chemical",
        "name": "化工",
        "categories": ("大宗商品",),
        "entities": ("化工", "化工ETF", "化学制品"),
        "exact": ("化工", "化学制品", "化纤"),
        "family": None,
    },
    {
        "id": "copper",
        "name": "铜",
        "categories": ("大宗商品",),
        "entities": ("铜价", "铜矿", "智利铜"),
        "exact": ("铜矿", "铜缆", "有色"),
        "family": None,
    },
    {
        "id": "lithium",
        "name": "锂电材料",
        "categories": ("大宗商品",),
        "entities": ("碳酸锂", "锂价", "锂矿"),
        "exact": ("锂矿概念", "锂电池", "电池"),
        "family": None,
    },
    {
        # 航运先于石油：油轮/运价新闻的执行对象是运输链，不是单纯油价。
        "id": "shipping",
        "name": "航运",
        "categories": ("大宗商品",),
        "entities": ("油轮", "运价", "航运", "红海", "船舶短缺"),
        "exact": ("航运", "港口", "船舶"),
        "family": None,
    },
    {
        "id": "gold",
        "name": "黄金",
        "categories": ("大宗商品",),
        "entities": ("金价", "COMEX", "黄金"),
        "exact": ("黄金", "黄金概念"),
        "family": None,
    },
    {
        "id": "oil",
        "name": "石油",
        "categories": ("大宗商品",),
        "entities": ("WTI", "原油", "油价", "OPEC", "布伦特"),
        "exact": ("石油", "油气", "油服工程"),
        "family": None,
    },
    {
        "id": "rare_earth",
        "name": "稀土",
        "categories": ("大宗商品",),
        "entities": ("稀土",),
        "exact": ("稀土", "稀土永磁"),
        "family": None,
    },
)

_POSITIVE_SIGNALS = frozenset({
    "发布", "推出", "合作", "投资", "订单", "量产", "扩产", "涨价",
    "上涨", "大涨", "暴涨", "飙升", "收涨", "走强", "增产", "超预期", "协议",
})
_NEGATIVE_SIGNALS = frozenset({
    "制裁", "禁令", "出口管制", "下跌", "大跌", "暴跌", "跳水", "收跌",
    "走弱", "停产", "减产", "不及预期", "升级",
})
_SOURCE_SCORE_WEIGHT = 25
_BREADTH_SCORE_WEIGHT = 25
_STRENGTH_SCORE_WEIGHT = 30
_EXCESS_SCORE_WEIGHT = 20
_MAX_CANDIDATE_PROXIES = 12
_MAX_TRIGGER_LENGTH = 240


def as_of_cutoff_ms(as_of: str) -> int:
    """Convert an ISO date/as-of string to exclusive Beijing-time epoch ms."""
    try:
        value = datetime.fromisoformat(str(as_of))
    except ValueError as exc:
        raise ValueError(f"invalid as_of date: {as_of}") from exc
    if value.tzinfo is None:
        value = value.replace(tzinfo=CN_TZ)
    return int(value.astimezone(CN_TZ).timestamp() * 1000)


def _direction(signals: list[str]) -> str:
    positive = bool(_POSITIVE_SIGNALS.intersection(signals))
    negative = bool(_NEGATIVE_SIGNALS.intersection(signals))
    if positive and not negative:
        return "bullish"
    if negative and not positive:
        return "bearish"
    return "unknown"


def _rule_entity_hits(rule: dict, entities: list[str], text: str) -> set[str]:
    normalized_text = str(text).casefold()
    return {
        str(entity)
        for entity in rule["entities"]
        if entity in entities
        or (len(entity) >= 2 and entity.casefold() in normalized_text)
    }


def _rule_for(item: dict) -> dict | None:
    """Require a rule-specific subject hit; category is a scope, not a trigger.

    Focused news already extracts common entities.  A small set of current
    commodity subjects (chemical/shipping) are not yet in that source lexicon,
    so the mapper also scans the bounded rule terms in title/detail.  This keeps
    mapping deterministic without widening a whole category to one theme.
    """
    category = str(item.get("category") or "")
    entities = [str(value) for value in item.get("matched_entities") or []]
    text = f"{item.get('title') or ''} {item.get('detail') or ''}"
    for rule in THEME_RULES:
        if rule["categories"] and category not in rule["categories"]:
            continue
        if _rule_entity_hits(rule, entities, text):
            return rule
    return None


def _core_entity(rule: dict, entities: list[str]) -> str:
    for entity in rule["entities"]:
        if entity in entities:
            return entity
    return sorted(entities)[0] if entities else rule["id"]


def _local_date(ms: float) -> str:
    return datetime.fromtimestamp(ms / 1000, CN_TZ).date().isoformat()


def _safe_ms(item: dict) -> int:
    try:
        value = int(item.get("timestamp") or 0)
    except (TypeError, ValueError):
        return 0
    return value if value > 0 else 0


def _source_evidence(item: dict) -> dict:
    timestamp = _safe_ms(item)
    pub_date = str(item.get("pub_date") or "")
    if not pub_date and timestamp > 0:
        pub_date = datetime.fromtimestamp(timestamp / 1000, CN_TZ).strftime("%Y-%m-%d %H:%M:%S")
    return {
        "source": str(item.get("source") or "未知来源"),
        "title": str(item.get("title") or ""),
        "url": str(item.get("url") or ""),
        "pub_date": pub_date,
        "timestamp": timestamp,
    }


def build_theme_events(
    items: list[dict], as_of: str | None = None
) -> list[dict]:
    """Normalize focused news into deterministic, deduplicated rule events.

    The event key is ``(rule, direction, local date, core entity)``.  Multiple
    sources for that key become evidence; repeated reports from one source do not
    inflate source count.  When ``as_of`` is supplied, both publication and
    first-seen time must be earlier than that boundary.
    """
    cutoff = as_of_cutoff_ms(as_of) if as_of else None
    grouped: dict[tuple[str, str, str, str], dict] = {}
    for raw in items:
        timestamp = _safe_ms(raw)
        if timestamp <= 0:
            continue
        first_seen = max(timestamp, int(raw.get("first_seen") or 0))
        if cutoff is not None and (timestamp >= cutoff or first_seen >= cutoff):
            continue
        rule = _rule_for(raw)
        if rule is None:
            continue
        entities = [str(value) for value in raw.get("matched_entities") or []]
        text = f"{raw.get('title') or ''} {raw.get('detail') or ''}"
        entities = sorted(set(entities).union(_rule_entity_hits(rule, entities, text)))
        signals = [str(value) for value in raw.get("matched_signals") or []]
        direction = _direction(signals)
        if direction == "unknown":
            continue
        key = (str(rule["id"]), direction, _local_date(timestamp), _core_entity(rule, entities))
        event = grouped.get(key)
        source = _source_evidence(raw)
        if event is None:
            event = {
                "rule_id": key[0],
                "theme_name": str(rule["name"]),
                "direction": key[1],
                "date": key[2],
                "core_entity": key[3],
                "at_ms": timestamp,
                "title": str(raw.get("title") or ""),
                "sources": [],
                "source_keys": set(),
                "matched_entities": [],
                "matched_signals": [],
            }
            grouped[key] = event
        if source["source"] not in event["source_keys"]:
            event["sources"].append(source)
            event["source_keys"].add(source["source"])
        # 2026-12-09 L2 进化审 P1-7：快讯跨源聚簇后将印证来源回喂 source_keys，
        # 保持多源印证分（source_count）不因去重合并而下降。
        for extra_src in raw.get("corroborating_sources") or []:
            extra_name = str(extra_src or "").strip()
            if extra_name and extra_name not in event["source_keys"]:
                event["sources"].append({**source, "source": extra_name})
                event["source_keys"].add(extra_name)
        event["matched_entities"] = sorted(set(event["matched_entities"]).union(entities))
        event["matched_signals"] = sorted(set(event["matched_signals"]).union(signals))
        if timestamp < event["at_ms"]:
            event["at_ms"] = timestamp
            event["title"] = source["title"]

    events = list(grouped.values())
    for event in events:
        event.pop("source_keys")
        event["source_count"] = len(event["sources"])
    events.sort(key=lambda event: (event["date"], event["rule_id"], event["core_entity"]))
    return events


def _latest_move(name: str, series: dict[str, dict[str, float]]) -> float:
    moves = series.get(name) or {}
    if not moves:
        return float("-inf")
    date = max(moves)
    try:
        return float(moves[date])
    except (TypeError, ValueError):
        return float("-inf")


def _bounded_proxies(
    names: list[str], series: dict[str, dict[str, float]]
) -> list[str]:
    """Keep candidates inside the explicit-confirm API's 12-proxy contract."""
    if len(names) <= _MAX_CANDIDATE_PROXIES:
        return sorted(names)
    ranked = sorted(
        names,
        key=lambda name: (-_latest_move(name, series), name),
    )
    return sorted(ranked[:_MAX_CANDIDATE_PROXIES])


def _resolve_proxies(rule: dict, series: dict[str, dict[str, float]]) -> list[str]:
    exact = [name for name in rule["exact"] if name in series]
    if exact:
        return _bounded_proxies(exact, series)
    family = rule.get("family")
    if not family:
        return []
    import sector_family

    return _bounded_proxies(
        [name for name in series if sector_family.family_of(name) == family],
        series,
    )


def _candidate_trigger(event: dict, source_names: list[str]) -> str:
    trigger = (
        f"{event['title']}（{'、'.join(source_names)} {event['date']}）"
    )
    if len(trigger) <= _MAX_TRIGGER_LENGTH:
        return trigger
    return trigger[: _MAX_TRIGGER_LENGTH - 1] + "…"


def _reaction_date(event: dict, dates: list[str]) -> str | None:
    # News is a leading input, so validate on the first ready sector snapshot after
    # the news date.  This avoids crediting a same-day close to an evening story.
    later = [date for date in dates if date > event["date"]]
    return later[0] if later else None


def _validate_reaction(
    proxies: list[str], series: dict[str, dict[str, float]], date: str
) -> tuple[bool, dict]:
    moves = {name: float(series[name][date]) for name in proxies if date in series[name]}
    positive = {name: pct for name, pct in moves.items() if pct >= 0.0}
    positive_count = len(positive)
    proxy_count = len(proxies)
    best_pct = max(positive.values(), default=0.0)
    average_pct = sum(positive.values()) / positive_count if positive_count else 0.0
    market_moves = [float(values[date]) for values in series.values() if date in values]
    market_moves.sort()
    count = len(market_moves)
    median_index = (count - 1) // 2 if count else 0
    if not market_moves:
        market_median = 0.0
    elif count % 2:
        market_median = market_moves[median_index]
    else:
        market_median = (market_moves[median_index] + market_moves[median_index + 1]) / 2
    excess = average_pct - market_median
    best_name = max(positive, key=lambda name: (positive[name], name)) if positive else None
    if best_name is None:
        same_family_support = False
    else:
        import sector_family

        best_family = sector_family.family_of(best_name)
        same_family_support = any(
            name != best_name
            and pct >= 0.0
            and sector_family.family_of(name) == best_family
            for name, pct in moves.items()
        )
    strength_ok = (
        sum(pct >= 1.5 for pct in positive.values()) >= 2
        or (best_pct >= 3.0 and same_family_support)
    )
    reaction = {
        "breadth": round(positive_count / proxy_count, 4) if proxy_count else 0.0,
        "positive_count": positive_count,
        "proxy_count": proxy_count,
        "best_pct": round(best_pct, 2),
        "average_pct": round(average_pct, 2),
        "market_median_pct": round(market_median, 2),
        "excess_pct": round(excess, 2),
    }
    passed = bool(positive_count >= 2 and strength_ok and excess >= 0.5)
    return passed, reaction


def _score(source_count: int, reaction: dict) -> tuple[int, dict]:
    components = {
        "source_count": source_count,
        "breadth": float(reaction["breadth"]),
        "best_pct": float(reaction["best_pct"]),
        "excess_pct": float(reaction["excess_pct"]),
        "source_weight": _SOURCE_SCORE_WEIGHT,
        "breadth_weight": _BREADTH_SCORE_WEIGHT,
        "strength_weight": _STRENGTH_SCORE_WEIGHT,
        "excess_weight": _EXCESS_SCORE_WEIGHT,
    }
    source_component = min(source_count, 3) / 3 * _SOURCE_SCORE_WEIGHT
    breadth_component = min(max(float(reaction["breadth"]), 0.0), 1.0) * _BREADTH_SCORE_WEIGHT
    strength_component = min(max(float(reaction["best_pct"]) / 5.0, 0.0), 1.0) * _STRENGTH_SCORE_WEIGHT
    excess_component = min(max(float(reaction["excess_pct"]) / 2.0, 0.0), 1.0) * _EXCESS_SCORE_WEIGHT
    components["source_score"] = round(source_component, 2)
    components["breadth_score"] = round(breadth_component, 2)
    components["strength_score"] = round(strength_component, 2)
    components["excess_score"] = round(excess_component, 2)
    score = round(source_component + breadth_component + strength_component + excess_component)
    return int(score), components


def validate_theme_events(
    events: list[dict], series: dict[str, dict[str, float]], dates: list[str]
) -> list[dict]:
    """Turn bullish news events into reaction-gated ThemeCandidate-compatible payloads."""
    rules = {str(rule["id"]): rule for rule in THEME_RULES}
    sorted_dates = sorted(str(date) for date in dates)
    candidates: list[dict] = []
    for event in events:
        if event.get("direction") != "bullish":
            continue
        rule = rules.get(str(event.get("rule_id")))
        if rule is None:
            continue
        proxies = _resolve_proxies(rule, series)
        reaction_date = _reaction_date(event, sorted_dates)
        if not proxies or reaction_date is None:
            continue
        passed, reaction = _validate_reaction(proxies, series, reaction_date)
        if not passed:
            continue
        score, score_components = _score(int(event.get("source_count") or 0), reaction)
        source_names = [source["source"] for source in event["sources"]]
        candidates.append({
            "name": f"{rule['name']}新闻·{event['core_entity']}",
            "trigger": _candidate_trigger(event, source_names),
            "since": event["date"],
            "proxies": proxies,
            "top_pct": reaction["best_pct"],
            "days_in_window": sum(event["date"] < date <= reaction_date for date in sorted_dates),
            "status": "candidate",
            "source_kind": "news",
            "rule_id": rule["id"],
            "source_count": int(event.get("source_count") or 0),
            "sources": event["sources"],
            "matched_entities": list(event.get("matched_entities") or []),
            "matched_signals": list(event.get("matched_signals") or []),
            "evidence": [
                f"规则版本 {THEME_RULE_VERSION} · 方向 bullish",
                f"反应日 {reaction_date}",
                "阈值：2个代理≥1.50%，或1个≥3.00%且同家族代理≥0%；平均超额≥0.50pct",
            ],
            "reaction": reaction,
            "score": score,
            "score_components": score_components,
        })
    candidates.sort(key=lambda item: (-int(item["score"]), str(item["name"])))
    return candidates
