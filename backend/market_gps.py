"""市场GPS：情绪相位罗盘 + 相似日推演（纯读旁路，零上游采集）。

定位（2026-10-01 立项，prd 01 市场GPS）：
- 相位权威源：market_pulse_history 判词列（emotion_phase / emotion_candidate /
  emotion_streak，由 market_verdict 判词链每日落库）。本模块只读复用，
  不复算 classify_emotion——相位判定单一事实源（code-reuse spec）。
- 相似日推演：13 维日特征在比较窗内 z-score → 等权欧氏距离 → Top5 →
  T+1/T+3 结果富化 + 姿态判词验收聚合。维度缺失显性透出（coverage /
  confidence / missing 标记），不补零、不伪造（market-source-degradation
  spec：fail-closed，不聚合低覆盖并集）。
- 只读 GET：不写任何引擎状态，无写闸需求。

数据边界：
- 特征全部读本地表；上证 T+1 涨跌幅走 tushare_client.get_index_daily 现有
  缓存封装（不新写裸 HTTP、不新增采集链路）。
- 判词验收（design.md 语义名「market_pulse_history 验收列」的真实落点）：
  该表没有验收结果列；大盘姿态判词由 market_verdict._record_posture_signal
  记入 radar_signals(signal_type='market_posture')，次日强势股溢价
  （next_day_return_pct）由 evaluate_posture_signals 结算——本模块读该表
  聚合，验收符号口径复用 decision_engine._audit_outcome（±0.5% 中性带）。

维度映射（design.md 语义名 → 真实列名，不符处按语义映射）：
  market_pulse_history（8 维）：涨停数=limit_up 跌停数=limit_down
    炸板率=zha_ban_rate 最高板=highest_board 连板数=multi_board_count
    晋级率=promotion_rate 涨跌比=up/(up+flat+down)*100 上涨占比（原始列为
    涨/平/跌家数计数，无现成比值列；口径与 market_verdict
    _metrics_from_overview 的 up_ratio 一致） 成交额分位=amount_percentile
  daily_regime_features（4 维）：承接档=open_reception 日内冲高=intraday_rally_pct
    尾盘回吐=tail_giveback_pct 节前窗口=pre_holiday_day
  market_main_fund_daily（1 维，2026-11-13 换源）：全市场主力净占比=main_net_ratio
    （Tushare moneyflow 主力净额÷四档买入合计，口径由 market_main_fund.net_ratio_by_date
    单点提供；原 daily_regime_features.main_net_yi 为重叠板块求和且仅 9/14 起有值，弃用）
"""
from __future__ import annotations

import bisect
import logging
import math
import sqlite3
import threading
import time
from contextlib import closing
from datetime import datetime

import market_main_fund
from db import get_conn
from market_verdict import PHASE_LABELS, SIGNAL_TYPE
from pyutil import to_float

logger = logging.getLogger(__name__)

# ---------------- 阈值与口径常量（集中定义，design.md 契约） ----------------
BAND_DAYS = 12                  # 相位带格数（近 12 个交易日）
TOP_K = 5                       # 相似日 Top N
MIN_SAMPLE_DAYS = 60            # 可用样本日下限，低于出 degraded 不出推演结论
CONFIRMED_DIMS = 10             # 查询/候选共同可用维度 ≥10 → confirmed
PARTIAL_DIMS = 6                # 6-9 → partial；<6 不出结果（查询日 <6 → degraded）
EXCLUDE_NEIGHBOR_DAYS = 2       # 排除查询日 ±N 个交易日（防相邻日自相似）
D_REF_PERCENTILE = 0.95         # 相似度分母 = 窗内候选距离的 95 分位
DEBOUNCE_DAYS = 2               # 进攻相位升级防抖天数（market_verdict._apply_debounce 同语义）
GPS_CACHE_TTL_SECONDS = 600     # 模块级 TTL 缓存 10min（与现有读接口一致）
SH_INDEX_CODE = "000001.SH"     # 上证指数（T+1 涨跌幅富化）
INDEX_DAILY_DAYS = 500          # 指数日线取数长度（覆盖回填目标 250 交易日 + 余量，定长防缓存键抖动）

# 13 维特征定义（key, 中文标签, 来源组）。v1 等权，见 DIM_WEIGHTS。
FEATURE_DIMS: tuple[tuple[str, str, str], ...] = (
    ("limit_up", "涨停数", "pulse"),
    ("limit_down", "跌停数", "pulse"),
    ("zha_ban_rate", "炸板率", "pulse"),
    ("highest_board", "最高板", "pulse"),
    ("multi_board_count", "连板数", "pulse"),
    ("promotion_rate", "晋级率", "pulse"),
    ("up_ratio", "涨跌比", "pulse"),
    ("amount_percentile", "成交额分位", "pulse"),
    ("open_reception", "承接档", "regime"),
    ("intraday_rally_pct", "日内冲高", "regime"),
    ("tail_giveback_pct", "尾盘回吐", "regime"),
    ("main_net_ratio", "全市场主力净占比", "fund"),
    ("pre_holiday_day", "节前窗口", "regime"),
)
DIM_KEYS = tuple(key for key, _, _ in FEATURE_DIMS)
DIM_LABELS = {key: label for key, label, _ in FEATURE_DIMS}
_DIM_SOURCE_TABLE = {
    "pulse": "market_pulse_history", "regime": "daily_regime_features", "fund": "market_main_fund_daily",
}

# v1 等权；后续做权重学习（判词验收命中率离线评估）只改这张表，结构预留。
DIM_WEIGHTS: dict[str, float] = {key: 1.0 for key in DIM_KEYS}

# 姿态判词验收方向（符号验收用）：防守=规避亏钱效应（bearish 证伪），
# 试错/进攻=验证赚钱效应（bullish 证伪）。姿态语义源 market_verdict._PHASE_TO_CLASS。
POSTURE_DIRECTION = {"defend": "bearish", "trial": "bullish", "attack": "bullish"}

# coverage 数据源说明（正常与降级响应同款：前端类型 source 为必填且降级态
# 也无条件渲染「数据源」小字——PRD R4 要求 coverage 说明不随降级消失）。
_COVERAGE_SOURCE = ["market_pulse_history", "daily_regime_features", "market_main_fund_daily", "index_daily"]
_COVERAGE_SOURCE_NOTE = (
    "特征=本地持久化表（零上游采集）；上证T+1涨跌幅=tushare index_daily 缓存；"
    "相位=market_pulse_history 判词列（market_verdict 权威源）"
)

_gps_cache: dict[str, tuple[float, dict]] = {}
_gps_cache_lock = threading.Lock()


def invalidate_gps_cache(trade_date: str | None = None) -> None:
    """清理 GPS 缓存（2026-12-08 Wave 4：17:25 主力资金落库后失效，防滞留旧判词缓存）。"""
    with _gps_cache_lock:
        if trade_date is None:
            _gps_cache.clear()
        else:
            for key in [k for k in _gps_cache if k == trade_date or k == ""]:
                _gps_cache.pop(key, None)


# ---------------- 本地表读取（缺表/缺列显性降级，不抛错） ----------------

_PULSE_BASE_COLUMNS = (
    "trade_date", "up", "flat", "down", "amount_percentile", "limit_up",
    "limit_down", "highest_board", "multi_board_count", "promotion_rate",
)
# zha_ban_rate 与判词列都是 market_verdict._EXTRA_PULSE_COLUMNS 补的扩展列，
# 老库可能没有：按 PRAGMA 实际列集裁剪 SELECT，缺列读作 None。
_PULSE_EXTRA_COLUMNS = (
    "zha_ban_rate", "emotion_phase", "emotion_phase_label",
    "emotion_candidate", "emotion_streak",
)


def _load_pulse_rows(conn) -> dict[str, dict]:
    available = {row[1] for row in conn.execute("PRAGMA table_info(market_pulse_history)")}
    if "trade_date" not in available:
        return {}
    cols = [c for c in _PULSE_BASE_COLUMNS + _PULSE_EXTRA_COLUMNS if c in available]
    rows = conn.execute(
        f"SELECT {', '.join(cols)} FROM market_pulse_history ORDER BY trade_date"
    ).fetchall()
    return {str(row["trade_date"]): dict(row) for row in rows}


def _load_regime_rows(conn) -> dict[str, dict]:
    """daily_regime_features 4 维（承接/冲高/回吐/节前窗口）。
    表不存在（未跑宽表 sync 的库）返回空：维度全缺，计入 coverage。"""
    try:
        rows = conn.execute(
            """SELECT trade_date, open_reception, intraday_rally_pct,
                      tail_giveback_pct, pre_holiday_day
               FROM daily_regime_features ORDER BY trade_date"""
        ).fetchall()
    except sqlite3.OperationalError:
        return {}
    return {str(row["trade_date"]): dict(row) for row in rows}


def _load_fund_rows(conn) -> dict[str, dict]:
    """主力净占比 1 维（Tushare 档）；表不存在/缺档日不出行，按缺维降级。"""
    return {d: {"main_net_ratio": v} for d, v in market_main_fund.net_ratio_by_date(conn).items()}


def _load_posture_signals() -> dict[str, dict]:
    """大盘姿态判词信号（验收数据源，见模块 docstring 的落点映射）。"""
    try:
        with closing(get_conn()) as conn:
            rows = conn.execute(
                "SELECT signal_date, stage, settled, next_day_return_pct "
                "FROM radar_signals WHERE signal_type=?",
                (SIGNAL_TYPE,),
            ).fetchall()
    except sqlite3.OperationalError:
        return {}
    return {str(row["signal_date"]): dict(row) for row in rows}


def assemble_day_features(pulse_rows: dict[str, dict],
                          regime_rows: dict[str, dict],
                          fund_rows: dict[str, dict]) -> dict[str, dict]:
    """两表特征装配为 {date: {dim: float|None}}。派生维（涨跌比）在此计算；
    缺失一律 None，不补零。纯函数（单测入口）。"""
    features: dict[str, dict] = {}
    for date, row in pulse_rows.items():
        up = to_float(row.get("up"))
        flat = to_float(row.get("flat"))
        down = to_float(row.get("down"))
        total = sum(v for v in (up, flat, down) if v is not None)
        up_ratio = round(up / total * 100, 2) if total and up is not None else None
        feats = {
            "limit_up": to_float(row.get("limit_up")),
            "limit_down": to_float(row.get("limit_down")),
            "zha_ban_rate": to_float(row.get("zha_ban_rate")),
            "highest_board": to_float(row.get("highest_board")),
            "multi_board_count": to_float(row.get("multi_board_count")),
            "promotion_rate": to_float(row.get("promotion_rate")),
            "up_ratio": up_ratio,
            "amount_percentile": to_float(row.get("amount_percentile")),
        }
        regime = regime_rows.get(date) or {}
        feats.update({
            "open_reception": to_float(regime.get("open_reception")),
            "intraday_rally_pct": to_float(regime.get("intraday_rally_pct")),
            "tail_giveback_pct": to_float(regime.get("tail_giveback_pct")),
            "pre_holiday_day": to_float(regime.get("pre_holiday_day")),
            "main_net_ratio": to_float((fund_rows.get(date) or {}).get("main_net_ratio")),
        })
        features[date] = feats
    return features


# ---------------- 相似日核心（纯函数，单测入口） ----------------

def standardize_window(features: dict[str, dict], dates: list[str]) -> dict[str, tuple[float, float]]:
    """比较窗（默认全量可用历史）内逐维 z-score 参数 {dim: (mean, std)}。
    样本 <2 或零方差的维不进表（剔除并计入 coverage）。"""
    stats: dict[str, tuple[float, float]] = {}
    for dim in DIM_KEYS:
        values = [
            float(features[d][dim]) for d in dates
            if features.get(d, {}).get(dim) is not None
        ]
        if len(values) < 2:
            continue
        mean = sum(values) / len(values)
        variance = sum((v - mean) ** 2 for v in values) / len(values)
        if variance <= 0:
            continue
        stats[dim] = (mean, math.sqrt(variance))
    return stats


def confidence_tier(common_dims: int) -> str | None:
    """共同可用维度分档：≥CONFIRMED_DIMS confirmed / ≥PARTIAL_DIMS partial /
    更低 None（不出结果，只允许标注）。"""
    if common_dims >= CONFIRMED_DIMS:
        return "confirmed"
    if common_dims >= PARTIAL_DIMS:
        return "partial"
    return None


def _weighted_distance(query: dict, candidate: dict, stats: dict) -> tuple[float | None, int]:
    """加权欧氏距离 d = sqrt(Σw·(z_q-z_c)²/Σw)，只取双方都可用且非零方差的维。
    返回 (distance, 共同维度数)；无共同维返回 (None, 0)。"""
    acc = 0.0
    total_weight = 0.0
    common = 0
    for dim, (mean, std) in stats.items():
        qv = query.get(dim)
        cv = candidate.get(dim)
        if qv is None or cv is None:
            continue
        diff = (qv - mean) / std - (cv - mean) / std
        weight = DIM_WEIGHTS.get(dim, 1.0)
        acc += weight * diff * diff
        total_weight += weight
        common += 1
    if not common or total_weight <= 0:
        return None, 0
    return math.sqrt(acc / total_weight), common


def _percentile_nearest(values: list[float], ratio: float) -> float | None:
    """最近邻法分位（与 market_verdict._percentile 同切法，去掉 fallback 语义）。"""
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round((len(ordered) - 1) * ratio)))
    return ordered[index]


def find_analogs(features: dict[str, dict], dates: list[str], query_date: str,
                 stats: dict | None = None) -> dict:
    """相似日最近邻：候选严格早于查询日（回看历史日时防未来数据泄入，决策
    工具语义），且排除查询日 ±EXCLUDE_NEIGHBOR_DAYS 邻近日（防相邻日自相似），
    距离升序 Top-K。

    返回 {query_dims, d_ref, candidates_evaluated, analogs:[{date, rank,
    distance, similarity, common_dims, confidence}]}。confidence=None 的候选
    （共同维度 <PARTIAL_DIMS）只计入 candidates_evaluated，不进结果。
    纯函数（不触库、不触网）。"""
    query = features.get(query_date)
    if query is None:
        return {"query_dims": 0, "d_ref": None, "candidates_evaluated": 0, "analogs": []}
    if stats is None:
        stats = standardize_window(features, dates)
    query_dims = sum(
        1 for dim in DIM_KEYS if dim in stats and query.get(dim) is not None
    )
    idx = dates.index(query_date)
    # 候选窗 = 查询日前全部交易日，再去掉紧邻 ±N 日：查询日当天与其后所有
    # 日期（含最新档）一律不参与比较——它们对回看视图是「未来」。
    candidates = dates[:max(0, idx - EXCLUDE_NEIGHBOR_DAYS)]
    scored: list[dict] = []
    for date in candidates:
        distance, common = _weighted_distance(query, features[date], stats)
        if distance is None:
            continue
        scored.append({"date": date, "distance": distance, "common_dims": common})
    d_ref = _percentile_nearest([s["distance"] for s in scored], D_REF_PERCENTILE)

    def similarity(distance: float) -> float:
        if d_ref is None:
            return 0.0
        if d_ref <= 0:
            return 1.0 if distance <= 0 else 0.0
        return round(max(0.0, 1.0 - distance / d_ref), 3)

    analogs = []
    for entry in sorted(scored, key=lambda s: (s["distance"], s["date"])):
        tier = confidence_tier(entry["common_dims"])
        if tier is None:
            continue
        entry = {**entry, "similarity": similarity(entry["distance"]), "confidence": tier}
        analogs.append(entry)
        if len(analogs) >= TOP_K:
            break
    for rank, entry in enumerate(analogs, start=1):
        entry["rank"] = rank
    return {
        "query_dims": query_dims,
        "d_ref": d_ref,
        "candidates_evaluated": len(scored),
        "analogs": analogs,
    }


# ---------------- 相位带（权威源 = market_pulse_history 判词列） ----------------

def _phase_cell(row: dict, date: str) -> dict:
    phase = str(row.get("emotion_phase") or "")
    if not phase:
        # 判词未落库（判词列覆盖前的老档 / 当日未生成）：显性 unknown，不伪造
        return {"date": date, "phase": None, "phase_label": None, "status": "unknown"}
    label = str(row.get("emotion_phase_label") or "") or PHASE_LABELS.get(phase, phase)
    cell = {"date": date, "phase": phase, "phase_label": label, "status": "confirmed"}
    candidate = str(row.get("emotion_candidate") or "")
    if candidate and candidate != phase:
        # 防抖挂起：生效相位仍是上一确认相位，新相位处候选态
        cell["status"] = "candidate"
        cell["candidate"] = candidate
        cell["candidate_label"] = PHASE_LABELS.get(candidate, candidate)
        cell["candidate_streak"] = int(row.get("emotion_streak") or 0)
    return cell


def build_phase_band(pulse_rows: dict[str, dict], dates: list[str],
                     query_date: str, band_days: int = BAND_DAYS) -> list[dict]:
    """近 N 交易日相位带（窗口以查询日收口；回看历史日不带出「未来」格子）。"""
    idx = dates.index(query_date)
    window = dates[max(0, idx + 1 - band_days): idx + 1]
    return [_phase_cell(pulse_rows.get(d) or {}, d) for d in window]


# ---------------- 判词验收（radar_signals 姿态信号） ----------------

def posture_verdict_outcome(signal: dict | None) -> str | None:
    """相似日姿态判词验收：hit/miss/neutral/pending；None=当日无判词记录。

    符号口径复用 decision_engine._audit_outcome（±0.5% 中性带、平不计
    分母）：premium=次日强势股溢价（radar_signals.next_day_return_pct）。
    """
    if not signal:
        return None
    direction = POSTURE_DIRECTION.get(str(signal.get("stage") or ""))
    if not direction:
        return None
    premium = to_float(signal.get("next_day_return_pct"))
    if premium is None or not int(signal.get("settled") or 0):
        return "pending"
    from decision_engine import _audit_outcome

    _hit, outcome = _audit_outcome(direction, premium)
    return {"hit": "hit", "miss": "miss", "flat": "neutral"}.get(outcome, "pending")


# ---------------- 结果富化 ----------------

def _index_daily_series(query_date: str) -> list[dict]:
    """上证日线（tushare_client.get_index_daily 现有缓存封装；失败返回空=显性缺失）。"""
    try:
        import tushare_client as tc

        records = tc.get_index_daily(SH_INDEX_CODE, days=INDEX_DAILY_DAYS, date_iso=query_date)
        return [r for r in (records or []) if r.get("close") is not None]
    except Exception:
        logger.exception("gps_index_daily_failed")
        return []


def _next_index_pct(series: list[dict], date_iso: str) -> tuple[float | None, bool]:
    """date_iso 次一交易日上证涨跌幅（%）。缺失返回 (None, True)。"""
    for i, bar in enumerate(series):
        if str(bar.get("date")) != date_iso:
            continue
        if i + 1 >= len(series):
            return None, True
        base = to_float(bar.get("close"))
        nxt = to_float(series[i + 1].get("close"))
        if base is None or nxt is None or not base:
            return None, True
        return round((nxt / base - 1) * 100, 2), False
    return None, True


def _forward_limit_change(features: dict[str, dict], dates: list[str],
                          date_iso: str, offset: int) -> int | None:
    """T+offset 交易日涨停数变化（交易日序列=market_pulse_history 落库日）。
    序列越界（最新档无次日）或任一侧缺值 → None。"""
    try:
        idx = dates.index(date_iso)
    except ValueError:
        return None
    j = idx + offset
    if j < 0 or j >= len(dates):
        return None
    current = to_float(features[date_iso].get("limit_up"))
    future = to_float(features[dates[j]].get("limit_up"))
    if current is None or future is None:
        return None
    return int(future - current)


def _forward_limit_down(features: dict[str, dict], dates: list[str],
                        date_iso: str, offset: int = 1) -> int | None:
    """T+offset 交易日跌停家数（2026-12-04 补：用于相似日次日跌停扩散风险证据）。
    序列越界或目标日缺值 → None，绝不补零。"""
    try:
        idx = dates.index(date_iso)
    except ValueError:
        return None
    j = idx + offset
    if j < 0 or j >= len(dates):
        return None
    val = to_float(features[dates[j]].get("limit_down"))
    return None if val is None else int(val)


# ---------------- 主入口 ----------------

def _resolve_query_date(dates: list[str], requested: str | None) -> str | None:
    """查询日落位：缺省=最新有档日；给定日期回退到 ≤ 该日的最新有档日
    （与现有行情接口「自动回退到最近交易日」同语义，但只用本地档，不触日历）。"""
    if not dates:
        return None
    if not requested:
        return dates[-1]
    if requested < dates[0]:
        return None
    return dates[bisect.bisect_right(dates, requested) - 1]


def _coverage_dims(features: dict[str, dict], dates: list[str],
                   query_date: str, stats: dict) -> list[dict]:
    """每维度覆盖情况透出（相似度口径显性：用了哪些维、各维覆盖多少）。"""
    total_days = len(dates) or 1
    dims: list[dict] = []
    for key, label, source in FEATURE_DIMS:
        present = [d for d in dates if features[d].get(key) is not None]
        if key in stats:
            drop_reason = None
        elif len(present) >= 2:
            drop_reason = "zero_variance"
        elif present:
            drop_reason = "insufficient_samples"
        else:
            drop_reason = "no_data"
        dims.append({
            "key": key,
            "label": label,
            "source": _DIM_SOURCE_TABLE[source],
            "query_available": features[query_date].get(key) is not None,
            "window_coverage_pct": round(len(present) / total_days * 100, 1),
            "drop_reason": drop_reason,
        })
    return dims


def _degraded_payload(reasons: list[str], sample_days: int, query_dims: int,
                      date_value: str, requested: str | None = None,
                      band: list[dict] | None = None,
                      today: dict | None = None, coverage_extra: dict | None = None) -> dict:
    """降级响应：HTTP 200 + 显性 degraded（不显示推演结论，样本数/缺失说明透出）。"""
    payload = {
        "date": date_value,
        "requested_date": requested,
        "phase_band": band or [],
        "today": today,
        "analogs": [],
        "verdict_stats": {"hit": 0, "miss": 0, "neutral": 0, "pending": 0, "evaluable": 0},
        "coverage": {
            "sample_days": sample_days,
            "dims_used": query_dims,
            "dims_total": len(DIM_KEYS),
            "source": _COVERAGE_SOURCE,
            "source_note": _COVERAGE_SOURCE_NOTE,
            **(coverage_extra or {}),
        },
        "degraded": {
            "reason": reasons[0],
            "reasons": reasons,
            "sample_days": sample_days,
            "query_dims_available": query_dims,
            "min_sample_days": MIN_SAMPLE_DAYS,
            "min_query_dims": PARTIAL_DIMS,
        },
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
    }
    return payload


def is_intraday_partial(resolved: str, requested: str | None,
                        now: datetime) -> bool:
    """查询日是否「今日且未收盘」的盘中半日态（纯函数，单测入口）。

    仅默认查询与显式查今日时适用（历史日回看的特征已定型，不受影响）；
    15:05（收盘快照缓冲后）视为全日。"""
    if requested and requested != resolved:
        return False
    return resolved == now.strftime("%Y-%m-%d") and now.hour * 60 + now.minute < 15 * 60 + 5


def get_market_gps(date_iso: str | None = None) -> dict:
    """市场GPS主入口：相位带 + 相似日 Top5 + 判词验收聚合 + coverage。

    只读本地表 + tushare index_daily 缓存封装；历史不足 / 查询日覆盖过低 /
    无可比较日时返回 HTTP 200 的显性 degraded payload（不伪造空成功）。
    """
    requested = (date_iso or "").strip() or None
    with closing(get_conn()) as conn:
        pulse_rows = _load_pulse_rows(conn)
        regime_rows = _load_regime_rows(conn)
        fund_rows = _load_fund_rows(conn)
    dates = sorted(pulse_rows)
    if not dates:
        return _degraded_payload(["no_data"], 0, 0, requested or "", requested)
    resolved = _resolve_query_date(dates, requested)
    if resolved is None:
        return _degraded_payload(["no_data_for_date"], 0, 0, requested or "", requested)

    cache_key = f"{requested or '-'}:{resolved}"
    with _gps_cache_lock:
        cached = _gps_cache.get(cache_key)
    if cached and time.monotonic() - cached[0] < GPS_CACHE_TTL_SECONDS:
        return cached[1]

    features = assemble_day_features(pulse_rows, regime_rows, fund_rows)
    band = build_phase_band(pulse_rows, dates, resolved)
    today_feats = features.get(resolved) or {}
    today_ld = to_float(today_feats.get("limit_down"))
    today = {
        **band[-1],
        "debounce_days": DEBOUNCE_DAYS,
        "limit_down": None if today_ld is None else int(today_ld),
        "main_net_ratio": to_float(today_feats.get("main_net_ratio")),
    }
    # 标准化窗口=查询日之前（2026-10-08 审查 P2-6 修复）：此前用全量 dates
    # （含查询日之后），z-score 的 mean/std 泄漏未来分布——候选窗挡住了未来
    # 样本，标准化参数却随未来数据漂移，回看历史日时 Top5 排名与 similarity
    # 失真。窗口与 find_analogs 候选窗 / sample_days 口径统一。
    stats = standardize_window(features, dates[:dates.index(resolved)])

    # 可用样本日 = 严格早于查询日、自身特征足以出结果的交易日（≥PARTIAL_DIMS
    # 维可用）。与 find_analogs 的候选窗同语义：查询日之后的日期对回看视图是
    # 「未来」，不得计入样本量（否则回看早段历史时 coverage 虚高）。
    sample_days = sum(
        1 for d in dates[:dates.index(resolved)]
        if sum(1 for k in DIM_KEYS if features[d].get(k) is not None) >= PARTIAL_DIMS
    )
    result = find_analogs(features, dates, resolved, stats)
    query_dims = result["query_dims"]

    reasons: list[str] = []
    if sample_days < MIN_SAMPLE_DAYS:
        reasons.append("insufficient_samples")
    if query_dims < PARTIAL_DIMS:
        reasons.append("query_coverage_low")
    # 盘中半日特征冒充完整日（2026-10-08 审查 P3#4）：查询日=今天且未收盘，
    # pulse 的 live 行是半日演化值，与历史全日特征等权比较会系统性偏向弱日
    # 样本——degraded 显性标注，收盘后（15:05）自动恢复正常推演。
    from zoneinfo import ZoneInfo

    if is_intraday_partial(resolved, requested, datetime.now(ZoneInfo("Asia/Shanghai"))):
        reasons.append("intraday_partial")
    if not reasons and not result["analogs"]:
        reasons.append("no_comparable_days")

    coverage = {
        "sample_days": sample_days,
        "candidates_evaluated": result["candidates_evaluated"],
        "dims_used": query_dims,
        "dims_total": len(DIM_KEYS),
        "dims": _coverage_dims(features, dates, resolved, stats),
        "d_ref": result["d_ref"],
        "source": _COVERAGE_SOURCE,
        "source_note": _COVERAGE_SOURCE_NOTE,
    }
    if reasons:
        payload = _degraded_payload(
            reasons, sample_days, query_dims, resolved, requested, band, today,
            {"candidates_evaluated": result["candidates_evaluated"], "dims": coverage["dims"]},
        )
    else:
        signals = _load_posture_signals()
        index_series = _index_daily_series(resolved)
        counts = {"hit": 0, "miss": 0, "neutral": 0, "pending": 0}
        analogs = []
        for entry in result["analogs"]:
            date = entry["date"]
            outcome = posture_verdict_outcome(signals.get(date))
            if outcome in counts:
                counts[outcome] += 1
            t1_index_chg, t1_missing = _next_index_pct(index_series, date)
            row = pulse_rows.get(date) or {}
            phase = str(row.get("emotion_phase") or "") or None
            day_feats = features.get(date) or {}
            day_ld = to_float(day_feats.get("limit_down"))
            analogs.append({
                "date": date,
                "rank": entry["rank"],
                "similarity": entry["similarity"],
                "distance": entry["distance"],
                "common_dims": entry["common_dims"],
                "confidence": entry["confidence"],
                "phase": phase,
                "phase_label": (
                    str(row.get("emotion_phase_label") or "") or PHASE_LABELS.get(phase or "", phase)
                ) if phase else None,
                "limit_down": None if day_ld is None else int(day_ld),
                "main_net_ratio": to_float(day_feats.get("main_net_ratio")),
                "t1_limit_change": _forward_limit_change(features, dates, date, 1),
                "t3_limit_change": _forward_limit_change(features, dates, date, 3),
                "t1_limit_down": _forward_limit_down(features, dates, date, 1),
                "t1_index_chg": t1_index_chg,
                "t1_index_missing": t1_missing,
                "verdict": outcome,
            })
        payload = {
            "date": resolved,
            "requested_date": requested,
            "phase_band": band,
            "today": today,
            "analogs": analogs,
            "verdict_stats": {
                **counts,
                "evaluable": counts["hit"] + counts["miss"],
            },
            "coverage": coverage,
            "degraded": None,
            "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        }

    with _gps_cache_lock:
        _gps_cache[cache_key] = (time.monotonic(), payload)
    return payload
