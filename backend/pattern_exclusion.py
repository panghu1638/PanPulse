"""量价排雷标签：出票后的统计分轨标记，不参与任何入场判定。"""
from __future__ import annotations

import logging
import math
from datetime import date, timedelta
from typing import Iterable

from research.pattern_breakout_backtest import (
    C_ENTRY_BUY_DAYS,
    PULLBACK_MIN_DAYS,
    VOLUME_EXPAND_MIN,
    _pullback_end,
    _uptrend_candidates,
    _volume_mean,
)

logger = logging.getLogger(__name__)

PATTERN_TAG_PREFIX = "量价·"
EXPANDING_PULLBACK_TAG = "放量回调"
NO_NEW_HIGH_TAG = "回调未创新高"
PATTERN_WINDOW_DAYS = 40
# 40 个交易日 ≈ 56 个自然日；取 70 天留出长假/停牌余量，避免窗口被截短到判不出形态
PATTERN_CALENDAR_DAYS = 70


def _valid_number(value: object) -> bool:
    try:
        return value is not None and math.isfinite(float(value))
    except (TypeError, ValueError):
        return False


def detect_pattern_tags(rows: list[dict]) -> list[str]:
    """Detect tags from the latest close; rows must contain close and vol."""
    if len(rows) > PATTERN_WINDOW_DAYS:
        rows = rows[-PATTERN_WINDOW_DAYS:]
    if not rows or len(rows) < PULLBACK_MIN_DAYS + 1:
        return []
    if any(
        not _valid_number(row.get("close")) or not _valid_number(row.get("vol"))
        for row in rows
    ):
        raise ValueError("daily close/vol missing")

    end = len(rows) - 1
    tags: set[str] = set()
    for low_i, high_i in _uptrend_candidates(rows, end):
        pullback = _pullback_end(rows, high_i, end)
        if pullback is None:
            continue
        pb_i, _ = pullback
        up_volume = _volume_mean(rows, low_i, high_i)
        pullback_volume = _volume_mean(rows, high_i + 1, pb_i)
        if up_volume and pullback_volume:
            if pullback_volume >= VOLUME_EXPAND_MIN * up_volume:
                tags.add(EXPANDING_PULLBACK_TAG)
            if end - high_i >= C_ENTRY_BUY_DAYS and all(
                row["close"] <= rows[high_i]["close"]
                for row in rows[high_i + 1:end + 1]
            ):
                tags.add(NO_NEW_HIGH_TAG)
    return [tag for tag in (EXPANDING_PULLBACK_TAG, NO_NEW_HIGH_TAG) if tag in tags]


def pattern_note(note: str, tags: Iterable[str]) -> str:
    """Prefix tags once; preserve an existing shadow prefix."""
    tags = list(tags)
    tag_text = PATTERN_TAG_PREFIX + "、".join(tags)
    plain = str(note or "")
    if plain.startswith(PATTERN_TAG_PREFIX):
        content = plain[len(PATTERN_TAG_PREFIX):]
        existing, separator, rest = content.partition("·")
        if separator and set(filter(None, existing.split("、"))) >= set(tags):
            return plain
    if plain.startswith("影子·"):
        return f"影子·{tag_text}·{plain[3:]}"
    return f"{tag_text}·{plain}" if plain else tag_text


def tags_for_pick(symbol: str, td_iso: str, *, rows_provider=None) -> list[str]:
    """Fetch latest 40 daily bars and return tags; data failure is non-blocking."""
    provider = rows_provider or _default_rows_provider
    try:
        rows = provider(symbol, td_iso)
        return detect_pattern_tags(rows)
    except Exception as exc:
        logger.warning("pattern_tag_data_unavailable symbol=%s date=%s error=%s",
                       symbol, td_iso, exc)
        return []


def _calendar_start(compact: str) -> str:
    """从 end_date 往前推 PATTERN_CALENDAR_DAYS 个自然日；解析失败就原样返回。"""
    try:
        day = date(int(compact[:4]), int(compact[4:6]), int(compact[6:8]))
    except (TypeError, ValueError):
        return compact
    return (day - timedelta(days=PATTERN_CALENDAR_DAYS)).strftime("%Y%m%d")


def _default_rows_provider(symbol: str, td_iso: str) -> list[dict]:
    import tushare_client as tc

    end = str(td_iso).replace("-", "")
    # 只拉当日会返回 1 根 K 线，形态判定永远判不出（Pi 复现：线上标签恒为空）
    frame = tc.pro.daily(
        ts_code=tc.to_ts_code(symbol),
        start_date=_calendar_start(end),
        end_date=end,
        fields="trade_date,close,vol",
    )
    if frame is None or frame.empty:
        return []
    frame = frame.astype({"trade_date": str}).sort_values("trade_date").tail(PATTERN_WINDOW_DAYS)
    return [
        {"date": row.trade_date, "close": float(row.close), "vol": float(row.vol)}
        for row in frame.itertuples(index=False)
    ]
