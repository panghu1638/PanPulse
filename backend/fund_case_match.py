# -*- coding: utf-8 -*-
"""Shared similarity helpers for historical fund-leg cases.

The matcher is intentionally conservative: an intraday positive snapshot is not
compared with a historical close-based giveback. Giveback, close direction, and
close size only participate when the current snapshot is already negative or
the reference is at/after 14:30.
"""
from __future__ import annotations

import math

SAME_SHAPE = "same_shape"
NEAR_SHAPE = "near_shape"
REFERENCE_ONLY = "reference_only"

CAPACITY_FREE_RATIO = 1.9
CAPACITY_NEAR_RATIO = 2.5
TIME_SAME_MINUTES = 60
TIME_NEAR_MINUTES = 120
GIVEBACK_SAME_LOG_GAP = 0.45
GIVEBACK_NEAR_LOG_GAP = 0.85
CLOSE_SAME_LOG_GAP = 0.5
CLOSE_NEAR_LOG_GAP = 1.0
LATE_HHMM = "14:30"


def _number(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _minutes(value: str | None) -> int | None:
    text = str(value or "").strip()
    if " " in text:
        text = text.split(" ")[-1]
    try:
        hour, minute = (int(part) for part in text[-5:].split(":"))
    except (TypeError, ValueError):
        return None
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return hour * 60 + minute


def log_gap(left, right) -> float:
    """Absolute log gap; negative values clamp to zero for trigger comparisons."""
    try:
        left_value = max(float(left or 0), 0.0)
        right_value = max(float(right or 0), 0.0)
    except (TypeError, ValueError):
        return 2.0
    return abs(math.log1p(left_value) - math.log1p(right_value))


def giveback_pct(peak, close) -> float | None:
    peak_value = _number(peak)
    close_value = _number(close)
    if peak_value is None or close_value is None or peak_value <= 0:
        return None
    return (peak_value - close_value) / peak_value * 100


def _case_giveback_ratio(case: dict) -> float | None:
    pct = giveback_pct(case.get("peak_yi"), case.get("close_yi"))
    return pct / 100.0 if pct is not None else None


def _reference_giveback_ratio(reference: dict) -> float | None:
    pct = giveback_pct(reference.get("ref_peak"), reference.get("ref_value"))
    return pct / 100.0 if pct is not None else None


def _late(reference: dict) -> bool:
    current = _number(reference.get("ref_value"))
    minute = _minutes(reference.get("ref_bucket"))
    return (
        (current is not None and current < 0)
        or (minute is not None and minute >= _minutes(LATE_HHMM))
    )


def _time_gap_minutes(case: dict, reference: dict) -> int:
    case_minute = _minutes(case.get("trigger_bucket"))
    ref_minute = _minutes(reference.get("ref_bucket"))
    if case_minute is None or ref_minute is None:
        return 240
    return min(abs(case_minute - ref_minute), 240)


def _capacity_ratio(case: dict, reference: dict) -> float:
    case_peak = _number(case.get("peak_yi"))
    ref_peak = _number(reference.get("ref_peak"))
    if case_peak is None or ref_peak is None or case_peak <= 0 or ref_peak <= 0:
        return 1.0
    return max(case_peak, ref_peak) / max(min(case_peak, ref_peak), 1.0)


def _sign(value) -> int:
    number = _number(value)
    if number is None or number == 0:
        return 0
    return 1 if number > 0 else -1


def _giveback_log_gap(case: dict, reference: dict) -> float | None:
    case_ratio = _case_giveback_ratio(case)
    ref_ratio = _reference_giveback_ratio(reference)
    if case_ratio is None or ref_ratio is None:
        return None
    return abs(math.log1p(max(case_ratio, 0.0)) - math.log1p(max(ref_ratio, 0.0)))


def case_score(case: dict, reference: dict) -> float:
    """Lower is more similar. Time/trigger/peak are always compared."""
    time_gap = _time_gap_minutes(case, reference)
    # Early intraday: compare against the current level, because the historical
    # trigger value is the closest analogue to what is happening now. Late or
    # negative: compare against the actual trigger, not the final liquidation
    # level, otherwise every case collapses to the same zero-clamped gap.
    if _late(reference):
        ref_trigger = reference.get("ref_trigger")
        if ref_trigger is None:
            ref_trigger = reference.get("ref_value")
    else:
        ref_trigger = reference.get("ref_value")

    score = (
        0.3 * time_gap / 60.0
        + 0.5 * log_gap(case.get("trigger_yi"), ref_trigger)
        + 0.5 * log_gap(case.get("peak_yi"), reference.get("ref_peak"))
    )
    ratio = _capacity_ratio(case, reference)
    if ratio > CAPACITY_FREE_RATIO:
        score += math.log(ratio)

    if _late(reference):
        giveback_gap = _giveback_log_gap(case, reference)
        if giveback_gap is not None:
            score += 4.0 * giveback_gap
        if _sign(case.get("close_yi")) != _sign(reference.get("ref_value")):
            score += 4.0
        score += 0.5 * log_gap(
            abs(_number(case.get("close_yi")) or 0.0),
            abs(_number(reference.get("ref_value")) or 0.0),
        )
    return score


def _mismatch_parts(case: dict, reference: dict) -> list[str]:
    parts: list[str] = []
    ratio = _capacity_ratio(case, reference)
    if ratio > CAPACITY_FREE_RATIO:
        parts.append(f"峰值容量约 {ratio:.1f} 倍")

    if _late(reference):
        if _sign(case.get("close_yi")) != _sign(reference.get("ref_value")):
            parts.append("收盘方向相反")
        giveback_gap = _giveback_log_gap(case, reference)
        if giveback_gap is not None and giveback_gap > 0.25:
            case_ratio = _case_giveback_ratio(case) or 0.0
            ref_ratio = _reference_giveback_ratio(reference) or 0.0
            parts.append(f"回吐幅度差 {abs(case_ratio - ref_ratio) * 100:.0f}pp")
        close_gap = abs(
            abs(_number(case.get("close_yi")) or 0.0)
            - abs(_number(reference.get("ref_value")) or 0.0)
        )
        if close_gap >= 100 and len(parts) < 2:
            parts.append(f"收盘量级差 {close_gap:.0f}亿")

    time_gap = _time_gap_minutes(case, reference)
    if time_gap > TIME_SAME_MINUTES and len(parts) < 2:
        parts.append(f"触发时间差 {time_gap / 60.0:.1f}h")
    return parts[:2]


def match_quality(case: dict, reference: dict) -> tuple[str, str]:
    """Return ``(quality, note)`` for one historical case."""
    ratio = _capacity_ratio(case, reference)
    time_gap = _time_gap_minutes(case, reference)
    same = ratio <= CAPACITY_FREE_RATIO and time_gap <= TIME_SAME_MINUTES
    near = ratio <= CAPACITY_NEAR_RATIO and time_gap <= TIME_NEAR_MINUTES

    if _late(reference):
        giveback_gap = _giveback_log_gap(case, reference)
        close_gap = log_gap(
            abs(_number(case.get("close_yi")) or 0.0),
            abs(_number(reference.get("ref_value")) or 0.0),
        )
        same = (
            same
            and _sign(case.get("close_yi")) == _sign(reference.get("ref_value"))
            and (giveback_gap is None or giveback_gap <= GIVEBACK_SAME_LOG_GAP)
            and close_gap <= CLOSE_SAME_LOG_GAP
        )
        near = (
            near
            and _sign(case.get("close_yi")) == _sign(reference.get("ref_value"))
            and (giveback_gap is None or giveback_gap <= GIVEBACK_NEAR_LOG_GAP)
            and close_gap <= CLOSE_NEAR_LOG_GAP
        )

    parts = _mismatch_parts(case, reference)
    if same:
        return SAME_SHAPE, "同型"
    if near:
        note = "近似同型"
        if parts:
            note += "：" + "；".join(parts)
        return NEAR_SHAPE, note
    note = "方向对照，非同型"
    if parts:
        note += "：" + "；".join(parts)
    return REFERENCE_ONLY, note


def _decorate(case: dict, reference: dict) -> dict:
    item = dict(case)
    quality, note = match_quality(case, reference)
    item["match_quality"] = quality
    item["match_note"] = note
    item["match_score"] = round(case_score(case, reference), 3)
    return item


def _sort_key(case: dict, reference: dict):
    # Close-based giveback is not a valid discriminator before the reference
    # has an observed close/negative level.
    giveback_gap = _giveback_log_gap(case, reference) if _late(reference) else None
    return (
        case_score(case, reference),
        _time_gap_minutes(case, reference),
        giveback_gap if giveback_gap is not None else 9.0,
    )


def select_cases(
    cases: list[dict],
    reference: dict,
    primary_outcome: str,
    secondary_outcome: str,
    limit: int = 2,
) -> list[dict]:
    """Pick same-direction cases first; only append a qualifying opposite case."""
    primary = sorted(
        [case for case in cases if case.get("outcome") == primary_outcome],
        key=lambda case: _sort_key(case, reference),
    )
    secondary = sorted(
        [case for case in cases if case.get("outcome") == secondary_outcome],
        key=lambda case: _sort_key(case, reference),
    )

    def first_qualifying(cases: list[dict]) -> dict | None:
        for case in cases:
            quality, _ = match_quality(case, reference)
            if quality in (SAME_SHAPE, NEAR_SHAPE):
                return case
        return None

    selected = primary[:limit]
    if len(selected) < limit:
        counterpart = first_qualifying(secondary)
        if counterpart is not None:
            selected.append(counterpart)
    return [_decorate(case, reference) for case in selected]
