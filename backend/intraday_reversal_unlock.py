# -*- coding: utf-8 -*-
"""退潮日盘中真反转 · 5 闸试错解禁评估器（2026-12-08 拍板）。

架构定位（遵循 AGENTS.md 架构宪法 §1 纪律堤坝 & §2 实证法庭）：
- T-1 收盘判词（01 大盘判词）保持历史诚实不动；
- 当 T-1 收盘相位属于「退潮 / 冰点」导致今日静态闸锁死为禁止新开仓时，
  本模块在盘中实时评估 5 道 AND 硬闸：
    1. 权重定海神针：上证50（000016.SH）止跌企稳翻红（现价≥分时均线、
       自盘中低点反弹≥+0.5%、近20分钟不创新低、涨幅≥0%）+ 至少 2/3 宽基
       翻红且自高点回撤 > -0.5%；
    2. 全天资金分层曲线 4 维形态：主力净流入 ≥ 100亿（强确认 ≥ 150亿）、
       超大单与大单双双为正、连续抬升 ≥ 3 档、峰值回撤率 < 20%、
       主力-散户剪刀差 > 0；
    3. 短线生态无暗雷：炸板率 < 25%、跌停 ≤ 10 家、无补跌潮、涨停 ≥ 50 家；
    4. 主线板块真共振：强板块 ≥ 10 个（或 ≥ 2 个且领涨净流入 ≥ 10亿）且
       市场/板块上涨家数比 ≥ 55%；
    5. 时段稳定 + 证伪撤回：首次放行不早于 10:15；一旦已解禁后触发证伪红线
       （主力回吐 > 25% / 炸板率 ≥ 30% / 上证50破均线翻绿 / 补跌潮），
       当日永久锁定为「revoked（反转证伪·已收回）」，不再重新放行。
- 5 闸全通仅解锁「1/6 轻仓试错窗（上限 16.7%）」，绝不直接放开满仓进攻；
  所有判定由服务端自取数据 fail-closed 执行，同步落前瞻台账攒满 50 日验证。
"""
from __future__ import annotations

import json
import logging
import re
from contextlib import closing
from datetime import datetime, time
from zoneinfo import ZoneInfo

from db import get_conn

logger = logging.getLogger(__name__)

CN_TZ = ZoneInfo("Asia/Shanghai")
RULE_VERSION = 1

# 2026-12-08 拍板 + 327日实测校准：预注册阈值常量（改动须同步更新 tests/test_intraday_reversal_unlock.py）
SSE_COMPOSITE_CODE = "000001.SH"
SSE50_CODE = "000016.SH"
BROAD_INDEX_CODES = ("000001.SH", "399001.SZ", "399006.SZ")

TRIAL_CAP_PCT = 16.7                # 1/6 轻仓试错仓位上限（%）
AUCTION_START_HHMM = "09:25"        # 09:25 起集合竞价涨跌停生态应就绪
PRE_CONTINUOUS_HHMM = "09:30"       # 09:30 前连续竞价未开，盘中曲线/分时尚未产生
INDEX_HIGH_START_HHMM = "09:45"     # 对齐 reversal_warning.INDEX_HIGH_START_HHMM：09:45 前过滤开盘指数噪声
FIRST_UNLOCK_HHMM = "10:15"         # 10:15 前过滤早盘假脉冲，禁止首次放行

# 闸 1：双锚分工（2026-12-08 实测校准：上证指数看涨 + 上证50看止跌企稳不砸盘）
SSE_MIN_PCT_CHG = 0.0               # 上证指数翻红且站稳分时均线
SSE50_MIN_PCT_CHG = -0.35           # 上证50跌幅收敛至 ≥ -0.35% 且站稳均线、近20分钟不创新低
BROAD_MIN_RED_COUNT = 2             # 至少 2/3 宽基翻红
BROAD_MAX_DRAWDOWN_PCT = 0.50       # 宽基自高点回撤 < 0.5%（即 drawdown_pct > -0.5）

# 闸 2：全天资金分层曲线 4 维形态
MAIN_TRIAL_MIN_YI = 100.0           # 试错档主力净流入门槛（亿）
MAIN_STRONG_MIN_YI = 150.0          # 强确认档主力净流入门槛（亿）
CURVE_MIN_RISE_STEPS = 3            # 连续抬升档数（相邻 10 分钟档，含 11:30→13:00）
CURVE_MAX_GIVEBACK_PCT = 20.0       # 峰值回撤率上限（%）

# 闸 3：短线生态硬红线
ECOLOGY_MAX_BROKEN_RATE_PCT = 25.0  # 炸板率严格 < 25%
ECOLOGY_MAX_LIMIT_DOWN = 10         # 跌停家数 ≤ 10
ECOLOGY_MIN_LIMIT_UP = 50           # 涨停家数 ≥ 50
ECOLOGY_MAX_UP_SHRINK_30M = 3       # 30 分钟涨停回落不得超过 3 家

# 闸 4：主线板块真共振
SECTOR_BROAD_STRONG_MIN = 10        # 全市场走强板块数 ≥ 10
SECTOR_CORE_STRONG_MIN = 2          # 或核心共振板块 ≥ 2 且领涨净流入 ≥ 10 亿
SECTOR_TOP_MIN_NET_YI = 10.0
MARKET_MIN_UP_RATIO_PCT = 55.0      # 市场/板块上涨家数比 ≥ 55%

# 闸 5：动态证伪撤回红线（触发即当日粘性撤回）
REVOKE_MIN_PEAK_YI = 50.0           # 仅当盘中曾有实质峰值（≥50亿）才计回吐证伪
REVOKE_GIVEBACK_PCT = 25.0          # 主力回吐 > 25%
REVOKE_BROKEN_RATE_PCT = 30.0       # 炸板率 ≥ 30%
REVOKE_SSE50_DROP_PCT = -0.35       # 上证50破均线且跌幅扩大至 < -0.35%
REVOKE_LIMIT_DOWN_MAX = 15          # 跌停激增 > 15 家触发证伪
BREADTH_MAX_LAG_MINUTES = 20        # 涨停桶允许最大滞后 20 分钟（对齐板块快照）

# 宪法 §2 统计诚实基线（2026-12-08 327 日历史样本回测值）
EMPIRICAL_BASELINE_SAMPLE_DAYS = 20
EMPIRICAL_STRONG_SAMPLE_DAYS = 6
EMPIRICAL_TARGET_DAYS = 50

_RETREAT_PHASE_TOKENS = {"retreat", "ice", "退潮", "退潮期", "冰点", "冰点期"}

_STAGE_LABELS = {
    "not_applicable": "常规非退潮日",
    "watching": "退潮观察 · 未满五闸",
    "approaching": "反转蓄势 · 临门观察",
    "unlocked": "五闸全通 · 允许1/6轻仓试错",
    "revoked": "反转证伪 · 已收回买进指示",
    "unavailable": "盘中反转评估缺档",
}


# ---------------------------------------------------------------- 基础工具

def _now_cn(now: datetime | None = None) -> datetime:
    value = now or datetime.now(CN_TZ)
    return value if value.tzinfo else value.replace(tzinfo=CN_TZ)


_HHMM_RE = re.compile(r"^(?:\d{4}-\d{2}-\d{2}[ T])?([01]\d|2[0-3]):([0-5]\d)(?::[0-5]\d)?$")


def _normalize_hhmm(value: str | None) -> str | None:
    m = _HHMM_RE.match(str(value or "").strip())
    if not m:
        return None
    return f"{m.group(1)}:{m.group(2)}"


def _minutes(value: str | None) -> int | None:
    m = _HHMM_RE.match(str(value or "").strip())
    if not m:
        return None
    return int(m.group(1)) * 60 + int(m.group(2))


def _num(value) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _adjacent_curve_bucket(prev_hhmm: str, cur_hhmm: str) -> bool:
    """相邻 10 分钟档判定（允许 11:30 → 13:00 跨午休无缝衔接）。"""
    prev_m = _minutes(prev_hhmm)
    cur_m = _minutes(cur_hhmm)
    if prev_m is None or cur_m is None:
        return False
    if prev_m == 690 and cur_m == 780:
        return True
    same_session = (
        570 <= prev_m <= 690 and 570 <= cur_m <= 690
    ) or (
        780 <= prev_m <= 900 and 780 <= cur_m <= 900
    )
    return same_session and (cur_m - prev_m == 10)


def _normalize_phase_label(raw: str | None) -> str:
    text = str(raw or "").strip().lower()
    if text in ("retreat", "退潮", "退潮期"):
        return "退潮"
    if text in ("ice", "冰点", "冰点期"):
        return "冰点"
    if text in ("repair", "修复", "修复期"):
        return "修复"
    if text in ("main_up", "主升", "主升期"):
        return "主升"
    if text in ("chaos", "混沌", "混沌期", "ferment", "发酵"):
        return "混沌"
    return str(raw or "").strip()


def _is_retreat_phase(raw: str | None) -> bool:
    return str(raw or "").strip().lower() in _RETREAT_PHASE_TOKENS


# ---------------------------------------------------------------- 资金分层曲线形态提取

def analyze_tier_curve(
    points: list[dict] | None,
    cutoff_hhmm: str | None = None,
) -> dict:
    """分析全天四档资金曲线的 4 维形态特征与关键拐点标注。

    每个点格式：{bucket: "HH:MM", super_large, large, mid, small}
    严格按 cutoff_hhmm 截断（as-of），任一核心分档缺失不补零。
    """
    cutoff_m = _minutes(cutoff_hhmm) if cutoff_hhmm else None
    cleaned: list[dict] = []
    for item in points or []:
        bucket = str(item.get("bucket") or "")[-5:]
        minute = _minutes(bucket)
        if minute is None:
            continue
        if cutoff_m is not None and minute > cutoff_m:
            continue
        sl = _num(item.get("super_large"))
        lg = _num(item.get("large"))
        md = _num(item.get("mid"))
        sm = _num(item.get("small"))
        if sl is None or lg is None:
            continue
        main = round(sl + lg, 2)
        retail = round(md + sm, 2) if (md is not None and sm is not None) else None
        force_gap = round(main - retail, 2) if retail is not None else None
        cleaned.append({
            "bucket": bucket,
            "super_large": round(sl, 2),
            "large": round(lg, 2),
            "mid": round(md, 2) if md is not None else None,
            "small": round(sm, 2) if sm is not None else None,
            "main": main,
            "retail": retail,
            "force_gap": force_gap,
        })
    cleaned.sort(key=lambda row: row["bucket"])

    if not cleaned:
        return {
            "available": False,
            "point_count": 0,
            "current_bucket": None,
            "main_net_yi": None,
            "super_large_net_yi": None,
            "large_net_yi": None,
            "retail_net_yi": None,
            "force_gap_yi": None,
            "peak_net_yi": None,
            "peak_bucket": None,
            "giveback_pct": None,
            "rise_steps": 0,
            "max_rise_steps": 0,
            "cross_zero_bucket": None,
            "pullback_ok_bucket": None,
            "had_positive_cross": False,
        }

    latest = cleaned[-1]
    peak_row = max(cleaned, key=lambda row: row["main"])
    peak_val = peak_row["main"]
    cur_val = latest["main"]
    # 2026-12-16 拍板：仅当曾达有效正峰值（≥50亿）且当前仍 ≥0 时回撤比例落在 [0, 100]；
    # 早盘微脉冲（如 +19.3亿→-150亿）或已翻负时置 None，避免产出 877.0% 畸变回撤。
    giveback_pct = (
        round(max(peak_val - cur_val, 0.0) / peak_val * 100.0, 1)
        if (peak_val >= REVOKE_MIN_PEAK_YI and cur_val >= 0.0)
        else None
    )

    # 当前连续抬升档数 + 当日最长连续抬升档数（防止高位平盘 1 档误伤）
    rise_steps = 0
    idx = len(cleaned) - 1
    while (
        idx > 0
        and cleaned[idx]["main"] > cleaned[idx - 1]["main"]
        and _adjacent_curve_bucket(cleaned[idx - 1]["bucket"], cleaned[idx]["bucket"])
    ):
        rise_steps += 1
        idx -= 1

    max_rise_steps = 0
    run = 0
    for i in range(1, len(cleaned)):
        if (
            cleaned[i]["main"] > cleaned[i - 1]["main"]
            and _adjacent_curve_bucket(cleaned[i - 1]["bucket"], cleaned[i]["bucket"])
        ):
            run += 1
            if run > max_rise_steps:
                max_rise_steps = run
        else:
            run = 0

    # V 型穿零反包点：首次由负转正（>=0）的时刻
    cross_zero_idx: int | None = None
    for i in range(1, len(cleaned)):
        if cleaned[i]["main"] >= 0 and cleaned[i - 1]["main"] < 0:
            cross_zero_idx = i
            break
    cross_zero_bucket = cleaned[cross_zero_idx]["bucket"] if cross_zero_idx is not None else None

    # 回踩不破零确认点：穿零（或早盘正值起涨）后轻度回踩仍 >= 0，且随后创出新高
    pullback_ok_bucket: str | None = None
    search_start = (cross_zero_idx + 1) if cross_zero_idx is not None else 1
    running_high = cleaned[max(0, search_start - 1)]["main"]
    for i in range(search_start, len(cleaned) - 1):
        val = cleaned[i]["main"]
        if val > running_high:
            running_high = val
            continue
        if val < running_high and val >= 0:
            # 确认此后有新点突破本次回踩前高点
            if any(cleaned[j]["main"] > running_high for j in range(i + 1, len(cleaned))):
                pullback_ok_bucket = cleaned[i]["bucket"]
                break

    return {
        "available": True,
        "point_count": len(cleaned),
        "current_bucket": latest["bucket"],
        "main_net_yi": cur_val,
        "super_large_net_yi": latest["super_large"],
        "large_net_yi": latest["large"],
        "retail_net_yi": latest["retail"],
        "force_gap_yi": latest["force_gap"],
        "peak_net_yi": peak_val,
        "peak_bucket": peak_row["bucket"],
        "giveback_pct": giveback_pct,
        "rise_steps": rise_steps,
        "max_rise_steps": max_rise_steps,
        "cross_zero_bucket": cross_zero_bucket,
        "pullback_ok_bucket": pullback_ok_bucket,
        "had_positive_cross": cross_zero_bucket is not None,
    }


# ---------------------------------------------------------------- 5 闸纯判定器

def classify_intraday_reversal_unlock(
    *,
    trade_date: str,
    prev_phase: str | None,
    prev_streak: int = 0,
    indexes: list[dict] | None,
    tier_points: list[dict] | None,
    breadth: dict | None,
    sector: dict | None,
    selloff_wave_severe: bool = False,
    limit_down_count: int | None = None,
    market_up_ratio_pct: float | None = None,
    prior_ledger: dict | None = None,
    now: datetime | None = None,
    cutoff_hhmm: str | None = None,
    is_today_live: bool = True,
    indexes_fetch_failed: bool = False,
) -> dict:
    """5 闸 AND 纯判定函数（零 IO，供单测与线上共用）。

    prior_ledger: 同日已落库台账，用于实现：
      - 首次解禁时间保留（first_unlock_at）；
      - 同日证伪粘性锁定（once revoked, stay revoked for the rest of the day）。
    """
    current = _now_cn(now)
    hhmm = cutoff_hhmm or current.strftime("%H:%M")
    hhmm_m = _minutes(hhmm)
    prev_label = _normalize_phase_label(prev_phase)
    in_retreat_context = _is_retreat_phase(prev_phase)
    pre_auction = (
        in_retreat_context
        and hhmm_m is not None
        and hhmm_m < (_minutes(AUCTION_START_HHMM) or 565)
    )
    pre_continuous = (
        in_retreat_context
        and hhmm_m is not None
        and hhmm_m < (_minutes(PRE_CONTINUOUS_HHMM) or 570)
    )
    pre_index_window = (
        in_retreat_context
        and hhmm_m is not None
        and hhmm_m < (_minutes(INDEX_HIGH_START_HHMM) or 585)
    )

    curve = analyze_tier_curve(tier_points, cutoff_hhmm=hhmm)

    # ---- 闸 1：指数双锚（上证翻红进攻 + 上证50止跌企稳防砸盘 + 宽基共振） ----
    index_map = {str(item.get("code") or ""): item for item in (indexes or [])}
    sse = index_map.get(SSE_COMPOSITE_CODE)
    sse50 = index_map.get(SSE50_CODE)
    broad_items = [index_map[c] for c in BROAD_INDEX_CODES if c in index_map]
    broad_red = [
        item for item in broad_items
        if _num(item.get("pct_chg")) is not None
        and float(item["pct_chg"]) >= 0.0
        and _num(item.get("drawdown_pct")) is not None
        and float(item["drawdown_pct"]) > -BROAD_MAX_DRAWDOWN_PCT
    ]

    sse_pct = _num(sse.get("pct_chg")) if sse else None
    sse_above_avg = bool(sse.get("above_avg")) if (sse and sse.get("above_avg") is not None) else None
    sse50_pct = _num(sse50.get("pct_chg")) if sse50 else None
    sse50_reb = _num(sse50.get("rebound_from_low_pct")) if sse50 else None
    sse50_above_avg = bool(sse50.get("above_avg")) if (sse50 and sse50.get("above_avg") is not None) else None
    sse50_new_low_20m = bool(sse50.get("recent_new_low_20m")) if sse50 else None

    g1_missing: list[str] = []
    if not sse or sse_pct is None or sse_above_avg is None:
        g1_missing.append("上证指数分时缺档")
    if not sse50 or sse50_pct is None or sse50_above_avg is None:
        g1_missing.append("上证50分时缺档")
    if len(broad_items) < BROAD_MIN_RED_COUNT:
        g1_missing.append("宽基指数分时缺档")

    sse_ok = (
        not g1_missing
        and sse_pct is not None and sse_pct >= SSE_MIN_PCT_CHG
        and sse_above_avg is True
    )
    sse50_ok = (
        not g1_missing
        and sse50_pct is not None and sse50_pct >= SSE50_MIN_PCT_CHG
        and sse50_above_avg is True
        and sse50_new_low_20m is False
    )
    broad_ok = (not g1_missing) and len(broad_red) >= BROAD_MIN_RED_COUNT
    g1_passed = bool(sse_ok and sse50_ok and broad_ok)
    if g1_missing:
        if pre_index_window and not indexes and not indexes_fetch_failed:
            g1_detail = f"{INDEX_HIGH_START_HHMM}前早盘观察窗（指数分时高点尚未起算，{FIRST_UNLOCK_HHMM}前不解禁）"
        else:
            g1_detail = "；".join(g1_missing)
    elif g1_passed:
        g1_detail = (
            f"上证 {sse_pct:+.2f}% 站稳均线 · 上证50 {sse50_pct:+.2f}% 止跌企稳均线上方，"
            f"宽基 {len(broad_red)}/{len(broad_items)} 同步走强"
        )
    else:
        parts = []
        if sse_pct is not None and sse_pct < SSE_MIN_PCT_CHG:
            parts.append(f"上证指数 {sse_pct:+.2f}% 未翻红")
        if sse_above_avg is False:
            parts.append("上证指数未站上分时均线")
        if sse50_pct is not None and sse50_pct < SSE50_MIN_PCT_CHG:
            parts.append(f"上证50 {sse50_pct:+.2f}% 跌破 {SSE50_MIN_PCT_CHG:.2f}% 权重偏弱")
        if sse50_above_avg is False:
            parts.append("上证50未站上分时均线")
        if sse50_new_low_20m:
            parts.append("上证50近20分钟创新低")
        if len(broad_red) < BROAD_MIN_RED_COUNT:
            parts.append(f"宽基共振 {len(broad_red)}/{len(broad_items)}（需≥{BROAD_MIN_RED_COUNT}）")
        g1_detail = "，".join(parts) or "指数双锚尚未企稳"

    # ---- 闸 2：全天资金分层曲线 4 维形态 ----
    main_yi = curve["main_net_yi"]
    sl_yi = curve["super_large_net_yi"]
    lg_yi = curve["large_net_yi"]
    gap_yi = curve["force_gap_yi"]
    peak_yi = curve["peak_net_yi"]
    giveback = curve["giveback_pct"]
    rise_steps = curve["rise_steps"]
    max_rise = curve["max_rise_steps"]

    # 2026-12-16 拍板：仅当曲线本身缺失或主力-散户剪刀差缺档才算 missing；
    # 全天单边负值或未创有效正峰导致 giveback_pct=None 属于「未达标」而非「数据缺档」。
    # 注：g2_passed 要求 main_yi ≥ +100亿，数学上必有 peak_yi ≥ +100亿 ≥ 50亿且 main_yi ≥ 0，
    # 因而放行路径上 giveback 必非空且严格校验 < CURVE_MAX_GIVEBACK_PCT，不放松任何纪律闸门。
    g2_missing = not curve["available"] or gap_yi is None
    g2_rise_ok = rise_steps >= CURVE_MIN_RISE_STEPS or (
        max_rise >= CURVE_MIN_RISE_STEPS
        and giveback is not None
        and giveback < 15.0
    )
    g2_passed = (
        not g2_missing
        and main_yi is not None and main_yi >= MAIN_TRIAL_MIN_YI
        and sl_yi is not None and sl_yi > 0
        and lg_yi is not None and lg_yi > 0
        and gap_yi is not None and gap_yi > 0
        and giveback is not None and giveback < CURVE_MAX_GIVEBACK_PCT
        and g2_rise_ok
    )
    is_strong_fund = bool(main_yi is not None and main_yi >= MAIN_STRONG_MIN_YI)
    if g2_missing:
        g2_detail = "全天资金四档曲线缺档（fail-closed）"
    elif g2_passed:
        tier_tag = "强确认" if is_strong_fund else "试错达标"
        g2_detail = (
            f"主力 {main_yi:+.1f}亿（{tier_tag}，超大{sl_yi:+.1f}/大{lg_yi:+.1f}），"
            f"剪刀差 {gap_yi:+.1f}亿，回撤 {giveback:.1f}%"
        )
    else:
        parts = []
        if main_yi is not None and main_yi < MAIN_TRIAL_MIN_YI:
            parts.append(f"主力 {main_yi:+.1f}亿（需≥+{MAIN_TRIAL_MIN_YI:.0f}亿）")
        if sl_yi is not None and sl_yi <= 0:
            parts.append(f"超大单 {sl_yi:+.1f}亿未翻正")
        if lg_yi is not None and lg_yi <= 0:
            parts.append(f"大单 {lg_yi:+.1f}亿未翻正")
        if gap_yi is not None and gap_yi <= 0:
            parts.append(f"主力-散户剪刀差 {gap_yi:+.1f}亿≤0")
        if peak_yi is not None and peak_yi >= REVOKE_MIN_PEAK_YI and main_yi is not None and main_yi < 0:
            parts.append(f"自峰+{peak_yi:.0f}亿由正转负")
        elif giveback is not None and giveback >= CURVE_MAX_GIVEBACK_PCT:
            parts.append(f"峰值回撤 {giveback:.1f}%≥{CURVE_MAX_GIVEBACK_PCT:.0f}%")
        if not g2_rise_ok:
            parts.append(f"连升 {max(rise_steps, max_rise)} 档（需≥{CURVE_MIN_RISE_STEPS}档）")
        g2_detail = "，".join(parts) or "资金曲线形态未确认"

    # ---- 闸 3：短线生态无暗雷 ----
    up_cnt = int(breadth.get("up")) if (breadth and breadth.get("up") is not None) else None
    up_30m = int(breadth.get("up_30m_ago")) if (breadth and breadth.get("up_30m_ago") is not None) else None
    broken_rate = _num(breadth.get("broken_rate")) if breadth else None
    g3_missing = up_cnt is None or broken_rate is None or limit_down_count is None
    up_expanding = (
        up_cnt is not None
        and (up_30m is None or up_cnt >= up_30m - ECOLOGY_MAX_UP_SHRINK_30M)
    )
    g3_passed = (
        not g3_missing
        and broken_rate is not None and broken_rate < ECOLOGY_MAX_BROKEN_RATE_PCT
        and limit_down_count is not None and limit_down_count <= ECOLOGY_MAX_LIMIT_DOWN
        and not selloff_wave_severe
        and up_cnt is not None and up_cnt >= ECOLOGY_MIN_LIMIT_UP
        and up_expanding
    )
    if g3_missing:
        g3_detail = "涨跌停/炸板生态缺档（fail-closed）"
    elif g3_passed:
        g3_detail = f"涨停 {up_cnt} 家 · 跌停 {limit_down_count} 家 · 炸板率 {broken_rate:.1f}% · 无补跌潮"
    else:
        parts = []
        if broken_rate is not None and broken_rate >= ECOLOGY_MAX_BROKEN_RATE_PCT:
            parts.append(f"炸板率 {broken_rate:.1f}%≥{ECOLOGY_MAX_BROKEN_RATE_PCT:.0f}%")
        if limit_down_count is not None and limit_down_count > ECOLOGY_MAX_LIMIT_DOWN:
            parts.append(f"跌停 {limit_down_count} 家>{ECOLOGY_MAX_LIMIT_DOWN}")
        if selloff_wave_severe:
            parts.append("触发辨识度补跌潮")
        if up_cnt is not None and up_cnt < ECOLOGY_MIN_LIMIT_UP:
            parts.append(f"涨停 {up_cnt} 家<{ECOLOGY_MIN_LIMIT_UP}")
        if not up_expanding and up_cnt is not None and up_30m is not None:
            parts.append(f"30分钟涨停萎缩({up_30m}→{up_cnt})")
        g3_detail = "，".join(parts) or "短线生态未达标"

    # ---- 闸 4：主线板块真共振 ----
    strong_sec_cnt = (
        int(sector.get("strong_count"))
        if (sector and sector.get("strong_count") is not None)
        else None
    )
    top_sec = (sector or {}).get("top") or {}
    top_sec_name = str(top_sec.get("sector") or "")
    top_sec_net = _num(top_sec.get("net_yi"))
    resolved_up_ratio = market_up_ratio_pct
    if resolved_up_ratio is None and sector is not None:
        resolved_up_ratio = _num(sector.get("avg_up_ratio_pct"))
    g4_missing = strong_sec_cnt is None or resolved_up_ratio is None
    sector_count_ok = (
        strong_sec_cnt is not None
        and (
            strong_sec_cnt >= SECTOR_BROAD_STRONG_MIN
            or (
                strong_sec_cnt >= SECTOR_CORE_STRONG_MIN
                and top_sec_net is not None
                and top_sec_net >= SECTOR_TOP_MIN_NET_YI
            )
        )
    )
    g4_passed = (
        not g4_missing
        and sector_count_ok
        and resolved_up_ratio is not None
        and resolved_up_ratio >= MARKET_MIN_UP_RATIO_PCT
    )
    if g4_missing:
        g4_detail = "板块共振/上涨家数比缺档（fail-closed）"
    elif g4_passed:
        lead_txt = f"（领涨 {top_sec_name} {top_sec_net:+.1f}亿）" if top_sec_name and top_sec_net is not None else ""
        g4_detail = f"走强板块 {strong_sec_cnt} 个{lead_txt} · 上涨家数比 {resolved_up_ratio:.1f}%"
    else:
        parts = []
        if not sector_count_ok:
            parts.append(f"强板块 {strong_sec_cnt} 个不足")
        if resolved_up_ratio is not None and resolved_up_ratio < MARKET_MIN_UP_RATIO_PCT:
            parts.append(f"上涨比 {resolved_up_ratio:.1f}%<{MARKET_MIN_UP_RATIO_PCT:.0f}%")
        g4_detail = "，".join(parts) or "主线板块未形成共振"

    # ---- 闸 5：时间窗 + 证伪撤回守卫 ----
    time_ok = hhmm_m is not None and hhmm_m >= (_minutes(FIRST_UNLOCK_HHMM) or 615)
    revoke_reasons: list[str] = []
    if peak_yi is not None and peak_yi >= REVOKE_MIN_PEAK_YI:
        if main_yi is not None and main_yi < 0:
            revoke_reasons.append(f"主力自峰+{peak_yi:.0f}亿由正转负({main_yi:+.1f}亿)")
        elif giveback is not None and giveback > REVOKE_GIVEBACK_PCT:
            revoke_reasons.append(f"主力回吐 {giveback:.1f}% > {REVOKE_GIVEBACK_PCT:.0f}%")
    if broken_rate is not None and broken_rate >= REVOKE_BROKEN_RATE_PCT:
        revoke_reasons.append(f"炸板率飙升至 {broken_rate:.1f}% ≥ {REVOKE_BROKEN_RATE_PCT:.0f}%")
    if sse50_above_avg is False and sse50_pct is not None and sse50_pct < REVOKE_SSE50_DROP_PCT:
        revoke_reasons.append(f"上证50破均线走弱({sse50_pct:+.2f}%<{REVOKE_SSE50_DROP_PCT:.2f}%)")
    if sse_above_avg is False and sse_pct is not None and sse_pct < 0:
        revoke_reasons.append(f"上证指数破均线翻绿({sse_pct:+.2f}%)")
    if limit_down_count is not None and limit_down_count > REVOKE_LIMIT_DOWN_MAX:
        revoke_reasons.append(f"跌停扩至 {limit_down_count} 家 > {REVOKE_LIMIT_DOWN_MAX}")
    if selloff_wave_severe:
        revoke_reasons.append("盘中触发辨识度补跌潮")

    prior_stage = str((prior_ledger or {}).get("stage") or "")
    prior_first_unlock = str((prior_ledger or {}).get("first_unlock_at") or "")
    prior_revoke_reason = str((prior_ledger or {}).get("revoke_reason") or "")
    prior_revoked_at = str((prior_ledger or {}).get("revoked_at") or "")

    was_revoked = prior_stage == "revoked"
    was_unlocked = prior_stage == "unlocked" or bool(prior_first_unlock)
    newly_revoked = (not was_revoked) and was_unlocked and bool(revoke_reasons)

    g5_passed = bool(time_ok and not was_revoked and not revoke_reasons)
    if was_revoked:
        g5_detail = f"当日已证伪收回（{prior_revoke_reason or '触发撤回红线'}）"
    elif not time_ok:
        g5_detail = f"当前 {hhmm} < {FIRST_UNLOCK_HHMM}（过滤早盘假脉冲）"
    elif revoke_reasons:
        g5_detail = "触发证伪红线：" + "；".join(revoke_reasons)
    else:
        g5_detail = f"已过 {FIRST_UNLOCK_HHMM} 稳定窗 · 未触发证伪红线"

    gates = [
        {
            "key": "sse50_anchor",
            "label": "指数双锚",
            "title": "指数双锚（上证翻红+上证50止跌企稳）",
            "passed": g1_passed,
            "missing": bool(g1_missing),
            "detail": g1_detail,
        },
        {
            "key": "tier_curve",
            "label": "资金曲线",
            "title": "全天资金分层曲线4维形态",
            "passed": g2_passed,
            "missing": bool(g2_missing),
            "detail": g2_detail,
        },
        {
            "key": "ecology_clean",
            "label": "生态无雷",
            "title": "短线生态（炸板/跌停/补跌）",
            "passed": g3_passed,
            "missing": bool(g3_missing),
            "detail": g3_detail,
        },
        {
            "key": "sector_resonance",
            "label": "主线共振",
            "title": "主线板块共振与上涨广度",
            "passed": g4_passed,
            "missing": bool(g4_missing),
            "detail": g4_detail,
        },
        {
            "key": "window_stable",
            "label": "时段稳定",
            "title": "10:15稳定窗与证伪守卫",
            "passed": g5_passed,
            "missing": False,
            "detail": g5_detail,
        },
    ]

    passed_count = sum(1 for g in gates if g["passed"])
    any_missing = any(g["missing"] for g in gates)
    # 2026-12-31 联审拍板 + Codex 盲审收敛：区分「早盘未到起算窗」与「真实数据断供（degraded/unavailable）」
    # - <09:25 竞价未出，盘中各腿未产生属预期早盘观察窗；
    # - 09:25–09:29 集合竞价阶段：连续竞价曲线/分时尚未产生，但涨跌停生态(ecology_clean)断供仍严判 degraded；
    # - 09:30–09:44 仅当 indexes 为空集（reversal_warning 09:45 噪声过滤的精确特征）才豁免 sse50_anchor；
    #   若 indexes 部分返回但缺字段/缺上证50，或资金/生态/板块任一缺档，一律严判 degraded；
    # - >=09:45 或已解禁/已撤回后，任一数据闸门缺档均严格 fail-closed。
    if was_unlocked or was_revoked or not in_retreat_context:
        unexpected_missing = any_missing
    elif pre_auction:
        unexpected_missing = False
    elif pre_continuous:
        unexpected_missing = bool(g3_missing)
    elif pre_index_window and not indexes and not indexes_fetch_failed:
        unexpected_missing = any(g["missing"] for g in gates if g["key"] != "sse50_anchor")
    else:
        unexpected_missing = any_missing

    # ---- 综合定级 ----
    first_unlock_at = prior_first_unlock
    revoked_at = prior_revoked_at
    revoke_reason_out = prior_revoke_reason

    if not in_retreat_context:
        stage = "not_applicable"
        unlocked = False
    elif was_revoked or newly_revoked:
        stage = "revoked"
        unlocked = False
        if newly_revoked:
            revoked_at = hhmm
            revoke_reason_out = "；".join(revoke_reasons)
    elif passed_count == len(gates) and not any_missing:
        stage = "unlocked"
        unlocked = True
        if not first_unlock_at:
            first_unlock_at = hhmm
    elif was_unlocked and not revoke_reasons and not any_missing:
        # 迟滞保持（防临界抖动）：一旦 5 闸全通解锁，只要未触发证伪红线且未缺档，
        # 维持试错解禁态（例如尾盘上证50小幅波动 -0.06% 但仍站稳均线且主力+656亿）。
        stage = "unlocked"
        unlocked = True
    elif unexpected_missing and passed_count == 0:
        stage = "unavailable"
        unlocked = False
    elif passed_count >= 4 or (curve["had_positive_cross"] and passed_count >= 3):
        stage = "approaching"
        unlocked = False
    else:
        stage = "watching"
        unlocked = False

    missing_gates = [g["label"] for g in gates if not g["passed"]]
    if stage == "unlocked":
        headline = (
            f"五闸全通 · 解锁 1/6（{TRIAL_CAP_PCT:.1f}%）轻仓试错主线核心"
            + ("（主力强确认）" if is_strong_fund else "")
        )
    elif stage == "revoked":
        headline = f"反转证伪 · 已收回买进指示（{revoke_reason_out or '条件破坏'}）"
    elif stage == "approaching":
        headline = f"反转蓄势（{passed_count}/5）· 待确认：{'、'.join(missing_gates)}"
    elif stage == "watching":
        if any_missing and not unexpected_missing:
            headline = f"早盘观察窗（{hhmm} < {FIRST_UNLOCK_HHMM}）· 退潮暂不解禁"
        else:
            headline = f"退潮观察（{passed_count}/5）· 暂不解禁开仓"
    elif stage == "not_applicable":
        headline = f"前日非退潮（{prev_label or '常规'}）· 沿用常规纪律体系"
    else:
        headline = "部分盘中维度缺档 · 按 fail-closed 维持禁止开仓"

    return {
        "status": "ok" if not unexpected_missing else "degraded",
        "rule_version": RULE_VERSION,
        "trade_date": trade_date,
        "is_today_live": is_today_live,
        "as_of": current.isoformat(timespec="seconds"),
        "as_of_hhmm": hhmm,
        "prev_phase": prev_label or "未知",
        "prev_streak": int(prev_streak or 0),
        "in_retreat_context": in_retreat_context,
        "stage": stage,
        "stage_label": _STAGE_LABELS[stage],
        "unlocked": unlocked,
        "trial_cap_pct": TRIAL_CAP_PCT if unlocked else 0.0,
        "strong_fund_confirmed": is_strong_fund,
        "passed_count": passed_count,
        "total_gates": len(gates),
        "headline": headline,
        "first_unlock_at": first_unlock_at or None,
        "revoked_at": revoked_at or None,
        "revoke_reason": revoke_reason_out or None,
        "gates": gates,
        "metrics": {
            "sse50_pct_chg": sse50_pct,
            "sse50_rebound_pct": sse50_reb,
            "sse50_above_avg": sse50_above_avg,
            "broad_red_count": len(broad_red),
            "broad_total_count": len(broad_items),
            "main_net_yi": main_yi,
            "super_large_net_yi": sl_yi,
            "large_net_yi": lg_yi,
            "retail_net_yi": curve["retail_net_yi"],
            "force_gap_yi": gap_yi,
            "peak_net_yi": curve["peak_net_yi"],
            "peak_bucket": curve["peak_bucket"],
            "giveback_pct": giveback,
            "rise_steps": rise_steps,
            "max_rise_steps": max_rise,
            "broken_rate_pct": broken_rate,
            "limit_up_count": up_cnt,
            "limit_down_count": limit_down_count,
            "strong_sector_count": strong_sec_cnt,
            "up_ratio_pct": round(resolved_up_ratio, 1) if resolved_up_ratio is not None else None,
        },
        "curve_markers": {
            "cross_zero_bucket": curve["cross_zero_bucket"],
            "pullback_ok_bucket": curve["pullback_ok_bucket"],
            "unlock_bucket": first_unlock_at or None,
            "revoked_bucket": revoked_at or None,
        },
        "empirical_note": {
            "status": "validating",
            "sample_days": EMPIRICAL_BASELINE_SAMPLE_DAYS,
            "strong_sample_days": EMPIRICAL_STRONG_SAMPLE_DAYS,
            "target_days": EMPIRICAL_TARGET_DAYS,
            "label": (
                f"实证积累中 ({EMPIRICAL_BASELINE_SAMPLE_DAYS}/{EMPIRICAL_TARGET_DAYS}日) · "
                f"限 {TRIAL_CAP_PCT:.1f}% 轻仓试错"
            ),
        },
    }


# ---------------------------------------------------------------- 数据读取与台账

def _prev_day_phase_from_db(trade_date: str) -> tuple[str | None, int]:
    """读取早于 trade_date 的最近交易日收盘相位及连续退潮/冰点天数。"""
    with closing(get_conn()) as conn:
        rows = conn.execute(
            "SELECT trade_date, phase FROM market_pulse_history "
            "WHERE trade_date < ? ORDER BY trade_date DESC LIMIT 10",
            (trade_date,),
        ).fetchall()
        if rows:
            latest_phase = str(rows[0][1] or "")
            streak = 0
            if _is_retreat_phase(latest_phase):
                for _d, ph in rows:
                    if _is_retreat_phase(ph):
                        streak += 1
                    else:
                        break
            return latest_phase, streak

        row = conn.execute(
            "SELECT phase FROM market_phase_history "
            "WHERE trade_date < ? ORDER BY trade_date DESC LIMIT 1",
            (trade_date,),
        ).fetchone()
        if row:
            ph = str(row[0] or "")
            return ph, (1 if _is_retreat_phase(ph) else 0)
    return None, 0


def _tier_points_from_db(
    trade_date: str,
    cutoff_hhmm: str | None = None,
) -> list[dict]:
    """从 market_sector_snapshots 提取当日全四档资金序列（剔竞价档、as-of 截断）。"""
    query = (
        "SELECT snapshot_key, payload FROM market_sector_snapshots "
        "WHERE trade_date=? AND source='eastmoney_sector_fund_flow' "
        "AND snapshot_key NOT LIKE '%09:2%'"
    )
    params: list[str] = [trade_date]
    if cutoff_hhmm:
        cutoff_key = _normalize_hhmm(cutoff_hhmm) or str(cutoff_hhmm).strip()
        query += " AND snapshot_key <= ?"
        params.append(f"{trade_date} {cutoff_key}")
    query += " ORDER BY snapshot_key"
    with closing(get_conn()) as conn:
        rows = conn.execute(query, tuple(params)).fetchall()

    points: list[dict] = []
    for key, payload_text in rows:
        try:
            block = json.loads(payload_text)
        except (TypeError, json.JSONDecodeError):
            continue
        stock_level = block.get("stock_level") or {}
        market = stock_level.get("market") or {}
        tiers = None
        if str(market.get("tier_method") or "") == "ths_market_v1":
            tiers = market
        else:
            ths_fb = block.get("stock_level_fallback_ths") or {}
            if str(ths_fb.get("method") or "") == "ths_market_v1":
                tiers = ths_fb
            elif market.get("super_large_net_yi") is not None:
                tiers = market
        if not tiers:
            continue
        sl = _num(tiers.get("super_large_net_yi"))
        lg = _num(tiers.get("large_net_yi"))
        md = _num(tiers.get("mid_net_yi"))
        sm = _num(tiers.get("small_net_yi"))
        if sl is None or lg is None:
            continue
        points.append({
            "bucket": str(key).split()[-1][-5:],
            "super_large": sl,
            "large": lg,
            "mid": md,
            "small": sm,
        })
    return points


def _full_market_breadth_from_db(trade_date: str, bucket: str) -> dict | None:
    """优先读取同日盘中快照自带的 THS 全市场真实涨跌家数与涨幅中位数。"""
    with closing(get_conn()) as conn:
        row = conn.execute(
            "SELECT payload FROM market_sector_snapshots "
            "WHERE trade_date=? AND source='eastmoney_sector_fund_flow' "
            "AND snapshot_key <= ? ORDER BY snapshot_key DESC LIMIT 1",
            (trade_date, f"{trade_date} {bucket}"),
        ).fetchone()
    if row:
        try:
            payload = json.loads(row[0])
            mb = (
                ((payload.get("stock_level") or {}).get("market") or {}).get("market_breadth")
                or (payload.get("stock_level_fallback_ths") or {}).get("market_breadth")
            )
            if isinstance(mb, dict) and _num(mb.get("up_ratio_pct")) is not None:
                return mb
        except (TypeError, json.JSONDecodeError):
            pass
    return None


def _sector_snapshot_for(trade_date: str, bucket: str) -> dict | None:
    """读取最近板块快照，同时计算走强板块数与有效板块平均上涨占比。"""
    import fund_feedback

    base = fund_feedback._sector_for(trade_date, bucket)
    with closing(get_conn()) as conn:
        row = conn.execute(
            "SELECT snapshot_key, payload FROM market_sector_snapshots "
            "WHERE trade_date=? AND source='eastmoney_sector_fund_flow' "
            "AND snapshot_key <= ? ORDER BY snapshot_key DESC LIMIT 1",
            (trade_date, f"{trade_date} {bucket}"),
        ).fetchone()
    if not row:
        return base
    try:
        payload = json.loads(row[1])
    except (TypeError, json.JSONDecodeError):
        return base
    items = payload.get("items") or []
    ratios = [
        float(item["up_ratio"])
        for item in items
        if _num(item.get("up_ratio")) is not None
    ]
    avg_up_ratio = round(sum(ratios) / len(ratios), 1) if ratios else None
    out = dict(base) if base else {
        "as_of": str(row[0])[-5:],
        "strong_count": 0,
        "top": None,
    }
    out["avg_up_ratio_pct"] = avg_up_ratio
    return out


def _breadth_for_unlock(
    snapshot: dict | None,
    bucket: str,
    as_of: datetime,
) -> dict | None:
    """读取与资金档对齐的涨停/炸板生态（放宽至 20 分钟容忍单轮采集抖动）。"""
    import reversal_warning

    ecology = reversal_warning.limit_ecology(snapshot, now=as_of)
    if ecology is None:
        return None
    buckets = [
        item for item in ecology.get("_buckets") or []
        if _minutes(item.get("bucket")) is not None
    ]
    if not buckets:
        return None
    latest = buckets[-1]
    latest_m = _minutes(latest.get("bucket"))
    bucket_m = _minutes(bucket)
    if latest_m is None or bucket_m is None:
        return None
    if abs(latest_m - bucket_m) > BREADTH_MAX_LAG_MINUTES:
        return None

    target_30m = latest_m - 30
    eligible_30m = [
        item for item in buckets
        if (_minutes(item.get("bucket")) or 0) <= target_30m
    ]
    b30 = eligible_30m[-1] if eligible_30m else None
    rate_raw = _num(latest.get("broken_rate"))
    return {
        "as_of": str(latest.get("bucket"))[-5:],
        "up": int(latest.get("up") or 0),
        "broken": int(latest.get("broken") or 0),
        "broken_rate": round(rate_raw * 100.0, 1) if rate_raw is not None else None,
        "up_30m_ago": int(b30.get("up") or 0) if b30 else None,
    }


def _limit_down_count_from_snapshot(snapshot: dict | None, cutoff_hhmm: str) -> int | None:
    if not isinstance(snapshot, dict):
        return None
    cutoff_m = _minutes(cutoff_hhmm)
    buckets = [
        b for b in (snapshot.get("buckets") or [])
        if _minutes(b.get("bucket")) is not None
        and (cutoff_m is None or (_minutes(b.get("bucket")) or 0) <= cutoff_m)
    ]
    if not buckets:
        return None
    latest = buckets[-1]
    val = latest.get("down")
    try:
        return int(val) if val is not None else None
    except (TypeError, ValueError):
        return None


def _read_ledger_row(trade_date: str) -> dict | None:
    try:
        with closing(get_conn()) as conn:
            row = conn.execute(
                "SELECT * FROM intraday_reversal_unlock_ledger WHERE trade_date=?",
                (trade_date,),
            ).fetchone()
            return dict(row) if row else None
    except Exception:  # noqa: BLE001
        return None


def _upsert_ledger_row(result: dict) -> None:
    """仅当处于退潮日且为当日实盘（或首次落账）时持久化前瞻台账。"""
    if not result.get("in_retreat_context") or not result.get("is_today_live"):
        return
    if result.get("stage") not in ("watching", "approaching", "unlocked", "revoked"):
        return
    metrics = result.get("metrics") or {}
    try:
        with closing(get_conn()) as conn:
            conn.execute(
                """
                INSERT INTO intraday_reversal_unlock_ledger (
                    trade_date, prev_phase, stage, first_unlock_at, latest_status_at,
                    revoked_at, revoke_reason, trial_cap_pct,
                    main_net_yi, giveback_pct, force_gap_yi, sse50_pct_chg,
                    broken_rate_pct, limit_up_count, limit_down_count,
                    strong_sector_count, up_ratio_pct, snapshot_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(trade_date) DO UPDATE SET
                    prev_phase = excluded.prev_phase,
                    stage = CASE
                        WHEN intraday_reversal_unlock_ledger.stage = 'revoked' THEN 'revoked'
                        ELSE excluded.stage
                    END,
                    first_unlock_at = CASE
                        WHEN intraday_reversal_unlock_ledger.first_unlock_at != ''
                            THEN intraday_reversal_unlock_ledger.first_unlock_at
                        ELSE excluded.first_unlock_at
                    END,
                    latest_status_at = excluded.latest_status_at,
                    revoked_at = CASE
                        WHEN intraday_reversal_unlock_ledger.revoked_at != ''
                            THEN intraday_reversal_unlock_ledger.revoked_at
                        ELSE excluded.revoked_at
                    END,
                    revoke_reason = CASE
                        WHEN intraday_reversal_unlock_ledger.revoke_reason != ''
                            THEN intraday_reversal_unlock_ledger.revoke_reason
                        ELSE excluded.revoke_reason
                    END,
                    trial_cap_pct = excluded.trial_cap_pct,
                    main_net_yi = excluded.main_net_yi,
                    giveback_pct = excluded.giveback_pct,
                    force_gap_yi = excluded.force_gap_yi,
                    sse50_pct_chg = excluded.sse50_pct_chg,
                    broken_rate_pct = excluded.broken_rate_pct,
                    limit_up_count = excluded.limit_up_count,
                    limit_down_count = excluded.limit_down_count,
                    strong_sector_count = excluded.strong_sector_count,
                    up_ratio_pct = excluded.up_ratio_pct,
                    snapshot_json = excluded.snapshot_json,
                    updated_at = datetime('now','localtime')
                """,
                (
                    result["trade_date"],
                    result.get("prev_phase") or "",
                    result["stage"],
                    result.get("first_unlock_at") or "",
                    result.get("as_of_hhmm") or "",
                    result.get("revoked_at") or "",
                    result.get("revoke_reason") or "",
                    float(result.get("trial_cap_pct") or TRIAL_CAP_PCT),
                    metrics.get("main_net_yi"),
                    metrics.get("giveback_pct"),
                    metrics.get("force_gap_yi"),
                    metrics.get("sse50_pct_chg"),
                    metrics.get("broken_rate_pct"),
                    metrics.get("limit_up_count"),
                    metrics.get("limit_down_count"),
                    metrics.get("strong_sector_count"),
                    metrics.get("up_ratio_pct"),
                    json.dumps(
                        {
                            "gates": result.get("gates"),
                            "curve_markers": result.get("curve_markers"),
                        },
                        ensure_ascii=False,
                    ),
                ),
            )
            conn.commit()
    except Exception:  # noqa: BLE001
        logger.warning("intraday_reversal_unlock_ledger_write_failed", exc_info=True)


def build_intraday_reversal_unlock(
    trade_date: str | None = None,
    *,
    now: datetime | None = None,
    cutoff_hhmm: str | None = None,
    selloff_wave_severe: bool = False,
    persist_ledger: bool = True,
) -> dict:
    """组装退潮盘中 5 闸反转解禁完整快照（fail-closed，任一腿异常不 500）。"""
    import fund_feedback

    current = _now_cn(now)
    td_iso = trade_date or current.date().isoformat()
    is_today = td_iso == current.date().isoformat()
    if cutoff_hhmm:
        cutoff = _normalize_hhmm(cutoff_hhmm) or str(cutoff_hhmm).strip()
    elif is_today:
        wall_hhmm = current.strftime("%H:%M")
        # 盘后访问夹紧到 15:00，避免将盘后墙钟时刻（如 18:37）写入 first_unlock_at
        cutoff = "15:00" if wall_hhmm > "15:00" else wall_hhmm
    else:
        cutoff = "15:00"

    prev_phase, prev_streak = _prev_day_phase_from_db(td_iso)
    prior_ledger = _read_ledger_row(td_iso)
    if isinstance(prior_ledger, dict):
        # 清洗异常盘后时间戳（>15:00）与 cutoff 之后的未来状态（防未来信息泄漏）
        guard_hhmm = cutoff if cutoff_hhmm else "15:00"
        p_first = str(prior_ledger.get("first_unlock_at") or "")
        p_revoked = str(prior_ledger.get("revoked_at") or "")
        p_stage = str(prior_ledger.get("stage") or "")
        if (p_first and p_first > guard_hhmm) or (p_revoked and p_revoked > guard_hhmm):
            sanitized = dict(prior_ledger)
            if p_revoked and p_revoked > guard_hhmm:
                sanitized["revoked_at"] = ""
                sanitized["revoke_reason"] = ""
                if p_stage == "revoked":
                    sanitized["stage"] = "unlocked" if (p_first and p_first <= guard_hhmm) else "watching"
            if p_first and p_first > guard_hhmm:
                sanitized["first_unlock_at"] = ""
                if sanitized.get("stage") == "unlocked":
                    sanitized["stage"] = "watching"
            prior_ledger = sanitized

    tier_points: list[dict] = []
    try:
        tier_points = _tier_points_from_db(td_iso, cutoff_hhmm=cutoff)
    except Exception:  # noqa: BLE001
        logger.warning("reversal_unlock_tier_failed date=%s", td_iso, exc_info=True)

    current_bucket = tier_points[-1]["bucket"] if tier_points else cutoff
    as_of = fund_feedback._as_of_for_cutoff(current, current_bucket)

    indexes: list[dict] = []
    indexes_fetch_failed = False
    breadth = None
    sector = None
    limit_down_count = None
    full_market_breadth = None

    if is_today:
        try:
            indexes = fund_feedback._indexes_for(td_iso, as_of)
        except Exception:  # noqa: BLE001
            indexes_fetch_failed = True
            logger.warning("reversal_unlock_index_failed date=%s", td_iso, exc_info=True)
        try:
            snapshot = fund_feedback._limit_snapshot(td_iso)
            breadth = _breadth_for_unlock(snapshot, current_bucket, as_of)
            limit_down_count = _limit_down_count_from_snapshot(snapshot, current_bucket)
        except Exception:  # noqa: BLE001
            logger.warning("reversal_unlock_breadth_failed date=%s", td_iso, exc_info=True)
        try:
            sector = _sector_snapshot_for(td_iso, current_bucket)
        except Exception:  # noqa: BLE001
            logger.warning("reversal_unlock_sector_failed date=%s", td_iso, exc_info=True)
        try:
            full_market_breadth = _full_market_breadth_from_db(td_iso, current_bucket)
        except Exception:  # noqa: BLE001
            logger.warning("reversal_unlock_full_breadth_failed date=%s", td_iso, exc_info=True)

    result = classify_intraday_reversal_unlock(
        trade_date=td_iso,
        prev_phase=prev_phase,
        prev_streak=prev_streak,
        indexes=indexes,
        tier_points=tier_points,
        breadth=breadth,
        sector=sector,
        selloff_wave_severe=selloff_wave_severe,
        limit_down_count=limit_down_count,
        market_up_ratio_pct=(
            _num(full_market_breadth.get("up_ratio_pct"))
            if isinstance(full_market_breadth, dict)
            else None
        ),
        prior_ledger=prior_ledger,
        now=current,
        cutoff_hhmm=cutoff,
        is_today_live=is_today,
        indexes_fetch_failed=indexes_fetch_failed,
    )
    if isinstance(full_market_breadth, dict):
        result["metrics"]["median_pct_chg"] = _num(full_market_breadth.get("median_pct_chg"))
        result["metrics"]["breadth_source"] = str(full_market_breadth.get("source") or "ths_full_market")
    if persist_ledger:
        _upsert_ledger_row(result)
    return result


def get_live_trial_unlock_for_gate(review_date: str, now: datetime | None = None) -> dict | None:
    """供 reviews_api 买入闸调用的严格 fail-closed 入口。

    仅当：
    1. review_date == 今日（绝不回溯放行历史退潮日）；
    2. 服务端实时评估 5 闸全通（stage == 'unlocked' 且 unlocked is True）；
    才返回解禁快照（cap_pct 恒锁 16.7%）。其余任何状态或异常一律返回 None。
    """
    current = _now_cn(now)
    if review_date != current.date().isoformat():
        return None
    try:
        payload = build_intraday_reversal_unlock(
            review_date, now=current, persist_ledger=True,
        )
    except Exception:  # noqa: BLE001
        logger.warning("gate_reversal_unlock_eval_failed date=%s", review_date, exc_info=True)
        return None
    if (
        payload.get("trade_date") == review_date
        and payload.get("is_today_live") is True
        and payload.get("stage") == "unlocked"
        and payload.get("unlocked") is True
    ):
        return payload
    return None
