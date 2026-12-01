"""形态猎人：全市场形态猜想即时验证器（10-01-shape-hunter）。

stock_daily_archive（≈205 交易日 × 全市场 high/low/close + adj_factor，无量、
无开、无市值）此前只喂 #23 V形反转一个选股器；本模块把它开放成任意形态
猜想的快速证伪工具：选形态 → 全市场历史扫描 → T+N 收盘对收盘收益分布。

口径与边界（PRD R4 诚实边界，与目录 description 同源）：
- 价格 = high/low/close × adj_factor 按窗口末日因子归一（#23 _qfq_series
  同式）；形态判定与 T+N 收益都用归一价，拆分日不产生假跳空/假信号；
- T+N = 确认日后第 N 根收盘 / 确认日收盘 - 1（eval_engine t0_close 口径；
  停牌顺延按根计）。序列尾部不足 N 根的确认日 pending，不计胜率分母——
  eval_engine「缺失不进分母」语义；
- 出样本 = 首次确认日：条件今日成立且昨日不成立（#23 出票语义的遍历版），
  中途失守后再确认 = 新样本；同一形态连续成立只记首日，避免重叠样本灌水；
- 无量无开无市值：「放量 / 缩量 / 开盘价参与」全部缺席，涉及形态（放量长阳、
  缩量阴跌）以纯形状近似实现并在目录如实标注，不伪造精度；身份层过滤
  （市值/换手/峰前大阳）为 v2（需 daily_basic 联查），v1 不伪装；
- 宇宙：按代码前缀剔科创板(688/689)/北交所(4/8/9 开头)（家族口径的代码段，
  is_stock_excluded 前缀部分）；日档无股票名称，ST/退市无法剔除，边界写进
  coverage.universe_note，不静默；
- 纯读：零上游、零建表（不做 CREATE，只读连接可用）。本模块不是调度链
  选股器，数据不完整不抛错重试：单票无效价格/因子跳过并计数（日档入库时
  已逐日校验，正常为 0），日档为空或样本 < MIN_SAMPLES 显性降级
  （degraded parity 同构：统计字段在场为 null + reason，market-gps 先例）。

性能：谓词按票一次线性预处理（单调队列滑窗最值 / 连跌计数），全市场
~5000 票 × 205 根目标 <10s（真实库实测数见任务 notes.md）。结果缓存
key=(pattern+params+t+日档最新交易日)：日档只在盘后增量，最新日变化即
自然失效，无需 TTL。

谓词形态说明：设计文档写的是 `(bars) -> 确认日索引 | None`；实现取其遍历
等价形——每形态一个纯函数 `(highs, lows, closes, params) -> list[int]`
（升序全部确认日索引）。逐日前缀调用会把滑窗结构重复构建 205 次/票，
按票单次预处理 + 逐日判定是同一语义（判据只向后看）的 1/200 成本。
"""
from __future__ import annotations

import logging
import math
import sqlite3
import statistics
import threading
import time
from collections import deque
from contextlib import closing
from datetime import datetime
from typing import Callable, Mapping

import stock_daily_archive
from db import get_conn
from screener_base import compact_to_iso, is_stock_excluded

logger = logging.getLogger(__name__)

MIN_SAMPLES = 20                              # 样本下限，低于出 degraded 不出统计
T_OPTIONS = (1, 3, 5)                         # 前端档位（PRD T+1/T+3/T+5）
T_DEFAULT = 3
T_MIN, T_MAX = 1, 10
SCAN_WINDOW_BARS = stock_daily_archive.KEEP_WINDOW   # 扫描窗口=日档保留窗（205 根）
MAX_CACHE_ENTRIES = 32
RECENT_SAMPLES = 30

_SOURCE_NOTE = (
    "stock_daily_archive 本地表（205 交易日 × 全市场 high/low/close + adj_factor），"
    "零上游调用；价格按窗口末日复权因子归一（前复权口径，#23 同式）"
)
_UNIVERSE_NOTE = (
    "按代码前缀剔科创板(688/689)/北交所(4/8/9 开头)；日档无股票名称，ST/退市无法剔除"
    "（样本可能含 ST）；无市值/量能数据，身份层过滤 v2 需 daily_basic 联查"
)


class PatternNotFound(LookupError):
    """形态 id 不在目录（API 层转 404）。"""


class InvalidScanParams(ValueError):
    """参数缺失/非数字/未知键/越界（API 层转 422；范围越界钳制不报错）。"""


# ---------------- 形态目录（单一 dict 定义，API 直接吐） ----------------

PATTERNS: dict[str, dict] = {
    "v_right_slope": {
        "id": "v_right_slope",
        "name": "V形右坡（谷底回升N%确认）",
        "description": (
            "深跌后右侧爬坡的首次确认日：近 trough_lookback 根最低 low 距其前 "
            "peak_lookback 根窗内最高 high（峰必须在谷底之前，下跌腿≥min_leg_bars 根）"
            "深跌≥crash_pct%；确认日收盘较谷底 low 回升≥rebound_pct%，且收盘仍未越前高"
            "（已越前高=V完成段，右坡半路语义，#23 同口径）。"
            "对齐 #23 核心形状条件（深跌+V起+半路）并参数化；#23 的 MA20 确认、"
            "峰前大阳身份层、市值门不在本形态（身份层需 daily_basic 联查，v2）。"
            "无量无开：谷底取 low、回升取收盘口径，不涉量价配合。"
            "样本=首次确认日（今日成立昨日不成立，失守后再确认=新样本）。"
        ),
        "params": [
            {"key": "trough_lookback", "label": "谷底回看窗（根）", "type": "int",
             "default": 40, "min": 10, "max": 120},
            {"key": "peak_lookback", "label": "峰窗（根）", "type": "int",
             "default": 120, "min": 30, "max": 200},
            {"key": "min_leg_bars", "label": "下跌腿最短历时（根）", "type": "int",
             "default": 15, "min": 5, "max": 60},
            {"key": "crash_pct", "label": "深跌幅度门（%）", "type": "float",
             "default": 40.0, "min": 10.0, "max": 90.0},
            {"key": "rebound_pct", "label": "V起幅度门（%）", "type": "float",
             "default": 20.0, "min": 3.0, "max": 200.0},
        ],
    },
    "box_breakout": {
        "id": "box_breakout",
        "name": "平台突破（N日箱体收盘破上沿）",
        "description": (
            "前 box_days 根构成箱体（箱高/箱底≤box_range_pct%），确认日收盘首次站上"
            "箱体上沿（前箱 high 最大值）且超出≥margin_pct%。首次收盘破沿记一次样本"
            "（连续收在沿上只记首日）。近似口径：日档无量，「放量突破」的量能确认"
            "缺席；无开盘价，只看收盘 vs 上沿，不判盘中冲沿回落。"
        ),
        "params": [
            {"key": "box_days", "label": "箱体根数", "type": "int",
             "default": 20, "min": 5, "max": 60},
            {"key": "box_range_pct", "label": "箱体最大高度（%）", "type": "float",
             "default": 20.0, "min": 5.0, "max": 100.0},
            {"key": "margin_pct", "label": "破沿余量（%）", "type": "float",
             "default": 0.0, "min": 0.0, "max": 10.0},
        ],
    },
    "box_pullback": {
        "id": "box_pullback",
        "name": "箱体回踩（突破后回踩上沿不破）",
        "description": (
            "box_days 根箱体突破（同平台突破口径，margin=0）后 after_days 根内，"
            "回踩日 low 触及箱体上沿 ±touch_pct% 区且收盘守住上沿 -hold_pct%"
            "（收盘明显跌破=回踩失败，不计样本）。取最近一次突破的箱体上沿为参照。"
            "近似口径：无量无开——「缩量回踩」与盘中假破无法判定，均为形状近似；"
            "连续多日贴沿会各自成候选，仅首次成立日记样本。"
        ),
        "params": [
            {"key": "box_days", "label": "箱体根数", "type": "int",
             "default": 20, "min": 5, "max": 60},
            {"key": "box_range_pct", "label": "箱体最大高度（%）", "type": "float",
             "default": 20.0, "min": 5.0, "max": 100.0},
            {"key": "after_days", "label": "突破后回看（根）", "type": "int",
             "default": 10, "min": 3, "max": 30},
            {"key": "touch_pct", "label": "触沿容差（%）", "type": "float",
             "default": 1.0, "min": 0.0, "max": 10.0},
            {"key": "hold_pct", "label": "守沿容差（%）", "type": "float",
             "default": 1.0, "min": 0.0, "max": 10.0},
        ],
    },
    "new_high_yang": {
        "id": "new_high_yang",
        "name": "N日新高长阳（形状近似）",
        "description": (
            "收盘创 high_days 根收盘新高，日涨幅≥yang_pct%，且收盘位于当日振幅上"
            "close_pos_min%（(收-低)/(高-低)，近似长阳实体、小上影）。"
            "近似口径：原形态为「N 日新高放量长阳」——日档无量，「放量」不可判，"
            "量能条件缺席，以收盘位置+涨幅的形状近似替代（高-收/低-收只能近似上影/"
            "下影，不能替代成交量）；新高取收盘口径（非 high 口径）。"
        ),
        "params": [
            {"key": "high_days", "label": "新高回看（根）", "type": "int",
             "default": 60, "min": 10, "max": 120},
            {"key": "yang_pct", "label": "长阳涨幅门（%）", "type": "float",
             "default": 5.0, "min": 1.0, "max": 20.0},
            {"key": "close_pos_min", "label": "收盘位下限（%振幅）", "type": "float",
             "default": 75.0, "min": 50.0, "max": 100.0},
        ],
    },
    "decline_reversal_yang": {
        "id": "decline_reversal_yang",
        "name": "连续阴跌后长阳（近似）",
        "description": (
            "此前 down_days 根连续收阴（收盘逐日走低）且近 down_days 根累计跌幅"
            "≥decline_pct%，当日长阳（涨幅≥yang_pct% 且收盘位≥close_pos_min%）。"
            "近似口径：原形态为「连续缩量阴跌后长阳」——日档无量，「缩量」不可判，"
            "以连续阴跌的形状近似替代；跌幅按最近 down_days 根计算（更长的阴跌段"
            "只取近段）。"
        ),
        "params": [
            {"key": "down_days", "label": "连阴根数", "type": "int",
             "default": 5, "min": 2, "max": 20},
            {"key": "decline_pct", "label": "阴跌累计跌幅门（%）", "type": "float",
             "default": 10.0, "min": 0.0, "max": 90.0},
            {"key": "yang_pct", "label": "长阳涨幅门（%）", "type": "float",
             "default": 5.0, "min": 1.0, "max": 20.0},
            {"key": "close_pos_min", "label": "收盘位下限（%振幅）", "type": "float",
             "default": 75.0, "min": 50.0, "max": 100.0},
        ],
    },
}


# ---------------- 共享判定工具（纯函数） ----------------

def _sliding_extreme_index(values: list[float], window: int, *, maximum: bool) -> list[int | None]:
    """ret[i] = 窗口 [i-window+1, i] 内 values 最值索引（并列取最左）；窗口不满为 None。

    单调队列 O(n)：与 min/max+index 的朴素滑窗（#23 seg.index(min(seg)) 口径，
    并列取最左）结果一致，成本线性。
    """
    out: list[int | None] = [None] * len(values)
    q: deque[int] = deque()
    for i, v in enumerate(values):
        while q and ((values[q[-1]] < v) if maximum else (values[q[-1]] > v)):
            q.pop()
        q.append(i)
        if q[0] <= i - window:
            q.popleft()
        if i >= window - 1:
            out[i] = q[0]
    return out


def _first_confirmations(held: list[bool]) -> list[int]:
    """首次确认遍历：held[i] 且 not held[i-1]（#23 出票语义的遍历版）。"""
    out: list[int] = []
    prev = False
    for i, h in enumerate(held):
        if h and not prev:
            out.append(i)
        prev = h
    return out


def _close_pos(highs: list[float], lows: list[float], closes: list[float], i: int) -> float | None:
    """收盘在当日振幅的位置（%）；高=低（一字/无振幅）返回 None。"""
    rng = highs[i] - lows[i]
    if rng <= 0:
        return None
    return (closes[i] - lows[i]) / rng * 100.0


# ---------------- 五个形态谓词（纯函数：升序确认日索引） ----------------

def v_right_slope(highs: list[float], lows: list[float], closes: list[float],
                  p: dict) -> list[int]:
    """V形右坡首次确认（#23 核心形状条件的参数化，见目录 description）。"""
    tl, pl, leg = int(p["trough_lookback"]), int(p["peak_lookback"]), int(p["min_leg_bars"])
    crash_min = float(p["crash_pct"]) / 100.0
    reb_min = float(p["rebound_pct"]) / 100.0
    n = len(closes)
    held = [False] * n
    if n < 2:
        return []
    trough = _sliding_extreme_index(lows, tl, maximum=False)
    # 峰窗 [i-pl+1, trough_i]：滑窗左端点 argmin 随 i 单调不减（并列取最左），
    # 窗两端都只前进 → 双指针单调队列求窗内 leftmost argmax，O(n) 摊还。
    maxq: deque[int] = deque()
    pushed = 0
    for i in range(max(pl, tl - 1) + 1, n):   # 峰窗/谷窗都须完整
        t = trough[i]
        if t is None:
            continue
        while pushed <= t:
            while maxq and highs[maxq[-1]] < highs[pushed]:
                maxq.pop()
            maxq.append(pushed)
            pushed += 1
        p0 = i - pl + 1
        while maxq and maxq[0] < p0:
            maxq.popleft()
        if not maxq:
            continue
        peak_i = maxq[0]
        if t - peak_i < leg:
            continue
        pk, tr, c = highs[peak_i], lows[t], closes[i]
        if tr / pk - 1 > -crash_min:
            continue
        if c / tr - 1 < reb_min:
            continue
        if c >= pk:
            continue  # 已越前高=V完成段，右坡半路语义不成立
        held[i] = True
    return _first_confirmations(held)


def _box_levels(highs: list[float], lows: list[float], box_days: int
                ) -> tuple[list[int | None], list[int | None]]:
    """滑窗最值索引：top[i] = 窗口 [i-box_days+1, i]（含 i）high 最大值索引。

    调用方取 top[j-1] 即「j 之前 box_days 根（不含 j）」的箱体上沿；bot 同理。
    """
    top_full = _sliding_extreme_index(highs, box_days, maximum=True)
    bot_full = _sliding_extreme_index(lows, box_days, maximum=False)
    return top_full, bot_full


def _box_breakout_day(highs, lows, closes, top, bot, j, box_days, rng_max) -> int | None:
    """j 是否箱体突破日（收盘首次破沿）；返回箱顶索引作回踩参照，否则 None。"""
    if j < box_days + 1:
        return None
    ti, bi, tp = top[j - 1], bot[j - 1], top[j - 2]
    if ti is None or bi is None or tp is None:
        return None
    box_top, box_bot = highs[ti], lows[bi]
    if box_bot <= 0 or (box_top - box_bot) / box_bot > rng_max:
        return None
    if closes[j] <= box_top:
        return None
    if closes[j - 1] > highs[tp]:
        return None  # 昨日已在其箱顶上方：非首次破沿
    return ti


def box_breakout(highs: list[float], lows: list[float], closes: list[float],
                 p: dict) -> list[int]:
    """平台突破：N 日箱体收盘首次破上沿（见目录 description）。"""
    bd = int(p["box_days"])
    rng_max = float(p["box_range_pct"]) / 100.0
    margin = float(p["margin_pct"]) / 100.0
    top, bot = _box_levels(highs, lows, bd)
    held = [False] * len(closes)
    for i in range(bd + 1, len(closes)):
        ti = _box_breakout_day(highs, lows, closes, top, bot, i, bd, rng_max)
        if ti is None:
            continue
        if closes[i] <= highs[ti] * (1 + margin):
            continue
        held[i] = True
    return _first_confirmations(held)


def box_pullback(highs: list[float], lows: list[float], closes: list[float],
                 p: dict) -> list[int]:
    """箱体回踩不破：突破后回踩上沿且收盘守住（见目录 description）。"""
    bd = int(p["box_days"])
    rng_max = float(p["box_range_pct"]) / 100.0
    after = int(p["after_days"])
    touch = float(p["touch_pct"]) / 100.0
    hold = float(p["hold_pct"]) / 100.0
    n = len(closes)
    top, bot = _box_levels(highs, lows, bd)
    # 先按突破判定标出每个突破日及其箱顶（同平台突破口径，margin=0）
    breakout_top: list[int | None] = [None] * n
    for j in range(bd + 1, n):
        breakout_top[j] = _box_breakout_day(highs, lows, closes, top, bot, j, bd, rng_max)
    held = [False] * n
    for i in range(1, n):
        lo = max(i - after, bd + 1)
        ref = None
        for j in range(i - 1, lo - 1, -1):     # 最近一次突破
            if breakout_top[j] is not None:
                ref = breakout_top[j]
                break
        if ref is None:
            continue
        box_top = highs[ref]
        if lows[i] > box_top * (1 + touch):
            continue  # 没回到上沿区
        if closes[i] < box_top * (1 - hold):
            continue  # 收盘跌破上沿：回踩失败
        held[i] = True
    return _first_confirmations(held)


def new_high_yang(highs: list[float], lows: list[float], closes: list[float],
                  p: dict) -> list[int]:
    """N 日收盘新高长阳（形状近似，见目录 description）。"""
    hd = int(p["high_days"])
    yang = float(p["yang_pct"])
    pos_min = float(p["close_pos_min"])
    n = len(closes)
    prev_high = _sliding_extreme_index(closes, hd, maximum=True)
    held = [False] * n
    for i in range(1, n):
        pi = prev_high[i - 1]                  # 前 hd 根（不含 i）收盘最大值
        if i < hd or pi is None:
            continue
        if closes[i] <= closes[pi]:
            continue
        if (closes[i] / closes[i - 1] - 1) * 100 < yang:
            continue
        pos = _close_pos(highs, lows, closes, i)
        if pos is None or pos < pos_min:
            continue
        held[i] = True
    return _first_confirmations(held)


def decline_reversal_yang(highs: list[float], lows: list[float], closes: list[float],
                          p: dict) -> list[int]:
    """连续阴跌后长阳（缩量不可判的形状近似，见目录 description）。"""
    dd = int(p["down_days"])
    decl = float(p["decline_pct"])
    yang = float(p["yang_pct"])
    pos_min = float(p["close_pos_min"])
    n = len(closes)
    run = [0] * n                              # 连续收阴根数（收盘逐日走低）
    for i in range(1, n):
        run[i] = run[i - 1] + 1 if closes[i] < closes[i - 1] else 0
    held = [False] * n
    for i in range(dd + 1, n):
        if run[i - 1] < dd:
            continue
        base = closes[i - 1 - dd]
        if base <= 0 or (closes[i - 1] / base - 1) * 100 > -decl:
            continue
        if (closes[i] / closes[i - 1] - 1) * 100 < yang:
            continue
        pos = _close_pos(highs, lows, closes, i)
        if pos is None or pos < pos_min:
            continue
        held[i] = True
    return _first_confirmations(held)


PREDICATES: dict[str, Callable[[list, list, list, dict], list[int]]] = {
    "v_right_slope": v_right_slope,
    "box_breakout": box_breakout,
    "box_pullback": box_pullback,
    "new_high_yang": new_high_yang,
    "decline_reversal_yang": decline_reversal_yang,
}


# ---------------- 统计（纯函数，单测入口） ----------------

# 分桶 (lo, hi]：左开右闭；胜率口径 v>0 与 0%~1% 桶边界一致
_HISTOGRAM_BUCKETS: tuple[tuple[float, float, str], ...] = (
    (float("-inf"), -3.0, "≤-3%"),
    (-3.0, -1.0, "-3~-1%"),
    (-1.0, 0.0, "-1~0%"),
    (0.0, 1.0, "0~1%"),
    (1.0, 3.0, "1~3%"),
    (3.0, 5.0, "3~5%"),
    (5.0, float("inf"), ">5%"),
)


def summarize_returns(returns: list[float]) -> dict:
    """T+N 收益分布统计。胜率 = 收益>0 占比（缺失 T+N 不进本函数，分母语义在调用方）。"""
    n = len(returns)
    histogram = [{"label": label, "count": 0} for _, _, label in _HISTOGRAM_BUCKETS]
    for value in returns:
        for k, (lo, hi, _) in enumerate(_HISTOGRAM_BUCKETS):
            if lo < value <= hi:
                histogram[k]["count"] += 1
                break
    wins = sum(1 for v in returns if v > 0)
    return {
        "evaluable": n,
        "win_rate_pct": round(wins * 100 / n, 1) if n else None,
        "mean_pct": round(sum(returns) / n, 2) if n else None,
        "median_pct": round(statistics.median(returns), 2) if n else None,
        "histogram": histogram,
    }


def default_params(pattern_id: str) -> dict:
    """目录默认参数（测试/文档入口；未知 id 抛 PatternNotFound）。"""
    entry = PATTERNS.get(pattern_id)
    if entry is None:
        raise PatternNotFound(f"未知形态：{pattern_id}")
    return {sp["key"]: sp["default"] for sp in entry["params"]}


# ---------------- 日档读取（纯读：不建表、零上游） ----------------

def _latest_archive_date(conn) -> str | None:
    """日档最新交易日（compact）；表不存在/为空返回 None（降级，不建表）。"""
    try:
        row = conn.execute(
            "SELECT MAX(trade_date) AS d FROM stock_daily_archive"
        ).fetchone()
    except sqlite3.OperationalError:
        return None
    if row is None or not row["d"]:
        return None
    return str(row["d"])


def _load_scan_window(conn) -> tuple[list[str], dict[str, dict]]:
    """最近 SCAN_WINDOW_BARS 个交易日的全市场序列，按票聚合（行按日有序 → 组内有序）。"""
    try:
        date_rows = conn.execute(
            "SELECT DISTINCT trade_date FROM stock_daily_archive ORDER BY trade_date"
        ).fetchall()
    except sqlite3.OperationalError:
        return [], {}
    dates = [str(r["trade_date"]) for r in date_rows]
    if not dates:
        return [], {}
    window = dates[-min(SCAN_WINDOW_BARS, len(dates)):]
    rows = conn.execute(
        """SELECT trade_date, ts_code, high, low, close, adj_factor
           FROM stock_daily_archive WHERE trade_date >= ? ORDER BY trade_date""",
        (window[0],),
    ).fetchall()
    series: dict[str, dict] = {}
    for r in rows:
        s = series.setdefault(str(r["ts_code"]), {
            "dates": [], "high": [], "low": [], "close": [], "factor": []})
        s["dates"].append(str(r["trade_date"]))
        s["high"].append(r["high"])
        s["low"].append(r["low"])
        s["close"].append(r["close"])
        s["factor"].append(r["adj_factor"])
    return window, series


# ---------------- 扫描 ----------------

_scan_cache: dict[str, dict] = {}
_scan_cache_lock = threading.Lock()


def _parse_scan_request(query: Mapping[str, object]) -> tuple[dict, dict, int]:
    """解析/校验扫描请求 → (目录项, 生效参数, t)。未知形态 404 类；参数错误 422 类。"""
    pattern_id = str(query.get("pattern") or "").strip()
    if not pattern_id:
        raise InvalidScanParams("pattern 必填（目录见 /api/stocks/shape-hunter/patterns）")
    entry = PATTERNS.get(pattern_id)
    if entry is None:
        raise PatternNotFound(f"未知形态：{pattern_id}")

    t = T_DEFAULT
    raw_t = query.get("t")
    if raw_t is not None and str(raw_t).strip() != "":
        try:
            t_val = float(str(raw_t))
        except ValueError:
            t_val = float("nan")
        if not math.isfinite(t_val) or t_val != int(t_val):
            raise InvalidScanParams(f"t 必须是 {T_MIN}~{T_MAX} 的整数")
        t = int(t_val)
        if not T_MIN <= t <= T_MAX:
            raise InvalidScanParams(f"t 超出范围：{T_MIN}~{T_MAX}")

    specs = {sp["key"]: sp for sp in entry["params"]}
    params = {key: sp["default"] for key, sp in specs.items()}
    errors: list[str] = []
    for key in sorted(set(str(k) for k in query.keys()) - {"pattern", "t"}):
        spec = specs.get(key)
        if spec is None:
            errors.append(f"未知参数：{key}")
            continue
        raw = str(query.get(key))
        try:
            value = float(raw)
        except ValueError:
            errors.append(f"参数 {key} 不是数字：{raw!r}")
            continue
        if not math.isfinite(value):
            errors.append(f"参数 {key} 非有限值：{raw!r}")
            continue
        if spec["type"] == "int":
            if value != int(value):
                errors.append(f"参数 {key} 必须是整数：{raw!r}")
                continue
            value = int(value)
        params[key] = min(max(value, spec["min"]), spec["max"])   # 范围钳制
    if errors:
        raise InvalidScanParams("；".join(errors))
    return entry, params, t


def _scan_payload(entry: dict, params: dict, t: int, latest_compact: str | None,
                  stats: dict | None, histogram: list[dict], samples: list[dict],
                  coverage: dict, degraded_reasons: list[str], compute_ms: float) -> dict:
    """正常与降级共用一个构造器，保证字段同构（degraded parity spec）。"""
    return {
        "pattern": {"id": entry["id"], "name": entry["name"],
                    "description": entry["description"]},
        "params": dict(params),
        "t": t,
        "trade_date": compact_to_iso(latest_compact) if latest_compact else "",
        "stats": stats,
        "histogram": histogram,
        "samples": samples,
        "coverage": coverage,
        "compute_ms": compute_ms,
        "elapsed_ms": compute_ms,
        "cached": False,
        "degraded": ({
            "reason": degraded_reasons[0],
            "reasons": degraded_reasons,
            "sample_count": coverage["sample_count"],
            "min_samples": MIN_SAMPLES,
        } if degraded_reasons else None),
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
    }


def _coverage(symbols_total: int, excluded: int, invalid: int, scanned: int,
              window_dates: list[str], sample_count: int) -> dict:
    return {
        "symbols_total": symbols_total,
        "symbols_excluded": excluded,
        "symbols_skipped_invalid": invalid,
        "symbols_scanned": scanned,
        "bars_window": len(window_dates),
        "window_start": compact_to_iso(window_dates[0]) if window_dates else "",
        "sample_count": sample_count,
        "min_samples": MIN_SAMPLES,
        "source": "stock_daily_archive",
        "source_note": _SOURCE_NOTE,
        "universe_note": _UNIVERSE_NOTE,
    }


def _compute_scan(entry: dict, params: dict, t: int, latest_compact: str) -> dict:
    started = time.perf_counter()
    predicate = PREDICATES[entry["id"]]
    with closing(get_conn()) as conn:
        window_dates, series = _load_scan_window(conn)

    excluded = invalid = 0
    samples: list[dict] = []
    returns: list[float] = []
    pending = 0
    for code, s in series.items():
        sym = code.split(".")[0]
        if is_stock_excluded(sym):
            excluded += 1
            continue
        try:
            factors = [float(x) for x in s["factor"]]
            highs = [float(x) for x in s["high"]]
            lows = [float(x) for x in s["low"]]
            closes = [float(x) for x in s["close"]]
        except (TypeError, ValueError):
            invalid += 1
            continue
        if not factors or any(
            not math.isfinite(v) or v <= 0
            for v in [*factors, *highs, *lows, *closes]
        ):
            invalid += 1
            continue
        f_last = factors[-1]                   # #23 _qfq_series 同式：按窗口末日因子归一
        highs = [h * f / f_last for h, f in zip(highs, factors)]
        lows = [l * f / f_last for l, f in zip(lows, factors)]
        closes = [c * f / f_last for c, f in zip(closes, factors)]

        for i in predicate(highs, lows, closes, params):
            t0 = closes[i]
            if i + t < len(closes):
                ret = round((closes[i + t] / t0 - 1) * 100, 2)
                returns.append(ret)
            else:
                ret = None                     # 尾部确认日缺 T+N：不计分母
                pending += 1
            chg = (
                round((t0 / closes[i - 1] - 1) * 100, 2)
                if i >= 1 and closes[i - 1] > 0 else None
            )
            samples.append({
                "code": sym,
                "name": "",                    # 日档无名称，不伪造（coverage 注明）
                "confirm_date": compact_to_iso(s["dates"][i]),
                "confirm_chg_pct": chg,
                "t0_close": round(t0, 2),
                "ret_tn": ret,
            })

    samples.sort(key=lambda x: (x["confirm_date"], x["code"]), reverse=True)
    recent = samples[:RECENT_SAMPLES]
    coverage = _coverage(
        len(series), excluded, invalid,
        len(series) - excluded - invalid, window_dates, len(samples))

    sample_count = len(samples)
    if sample_count >= MIN_SAMPLES:
        summ = summarize_returns(returns)
        stats = {
            "sample_count": sample_count,
            "evaluable": summ["evaluable"],
            "pending": pending,
            "win_rate_pct": summ["win_rate_pct"],
            "mean_pct": summ["mean_pct"],
            "median_pct": summ["median_pct"],
        }
        histogram = summ["histogram"]
        degraded_reasons: list[str] = []
    else:
        stats = None
        histogram = []
        degraded_reasons = ["insufficient_samples"]

    compute_ms = round((time.perf_counter() - started) * 1000, 1)
    logger.info("shape_hunter_scan pattern=%s t=%d samples=%d degraded=%s ms=%s",
                entry["id"], t, sample_count, degraded_reasons or None, compute_ms)
    return _scan_payload(entry, params, t, latest_compact, stats, histogram,
                         recent, coverage, degraded_reasons, compute_ms)


def run_scan(query: Mapping[str, object]) -> dict:
    """扫描入口（API 直接调用）：解析校验 → 缓存查 → 计算缓存存 → payload。"""
    started = time.perf_counter()
    entry, params, t = _parse_scan_request(query)

    with closing(get_conn()) as conn:
        latest = _latest_archive_date(conn)
    if latest is None:
        coverage = _coverage(0, 0, 0, 0, [], 0)
        return _scan_payload(entry, params, t, None, None, [], [], coverage,
                             ["archive_empty"], 0.0)

    cache_key = "{pattern}|{params}|{t}|{date}".format(
        pattern=entry["id"], t=t, date=latest,
        params=",".join(f"{k}={params[k]}" for k in sorted(params)))
    with _scan_cache_lock:
        cached = _scan_cache.get(cache_key)
    if cached is not None:
        hit = dict(cached)
        hit["cached"] = True
        hit["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 1)
        return hit

    payload = _compute_scan(entry, params, t, latest)
    with _scan_cache_lock:
        if len(_scan_cache) >= MAX_CACHE_ENTRIES:
            _scan_cache.pop(next(iter(_scan_cache)))
        _scan_cache[cache_key] = dict(payload)
    return payload


def patterns_catalog() -> dict:
    """形态目录（id/名称/口径说明/参数 schema），与扫描口径说明同源。"""
    return {
        "patterns": [dict(entry, params=[dict(sp) for sp in entry["params"]])
                     for entry in PATTERNS.values()],
        "t_options": list(T_OPTIONS),
        "t_default": T_DEFAULT,
        "t_min": T_MIN,
        "t_max": T_MAX,
        "min_samples": MIN_SAMPLES,
        "source": "stock_daily_archive",
        "source_note": _SOURCE_NOTE,
        "universe_note": _UNIVERSE_NOTE,
    }
