"""贴线·核心低吸选股器（#31，2026-12-10 拍板预注册）。

定位：通用、随主线自动轮动的低乖离核心低吸器——在当日涨停聚集的概念最强线
（机器人概念/量子科技等）内，挑「20 日未透支、当日主动收阳且紧贴 5 日线、
容量充足」的未涨停核心硬件/趋势中军标的。5 日线即极窄防守位：贴线买入，
收盘跌回 5 日线下方即破位（止损空间 = 买入时的距 MA5 乖离）。

聚集线发现与 #17 头牌·板块最强同口径（复用其 F10 预聚集，成分真实聚集 ≥3 家，
取聚集最强前 4 条线）；本器不读判词、随市场涨停聚集自动轮动。2026-12-10 实跑
拍板两处增强：①财报/年度属性伪概念伞（如「2026中报预增」，_REPORT_UMBRELLA_RE）
不占板块槽位；②东财 push2 熔断致成分空时，走同花顺 ths_concept →
block_constituents 成分兜底（东财优先，THS 异常静默跳过不崩溃）。

规则（阈值全部模块级常量，2026-12-10 拍板；改值须同步改边界测试与 spec 预注册）：
- 票池：聚集线 BK 成分 ∩ 当日全市场前复权日线（21 个交易日窗口，末日=当日）；
- 未涨停且非贴涨停：今日涨幅 < 板别涨停阈值 - 0.5，且收盘价 < 交易所涨停价；
- 主动收阳站稳 MA5：今日涨幅 ≥ +0.8% 且 close ≥ open 且 close ≥ MA5；
- 紧贴 5 日线低乖离：0% ≤ (close / MA5 - 1) ≤ +5.5%；
- 短期/中期未透支：5 日涨幅 ≤ +12% 且 20 日涨幅 ≤ +15%；
- 容量与量能：当日成交额 ≥ 5 亿、流通市值 ≥ 40 亿、当日成交额 ≥ 5 日均额 × 0.85；
- 换手率估算下限：当日成交额 / 流通市值 ≥ 2.0%（剔除 3202 亿流值成交 15 亿换手
  仅 0.47% 的高市值低换手大象股，2026-12-10 实跑拍板）；
- 排序：板块按 (-涨停聚集数, 板块名)；板块内按 (-成交额, 距MA5, 代码)；
  每板最多 3 只、全天最多 8 只。同票跨板去重归聚集最强线；去重后板块内按同一
  排序递补（板块内排序始终按完整成分计算，去重只在出票层，无额外资格窗口）。

门控与合规（AGENTS.md 宪法 §2）：
- 统一情绪门控 screener_base.sentiment_gate_retryable（涨停 ≥40 家或最高板 ≥4）：
  数据缺失由底座抛错走链式重试；门不通过零出票 + skipped_reason 留痕；
- P0 脉搏前置闸：底座退潮判定在当日脉搏行未落库时保守返回「非退潮」
  （fail-open）——本器扫描前用 get_pulse_for_date(exact=True) 核验，当日未落库
  即抛 ScanDataUnavailable，绝不盲出 live 票；
- 退潮分轨（宪法 §2.3）：不入退潮 live 白名单，模块内不手动增删 shadow 前缀，
  全部经 replace_today_picks 单源自动处理（非退潮期出 live，退潮期照常出票并
  由底座自动转 shadow 轨攒证据）。

数据完整性（fail-closed：缺数抛 ScanDataUnavailable，不落库不记账，链式重试）：
- 前复权全市场面板 bulk_daily_panel；窗口内缺任一日的停牌/次新票直接弃计，
  不前向填充；复权因子/市值/名称缺失由底座抛错；
- 双向断供守卫：①反向——涨停集当日概念缓存命中率 <60% 抛错（F10/emweb 断供
  会把聚集线静默清空成零票）；②正向——F10 预聚集证有 ≥3 家线索而板块产出为空
  抛错（东财 push2 概念映射/成分断供）；
- 涨停价校验：stk_limit 为主，缺某票时回退 is_close_limit 涨幅阈值，绝不静默
  放行涨停票。

本地持久化抗断供（2026-12-10 L2 审查加固，消除「东财 push2 + 同花顺游客号双挂」
「东财 F10(emweb) 临时封锁」两处单点停摆；兜底只补数据缺口，不改任何选股规则）：
- P0-1 同花顺概念成分本地存档 ths_concept_constituents_cache（独立轻量表，不污染东财
  board_constituents_archive 日档）：实时 block_constituents 成功且成分 ≥BOARD_MIN_LIMITS 只
  即 INSERT OR REPLACE；东财与同花顺实时均空时读 trade_date ≤ 当日且距今
  ≤THS_CACHE_MAX_DAYS(30) 天的存档兜底，绝不穿越未来；读写皆极短事务
  （with closing(get_conn())），绝不持锁做网络 IO，SQLite 异常只 warning 不崩溃；
- P0-2 F10 概念 7 日补位：当日命中率 <MIN_CONCEPT_HIT_RATIO 时，未命中的涨停票读
  concept_overlay 本地缓存中严格早于当日且距今 ≤STALE_CONCEPT_MAX_DAYS(7) 天的非空
  概念列表补进预聚集（仍剔 is_umbrella_concept），有效覆盖率 =(当日命中+补位)/总数，
  仍不足才 fail-closed；funnel.stale_concept_hits 显性披露补位数，concept_hit_ratio
  始终只报当日新鲜命中率（补位绝不冒充当日缓存）。

note 禁区：严禁出现「红线」「支撑」字样（前者触发 screener_intelligence 证据
降档，后者会被 pick_thesis 当阈值解析），防守位文案统一用「防守」。

评估：T+1 开盘买入持有 2 日（T+2 家族统一口径），沪深300 超额，自动结算。
预注册判据（n≥50 交易日）：核心常量见本模块顶部定义。
"""
from __future__ import annotations

import json
import logging
import math
import re
from collections import Counter
from collections.abc import Iterable, Mapping
from contextlib import closing
from datetime import date, datetime

import pandas as pd

import tushare_client as tc
from db import get_conn
from screener_base import (
    ScanDataUnavailable,
    bulk_daily_panel,
    bulk_mv_and_names,
    compact_to_iso,
    count_picks,
    ensure_screener,
    evaluate_in_progress,
    is_close_limit,
    is_screener_retired,
    is_stock_excluded,
    limit_pct,
    replace_today_picks,
    sentiment_gate_retryable,
)

logger = logging.getLogger(__name__)

SCREENER_NAME = "贴线·核心低吸"
SORT_ORDER = 31
HOLD_DAYS = 2              # T+1 开盘买入持有 2 日（T+2 家族统一口径）
TARGET_PCT = 10.0
BENCHMARK = "000300.SH"

# ---- 阈值（2026-12-10 拍板；改值须同步改边界测试与 spec 预注册，禁止口头放宽）----
MA_WINDOW = 5                      # 5 日线：均价与均额同窗
RET_5_WINDOW = 5                   # 5 日涨幅窗口（含当日，= T-5 收盘到当日）
RET_20_WINDOW = 20                 # 20 日涨幅窗口（含当日，= T-20 收盘到当日）
LOOKBACK_DAYS = RET_20_WINDOW + 1  # 含当日在内 21 个交易日：末根=当日，首根=T-20
BOARD_MIN_LIMITS = 3               # 概念线当日涨停聚集 ≥3 家（与 #17 同口径）
MAX_BOARDS = 4                     # 取聚集最强的前 4 条线（与 #17 同口径）
PICKS_PER_BOARD = 3                # 每板最多 3 只
MAX_DAILY_PICKS = 8                # 全天上限 8 只
MIN_CONCEPT_HIT_RATIO = 0.60       # P0 反向断供守卫：涨停集当日概念缓存命中率下限
# 2026-12-10 L2 审查加固：概念成分低频变动，30 天内本地持久化缓存兜底防同花顺游客号临时失效
# （独立轻量表 ths_concept_constituents_cache，不污染东财 board_constituents_archive 日档）
THS_CACHE_MAX_DAYS = 30
# 2026-12-10 L2 审查加固：F10(emweb) 同族临时封锁时，严格早于当日且距今 ≤7 天的本地概念缓存
# 可补位命中率；有效覆盖率 = (当日命中 + 补位) / 总数，仍不足才 fail-closed
STALE_CONCEPT_MAX_DAYS = 7
MIN_PCT_TODAY = 0.8                # 当日主动上涨 ≥ +0.8%
MAX_DIST_MA5_PCT = 5.5             # 距 MA5 乖离上限 +5.5%（下限 0 = 站稳 MA5）
MAX_RET_5D = 12.0                  # 5 日涨幅上限
MAX_RET_20D = 15.0                 # 20 日涨幅上限
MIN_AMOUNT_YI = 5.0                # 当日成交额下限（亿元）
MIN_CIRC_MV_YI = 40.0              # 流通市值下限（亿元）
MIN_VOL_RATIO = 0.85               # 当日成交额 / 5 日均额 下限
# 2026-12-10 实跑拍板：换手率估算 amount_yi / circ_mv_yi * 100 >= 2.0%，剔除高市值低换手大象股
# （海康威视 3202 亿流通市值成交 15.2 亿、换手率仅 0.47%，靠纯成交额挤掉活跃核心硬件中军）
MIN_TURNOVER_PCT = 2.0             # 换手率估算下限（%）
LIMIT_BUFFER_PCT = 0.5             # 贴涨停缓冲：今日涨幅 < 板别涨停阈值 - 0.5
MIN_FLOW_ROWS = 4000               # 主力遥测：全市场资金流行数门槛（best-effort，不参与硬过滤）
EPS = 1e-9                         # 边界比较浮点容差（5.5%/0.8%/5亿 等端点含入）
FORBIDDEN_NOTE_WORDS = ("红线", "支撑")  # note 禁区字样（证据降档 / 阈值误解析）
# 2026-12-10 实跑拍板：年度/财报属性伪概念伞（如「2026中报预增」）——is_umbrella_concept 精确表
# 未收录，却会挤占前 4 板块槽位；概念线发现前先按此正则剔除
_REPORT_UMBRELLA_RE = re.compile(r"^\d{4}(?:一季|中报|三季|年报|业绩)")
# 同花顺证券标识（USHA600519 / USZA000001）：US + 2 位市场 + 6 位代码，捕获组即 6 位 A 股代码
_THS_CODE_RE = re.compile(r"^US[A-Z]{2}(\d{6})$")
# P0-1 独立轻量存档表（2026-12-10 L2 审查加固）：concept 为主键，每条概念只留最近一份快照
_THS_CACHE_DDL = """CREATE TABLE IF NOT EXISTS ths_concept_constituents_cache (
    concept    TEXT PRIMARY KEY,
    urfi_code  TEXT DEFAULT '',
    trade_date TEXT NOT NULL,
    codes_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
)"""


# ---------------- 纯规则（单测入口） ----------------

def is_limit_up(symbol: str, close_t: float, close_t1: float, up_limit: float | None) -> bool:
    """涨停判定：优先交易所涨停价（stk_limit.up_limit，原始价），缺档回退涨幅阈值。

    面板末日的复权比例恒为 1（最新因子=当日因子），close_t 即原始收盘价，
    可直接与涨停价比对；回退口径 is_close_limit 用前复权相邻收盘比，等于
    交易所涨跌幅（除权日亦然）。
    """
    if up_limit is not None and math.isfinite(float(up_limit)) and float(up_limit) > 0:
        return float(close_t) >= float(up_limit) - 1e-6
    return is_close_limit(symbol, float(close_t), float(close_t1))


def build_limit_set(
    today_rows: Iterable[Mapping],
    up_limits: Mapping[str, float],
    names: Mapping[str, str],
) -> set[str]:
    """当日涨停集（6 位代码）：剔 ST/退/科创/北交（与 #17 板块最强同口径）。

    today_rows 每行 {ts_code, close, pre_close}；up_limits/names 以 ts_code 为键。
    """
    out: set[str] = set()
    for r in today_rows:
        ts_code = str(r.get("ts_code") or "")
        sym = ts_code.split(".")[0]
        if not sym or is_stock_excluded(sym, names.get(ts_code, "")):
            continue
        if is_limit_up(sym, float(r["close"]), float(r.get("pre_close") or 0.0), up_limits.get(ts_code)):
            out.add(sym)
    return out


def stock_metrics(rows: list[Mapping]) -> dict | None:
    """个股前复权日线序列（升序）→ 当日指标；窗口不足 LOOKBACK_DAYS 根返回 None（弃计）。

    千元 → 亿元：amount / 1e5。
    """
    if len(rows) < LOOKBACK_DAYS:
        return None
    closes = [float(r["close"]) for r in rows]
    opens = [float(r["open"]) for r in rows]
    amounts = [float(r["amount"]) for r in rows]
    if any(not (math.isfinite(v) and v > 0) for v in closes) or not math.isfinite(opens[-1]):
        return None
    close_t = closes[-1]
    ma5 = sum(closes[-MA_WINDOW:]) / MA_WINDOW
    if ma5 <= 0:
        return None
    amount_yi = amounts[-1] / 1e5
    return {
        "open_t": opens[-1],
        "close_t": close_t,
        "ma5": ma5,
        "pct_today": (close_t / closes[-2] - 1) * 100,
        "ret_5d": (close_t / closes[-1 - RET_5_WINDOW] - 1) * 100,
        "ret_20d": (close_t / closes[-1 - RET_20_WINDOW] - 1) * 100,
        "amount_yi": amount_yi,
        "ma5_amount_yi": sum(amounts[-MA_WINDOW:]) / MA_WINDOW / 1e5,
    }


def evaluate_ma5_core(
    symbol: str,
    name: str,
    *,
    open_t: float,
    close_t: float,
    ma5: float,
    pct_today: float,
    ret_5d: float,
    ret_20d: float,
    amount_yi: float,
    ma5_amount_yi: float,
    circ_mv_yi: float,
    up_limit: float | None = None,
) -> dict | None:
    """贴线核心判定（纯函数）：全部条件同时满足才返回指标 dict，否则 None。

    端点含入（EPS 容差）：距 MA5 0%~5.5%、今日涨幅 ≥0.8%、5 日 ≤12%、20 日 ≤15%、
    成交额 ≥5 亿、流通市值 ≥40 亿、量比 ≥0.85、换手率估算 ≥2.0%；贴涨停为严格小于。
    返回 dict 含 turnover_pct（换手率估算 %，保留 2 位）。
    """
    if not symbol or is_stock_excluded(symbol, name):
        return None
    values = (open_t, close_t, ma5, pct_today, ret_5d, ret_20d, amount_yi, ma5_amount_yi, circ_mv_yi)
    try:
        if any(v is None or not math.isfinite(float(v)) for v in values):
            return None
    except (TypeError, ValueError):
        return None
    close_t, ma5 = float(close_t), float(ma5)
    if ma5 <= 0 or float(ma5_amount_yi) <= 0:
        return None
    # 未涨停且非贴涨停（2026-12-10 拍板）：涨幅留 0.5pp 缓冲；有交易所涨停价再核一道价格
    if float(pct_today) >= limit_pct(symbol) - LIMIT_BUFFER_PCT - EPS:
        return None
    if up_limit is not None and math.isfinite(float(up_limit)) and float(up_limit) > 0 \
            and close_t >= float(up_limit) - 1e-6:
        return None
    # 主动收阳站稳 MA5
    if float(pct_today) < MIN_PCT_TODAY - EPS or close_t < float(open_t) or close_t < ma5:
        return None
    # 紧贴 5 日线低乖离
    dist_ma5_pct = (close_t / ma5 - 1) * 100
    if dist_ma5_pct < -EPS or dist_ma5_pct > MAX_DIST_MA5_PCT + EPS:
        return None
    # 短期与中期未透支
    if float(ret_5d) > MAX_RET_5D + EPS or float(ret_20d) > MAX_RET_20D + EPS:
        return None
    # 容量与量能活跃
    amount_yi, ma5_amount_yi, circ_mv_yi = float(amount_yi), float(ma5_amount_yi), float(circ_mv_yi)
    vol_ratio = amount_yi / ma5_amount_yi
    if amount_yi < MIN_AMOUNT_YI - EPS or circ_mv_yi < MIN_CIRC_MV_YI - EPS \
            or vol_ratio < MIN_VOL_RATIO - EPS:
        return None
    # 换手率估算下限（2026-12-10 实跑拍板）：circ_mv_yi 已 ≥40 亿，除法安全
    turnover_pct = amount_yi / circ_mv_yi * 100
    if turnover_pct < MIN_TURNOVER_PCT - EPS:
        return None
    return {
        "open_t": float(open_t),
        "close_t": round(close_t, 4),
        "ma5": round(ma5, 4),
        "dist_ma5_pct": round(dist_ma5_pct, 3),
        "pct_today": round(float(pct_today), 3),
        "ret_5d": round(float(ret_5d), 3),
        "ret_20d": round(float(ret_20d), 3),
        "amount_yi": round(amount_yi, 3),
        "ma5_amount_yi": round(ma5_amount_yi, 3),
        "vol_ratio": round(vol_ratio, 3),
        "circ_mv_yi": round(circ_mv_yi, 2),
        "turnover_pct": round(turnover_pct, 2),
    }


def select_ma5_core(
    boards: list[Mapping],
    candidates_by_board: Mapping[str, list[Mapping]],
    *,
    picks_per_board: int = PICKS_PER_BOARD,
    max_daily_picks: int = MAX_DAILY_PICKS,
) -> list[dict]:
    """板块按 (-limit_count, board)，板块内按 (-amount_yi, dist_ma5_pct, symbol)。

    同票跨板去重：归聚集最强的线（先到先得）；去重后板块内按同一排序递补，
    每板最多 picks_per_board 只；全天截断到 max_daily_picks。标注 rank（板块内第N名）。
    """
    picked: list[dict] = []
    seen: set[str] = set()
    ordered = sorted(
        boards, key=lambda b: (-int(b.get("limit_count") or 0), str(b.get("board") or "")),
    )[:MAX_BOARDS]
    for b in ordered:
        ranked = sorted(
            candidates_by_board.get(b["board"], []),
            key=lambda c: (-float(c["amount_yi"]), float(c["dist_ma5_pct"]), str(c["symbol"])),
        )
        wins = []
        for c in ranked:
            if c["symbol"] in seen:
                continue
            seen.add(c["symbol"])
            wins.append(c)
            if len(wins) >= picks_per_board:
                break
        for rank, win in enumerate(wins, 1):
            picked.append({**win, "board": b["board"], "limit_count": int(b["limit_count"]), "rank": rank})
        if len(picked) >= max_daily_picks:
            break
    return picked[:max_daily_picks]


def flow_tag(symbol: str, flows: Mapping[str, Mapping]) -> str:
    """主力遥测：全市场档 ≥MIN_FLOW_ROWS 行且个股在档才写金额（亿元），否则「主力—」。"""
    if not isinstance(flows, Mapping) or len(flows) < MIN_FLOW_ROWS:
        return "主力—"
    entry = flows.get(symbol)
    main_wan = entry.get("main") if isinstance(entry, Mapping) else None
    try:
        main_wan = float(main_wan)
    except (TypeError, ValueError):
        return "主力—"
    if not math.isfinite(main_wan):
        return "主力—"
    return f"主力{main_wan / 1e4:+.2f}亿"


def build_note(p: Mapping) -> str:
    """票面 note（格式 2026-12-10 拍板）。禁区字样兜底剥离：板块名来自外部概念源。"""
    # 距 MA5 乖离钳到 ≥0：规则侧已保证 close_t ≥ ma5，此处只防浮点把 0 显示成 -0.0%
    dist = max(0.0, float(p["dist_ma5_pct"]))
    note = (
        f"{p['board']}(涨停{p['limit_count']}家)"
        f"·MA5(前复权)防守{p['ma5']:.2f}(距+{dist:.1f}%)"
        f"·今日{p['pct_today']:+.1f}%·5日{p['ret_5d']:+.1f}%/20日{p['ret_20d']:+.1f}%"
        f"·额{p['amount_yi']:.1f}亿·流值{p['circ_mv_yi']:.0f}亿·换手{p['turnover_pct']:.1f}%·{p['flow_tag']}"
    )
    for word in FORBIDDEN_NOTE_WORDS:
        note = note.replace(word, "")
    return note


def risk_level_of(p: Mapping) -> str:
    return f"贴线低吸·距MA5+{max(0.0, float(p['dist_ma5_pct'])):.1f}%"


# ---------------- 板块发现（双向断供守卫 + 同花顺成分兜底） ----------------

def concept_hit_stats(limit_set: Iterable[str], td_iso: str, *, peek=None) -> tuple[int, int]:
    """涨停集当日概念缓存命中统计 (命中数, 总数)；命中 = peek_stock_concepts 返回非空。"""
    import concept_overlay

    checker = peek or concept_overlay.peek_stock_concepts
    syms = sorted({str(s).split(".")[0] for s in limit_set if s})
    hits = sum(1 for s in syms if checker(s, td_iso))
    return hits, len(syms)


def _is_report_umbrella(concept: str) -> bool:
    return bool(_REPORT_UMBRELLA_RE.match(str(concept or "")))


def _ths_concept_index() -> dict[str, str]:
    """同花顺概念清单 {概念名: URFI 板块代码}；ths_query fail-closed 返回 None → {}。"""
    try:
        from ths_session import ths_query

        data = ths_query("ths_concept")
    except Exception:
        logger.warning("ma5_core_ths_concept_index_failed", exc_info=True)
        return {}
    if not isinstance(data, list):
        return {}
    return {
        str(row.get("名称") or "").strip(): str(row.get("代码") or "").strip()
        for row in data if isinstance(row, Mapping) and row.get("代码") and row.get("名称")
    }


def _ths_board_constituents(urfi_code: str) -> set[str]:
    """同花顺板块成分 → 6 位代码集（USHA600519 / USZA000001 剥前 4 位，与 watchlist_push
    同口径）；ths_query fail-closed 返回 None → 空集，非标准 10 位标识的行弃用。"""
    try:
        from ths_session import ths_query

        data = ths_query("block_constituents", urfi_code)
    except Exception:
        logger.warning("ma5_core_ths_constituents_failed urfi=%s", urfi_code, exc_info=True)
        return set()
    if not isinstance(data, list):
        return set()
    out: set[str] = set()
    for row in data:
        m = _THS_CODE_RE.match(str(row.get("代码") or "")) if isinstance(row, Mapping) else None
        if m:
            out.add(m.group(1))
    return out


# ---------------- 本地持久化抗断供（2026-12-10 L2 审查加固） ----------------

def _cache_age_days(cache_date, td_iso: str) -> int | None:
    """缓存日期距 td_iso 的自然日数（td_iso - cache_date，可为负 = 未来）；任一日期非法返回 None。"""
    try:
        return (date.fromisoformat(str(td_iso)) - date.fromisoformat(str(cache_date))).days
    except (TypeError, ValueError):
        return None


def _save_ths_constituents_cache(concept: str, urfi_code: str, td_iso: str, codes: Iterable[str]) -> None:
    """同花顺实时成分落本地存档（INSERT OR REPLACE，极短事务，调用于网络 IO 返回之后）。

    trade_date = 本次扫描日，updated_at = 实际落库时刻（历史补扫时二者不同，以后者为准）；
    任何 SQLite 异常只记 warning——存档是兜底资产，写不进去不影响本轮用实时成分成板。
    """
    try:
        payload = sorted(codes)
        with closing(get_conn()) as conn:
            conn.execute(_THS_CACHE_DDL)
            conn.execute(
                "INSERT OR REPLACE INTO ths_concept_constituents_cache "
                "(concept, urfi_code, trade_date, codes_json, updated_at) VALUES (?, ?, ?, ?, ?)",
                (concept, urfi_code, td_iso, json.dumps(payload, ensure_ascii=False),
                 datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
            )
            conn.commit()
    except Exception:
        logger.warning("ma5_core_ths_cache_write_failed concept=%s", concept, exc_info=True)


def _load_ths_constituents_cache(concept: str, td_iso: str) -> tuple[str, set[str]] | None:
    """读本地同花顺成分存档 → (存档日, 6 位代码集)；不可用返回 None。

    可用 = trade_date ≤ td_iso（绝不穿越未来）且距今 ≤ THS_CACHE_MAX_DAYS 自然日、成分为非空
    6 位数字代码。极短事务只读；SQLite 异常/坏行只记 warning，按「无兜底」处理。
    """
    try:
        with closing(get_conn()) as conn:
            conn.execute(_THS_CACHE_DDL)
            row = conn.execute(
                "SELECT trade_date, codes_json FROM ths_concept_constituents_cache "
                "WHERE concept=? AND trade_date<=? ORDER BY trade_date DESC LIMIT 1",
                (concept, td_iso),
            ).fetchone()
        if row is None:
            return None
        age = _cache_age_days(row["trade_date"], td_iso)
        if age is None or age > THS_CACHE_MAX_DAYS:
            return None
        payload = json.loads(row["codes_json"] or "[]")
        if not isinstance(payload, list):
            return None
        codes = {str(c) for c in payload if isinstance(c, str) and len(c) == 6 and c.isdigit()}
        return (str(row["trade_date"]), codes) if codes else None
    except Exception:
        logger.warning("ma5_core_ths_cache_read_failed concept=%s", concept, exc_info=True)
        return None


def _stale_concept_backfill(syms: Iterable[str], td_iso: str) -> tuple[int, Counter[str]]:
    """P0-2：当日概念未命中的涨停票读 concept_overlay 本地缓存补位（只读内存，不触网）。

    有效补位 = 缓存日期严格早于 td_iso 且距今 ≤ STALE_CONCEPT_MAX_DAYS 自然日、概念列表非空
    （命中口径与当日一致：原始缓存非空即算「有概念数据」）；概念计入 member_count 时仍剔
    is_umbrella_concept（与 #17 _precluster_concepts 同口径，财报伪伞由下游取成分前再剔）。
    返回 (补位票数, {概念: 挂票数})；读缓存异常只 warning 并返回空（退回纯当日命中率判定）。
    """
    import concept_overlay

    member_count: Counter[str] = Counter()
    stale_hits = 0
    try:
        concept_overlay._ensure_cache_loaded()
        syms6 = sorted({str(s).split(".")[0] for s in syms if s})
        with concept_overlay._cache_lock:
            entries = [(sym, concept_overlay._concept_cache.get(sym)) for sym in syms6]
        for sym, hit in entries:
            if not isinstance(hit, Mapping):
                continue
            age = _cache_age_days(hit.get("date"), td_iso)
            if age is None or age < 1 or age > STALE_CONCEPT_MAX_DAYS:
                continue  # 当日缓存（已归当日命中率统计，不重复计）/ 未来日期 / 超过 7 天：不计
            concepts = hit.get("concepts")
            if not isinstance(concepts, list) or not concepts:
                continue
            stale_hits += 1
            for c in concept_overlay._canonical_concept_list([str(x) for x in concepts]):
                if c and not concept_overlay.is_umbrella_concept(c):
                    member_count[c] += 1
    except Exception:
        logger.warning("ma5_core_stale_concept_backfill_failed date=%s", td_iso, exc_info=True)
        return 0, Counter()
    return stale_hits, member_count


def _discover_boards_with_ths_fallback(
    member_count: Mapping[str, int], limit_set: set[str], td_iso: str,
) -> list[dict]:
    """预聚集 ≥2 家的概念 → 成分真实聚集 ≥BOARD_MIN_LIMITS，东财断供走同花顺兜底。

    2026-12-10 实跑拍板：
    - 先剔财报/年度属性伪概念伞（_REPORT_UMBRELLA_RE），再取前 CAND_CONCEPT_CAP 个
      （#17 同上限，约束成分拉取量；伪伞不占名额）；
    - 每个概念先走东财 get_concept_board_code + get_board_constituents；返回空（push2
      熔断且无本地成分存档）才懒加载一次 ths_concept 建 {名称: URFI} 映射，再
      block_constituents 取成分。THS 异常静默跳过，不崩溃；
    - 按真实 cluster = len(codes & limit_set) ≥ BOARD_MIN_LIMITS 入选，
      (-cluster, board) 排序取前 MAX_BOARDS 条。

    成分三级优先（2026-12-10 L2 审查加固，P0-1）：① 东财 → ② 同花顺实时（成功且成分
    ≥BOARD_MIN_LIMITS 只即落 ths_concept_constituents_cache 本地存档）→ ③ 东财与同花顺
    实时均空时读 ≤THS_CACHE_MAX_DAYS 天的本地存档兜底（防东财 push2 + 同花顺游客号双挂
    单点停摆）。存档读写均为网络 IO 之外的极短事务，异常只 warning。
    """
    import board_strongest_screener as bss
    import concept_overlay

    ranked = sorted(member_count.items(), key=lambda kv: (-kv[1], kv[0]))
    cands = [(c, int(n)) for c, n in ranked if n >= 2 and not _is_report_umbrella(c)][:bss.CAND_CONCEPT_CAP]
    boards: list[dict] = []
    ths_index: dict[str, str] | None = None  # 懒加载：仅首个东财空成分的概念触发一次
    for concept, _cnt in cands:
        codes: set[str] = set()
        try:
            board_code = concept_overlay.get_concept_board_code(concept, td_iso)
            if board_code:
                codes = set(concept_overlay.get_board_constituents(board_code, td_iso))
        except Exception:
            logger.warning("ma5_core_concept_failed concept=%s", concept)
        if not codes:
            if ths_index is None:
                ths_index = _ths_concept_index()
            urfi = ths_index.get(concept)
            if urfi:
                codes = _ths_board_constituents(urfi)
                if len(codes) >= BOARD_MIN_LIMITS:
                    _save_ths_constituents_cache(concept, urfi, td_iso, codes)
            if not codes:
                cached = _load_ths_constituents_cache(concept, td_iso)
                if cached is not None:
                    logger.warning(
                        "ma5_core_ths_cache_fallback concept=%s cache_date=%s codes=%d "
                        "东财与同花顺实时成分均空，回退本地存档（%d 天内）",
                        concept, cached[0], len(cached[1]), THS_CACHE_MAX_DAYS,
                    )
                    codes = cached[1]
        cluster = len(codes & limit_set)
        if cluster >= BOARD_MIN_LIMITS:
            boards.append({"board": concept, "limit_count": cluster, "constituents": sorted(codes)})
    return sorted(boards, key=lambda b: (-b["limit_count"], b["board"]))[:MAX_BOARDS]


def discover_boards(limit_set: set[str], td_iso: str) -> dict:
    """涨停聚集线发现（复用 #17 预聚集 + BK 成分真实聚集），带双向断供守卫。
    返回 {boards, concept_hits, concept_total, concept_hit_ratio, stale_concept_hits}。
    - 涨停不足 BOARD_MIN_LIMITS 家：无线可发现，正常返回空（不触网）；
    - P0 反向守卫（2026-12-10 拍板）：F10 预热后涨停集当日概念缓存命中率
      <MIN_CONCEPT_HIT_RATIO → F10/emweb 断供，聚集线会被静默清空成零票 → 抛错重试；
    - P0-2 七日补位（2026-12-10 L2 审查加固）：当日命中率不足时，未命中的票读
      concept_overlay 本地缓存中严格早于当日且 ≤STALE_CONCEPT_MAX_DAYS 天的概念补进预聚集，
      有效覆盖率 =(当日命中+补位)/总数 仍不足才抛错。stale_concept_hits 显性披露补位数，
      concept_hit_ratio 始终只报当日新鲜命中率（补位绝不冒充当日缓存）；
    - 正向守卫（#17 同款，2026-09-30 事故）：预聚集证有 ≥BOARD_MIN_LIMITS 家线索
      而板块产出为空 → 东财 push2 映射/成分断供 → 抛错重试。线索只数真实概念线
      （财报/年度伪伞已剔，唯一 ≥3 家线索是伪伞 = 真实无线，正常返回空，不误报断供）；
    - 东财成分空时走同花顺概念成分兜底（_discover_boards_with_ths_fallback），
      东财、同花顺实时与本地存档都取不到成分才是断供。
    """
    import board_strongest_screener as bss
    import concept_overlay

    if len(limit_set) < BOARD_MIN_LIMITS:
        return {"boards": [], "concept_hits": 0, "concept_total": len(limit_set),
                "concept_hit_ratio": None, "stale_concept_hits": 0}
    member_count = bss._precluster_concepts(limit_set, td_iso)  # F10 预热（当日缓存）+ 预聚集
    hits, total = concept_hit_stats(limit_set, td_iso, peek=concept_overlay.peek_stock_concepts)
    ratio = hits / total if total else 0.0
    stale_hits, stale_members = 0, Counter()
    if ratio < MIN_CONCEPT_HIT_RATIO:
        misses = [s for s in sorted({str(x).split(".")[0] for x in limit_set if x})
                  if not concept_overlay.peek_stock_concepts(s, td_iso)]
        stale_hits, stale_members = _stale_concept_backfill(misses, td_iso)
    effective_ratio = (hits + stale_hits) / total if total else 0.0
    if effective_ratio < MIN_CONCEPT_HIT_RATIO:
        raise ScanDataUnavailable(
            f"涨停集概念缓存命中率 {ratio:.0%}（{hits}/{total}）<{MIN_CONCEPT_HIT_RATIO:.0%}（{td_iso}；"
            f"{STALE_CONCEPT_MAX_DAYS} 日内本地缓存补位 {stale_hits} 后有效覆盖率 "
            f"{effective_ratio:.0%} 仍不足）"
            "——F10/emweb 概念源疑似断供，聚集线会被静默清空，本轮不落库不记账，下轮自动重试"
        )
    if stale_hits:
        logger.warning(
            "ma5_core_stale_concept_backfill date=%s hits=%s stale_hits=%s total=%s "
            "F10 当日命中率不足，%d 日内本地概念缓存补位",
            td_iso, hits, stale_hits, total, STALE_CONCEPT_MAX_DAYS,
        )
    member_count = Counter(member_count)
    member_count.update(stale_members)
    boards = _discover_boards_with_ths_fallback(member_count, limit_set, td_iso)
    max_precluster = max(
        (int(n) for c, n in (member_count or {}).items() if not _is_report_umbrella(c)), default=0,
    )
    if max_precluster >= BOARD_MIN_LIMITS and not boards:
        raise ScanDataUnavailable(
            f"概念预聚集最强 {max_precluster} 家但板块产出为空（{td_iso}）——"
            "东财 push2 概念映射/成分疑似断供，本轮不落库不记账，下轮自动重试"
        )
    return {"boards": boards, "concept_hits": hits, "concept_total": total,
            "concept_hit_ratio": round(ratio, 4), "stale_concept_hits": stale_hits}


# ---------------- 数据装载 ----------------

def load_up_limits(td_compact: str) -> dict[str, float]:
    """{ts_code: 交易所涨停价}（stk_limit）。接口失败/缺行返回空——由涨幅阈值兜底。"""
    try:
        df = tc.pro.stk_limit(trade_date=td_compact, fields="ts_code,up_limit")
    except Exception:
        logger.warning("ma5_core_stk_limit_failed date=%s", td_compact, exc_info=True)
        return {}
    if df is None or len(df) == 0 or not {"ts_code", "up_limit"}.issubset(df.columns):
        return {}
    out: dict[str, float] = {}
    for r in df.itertuples():
        try:
            value = float(r.up_limit)
        except (TypeError, ValueError):
            continue
        if math.isfinite(value) and value > 0:
            out[str(r.ts_code)] = value
    return out


def load_main_flows(td_compact: str) -> dict:
    """当日全市场主力资金（best-effort）：失败/未发布返回 {}，绝不阻塞扫描。"""
    try:
        flows = tc.get_moneyflow_by_date(td_compact)
    except Exception:
        logger.warning("ma5_core_moneyflow_failed date=%s", td_compact, exc_info=True)
        return {}
    return flows if isinstance(flows, dict) else {}


# ---------------- 扫描 ----------------

def scan_ma5_core(td_compact: str) -> dict:
    """涨停聚集线内贴线核心扫描。td_compact=信号日（YYYYMMDD）。缺数抛 ScanDataUnavailable。"""
    td_iso = compact_to_iso(td_compact)
    dates = [str(d) for d in tc._recent_trade_dates(td_compact, LOOKBACK_DAYS)]
    if len(dates) < LOOKBACK_DAYS or dates[-1] != td_compact:
        raise ScanDataUnavailable(
            f"交易日历不足：{td_compact}（需含当日在内 {LOOKBACK_DAYS} 个交易日，实得 {len(dates)}）"
        )
    panel = bulk_daily_panel(dates, iso_dates=True, adjust=True)
    if panel is None or len(panel) == 0:
        raise ScanDataUnavailable(f"日线面板缺失：{td_compact}")
    panel = panel.sort_values(["ts_code", "date"], kind="stable").reset_index(drop=True)

    today_df = panel[panel["date"] == td_iso]
    if today_df.empty:
        raise ScanDataUnavailable(f"日线面板缺当日行情：{td_iso}")
    today_codes = {str(c) for c in today_df["ts_code"]}
    code_of = {c.split(".")[0]: c for c in today_codes}
    # 流通市值/名称（fail-closed：当日行情内任一票缺档由底座抛错）
    mv_map = bulk_mv_and_names(td_compact, expected_codes=today_codes)
    names = {ts: str((mv_map.get(ts) or {}).get("name") or "") for ts in today_codes}
    up_limits = load_up_limits(td_compact)

    prev_iso = compact_to_iso(dates[-2])
    prev_close = dict(zip(
        panel.loc[panel["date"] == prev_iso, "ts_code"].astype(str),
        panel.loc[panel["date"] == prev_iso, "close"],
    ))
    today_rows = [
        {"ts_code": str(ts), "close": float(close), "pre_close": float(prev_close.get(str(ts), 0.0) or 0.0)}
        for ts, close in zip(today_df["ts_code"], today_df["close"])
    ]
    limit_set = build_limit_set(today_rows, up_limits, names)

    found = discover_boards(limit_set, td_iso)
    boards = found["boards"]

    # 候选序列：仅取入选板块成分，窗口内缺任一日（停牌/次新）直接弃计
    cand_ts = {code_of[c] for b in boards for c in b["constituents"] if c in code_of}
    series: dict[str, list[dict]] = {}
    if cand_ts:
        sub = panel[panel["ts_code"].isin(cand_ts)]
        for ts_code, grp in sub.groupby("ts_code", sort=False):
            series[str(ts_code)] = grp.to_dict("records")

    candidates_by_board: dict[str, list[dict]] = {}
    board_stats: list[dict] = []
    funnel = {
        "limit_ups": len(limit_set),
        "concept_hits": found["concept_hits"],
        "concept_total": found["concept_total"],
        "concept_hit_ratio": found["concept_hit_ratio"],
        "stale_concept_hits": found["stale_concept_hits"],   # 断供补位显性披露（2026-12-10 L2 审查加固）
        "boards": len(boards),
        "universe": 0,     # 窗口完整的候选 (板块, 个股) 对
        "matched": 0,      # 通过全硬过滤的候选对
    }
    for b in boards:
        cands: list[dict] = []
        for sym in b["constituents"]:
            ts_code = code_of.get(sym)
            rows = series.get(ts_code or "")
            if not rows:
                continue  # 当日无行情（停牌）→ 弃计
            if len(rows) != LOOKBACK_DAYS or str(rows[-1].get("date")) != td_iso:
                continue  # 窗口缺日/次新 → 弃计，不前向填充
            metrics = stock_metrics(rows)
            if metrics is None:
                continue
            info = mv_map.get(ts_code) or {}
            name = str(info.get("name") or "")
            circ_mv_yi = float(info.get("circ_mv") or 0.0)
            funnel["universe"] += 1
            ev = evaluate_ma5_core(
                sym, name, up_limit=up_limits.get(ts_code), circ_mv_yi=circ_mv_yi, **metrics,
            )
            if ev is None:
                continue
            funnel["matched"] += 1
            cands.append({**ev, "symbol": sym, "ts_code": ts_code, "name": name, "circ_mv_yi": circ_mv_yi})
        candidates_by_board[b["board"]] = cands
        board_stats.append({"board": b["board"], "limits": b["limit_count"], "candidates": len(cands)})

    picks = select_ma5_core(boards, candidates_by_board)
    flows = load_main_flows(td_compact)  # best-effort 遥测，不参与硬过滤
    results = [{**p, "flow_tag": flow_tag(p["symbol"], flows)} for p in picks]
    for stat in board_stats:
        stat["picks"] = sum(1 for p in results if p["board"] == stat["board"])
    return {"date": td_iso, "results": results, "funnel": funnel, "boards": board_stats}


# ---------------- 入库 ----------------

SCREENER_DESC = (
    "贴线·核心低吸(2026-12-10拍板预注册)：通用随主线轮动的低乖离核心低吸器。"
    "票池=当日涨停聚集≥3家的概念最强线(前4条,F10预聚集+BK成分真实聚集,与#17同口径,"
    "不读判词)∩全市场前复权日线(21个交易日窗口,缺日弃计)；条件=未涨停且非贴涨停"
    "(涨幅<板别阈值-0.5且收盘<涨停价)+主动收阳站稳MA5(今日≥+0.8%且close≥open且close≥MA5)"
    "+紧贴5日线(0%≤距MA5≤+5.5%)+未透支(5日≤+12%,20日≤+15%)+容量(成交额≥5亿,"
    "流通市值≥40亿,换手≥2%,当日额≥5日均额×0.85)；排序=板块按涨停聚集数,板块内按成交额,"
    "每板≤3只全天≤8只,同票跨板归最强线；门控=情绪门(涨停≥40或最高板≥4)+当日脉搏"
    "前置闸(未落库不出票)+退潮期自动转shadow轨(宪法§2.3)；fail-closed：概念命中率<60%"
    "或预聚集有线索而板块为空均抛错重试；板块发现=东财成分优先,东财断供走同花顺概念成分兜底,"
    "财报/年度伪概念不占槽；T+1开盘买持有2天沪深300超额结算；"
    "预注册:n≥50交易日,胜率<45%或中位超额<-1%淘汰"
)


def _ensure_screener() -> int:
    return ensure_screener(
        SCREENER_NAME, SCREENER_DESC,
        hold_days=HOLD_DAYS, target_pct=TARGET_PCT, benchmark=BENCHMARK, sort_order=SORT_ORDER,
    )


def _require_market_pulse(td_iso: str) -> tuple[str, str]:
    """P0 脉搏前置闸（2026-12-10 拍板）：当日脉搏行必须已落库，否则无法判定退潮分轨。

    底座 _is_retreat_day 在脉搏未落库时保守返回 False（fail-open）——若放行，
    退潮日会被当非退潮日出 live 票。此处 ("", "") 即抛错走链式重试，绝不盲出。
    """
    from screener_regime_router import get_pulse_for_date

    posture, phase = get_pulse_for_date(td_iso, exact=True)
    if (posture, phase) == ("", ""):
        raise ScanDataUnavailable(f"当日市场脉搏未就绪：{td_iso}，无法判定退潮分轨")
    return posture, phase


def _pick_params(td_iso: str):
    """replace_today_picks 的 to_params：入库字段由本函数单点组装（前缀由底座处理）。"""

    def _to_params(p: dict) -> tuple:
        # entry_close = 当日收盘（面板末日复权比例为 1，即原始价）
        return (
            p["symbol"], p["name"], round(float(p["close_t"]), 2), td_iso,
            build_note(p), p["board"], risk_level_of(p),
        )

    return _to_params


def sync_ma5_core_today(trade_date_compact: str | None = None) -> dict:
    """主入口：归档守卫 → 脉搏前置闸 → 情绪门控 → 聚集线贴线核心扫描入库 + 前向评估。

    显式传参=调用方对日期负责（调度链传入的 compact 不重解析，防指数发布闸钳日）；
    数据未就绪抛 ScanDataUnavailable：不记账、不动当日票，链式下轮重试。
    """
    td = trade_date_compact or tc.resolve_trade_date(None, force=True)
    td_iso = compact_to_iso(td)
    # ensure 先于扫描（6ef64f1 家族同款）：scan 抛异常时 desc/参数仍刷新
    sid = _ensure_screener()
    if is_screener_retired(sid):
        return {"date": td_iso, "screener_id": sid, "added": 0, "total": 0,
                "skipped_reason": "已归档", "funnel": {}, "boards": []}

    posture, phase = _require_market_pulse(td_iso)

    gate = sentiment_gate_retryable(td_iso)
    if not gate.get("ok"):
        reason = str(gate.get("reason") or "情绪门控不通过")
        with closing(get_conn()) as conn:
            replace_today_picks(sid, td_iso, [], _pick_params(td_iso), conn)
            total = count_picks(sid, conn)
        logger.info("ma5_core_gate_blocked date=%s reason=%s", td_iso, reason)
        return {"date": td_iso, "screener_id": sid, "added": 0, "total": total,
                "skipped_reason": reason,
                "funnel": {"pool_size": gate.get("pool_size"), "top_streak": gate.get("top_streak")},
                "boards": []}

    scan = scan_ma5_core(td)
    picks = scan["results"]
    with closing(get_conn()) as conn:
        # 退潮分轨单源：replace_today_picks 内部按当日脉搏自动处理 shadow 前缀，
        # 本模块不手动增减（宪法 §2.3，不入退潮 live 白名单）
        replace_today_picks(sid, td_iso, picks, _pick_params(td_iso), conn)
        evaluate_in_progress(sid, HOLD_DAYS, td_iso, BENCHMARK, conn, "ma5_core")
        total = count_picks(sid, conn)

    logger.info(
        "ma5_core_synced date=%s posture=%s phase=%s added=%s total=%s funnel=%s",
        td_iso, posture, phase, len(picks), total, scan["funnel"],
    )
    return {
        "date": td_iso,
        "screener_id": sid,
        "added": len(picks),
        "total": total,
        "skipped_reason": None,
        "funnel": scan["funnel"],
        "boards": scan["boards"],
        "new_picks": [
            {"symbol": p["symbol"], "name": p["name"], "board": p["board"],
             "rank": p["rank"], "entry_close": round(float(p["close_t"]), 2),
             "dist_ma5_pct": p["dist_ma5_pct"], "pct_today": p["pct_today"],
             "amount_yi": p["amount_yi"], "circ_mv_yi": p["circ_mv_yi"],
             "risk_level": risk_level_of(p)}
            for p in picks
        ],
    }


if __name__ == "__main__":
    import json as _json
    import sys

    print(_json.dumps(sync_ma5_core_today(sys.argv[1] if len(sys.argv) > 1 else None),
                      ensure_ascii=False, indent=2, default=str))
