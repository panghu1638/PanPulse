"""大盘判词引擎（两层唯一事实源）。

第一层：日级情绪相位（冰点/修复/发酵/高潮/分歧/退潮，含超跌修复/强分歧变体），
第二层：趋势环境 regime（退潮期/混沌期/修复期/主升期，沿用 tushare_client 判定）。
相位/姿态每日落库到 market_pulse_history（新增列），姿态判词入 radar_signals
(signal_type='market_posture')，用次日强势股溢价与次日涨跌比做本地评估——
可证伪的是姿态（防守/试错/进攻），相位标签只是描述。

数据分三档，规则同一套、按可得证据自动降级：
- live：当日市场概览（真实涨跌停池/接力/炸板池 getTopicZBPool）；
- backfill_pool：近约3周，东财涨跌停池仍可按日回溯；
- backfill_estimated：更早历史，东财池超出滚动窗口返回空，用 Tushare 日线
  重建"估算涨停池"（涨跌幅达板限阈值），溢价/晋级率/高度按估算池自算，
  炸板率与跌停传导状态不可得。

相位迁移防抖：发酵/高潮属于进攻升级，需连续2日候选才生效；
退潮/冰点/分歧/修复即时生效（风险与默认态不等待确认）。
"""

# PEP 604 注解（X | None）惰性化：线上 venv 3.12 原生支持，系统 python3.9
# 会在定义期求值报 TypeError（2026-10-17 统一根治，3.12 零行为变化）
from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import threading
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from cache_utils import SingleFlight, post_close_ttl
from config import DB_PATH
from db import get_conn as db_get_conn
import scheduler_health  # P0-4：调度链健康账本（静默失败可观测）
from pyutil import to_float

logger = logging.getLogger(__name__)

SIGNAL_TYPE = "market_posture"
_SIGNAL_TS_CODE = "MKTPOSTURE:DAY"
_MIN_SAMPLES_FOR_RATE = 20
_BACKFILL_TARGET_SESSIONS = 250
_ESTIMATE_WARMUP_SESSIONS = 8

PHASE_LABELS = {
    "ice": "冰点", "repair": "修复", "ferment": "发酵",
    "climax": "高潮", "divergence": "分歧", "retreat": "退潮",
}
POSTURE_CLASS_LABELS = {"defend": "防守", "trial": "试错", "attack": "进攻"}
_PHASE_TO_CLASS = {
    "ice": "defend", "retreat": "defend",
    "repair": "trial", "divergence": "trial",
    "ferment": "attack", "climax": "attack",
}

_EXTRA_PULSE_COLUMNS = {
    "emotion_phase": "TEXT DEFAULT ''",
    "emotion_phase_label": "TEXT DEFAULT ''",
    "emotion_candidate": "TEXT DEFAULT ''",
    "emotion_streak": "INTEGER DEFAULT 0",
    "posture": "TEXT DEFAULT ''",
    "posture_class": "TEXT DEFAULT ''",
    "verdict_title": "TEXT DEFAULT ''",
    "verdict_scope": "TEXT DEFAULT ''",
    "zha_ban_count": "INTEGER",
    "zha_ban_rate": "REAL",
    "verdict_evidence": "TEXT DEFAULT ''",
    "verdict_source": "TEXT DEFAULT ''",
}

_verdict_cache: dict[str, tuple[float, dict]] = {}
_verdict_cache_lock = threading.Lock()
_verdict_flight = SingleFlight()


def invalidate_verdict_cache(trade_date: str | None = None) -> None:
    """清理判词缓存（2026-12-08 Wave 4：17:25 主力资金落库后失效，防固化 15:15 预热假修复）。"""
    with _verdict_cache_lock:
        if trade_date is None:
            _verdict_cache.clear()
        else:
            _verdict_cache.pop(trade_date, None)
_VERDICT_CACHE_TTL_SECONDS = 120


def _f(value):
    return to_float(value)


def _ensure_storage() -> None:
    import market_pulse

    market_pulse._ensure_storage()
    import db

    conn = db_get_conn()
    db.ensure_columns(conn, "market_pulse_history", _EXTRA_PULSE_COLUMNS)
    conn.commit()
    conn.close()


# ---------------- 炸板池 ----------------

def _get_zha_ban_pool(trade_date_compact: str) -> dict:
    """东财炸板池；与涨停池同滚动窗口，超窗返回 count=0。"""
    import emhttp
    import tushare_client as tc

    key = f"zb-pool-data:{trade_date_compact}"
    cached = tc._cache_get(key)
    if cached is not None:
        return cached
    payload = emhttp.get_json(
        "https://push2ex.eastmoney.com/getTopicZBPool",
        params={
            "ut": "7eea3edcaed734bea9cbfc24409ed989",
            "dpt": "wz.ztzt",
            "Pageindex": 0,
            "pagesize": 1000,
            "sort": "fbt:asc",
            "date": trade_date_compact,
        },
        timeout=12,
    )
    data = payload.get("data")
    if not isinstance(data, dict) or data.get("tc") is None:
        raise ValueError("炸板池暂不可用")
    result = {"count": int(data["tc"])}
    tc._cache_set(key, result)
    return result


def _zha_ban_metrics(trade_date_compact: str, limit_up: int) -> tuple[int | None, float | None]:
    """炸板数与炸板率；涨停池不可回溯（limit_up<=0）时视为数据缺失。"""
    if limit_up <= 0:
        return None, None
    try:
        zb_count = int(_get_zha_ban_pool(trade_date_compact)["count"])
    except Exception:
        return None, None
    denominator = limit_up + zb_count
    rate = round(zb_count / denominator * 100, 1) if denominator else None
    return zb_count, rate


# ---------------- 指标采集 ----------------

def _decision_counts(trade_date_iso: str) -> tuple[int | None, int | None]:
    """当日板块判词分布（主线数/修复数）；无记录返回 (None, None) 触发代理规则。"""
    try:
        conn = db_get_conn()
        rows = conn.execute(
            "SELECT decision_state, COUNT(*) FROM sector_decision_history "
            "WHERE trade_date = ? GROUP BY decision_state",
            (trade_date_iso,),
        ).fetchall()
        conn.close()
    except sqlite3.OperationalError:
        return None, None
    if not rows:
        return None, None
    counts = {state: int(count) for state, count in rows}
    mainline = counts.get("mainline", 0)
    repairs = counts.get("repair", 0) + counts.get("absorption", 0)
    return mainline, repairs


def _limit_up_counts_before(trade_date_iso: str, limit: int = 60) -> list[int]:
    conn = db_get_conn()
    rows = conn.execute(
        "SELECT limit_up FROM market_pulse_history "
        "WHERE trade_date < ? AND limit_up IS NOT NULL "
        "ORDER BY trade_date DESC LIMIT ?",
        (trade_date_iso, limit),
    ).fetchall()
    conn.close()
    return [int(row[0]) for row in rows]


def _percentile(counts: list[int], ratio: float, fallback: int) -> int:
    values = [count for count in counts if count is not None]
    if len(values) < 20:
        return fallback
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round((len(ordered) - 1) * ratio)))
    return ordered[index]


def _phase_thresholds(counts: list[int]) -> dict:
    return {
        "climax": max(40, _percentile(counts, 0.85, 70)),
        "repair_wave": max(30, _percentile(counts, 0.75, 60)),
        "ferment": max(25, _percentile(counts, 0.6, 35)),
        "ice": min(20, _percentile(counts, 0.25, 20)),
    }


def _metrics_from_overview(overview: dict) -> dict:
    relay = overview.get("short_term_relay") or {}
    up = int(overview.get("up") or 0)
    flat = int(overview.get("flat") or 0)
    down = int(overview.get("down") or 0)
    total = up + flat + down
    trade_date_iso = str(overview.get("trade_date") or "")
    compact = trade_date_iso.replace("-", "")
    limit_up = int(overview.get("limit_up") or 0)
    zb_count, zb_rate = _zha_ban_metrics(compact, limit_up)
    mainline_count, repair_count = _decision_counts(trade_date_iso)
    history = overview.get("limit_up_history") or []
    return {
        "trade_date": trade_date_iso,
        "estimated": False,
        "up": up, "flat": flat, "down": down,
        "up_ratio": up / total * 100 if total else 0.0,
        "down_ratio": down / total * 100 if total else 0.0,
        "limit_up": limit_up,
        "limit_down": int(overview.get("limit_down") or 0),
        "previous_limit_up": int(relay.get("previous_limit_up_count") or 0),
        "previous_limit_down": int(relay.get("previous_limit_down_count") or 0),
        "breadth_state": str(overview.get("breadth_state") or ""),
        "premium": _f(relay.get("next_day_premium_pct")),
        "premium_samples": int(relay.get("premium_sample_count") or 0),
        "promotion_rate": _f(relay.get("promotion_rate")),
        "highest_board": int(relay.get("highest_board") or 0),
        "multi_board_count": int(relay.get("multi_board_count") or 0),
        "relay_state": str(relay.get("state") or "") or None,
        "relay_state_label": str(relay.get("state_label") or ""),
        "limit_down_state": str(relay.get("limit_down_state") or "") or None,
        "limit_down_continuation_rate": _f(relay.get("limit_down_continuation_rate")),
        "limit_down_feedback": _f(relay.get("limit_down_next_day_feedback_pct")),
        "zha_ban_count": zb_count,
        "zha_ban_rate": zb_rate,
        "mainline_count": mainline_count,
        "repair_count": repair_count,
        "amount_trend": str(overview.get("amount_trend") or ""),
        "amount_percentile": _f(overview.get("amount_percentile")),
        "amount_reference_days": int(overview.get("amount_reference_days") or 0),
        "amount_change_pct": _f(overview.get("amount_change_pct")),
        # 与回填口径（_metrics_from_relay）一致：阈值分位用 DB 近60日涨停序列；
        # overview 的 limit_up_history 只有5日窗口（<20 恒回退静态阈值，live/回填会
        # 对同一天给出不同判词）。DB 无历史时退回 overview 窗口（同样回退静态）。
        "limit_up_counts": _limit_up_counts_before(trade_date_iso) or [
            int(item.get("count") or 0) for item in history if isinstance(item, dict)
        ][:-1],
    }


def _metrics_from_relay(trade_date_iso: str, row: dict, relay: dict | None,
                        zb_count: int | None, zb_rate: float | None) -> dict:
    relay = relay or {}
    up = int(row.get("up") or 0)
    flat = int(row.get("flat") or 0)
    down = int(row.get("down") or 0)
    total = up + flat + down
    mainline_count, repair_count = _decision_counts(trade_date_iso)
    return {
        "trade_date": trade_date_iso,
        "estimated": not relay,
        "up": up, "flat": flat, "down": down,
        "up_ratio": up / total * 100 if total else 0.0,
        "down_ratio": down / total * 100 if total else 0.0,
        "limit_up": int(row.get("limit_up") or 0),
        "limit_down": int(row.get("limit_down") or 0),
        "previous_limit_up": int(row.get("previous_limit_up_count") or 0),
        "previous_limit_down": int(relay.get("previous_limit_down_count") or 0),
        "breadth_state": "",
        "premium": _f(row.get("next_day_premium_pct")),
        "premium_samples": int(row.get("premium_sample_count") or 0),
        "promotion_rate": _f(row.get("promotion_rate")),
        "highest_board": int(row.get("highest_board") or 0),
        "multi_board_count": int(row.get("multi_board_count") or 0),
        "relay_state": str(relay.get("state") or "") or None,
        "relay_state_label": str(relay.get("state_label") or ""),
        "limit_down_state": str(relay.get("limit_down_state") or "") or None,
        "limit_down_continuation_rate": _f(relay.get("limit_down_continuation_rate")),
        "limit_down_feedback": _f(relay.get("limit_down_next_day_feedback_pct")),
        "zha_ban_count": zb_count,
        "zha_ban_rate": zb_rate,
        "mainline_count": mainline_count,
        "repair_count": repair_count,
        "amount_trend": "",
        "amount_percentile": None,
        "amount_reference_days": 0,
        "amount_change_pct": None,
        "limit_up_counts": _limit_up_counts_before(trade_date_iso),
    }


# ---------------- 相位规则（三档共用） ----------------

def classify_emotion(m: dict, prev_phase: str) -> tuple[str, dict]:
    """返回 (候选相位, 变体标记)。规则按可得证据自动降级。"""
    th = _phase_thresholds(m.get("limit_up_counts") or [])
    up_ratio = m["up_ratio"]
    down_ratio = m["down_ratio"]
    limit_up = m["limit_up"]
    limit_down = m["limit_down"]
    prev_limit_up = m["previous_limit_up"]
    prev_limit_down = m["previous_limit_down"]

    repair_failed = bool(
        prev_limit_up >= th["repair_wave"]
        and limit_up <= prev_limit_up * 0.6
        and down_ratio >= 60
    )
    if m["repair_count"] is not None:
        broad_oversold = (
            up_ratio >= 50 and limit_up >= th["repair_wave"]
            and limit_down <= 30 and m["repair_count"] >= 5
        )
    else:
        # 历史无板块判词记录：用"前一日冰点/退潮 + 今日普涨高涨停"代理
        broad_oversold = (
            up_ratio >= 55 and limit_up >= th["repair_wave"]
            and limit_down <= 30 and prev_phase in ("ice", "retreat")
        )
    fund_ratio = _f(m.get("main_net_ratio"))
    if fund_ratio is not None:
        fund_outflow_div = (
            fund_ratio <= REPAIR_BLOCK_FUND_RATIO_PCT
            or (
                fund_ratio <= REPAIR_BLOCK_FUND_WITH_LD_RATIO_PCT
                and limit_down >= REPAIR_BLOCK_LIMIT_DOWN
            )
        )
    else:
        fund_outflow_div = (
            limit_down >= REPAIR_BLOCK_LD_SURGE
            and (limit_down - prev_limit_down) >= REPAIR_BLOCK_LD_DELTA
        )
    flags = {
        "broad_oversold": broad_oversold,
        "repair_failed": repair_failed,
        "fund_outflow_divergence": fund_outflow_div,
    }

    # 2026-12-08 Wave 4：仅冰点/退潮后的真超跌修复豁免资金流出拦截；非冰点/退潮阶段遭遇主力流出分歧不得穿透为 repair
    if broad_oversold and (not fund_outflow_div or prev_phase in ("ice", "retreat")):
        return "repair", flags

    if m["limit_down_state"]:
        extreme_spread = m["limit_down_state"] == "extreme_spread"
        spreading = m["limit_down_state"] == "spreading"
    else:
        extreme_spread = limit_down >= 50
        spreading = bool(prev_limit_down and limit_down >= max(20, prev_limit_down * 1.5))
    extremely_weak = (
        m["breadth_state"] == "extremely_weak" if m["breadth_state"] else down_ratio >= 85
    )
    if (
        extremely_weak or down_ratio >= 80 or limit_down >= 50 or extreme_spread
        or (spreading and down_ratio >= 55 and limit_down >= 20)
    ):
        return "retreat", flags
    if repair_failed:
        return "divergence", flags
    if up_ratio < 35 or (limit_up < th["ice"] and limit_down >= 20):
        return "ice", flags

    premium_ok = (
        m["premium_samples"] >= 5 and m["premium"] is not None and m["premium"] >= 2
    )
    zha_ok = m["zha_ban_rate"] is None or m["zha_ban_rate"] <= 40
    if up_ratio >= 68 and limit_up >= th["climax"] and premium_ok and zha_ok:
        return "climax", flags

    if m["mainline_count"] is not None:
        ferment_core = m["mainline_count"] >= 3
    else:
        # 历史代理：晋级率与连板数说明主线在接力
        ferment_core = (
            (m["promotion_rate"] or 0) >= 15 and (m["multi_board_count"] or 0) >= 5
        )
    if ferment_core and up_ratio >= 52 and limit_up >= th["ferment"]:
        return "ferment", flags

    if not fund_outflow_div and (m["relay_state"] == "repairing" or (up_ratio >= 45 and limit_down < 20)):
        return "repair", flags
    return "divergence", flags


def _apply_debounce(candidate: str, flags: dict, prev_row: dict | None) -> tuple[str, int, str | None]:
    """进攻升级（发酵/高潮）需连续2日候选；其余相位即时生效。"""
    prev_candidate = str((prev_row or {}).get("emotion_candidate") or "")
    prev_phase = str((prev_row or {}).get("emotion_phase") or "")
    prev_streak = int((prev_row or {}).get("emotion_streak") or 0)
    streak = prev_streak + 1 if candidate == prev_candidate else 1
    if (
        candidate in ("ferment", "climax")
        and streak < 2
        and prev_phase
        and prev_phase != candidate
    ):
        pending = f"{PHASE_LABELS[candidate]}候选第{streak}日，需连续2日确认，暂按{PHASE_LABELS.get(prev_phase, prev_phase)}执行"
        return prev_phase, streak, pending
    return candidate, streak, None


# ---------------- 姿态文案与解锁条件 ----------------

def _phase_texts(phase: str, flags: dict, m: dict) -> dict:
    broad = flags.get("broad_oversold")
    repair_failed = flags.get("repair_failed")
    fund_outflow_div = flags.get("fund_outflow_divergence")
    config = {
        "ice": {
            "posture": "等待拐点",
            "summary": "赚钱效应接近冰点，先观察最先逆势走强的方向，不把低位当成买点。",
            "action": "记录首个主动修复的板块与核心股",
            "avoid": "不因跌幅大而抄底，不做无板块支撑的独立反抽",
        },
        "repair": {
            "posture": "前排试错",
            "summary": (
                "冰点后出现大面积超跌修复，先确认最强方向能否走出持续性，不能把首日普涨直接当成新主升。"
                if broad else
                "情绪开始修复，只看主动领涨和率先回流的前排，后排跟风仍不具备确定性。"
            ),
            "action": (
                "只看最强超跌方向的前排核心，不追普涨后排"
                if broad else "小范围验证主线前排，不追被动跟涨"
            ),
            "avoid": (
                "不把超跌首阳当反转，不追无辨识度的跟风补涨"
                if broad else "不把普涨等同主升，不在一致加速时扩大试错"
            ),
        },
        "ferment": {
            "posture": "聚焦主线",
            "summary": "赚钱效应扩散且主线得到资金与价格确认，交易集中到最有辨识度的核心。",
            "action": "围绕主线核心做分歧转一致",
            "avoid": "不切低位杂毛，不因错过核心转向后排补涨",
        },
        "climax": {
            "posture": "去弱留强",
            "summary": "市场进入一致高潮，持筹体验最好，但新增交易的赔率开始下降。",
            "action": "持有核心，主动淘汰后排与弱分支",
            "avoid": "不在情绪最一致时追后排，不用高开确认强度",
        },
        "divergence": {
            "posture": "只做抱团核心" if repair_failed else "只做核心",
            "summary": (
                f"昨日普涨修复未能延续，涨停从 {m['previous_limit_up']} 家收缩到 {m['limit_up']} 家；"
                "当前是强分歧，不是全面恐慌。"
                if repair_failed else
                "表面红盘但主力资金明显净流出或跌停抬头，属弱修复分歧而非真修复，严防次日反杀。"
                if fund_outflow_div else
                "资金与价格出现分歧，重点判断主线是良性换手还是开始退潮。"
            ),
            "action": (
                "只看逆势抱团方向的最高辨识度核心"
                if repair_failed else
                "不追弱修复跟风，持仓逢拉高看承接分批兑现，仅留最强核心观察"
                if fund_outflow_div else
                "只处理主线核心的分歧机会"
            ),
            "avoid": (
                "不做昨日普涨后排的低吸，不把个别反包当作全面回流"
                if repair_failed else
                "不把主力流出背景下的缩量红盘当真修复，不追高、不接弱封后排"
                if fund_outflow_div else
                "不做缩量加速，不参与失去板块带动性的高位股"
            ),
        },
        "retreat": {
            "posture": "防守等待",
            "summary": "亏钱效应扩散，当前首要任务是回避风险，等待冰点后的主动修复。",
            "action": "只处理持仓风险，跟踪逆势抗跌核心",
            "avoid": "不抢一致性反抽，不把盘中脉冲当作周期反转",
        },
    }
    return config[phase]


def _phase_label(phase: str, flags: dict) -> str:
    if phase == "repair" and flags.get("broad_oversold"):
        return "超跌修复"
    if phase == "divergence" and flags.get("repair_failed"):
        return "修复后强分歧"
    if phase == "divergence" and flags.get("fund_outflow_divergence"):
        return "资金流出分歧"
    return PHASE_LABELS.get(phase, phase)


def _cond(label: str, current: str, target: str, achieved: bool | None) -> dict:
    return {"label": label, "current": current, "target": target, "achieved": achieved}


def _fmt_num(value, suffix="", digits=0):
    if value is None:
        return "--"
    if digits:
        return f"{value:+.{digits}f}{suffix}" if suffix == "%" else f"{value:.{digits}f}{suffix}"
    return f"{int(value)}{suffix}"


def build_unlock_conditions(phase: str, m: dict) -> list[dict]:
    """转强/解锁条件数值化：绑定当日实际数值并给达成状态（None=数据缺失）。"""
    limit_down = m["limit_down"]
    prev_ld = m["previous_limit_down"]
    prev_lu = m["previous_limit_up"]
    premium = m["premium"]
    conds: list[dict] = []
    if phase == "retreat":
        target_ld = max(10, round(prev_ld * 0.5)) if prev_ld else 15
        conds.append(_cond("跌停显著收敛", f"{limit_down}家", f"≤{target_ld}家", limit_down <= target_ld))
        rate = m["limit_down_continuation_rate"]
        conds.append(_cond("跌停延续率回落", _fmt_num(rate, "%", 1) if rate is not None else "--", "<30%",
                           None if rate is None else rate < 30))
        feedback = m["limit_down_feedback"]
        conds.append(_cond("昨日跌停今日反馈转正", _fmt_num(feedback, "%", 2) if feedback is not None else "--", ">0%",
                           None if feedback is None else feedback > 0))
        conds.append(_cond("强势股停止补跌", _fmt_num(premium, "%", 2) if premium is not None else "--", ">-1%",
                           None if premium is None else premium > -1))
    elif phase == "ice":
        conds.append(_cond("涨停回暖", f"{m['limit_up']}家", f">{prev_lu}家且≥25家",
                           m["limit_up"] > prev_lu and m["limit_up"] >= 25))
        target_ld = max(10, round(prev_ld * 0.6)) if prev_ld else 10
        conds.append(_cond("跌停收敛", f"{limit_down}家", f"≤{target_ld}家", limit_down <= target_ld))
        conds.append(_cond("昨日强势反馈转正", _fmt_num(premium, "%", 2) if premium is not None else "--", ">0%",
                           None if premium is None else premium > 0))
    elif phase == "repair":
        conds.append(_cond("修复继续扩散", f"上涨{m['up_ratio']:.0f}%", "≥50%", m["up_ratio"] >= 50))
        conds.append(_cond("涨停不缩量", f"{m['limit_up']}家", f"≥{prev_lu}家", m["limit_up"] >= prev_lu))
        conds.append(_cond("强势股正反馈", _fmt_num(premium, "%", 2) if premium is not None else "--", "≥1%",
                           None if premium is None else premium >= 1))
    elif phase == "ferment":
        rate = m["promotion_rate"]
        conds.append(_cond("晋级率保持", _fmt_num(rate, "%", 1) if rate is not None else "--", "≥25%",
                           None if rate is None else rate >= 25))
        conds.append(_cond("溢价维持", _fmt_num(premium, "%", 2) if premium is not None else "--", "≥1%",
                           None if premium is None else premium >= 1))
        conds.append(_cond("空间高度不塌", f"{m['highest_board']}板", "≥4板", m["highest_board"] >= 4))
    elif phase == "climax":
        zb = m["zha_ban_rate"]
        conds.append(_cond("分歧保持良性", _fmt_num(zb, "%", 1) if zb is not None else "--", "炸板率≤45%",
                           None if zb is None else zb <= 45))
        conds.append(_cond("亏钱不扩散", f"{limit_down}家", "≤10家", limit_down <= 10))
        conds.append(_cond("溢价尚存", _fmt_num(premium, "%", 2) if premium is not None else "--", "≥0%",
                           None if premium is None else premium >= 0))
    else:  # divergence
        conds.append(_cond("承接稳定", _fmt_num(premium, "%", 2) if premium is not None else "--", "≥-0.5%",
                           None if premium is None else premium >= -0.5))
        target_ld = prev_ld if prev_ld else 15
        conds.append(_cond("跌停不扩散", f"{limit_down}家", f"≤{target_ld}家", limit_down <= target_ld))
        mainline = m["mainline_count"]
        conds.append(_cond("主线板块仍在", f"{mainline}个" if mainline is not None else "--", "≥1个",
                           None if mainline is None else mainline >= 1))
    return conds


def _verdict_title_scope(m: dict, flags: dict, phase: str) -> tuple[str, str]:
    down_ratio = m["down_ratio"]
    extremely_weak = (
        m["breadth_state"] == "extremely_weak" if m["breadth_state"] else down_ratio >= 85
    )
    if extremely_weak:
        scope = "全市场亏钱效应"
    elif m["relay_state"] == "clustered" or (down_ratio >= 60 and m["limit_down"] < 20):
        scope = "局部抱团"
    elif m["relay_state_label"]:
        scope = m["relay_state_label"]
    else:
        scope = _phase_label(phase, flags)

    if extremely_weak:
        title = "全市场普跌 · 防守优先"
    elif flags.get("repair_failed"):
        title = "普涨结束 · 强分歧"
    elif m["limit_down"] >= 30:
        title = "亏钱扩散 · 先防守"
    elif phase == "divergence" and flags.get("fund_outflow_divergence"):
        title = "资金流出 · 弱修复分歧"
    elif m["relay_state"] == "strengthening":
        # 2026-09-27 用户实报判词打架案（9/24）：接力微观健康（晋级率25.5%+
        # 溢价+0.55%）但宽度 20.2%/主线 0/主力净流出 2269 亿——「赚钱扩散·
        # 聚焦主线」在普跌日完全失真。扩散与主线必须有宽度/主线门背书：
        # 上涨占比≥45%（赚钱效应真的在扩散）且主线数≥1（有主线可聚焦）；
        # 不够格=只有接力人群抱团活着 → 降级「接力抱团 · 只做核心」
        #（与 scope「局部抱团」同语义，和防守姿态不再打架）
        breadth_ok = m["up_ratio"] >= 45
        mainline_ok = (m["mainline_count"] or 0) >= 1
        if breadth_ok and mainline_ok:
            title = "赚钱扩散 · 聚焦主线"
        else:
            title = "接力抱团 · 只做核心"
    elif m["relay_state_label"] and m["amount_trend"]:
        title = f"{m['relay_state_label']} · {m['amount_trend']}"
    else:
        title = f"{_phase_label(phase, flags)} · {POSTURE_CLASS_LABELS[_PHASE_TO_CLASS[phase]]}姿态"
    return title, scope


# ---------------- 组装与落库 ----------------

def _read_previous_verdict_row(trade_date_iso: str) -> dict | None:
    _ensure_storage()
    conn = db_get_conn()
    row = conn.execute(
        "SELECT trade_date, emotion_phase, emotion_phase_label, emotion_candidate, "
        "emotion_streak, posture_class "
        "FROM market_pulse_history WHERE trade_date < ? AND emotion_phase != '' "
        "ORDER BY trade_date DESC LIMIT 1",
        (trade_date_iso,),
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def _previous_verdict_review(trade_date_iso: str, verdict: dict) -> dict | None:
    """昨日判词回顾：昨日相位/姿态 + 今日实际验证（昨日强势股今日溢价）。"""
    prev_row = _read_previous_verdict_row(trade_date_iso)
    if not prev_row:
        return None
    posture_class = str(prev_row.get("posture_class") or "")
    return {
        "trade_date": str(prev_row["trade_date"]),
        "phase": str(prev_row.get("emotion_phase") or ""),
        "phase_label": str(
            prev_row.get("emotion_phase_label")
            or PHASE_LABELS.get(str(prev_row.get("emotion_phase") or ""), "")
        ),
        "posture_class": posture_class,
        "posture_class_label": POSTURE_CLASS_LABELS.get(posture_class, posture_class),
        "verified_premium_pct": verdict.get("evidence", {}).get("premium"),
        "verified_samples": verdict.get("evidence", {}).get("premium_samples") or 0,
    }


def _daily_features_row(trade_date_iso: str) -> dict | None:
    """读日特征宽表当日行（2026-09-27 第 1 步 B）。无表/无行返回 None。"""
    from contextlib import closing as _closing

    from db import get_conn as _get_conn

    try:
        with _closing(_get_conn()) as _conn:
            row = _conn.execute(
                """SELECT open_reception, intraday_rally_pct, main_net_yi,
                          morning_peak_yi, tail_giveback_pct, pre_holiday_day
                   FROM daily_regime_features WHERE trade_date=?""",
                (trade_date_iso,),
            ).fetchone()
        return dict(row) if row else None
    except Exception:
        return None


# 「主力资金确认离场」佐证阈值（2026-11-13 由板块求和 ≤-1000 亿换源标定）：Tushare 全市场
# 主力净占比 ≤ -2.0%。39 个重叠日旧规则触发 17 日，本阈值复现 16 日（漏 10-26 净占比 -1.70%
# 边缘），旧规则未触发日零误触；311 日全样本约最弱 28%。只增益文案，不改相位/姿态。
MAIN_FUND_EXIT_RATIO_PCT = -2.0

# 2026-12-04 326日实证标定：拦截「表面红盘但主力流出/跌停抬头」假修复（如 2026-12-03
# 上涨63.4%、但全市场主力净占比-1.51%/-247.6亿、跌停0→15家、次日跌停57家）。
# 118 个历史 repair 日离线验证：命中组（n=17）T+1 溢价均值仅 +0.49%、T+1 跌停≥15 概率 47.1%；
# 保留真修复组（n=101）T+1 溢价均值 +2.22%、T+1 跌停≥15 仅 15.8%（差 3 倍）。
REPAIR_BLOCK_FUND_RATIO_PCT = -1.5
REPAIR_BLOCK_FUND_WITH_LD_RATIO_PCT = -1.0
REPAIR_BLOCK_LIMIT_DOWN = 10
# 盘中/17:25 前 Tushare 主力资金档未发布时的结构兜底：跌停 ≥12 且较前日净增 ≥5
REPAIR_BLOCK_LD_SURGE = 12
REPAIR_BLOCK_LD_DELTA = 5


def _main_fund_day(trade_date_iso: str) -> dict | None:
    """Tushare 全市场主力当日 ready 档（约 17:25 发布）；未发布/异常返回 None，不回退旧口径。"""
    try:
        import market_main_fund

        return market_main_fund.read_day(trade_date_iso)
    except Exception:
        logger.exception("verdict_main_fund_read_failed date=%s", trade_date_iso)
        return None


def compose_verdict(m: dict, prev_row: dict | None, regime: dict) -> dict:
    prev_phase = str((prev_row or {}).get("emotion_phase") or "")
    # 2026-12-04：提前读取 Tushare 全市场主力当日档，供 classify_emotion 区分真修复与资金流出分歧
    fund = _main_fund_day(m["trade_date"])
    m_eff = dict(m)
    if m_eff.get("main_net_ratio") is None and fund and fund.get("net_ratio_pct") is not None:
        m_eff["main_net_ratio"] = fund["net_ratio_pct"]
    candidate, flags = classify_emotion(m_eff, prev_phase)
    phase, streak, pending = _apply_debounce(candidate, flags, prev_row)
    texts = _phase_texts(phase, flags, m_eff)
    posture_class = _PHASE_TO_CLASS[phase]
    combined_note = None
    if regime.get("phase") == "退潮期" and posture_class == "attack":
        posture_class = "trial"
        combined_note = "趋势环境仍处退潮期，进攻姿态压一档按试错执行"
    if (
        m.get("amount_trend") == "缩量"
        and m.get("amount_percentile") is not None
        and m["amount_percentile"] <= 20
        and m.get("up_ratio", 0) >= 50
    ):
        percentile = f"近{m.get('amount_reference_days') or 20}日{m['amount_percentile']:.0f}%分位"
        change = (
            "" if m.get("amount_change_pct") is None
            else f"、较前日{m['amount_change_pct']:+.1f}%"
        )
        note = (
            f"缩量强修复：上涨{m['up_ratio']:.0f}%但量能仅{percentile}{change}，"
            "增量资金未跟上，按试错看承接而非主升追高。"
        )
        combined_note = "；".join(filter(None, [combined_note, note]))
    title, scope = _verdict_title_scope(m, flags, phase)
    evidence = {
        "up_ratio": round(m["up_ratio"], 1),
        "down_ratio": round(m["down_ratio"], 1),
        "limit_up": m["limit_up"],
        "limit_down": m["limit_down"],
        "premium": m["premium"],
        "premium_samples": m["premium_samples"],
        "promotion_rate": m["promotion_rate"],
        "highest_board": m["highest_board"],
        "zha_ban_rate": m["zha_ban_rate"],
        "limit_down_feedback": m["limit_down_feedback"],
        "mainline_count": m["mainline_count"],
        "estimated": m["estimated"],
        "amount_trend": m.get("amount_trend") or None,
        "amount_percentile": m.get("amount_percentile"),
        "amount_change_pct": m.get("amount_change_pct"),
    }
    # 日级特征佐证（2026-09-27 最终方案第 1 步 B）：从宽表读当日承接/冲高/
    # 资金轨迹，进 evidence 与文案。缺档静默跳过（宽表 8/17 起覆盖，老档与
    # 盘中先行档无行是常态）——只增益，不做任何判定依据。
    try:
        feats = _daily_features_row(m["trade_date"])
    except Exception:
        logger.exception("verdict_daily_features_read_failed date=%s", m["trade_date"])
        feats = None
    # 资金佐证行：retreat/ice 离场佐证 + divergence 资金流出拦截说明（Tushare 未发布则不出）
    if fund and fund.get("net_ratio_pct") is not None:
        evidence["main_net_ratio"] = fund["net_ratio_pct"]
        if phase in ("retreat", "ice") and fund["net_ratio_pct"] <= MAIN_FUND_EXIT_RATIO_PCT:
            combined_note = "；".join(filter(None, [
                combined_note,
                (f"主力资金确认离场：全市场主力净流出{abs(fund['main_net']):.0f}亿"
                 f"（净占比{fund['net_ratio_pct']:.2f}%）"),
            ]))
        elif phase == "divergence" and flags.get("fund_outflow_divergence"):
            combined_note = "；".join(filter(None, [
                combined_note,
                (f"资金流出拦截假修复：全市场主力净流出{abs(fund['main_net']):.0f}亿"
                 f"（净占比{fund['net_ratio_pct']:.2f}%）、跌停{m['limit_down']}家，按分歧处理防次日反杀"),
            ]))
    if feats:
        if feats["main_net_yi"] is not None:
            evidence["main_net_yi"] = feats["main_net_yi"]
        if feats["open_reception"] is not None:
            evidence["open_reception"] = feats["open_reception"]
        if feats["intraday_rally_pct"] is not None:
            evidence["intraday_rally_pct"] = feats["intraday_rally_pct"]
        # 稳住跑路警示（预注册候选不拦截）：早盘峰值≥300亿且回吐≥60%
        if feats["morning_peak_yi"] is not None and feats["main_net_yi"] is not None:
            try:
                import daily_regime_features as _drf

                if _drf.is_giveback_day(feats["morning_peak_yi"], feats["main_net_yi"]):
                    combined_note = "；".join(filter(None, [
                        combined_note,
                        (f"早盘净流入峰值{feats['morning_peak_yi']:.0f}亿已回吐"
                         f"{feats['tail_giveback_pct']:.0f}亿（稳住跑路形态，次日承接存疑）"),
                    ]))
            except Exception:
                pass
        # 节前窗口常驻标签（924 圈套铁律：只提示不拦截，结构强则明示）
        pre = feats["pre_holiday_day"]
        if pre is not None:
            strong_structure = (
                (m["promotion_rate"] or 0) >= 50 or m["limit_up"] >= 40
            )
            tag = (f"长假前第{pre}个交易日"
                   + ("（结构偏强，节前效应豁免提示）" if strong_structure
                      else "（节前资金习惯性谨慎，关注承接）"))
            combined_note = "；".join(filter(None, [combined_note, tag]))
    return {
        "trade_date": m["trade_date"],
        "phase": phase,
        "phase_label": _phase_label(phase, flags),
        "candidate": candidate,
        "candidate_label": _phase_label(candidate, flags) if candidate == phase else PHASE_LABELS.get(candidate, candidate),
        "streak": streak,
        "pending_note": pending,
        "posture": texts["posture"],
        "posture_class": posture_class,
        "posture_class_label": POSTURE_CLASS_LABELS[posture_class],
        "summary": texts["summary"],
        "action": texts["action"],
        "avoid": texts["avoid"],
        "unlock_conditions": build_unlock_conditions(phase, m),
        "title": title,
        "scope": scope,
        "combined_note": combined_note,
        "up_ratio": round(m["up_ratio"], 1),
        "down_ratio": round(m["down_ratio"], 1),
        "regime": regime,
        "evidence": evidence,
    }


def _permission_gate(label: str, current: str, target: str, achieved: bool | None) -> dict:
    return _cond(label, current, target, achieved)


def _permission_gates(overview: dict | None) -> list[dict]:
    """仅组装 tomorrow_plan 已消费的输入，不重算风控口径。"""
    overview = overview or {}
    sh_index = overview.get("sh_index_risk") or {}
    close = _f(sh_index.get("close"))
    ma20 = _f(sh_index.get("ma20"))
    confirmed_count = len(overview.get("confirmed_mainlines") or [])
    limit_up = _f(overview.get("limit_up"))
    limit_down = _f(overview.get("limit_down"))
    phase = str(overview.get("suggested_emotion") or "")
    leverage = overview.get("margin_leverage_risk") or {}
    leverage_level = str(leverage.get("risk_level") or "")

    return [
        _permission_gate(
            "上证MA20",
            "--" if close is None or ma20 is None else f"{close:.2f} / {ma20:.2f}",
            "收盘≥MA20",
            None if close is None or ma20 is None else close >= ma20,
        ),
        _permission_gate("板块确认", f"{confirmed_count}个", "≥1个", confirmed_count >= 1),
        _permission_gate(
            "涨停广度",
            "--" if limit_up is None else f"{int(limit_up)}家",
            "≥70家",
            None if limit_up is None else limit_up >= 70,
        ),
        _permission_gate(
            "跌停收敛",
            "--" if limit_down is None else f"{int(limit_down)}家",
            "≤10家",
            None if limit_down is None else limit_down <= 10,
        ),
        _permission_gate("趋势相位", phase or "--", "修复期", phase == "修复期" if phase else None),
        _permission_gate(
            "融资杠杆",
            leverage.get("risk_label") or leverage_level or "--",
            "非defense",
            None if not leverage_level else leverage_level != "defense",
        ),
    ]


def align_with_permission(verdict: dict, plan: dict, overview: dict | None = None) -> dict:
    """展示层叠加生效权限；原始判词、姿态与落库字段保持原值。"""
    permission = str(plan.get("permission") or "")
    mainline_count = (verdict.get("evidence") or {}).get("mainline_count")
    no_mainline = mainline_count == 0
    forbidden_words = ("主线", "前排", "核心")
    title = str(verdict.get("title") or "")
    action = str(verdict.get("action") or "")

    if permission == "forbidden":
        display_title = "风控未解除 · 只观察不开仓"
        display_action = "只处理持仓，不开新仓；情绪信号仅作观察"
    else:
        display_title = title
        display_action = action
        if no_mainline and any(word in title for word in forbidden_words):
            display_title = "无确认主线 · 情绪仅观察承接"
        if no_mainline and any(word in action for word in forbidden_words):
            display_action = "无确认主线：只观察承接，不追高"
        if permission == "trial":
            # trial 不止 10%：指数 caution / 分数档都可能给 20%，写死会虚报仓位上限
            max_position_pct = plan.get("max_position_pct")
            cap = (
                f"限仓{int(max_position_pct)}%" if max_position_pct is not None else "限仓试错"
            )
            display_title = f"{cap} · {display_title}"

    return {
        "display_title": display_title,
        "display_action": display_action,
        "emotion_subtitle": (
            f"情绪相位：{verdict.get('phase_label') or '--'} · {verdict.get('posture') or '--'}"
        ),
        "permission_gates": _permission_gates(overview),
    }


def _persist_verdict(verdict: dict, m: dict, source: str) -> None:
    _ensure_storage()
    conn = db_get_conn()
    conn.execute(
        """UPDATE market_pulse_history SET
            emotion_phase=?, emotion_phase_label=?, emotion_candidate=?, emotion_streak=?,
            posture=?, posture_class=?, verdict_title=?, verdict_scope=?,
            zha_ban_count=?, zha_ban_rate=?, verdict_evidence=?, verdict_source=?,
            updated_at=datetime('now','localtime')
        WHERE trade_date=?""",
        (
            verdict["phase"], verdict["phase_label"], verdict["candidate"], verdict["streak"],
            verdict["posture"], verdict["posture_class"], verdict["title"], verdict["scope"],
            m["zha_ban_count"], m["zha_ban_rate"],
            json.dumps(verdict["evidence"], ensure_ascii=False), source,
            verdict["trade_date"],
        ),
    )
    conn.commit()
    conn.close()
    _record_posture_signal(verdict, m, source)


def _record_posture_signal(verdict: dict, m: dict, source: str) -> None:
    from contextlib import closing

    evidence = dict(verdict["evidence"])
    evidence["source"] = source
    with closing(db_get_conn()) as conn:
        conn.execute(
            """INSERT INTO radar_signals
                (ts_code, signal_type, instrument_type, name, sector, role, stage,
                 signal_date, evidence, sector_up_ratio, tradable)
            VALUES (?, ?, 'market', ?, ?, 'market', ?, ?, ?, ?, 0)
            ON CONFLICT(ts_code, signal_date) DO UPDATE SET
                name=excluded.name, sector=excluded.sector, stage=excluded.stage,
                evidence=excluded.evidence, sector_up_ratio=excluded.sector_up_ratio,
                tradable=0,
                updated_at=datetime('now','localtime')
            WHERE radar_signals.settled=0""",
            (
                _SIGNAL_TS_CODE, SIGNAL_TYPE, verdict["posture"], verdict["phase_label"],
                verdict["posture_class"], verdict["trade_date"],
                json.dumps(evidence, ensure_ascii=False), round(m["up_ratio"], 1),
            ),
        )
        conn.commit()


def persist_live_verdict(overview: dict) -> dict | None:
    """市场概览生成后同步计算并落库当日判词（market_pulse.upsert_from_overview 调用）。

    2026-09-18 P1-1 加闸：仅最新可写交易日才落库——历史日重算（decision 夜间
    补链 get_market_verdict(历史日) 借道此处）曾把判词/姿态信号覆盖成东财空池
    口径错值。判词本身照常计算返回，历史读不受影响，只是不写档案。
    """
    try:
        m = _metrics_from_overview(overview)
        prev_row = _read_previous_verdict_row(m["trade_date"])
        regime = {
            "phase": str(overview.get("suggested_emotion") or ""),
            "detail": str(overview.get("market_phase_detail") or ""),
            "confirmed": bool(overview.get("market_phase_confirmed")),
            "streak": int(overview.get("market_phase_streak") or 0),
            "transition": str(overview.get("market_phase_transition") or ""),
        }
        verdict = compose_verdict(m, prev_row, regime)
        import tushare_client as tc

        if tc._overview_may_persist(tc._iso_to_tushare(m["trade_date"])):
            _persist_verdict(verdict, m, "live")
        return verdict
    except Exception:
        logger.exception("persist_live_verdict_failed")
        return None


# ---------------- 对外 API ----------------

def _verdict_cache_get(
    cache_key: str, trade_date: str, in_intraday_window: bool, now_sh: datetime,
) -> dict | None:
    with _verdict_cache_lock:
        cached = _verdict_cache.get(cache_key)
    if not cached:
        return None
    ts, payload = cached
    ttl = post_close_ttl(
        trade_date,
        live_ttl=_VERDICT_CACHE_TTL_SECONDS,
        archive_ready=(not in_intraday_window and not bool(payload.get("is_preview"))),
        now=now_sh,
    )
    if time.monotonic() - ts < ttl:
        return payload
    return None


def get_market_verdict(date_iso: str | None = None) -> dict:
    """大盘判词总览：两层判词 + 解锁条件 + 姿态战绩 + 相位迁移统计。"""
    import tushare_client as tc

    compact = tc.resolve_trade_date(date_iso)
    trade_date = tc._format_date(compact)
    now_sh = datetime.now(ZoneInfo("Asia/Shanghai"))
    in_intraday_window = (
        trade_date == now_sh.date().isoformat()
        and 9 * 60 + 15 <= (now_sh.hour * 60 + now_sh.minute) < 15 * 60 + 15
    )
    hit = _verdict_cache_get(trade_date, trade_date, in_intraday_window, now_sh)
    if hit is not None:
        return hit

    return _verdict_flight.do(
        trade_date,
        lambda: _build_market_verdict_cached(date_iso, trade_date, in_intraday_window),
    )


def _build_market_verdict_cached(
    date_iso: str | None, trade_date: str, in_intraday_window: bool,
) -> dict:
    import tushare_client as tc

    now_sh = datetime.now(ZoneInfo("Asia/Shanghai"))
    hit = _verdict_cache_get(trade_date, trade_date, in_intraday_window, now_sh)
    if hit is not None:
        return hit

    overview = tc.get_market_overview_resilient(date_iso)
    verdict = persist_live_verdict(overview)
    if verdict is None:
        raise ValueError("大盘判词计算失败")
    # 收盘前的判词与解锁灯基于盘中口径（跌停可翻板），只算预亮，前端降权展示。
    now_sh = datetime.now(ZoneInfo("Asia/Shanghai"))
    is_preview = (
        trade_date == now_sh.date().isoformat()
        and now_sh.hour * 60 + now_sh.minute < 15 * 60 + 15
    )
    plan = overview.get("tomorrow_plan") or {}
    aligned = align_with_permission(verdict, plan, overview)
    phase_sequence, phase_flips_10d = _phase_sequence(trade_date)
    posture_stats, posture_separation = get_posture_metrics()
    result = {
        **verdict,
        "is_preview": is_preview,
        **aligned,
        "effective_permission": plan.get("permission"),
        "effective_max_position_pct": plan.get("max_position_pct"),
        "permission_reasons": list(plan.get("permission_reasons") or []),
        "phase_sequence": phase_sequence,
        "phase_flips_10d": phase_flips_10d,
        "previous_verdict": _previous_verdict_review(trade_date, verdict),
        "posture_stats": posture_stats,
        "posture_separation": posture_separation,
        "transition_stats": get_phase_transition_stats(),
        "stats_note": (
            "主口径：次日全市场等权收益（前复权、剔除北交所）与次日上涨占比相对当日变化；"
            "灰色副口径：次日强势股溢价及其相对近20日基线超额；"
            f"样本不足{_MIN_SAMPLES_FOR_RATE}次不给比率；"
            "约3周前的历史用日线估算涨停池回溯，炸板率与跌停传导仅近期真实。"
        ),
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
    }
    with _verdict_cache_lock:
        _verdict_cache[trade_date] = (time.monotonic(), result)
    return result


# ---------------- 历史回填 ----------------

def _pool_available(trade_date_compact: str) -> bool:
    import tushare_client as tc

    try:
        return int(tc._get_eastmoney_limit_pool(trade_date_compact, "up").get("count") or 0) > 0
    except Exception:
        return False


def _est_cohorts(frame) -> tuple[set, set, dict]:
    """按日线重建估算涨停/跌停名单；返回 (涨停集合, 跌停集合, symbol→pct)。"""
    import pandas as pd

    if frame is None or len(frame) == 0:
        return set(), set(), {}
    codes = frame["ts_code"].astype(str)
    symbols = codes.str[:6]
    thresholds = pd.Series(9.5, index=frame.index)
    thresholds.loc[codes.str.match(r"^(300|301).+\.SZ$")] = 19.5
    thresholds.loc[codes.str.match(r"^(688|689).+\.SH$")] = 19.5
    thresholds.loc[codes.str.endswith(".BJ")] = 29.5
    pct = pd.to_numeric(frame["pct_chg"], errors="coerce")
    up_mask = pct >= thresholds
    down_mask = pct <= -thresholds
    if "close" in frame.columns and "high" in frame.columns:
        close = pd.to_numeric(frame["close"], errors="coerce")
        high = pd.to_numeric(frame["high"], errors="coerce")
        low = pd.to_numeric(frame["low"], errors="coerce") if "low" in frame.columns else None
        sealed = close.notna() & high.notna() & (close >= high - 1e-9)
        up_mask &= sealed
        if low is not None:
            down_mask &= close.notna() & low.notna() & (close <= low + 1e-9)
    pct_map = dict(zip(symbols[pct.notna()], pct[pct.notna()]))
    return set(symbols[up_mask]), set(symbols[down_mask]), pct_map


def _estimated_day(td: str, prev_state: dict, prior_amounts: list[float]) -> tuple[dict, dict, dict]:
    """估算档回溯一个交易日；prev_state 携带前一日估算池与连板数。"""
    import tushare_client as tc

    daily = tc._get_stock_daily_frame(td)
    if daily is None or len(daily) == 0:
        raise ValueError(f"{td} 没有市场行情")
    up_cohort, down_cohort, pct_map = _est_cohorts(daily)
    prev_up = prev_state.get("up_cohort") or set()
    prev_down = prev_state.get("down_cohort") or set()
    prev_streaks = prev_state.get("streaks") or {}

    import pandas as pd

    pct = pd.to_numeric(daily["pct_chg"], errors="coerce").fillna(0)
    amount = pd.to_numeric(daily["amount"], errors="coerce").fillna(0)
    up = int((pct > 0).sum())
    flat = int((pct == 0).sum())
    down = int((pct < 0).sum())
    amount_yi = round(float(amount.sum()) / 100000.0, 2)
    breadth_metrics = tc._build_market_breadth_metrics(up, flat, down, pct)

    promoted = len(up_cohort & prev_up)
    promotion_rate = round(promoted / len(prev_up) * 100, 1) if prev_up else None
    streaks = {
        symbol: prev_streaks.get(symbol, 0) + 1 for symbol in up_cohort
    }
    highest_board = max(streaks.values(), default=0)
    multi_board_count = sum(1 for value in streaks.values() if value >= 2)

    premium_values = [pct_map[s] for s in prev_up if s in pct_map]
    premium = round(sum(premium_values) / len(premium_values), 2) if premium_values else None
    # 连板股溢价细分（与 _get_short_term_relay 同口径：昨日 lbc≥2 子集）
    lianban_values = [
        pct_map[s] for s in prev_up
        if s in pct_map and prev_streaks.get(s, 0) >= 2
    ]
    lianban_premium = (
        round(sum(lianban_values) / len(lianban_values), 2) if lianban_values else None
    )
    feedback_values = [pct_map[s] for s in prev_down if s in pct_map]
    ld_feedback = round(sum(feedback_values) / len(feedback_values), 2) if feedback_values else None

    amount_percentile = None
    if len(prior_amounts) >= 10:
        window = prior_amounts[-20:]
        amount_percentile = round(
            sum(value <= amount_yi for value in window) / len(window) * 100, 1
        )
    operation_score, _ = tc._calculate_operation_score(
        up=up, flat=flat, down=down, limit_up=len(up_cohort),
        median_pct_chg=breadth_metrics.get("median_pct_chg"),
        gain_2_count=breadth_metrics.get("gain_2_count") or 0,
        loss_2_count=breadth_metrics.get("loss_2_count") or 0,
        previous_limit_up_count=len(prev_up) or None,
        promotion_rate=promotion_rate,
        next_day_premium_pct=premium,
        amount_percentile=amount_percentile,
    )
    trade_date_iso = tc._format_date(td)
    import market_pulse

    recorded_phase = market_pulse._read_recorded_phase(trade_date_iso)
    plan = tc._build_tomorrow_plan({
        "limit_down": len(down_cohort),
        "operation_score": operation_score,
        "up": up,
        "down": down,
        "amount_percentile": amount_percentile,
        "etf_flows": [],
    })
    row = {
        "trade_date": trade_date_iso,
        "up": up, "flat": flat, "down": down,
        "amount_yi": amount_yi,
        "amount_percentile": amount_percentile,
        "limit_up": len(up_cohort),
        "limit_down": len(down_cohort),
        "highest_board": highest_board,
        "multi_board_count": multi_board_count,
        "previous_limit_up_count": len(prev_up),
        "promoted_count": promoted,
        "promotion_rate": promotion_rate,
        "next_day_premium_pct": premium,
        "premium_sample_count": len(premium_values),
        "lianban_premium_pct": lianban_premium,
        "lianban_sample_count": len(lianban_values),
        "operation_score": operation_score,
        "phase": recorded_phase or market_pulse._estimate_phase(operation_score),
        "phase_source": "recorded" if recorded_phase else "estimated",
        "plan_permission": str(plan.get("permission") or ""),
        "plan_label": str(plan.get("label") or ""),
        "plan_max_position_pct": plan.get("max_position_pct"),
        "plan_source": "backfill",
        "data_source": "backfill_estimated",
    }
    relay_like = {
        "previous_limit_down_count": len(prev_down),
        "limit_down_next_day_feedback_pct": ld_feedback,
    }
    next_state = {"up_cohort": up_cohort, "down_cohort": down_cohort, "streaks": streaks}
    return row, relay_like, next_state


def _existing_pulse_dates() -> dict[str, str]:
    _ensure_storage()
    conn = db_get_conn()
    rows = conn.execute(
        "SELECT trade_date, emotion_phase FROM market_pulse_history"
    ).fetchall()
    conn.close()
    return {str(date): str(phase or "") for date, phase in rows}


def _amounts_before(trade_date_iso: str) -> list[float]:
    conn = db_get_conn()
    rows = conn.execute(
        "SELECT amount_yi FROM market_pulse_history "
        "WHERE trade_date < ? AND amount_yi IS NOT NULL ORDER BY trade_date",
        (trade_date_iso,),
    ).fetchall()
    conn.close()
    return [float(row[0]) for row in rows]


def backfill_batch(limit: int = 5) -> int:
    """按时间正序回填缺失判词（防抖链依赖前一日），每批最多 limit 天。"""
    import market_pulse
    import tushare_client as tc

    end_td = tc.resolve_trade_date(None)
    all_dates = tc._get_recent_trade_dates(end_td, _BACKFILL_TARGET_SESSIONS + 1)
    if not all_dates:
        return 0
    previous_by_date = {
        current: previous for previous, current in zip(all_dates, all_dates[1:])
    }
    existing = _existing_pulse_dates()
    missing = [
        td for td in all_dates[1:]
        if not existing.get(tc._format_date(td))
    ]
    if not missing:
        return 0
    batch = missing[:limit]

    est_state: dict = {}
    est_state_date = ""
    filled = 0
    for td in batch:
        td_iso = tc._format_date(td)
        prev_td = previous_by_date.get(td)
        try:
            if _pool_available(td):
                prior_amounts = _amounts_before(td_iso)
                row = market_pulse._compute_backfill_row(td, prev_td, prior_amounts)
                if td_iso not in existing:
                    market_pulse._upsert_row(row)
                relay = None
                if prev_td:
                    try:
                        daily = tc._get_stock_daily_frame(td)
                        relay = tc._get_short_term_relay(
                            td, prev_td, daily, int(row.get("limit_down") or 0),
                        )
                    except Exception:
                        relay = None
                zb_count, zb_rate = _zha_ban_metrics(td, int(row.get("limit_up") or 0))
                m = _metrics_from_relay(td_iso, row, relay, zb_count, zb_rate)
                source = "backfill_pool"
            else:
                if est_state_date != prev_td:
                    est_state = _warmup_estimate_state(prev_td, previous_by_date)
                prior_amounts = _amounts_before(td_iso)
                row, relay_like, est_state = _estimated_day(td, est_state, prior_amounts)
                est_state_date = td
                if td_iso not in existing:
                    market_pulse._upsert_row(row)
                m = _metrics_from_relay(td_iso, row, None, None, None)
                m["previous_limit_down"] = int(relay_like.get("previous_limit_down_count") or 0)
                m["limit_down_feedback"] = relay_like.get("limit_down_next_day_feedback_pct")
                source = "backfill_estimated"
            prev_row = _read_previous_verdict_row(td_iso)
            regime = {"phase": str(row.get("phase") or ""), "detail": "", "confirmed": False,
                      "streak": 0, "transition": ""}
            verdict = compose_verdict(m, prev_row, regime)
            _persist_verdict(verdict, m, source)
            existing[td_iso] = verdict["phase"]
            filled += 1
        except Exception:
            logger.exception("market_verdict_backfill_failed date=%s", td_iso)
            break
    return filled


def _warmup_estimate_state(prev_td: str | None, previous_by_date: dict) -> dict:
    """为估算档重建前一日池与连板数：向前走 N 个交易日预热。"""
    if not prev_td:
        return {}
    chain = [prev_td]
    cursor = prev_td
    for _ in range(_ESTIMATE_WARMUP_SESSIONS - 1):
        cursor = previous_by_date.get(cursor)
        if not cursor:
            break
        chain.append(cursor)
    state: dict = {}
    for td in reversed(chain):
        try:
            import tushare_client as tc

            daily = tc._get_stock_daily_frame(td)
            up_cohort, down_cohort, _ = _est_cohorts(daily)
            prev_streaks = state.get("streaks") or {}
            streaks = {s: prev_streaks.get(s, 0) + 1 for s in up_cohort}
            state = {"up_cohort": up_cohort, "down_cohort": down_cohort, "streaks": streaks}
        except Exception:
            state = {}
    return state


# ---------------- 姿态战绩评估与统计 ----------------

def _next_trade_date_map() -> dict[str, str]:
    """交易日历上的严格"下一交易日"映射（避免回填空档导致跨期结算）。"""
    import tushare_client as tc

    end_td = tc.resolve_trade_date(None)
    dates = tc._get_recent_trade_dates(end_td, _BACKFILL_TARGET_SESSIONS + 10)
    iso = [tc._format_date(td) for td in dates]
    return dict(zip(iso, iso[1:]))


def evaluate_posture_signals() -> int:
    """用严格下一交易日的脉搏行结算姿态信号：next_day_return_pct=次日强势股溢价。"""
    _ensure_storage()
    conn = db_get_conn()
    signals = conn.execute(
        "SELECT id, signal_date FROM radar_signals "
        "WHERE signal_type = ? AND settled = 0 ORDER BY signal_date",
        (SIGNAL_TYPE,),
    ).fetchall()
    pulse_rows = conn.execute(
        "SELECT trade_date, next_day_premium_pct, premium_sample_count, up, flat, down "
        "FROM market_pulse_history ORDER BY trade_date",
    ).fetchall()
    conn.close()
    if not signals or not pulse_rows:
        return 0
    next_by_date = _next_trade_date_map()
    dates = [str(row["trade_date"]) for row in pulse_rows]
    by_date = {str(row["trade_date"]): row for row in pulse_rows}

    now_iso = datetime.now().astimezone().isoformat(timespec="seconds")
    updates = []
    for signal in signals:
        signal_date = str(signal["signal_date"])
        next_date = next_by_date.get(signal_date)
        if not next_date or next_date not in by_date:
            continue
        next_row = by_date[next_date]
        premium = _f(next_row["next_day_premium_pct"])
        has_later = any(d > next_date for d in dates)
        if premium is None and not has_later:
            continue
        day_returns = json.dumps([premium]) if premium is not None else ""
        updates.append((
            day_returns, premium, premium, premium,
            "", None, None, None, None, 1, now_iso,
            # P0-2：market_posture 收益=次日强势股溢价，情绪指标买不到
            # （edge-audit-2026-11 原文「不能当 edge 用」）→ tradable=0
            None, None, None, 0, signal["id"],
        ))
    if updates:
        import radar_ledger as rl

        rl._write_signal_updates(updates)
    return len(updates)


def _welch_t(left: list[float], right: list[float]) -> float | None:
    if len(left) < 2 or len(right) < 2:
        return None
    left_mean, right_mean = sum(left) / len(left), sum(right) / len(right)
    left_var = sum((value - left_mean) ** 2 for value in left) / (len(left) - 1)
    right_var = sum((value - right_mean) ** 2 for value in right) / (len(right) - 1)
    denominator = (left_var / len(left) + right_var / len(right)) ** 0.5
    return (left_mean - right_mean) / denominator if denominator else None


def _phase_sequence(trade_date_iso: str) -> tuple[list[dict], int]:
    _ensure_storage()
    conn = db_get_conn()
    rows = conn.execute(
        """SELECT trade_date, emotion_phase, emotion_phase_label, posture_class
           FROM market_pulse_history
           WHERE trade_date <= ? AND emotion_phase != ''
           ORDER BY trade_date DESC LIMIT 10""",
        (trade_date_iso,),
    ).fetchall()
    conn.close()
    sequence = [
        {
            "trade_date": str(row["trade_date"]),
            "phase": str(row["emotion_phase"]),
            "phase_label": str(row["emotion_phase_label"]),
            "posture_class": str(row["posture_class"] or ""),
        }
        for row in reversed(rows)
    ]
    flips = sum(
        1
        for left, right in zip(sequence, sequence[1:])
        if left["posture_class"] != right["posture_class"]
    )
    return sequence, flips


def _eqw_returns_by_date(next_by_date: dict[str, str]) -> dict[str, float]:
    """按日批量计算次日全市场等权收益；无档案覆盖的日期自然缺失。"""
    pairs = [
        (date.replace("-", ""), following.replace("-", ""))
        for date, following in next_by_date.items()
    ]
    if not pairs:
        return {}
    values = ",".join("(?,?)" for _ in pairs)
    params = [part for pair in pairs for part in pair]
    try:
        conn = db_get_conn()
        rows = conn.execute(
            f"""
            WITH next_dates(trade_date, next_date) AS (VALUES {values})
            SELECT nd.trade_date AS signal_date,
                   AVG((b.close * b.adj_factor) / (a.close * a.adj_factor) - 1) * 100 AS return_pct
            FROM next_dates nd
            JOIN stock_daily_archive a
              ON a.trade_date = nd.trade_date
             AND a.ts_code NOT LIKE '%.BJ'
             AND a.close > 0 AND a.adj_factor > 0
            JOIN stock_daily_archive b
              ON b.ts_code = a.ts_code
             AND b.trade_date = nd.next_date
             AND b.close > 0 AND b.adj_factor > 0
            GROUP BY nd.trade_date
            """,
            params,
        ).fetchall()
        conn.close()
    except sqlite3.Error:
        return {}
    return {
        f"{row['signal_date'][:4]}-{row['signal_date'][4:6]}-{row['signal_date'][6:]}": float(
            row["return_pct"]
        )
        for row in rows
        if row["return_pct"] is not None
    }


def get_posture_metrics() -> tuple[list[dict], dict]:
    """主口径=次日等权/涨跌比变化；原强势股溢价保留为副口径。"""
    _ensure_storage()
    conn = db_get_conn()
    signals = conn.execute(
        "SELECT signal_date, stage, next_day_return_pct FROM radar_signals "
        "WHERE signal_type = ? AND settled = 1",
        (SIGNAL_TYPE,),
    ).fetchall()
    pulse_rows = conn.execute(
        "SELECT trade_date, up, flat, down, next_day_premium_pct "
        "FROM market_pulse_history ORDER BY trade_date",
    ).fetchall()
    conn.close()
    ratio_by_date = {}
    for row in pulse_rows:
        total = int(row["up"] or 0) + int(row["flat"] or 0) + int(row["down"] or 0)
        ratio_by_date[str(row["trade_date"])] = (
            int(row["up"] or 0) / total * 100 if total else None
        )
    next_by_date = _next_trade_date_map()
    eqw_by_date = _eqw_returns_by_date(next_by_date)
    # 溢价滚动基线（近20个交易日均值）：绝对溢价受牛熊段基线影响，
    # 区分度看相对基线的超额才有环境无关的意义。
    premium_series = [
        (str(row["trade_date"]), _f(row["next_day_premium_pct"]))
        for row in pulse_rows
    ]
    baseline_by_date: dict[str, float] = {}
    window: list[float] = []
    for date, premium in premium_series:
        if len(window) >= 5:
            baseline_by_date[date] = sum(window[-20:]) / len(window[-20:])
        if premium is not None:
            window.append(premium)

    grouped: dict[str, dict] = {}
    for signal in signals:
        stage = str(signal["stage"] or "")
        if stage not in POSTURE_CLASS_LABELS:
            continue
        bucket = grouped.setdefault(
            stage,
            {
                "premiums": [],
                "excesses": [],
                "next_ratios": [],
                "eqw_returns": [],
                "up_ratio_deltas": [],
                "signal_dates": [],
            },
        )
        bucket["signal_dates"].append(str(signal["signal_date"]))
        premium = _f(signal["next_day_return_pct"])
        next_date = next_by_date.get(str(signal["signal_date"]))
        if premium is not None:
            bucket["premiums"].append(premium)
            baseline = baseline_by_date.get(next_date) if next_date else None
            if baseline is not None:
                bucket["excesses"].append(premium - baseline)
        next_ratio = ratio_by_date.get(next_date) if next_date else None
        if next_ratio is not None:
            bucket["next_ratios"].append(next_ratio)
        eqw_return = eqw_by_date.get(str(signal["signal_date"]))
        if eqw_return is not None:
            bucket["eqw_returns"].append(eqw_return)
        current_ratio = ratio_by_date.get(str(signal["signal_date"]))
        if next_ratio is not None and current_ratio is not None:
            bucket["up_ratio_deltas"].append(next_ratio - current_ratio)

    stats = []
    for stage in ("defend", "trial", "attack"):
        bucket = grouped.get(stage)
        if not bucket or (not bucket["premiums"] and not bucket["next_ratios"]):
            continue
        premiums = sorted(bucket["premiums"])
        n = len(premiums)
        median = premiums[n // 2] if n % 2 else (premiums[n // 2 - 1] + premiums[n // 2]) / 2 if n else None
        positive_rate = (
            round(sum(1 for value in premiums if value > 0) / n * 100, 1)
            if n >= _MIN_SAMPLES_FOR_RATE else None
        )
        ratios = bucket["next_ratios"]
        excesses = bucket["excesses"]
        eqw_returns = bucket["eqw_returns"]
        deltas = bucket["up_ratio_deltas"]
        stats.append({
            "posture_class": stage,
            "posture_class_label": POSTURE_CLASS_LABELS[stage],
            "sample_count": n,
            "avg_next_premium_pct": round(sum(premiums) / n, 2) if n else None,
            "median_next_premium_pct": round(median, 2) if median is not None else None,
            "avg_next_excess_pct": (
                round(sum(excesses) / len(excesses), 2) if excesses else None
            ),
            "premium_positive_rate_pct": positive_rate,
            "avg_next_up_ratio_pct": round(sum(ratios) / len(ratios), 1) if ratios else None,
            "next_eqw_return_pct": (
                round(sum(eqw_returns) / len(eqw_returns), 2) if eqw_returns else None
            ),
            "next_eqw_samples": len(eqw_returns),
            "next_up_ratio_delta_pct": round(sum(deltas) / len(deltas), 1) if deltas else None,
            "eqw_positive_rate_pct": (
                round(sum(1 for value in eqw_returns if value > 0) / len(eqw_returns) * 100, 1)
                if len(eqw_returns) >= _MIN_SAMPLES_FOR_RATE
                else None
            ),
            "next_eqw_missing_days": max(0, len(bucket["signal_dates"]) - len(eqw_returns)),
        })
    eqw_series = {
        stage: grouped.get(stage, {}).get("eqw_returns", [])
        for stage in ("defend", "trial", "attack")
    }
    separation = {
        "eqw_coverage_days": len(eqw_by_date),
        "eqw_signal_days": len({date for bucket in grouped.values() for date in bucket["signal_dates"]}),
        "attack_vs_defend": {
            "mean_diff_pct": (
                round(sum(eqw_series["attack"]) / len(eqw_series["attack"]) - sum(eqw_series["defend"]) / len(eqw_series["defend"]), 2)
                if eqw_series["attack"] and eqw_series["defend"] else None
            ),
            "welch_t": _welch_t(eqw_series["attack"], eqw_series["defend"]),
            "attack_samples": len(eqw_series["attack"]),
            "defend_samples": len(eqw_series["defend"]),
        },
        "trial_vs_defend": {
            "mean_diff_pct": (
                round(sum(eqw_series["trial"]) / len(eqw_series["trial"]) - sum(eqw_series["defend"]) / len(eqw_series["defend"]), 2)
                if eqw_series["trial"] and eqw_series["defend"] else None
            ),
            "welch_t": _welch_t(eqw_series["trial"], eqw_series["defend"]),
            "trial_samples": len(eqw_series["trial"]),
            "defend_samples": len(eqw_series["defend"]),
        },
    }
    return stats, separation


def get_posture_stats() -> list[dict]:
    return get_posture_metrics()[0]


def get_phase_transition_stats() -> list[dict]:
    """相位迁移规律：每个相位的平均持续天数与其后走向分布。"""
    _ensure_storage()
    conn = db_get_conn()
    rows = conn.execute(
        "SELECT trade_date, emotion_phase FROM market_pulse_history "
        "WHERE emotion_phase != '' ORDER BY trade_date",
    ).fetchall()
    conn.close()
    if not rows:
        return []
    runs: list[tuple[str, int]] = []
    for _, phase in rows:
        if runs and runs[-1][0] == phase:
            runs[-1] = (phase, runs[-1][1] + 1)
        else:
            runs.append((str(phase), 1))

    by_phase: dict[str, dict] = {}
    for index, (phase, length) in enumerate(runs):
        entry = by_phase.setdefault(phase, {"lengths": [], "next": {}})
        entry["lengths"].append(length)
        if index + 1 < len(runs):
            next_phase = runs[index + 1][0]
            entry["next"][next_phase] = entry["next"].get(next_phase, 0) + 1

    stats = []
    for phase in ("ice", "repair", "ferment", "climax", "divergence", "retreat"):
        entry = by_phase.get(phase)
        if not entry:
            continue
        lengths = entry["lengths"]
        completed = sum(entry["next"].values())
        next_dist = [
            {
                "phase": next_phase,
                "phase_label": PHASE_LABELS.get(next_phase, next_phase),
                "count": count,
                "pct": round(count / completed * 100, 1) if completed else None,
            }
            for next_phase, count in sorted(entry["next"].items(), key=lambda item: -item[1])
        ][:3]
        stats.append({
            "phase": phase,
            "phase_label": PHASE_LABELS[phase],
            "run_count": len(lengths),
            "avg_days": round(sum(lengths) / len(lengths), 1),
            "next_distribution": next_dist,
        })
    return stats


# ---------------- 调度器 ----------------

def _scheduler_may_run(now: datetime) -> bool:
    minute = now.hour * 60 + now.minute
    return minute < 9 * 60 or minute >= 15 * 60 + 15


async def run_market_verdict_scheduler(stop_event: asyncio.Event) -> None:
    """盘后回填历史大盘判词并结算姿态战绩；当日判词由概览生成时同步落库。"""
    try:
        await asyncio.wait_for(stop_event.wait(), timeout=45)
        return
    except asyncio.TimeoutError:
        pass
    while not stop_event.is_set():
        try:
            now = datetime.now(ZoneInfo("Asia/Shanghai"))
            if _scheduler_may_run(now):
                filled = await asyncio.to_thread(backfill_batch, 5)
                if filled:
                    logger.info("market_verdict_backfilled days=%s", filled)
                evaluated = await asyncio.to_thread(evaluate_posture_signals)
                if evaluated:
                    logger.info("market_posture_evaluated rows=%s", evaluated)
                await asyncio.to_thread(scheduler_health.record_success, "market_verdict")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("market_verdict_scheduler_failed")
            await asyncio.to_thread(scheduler_health.record_failure, "market_verdict", exc)
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=300)
        except asyncio.TimeoutError:
            continue
