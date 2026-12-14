# -*- coding: utf-8 -*-
"""选股跟踪单源实证法庭与交易可执行性显微镜（2026-12-09 深度重构）。

设计原则（做深不做大）：
1. 单一事实源：前端选股跟踪页（/api/screeners/court*）与离线审计脚本
   （scripts/edge_audit.py）强制共用同一套样本资格、成本扣除、交易日聚类
   Bootstrap、多重检验校正与硬门槛裁决内核，消除同一页面多套裁判分裂。
2. 严守只读与防泄漏：所有计算函数仅接收注入的 sqlite3.Connection，完全兼容
   mode=ro 只读连接，不建表、不写库、不联网；日档覆盖严格校验目标交易日
   <= archive_max_date，绝不在停更日之后静默截断窗口。
3. 除权不变与同基线铁律：
   - 盘中 MFE/MAE 使用同日 high/close 与 low/close 比例乘以 (1 + day_return/100)，
     同日 adj_factor 精确抵消，100% 除权不变、不伪造 open。
   - 反事实全市场等权基准显式采用 basis="t0_close"（同票 t0_close 收益减
     全市场等权 t0_close 收益），绝不与 t1_open 收益错位相减。
   - minute_bar_archive 仅覆盖抽样与自选池，只报真实覆盖率、禁止外推。
"""
from __future__ import annotations

import hashlib
import json
import math
import sqlite3
import subprocess
import threading
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np

from screener_metrics import exclusion_reason, has_scan_batches_table, in_scope

# ---------------------------------------------------------------------------
# 单源常量（前端法庭与 scripts/edge_audit.py 共享）
# ---------------------------------------------------------------------------
COSTS: tuple[float, ...] = (0.1, 0.2, 0.3)
DEFAULT_COST: float = 0.2
MIN_N: int = 50
MIN_DAYS: int = 20
BOOT: int = 10000
SEED: int = 20261103
CONTRACT_VERSION: str = "court-v1"
HIGH_OPEN_CHASE_PCT: float = 5.0
DEFAULT_STOP_LOSS_PCT: float = -5.0
STOP_LOSS_LEVELS: tuple[float, ...] = (-3.0, -5.0, -7.0)
RECON_MIN_TRADES: int = 30
RECON_TOLERANCE_PCT: float = 0.3

_CACHE_LOCK = threading.Lock()
_COURT_CACHE: dict[tuple, tuple[tuple, dict[str, Any]]] = {}
_CODE_HASH_CACHE: str | None = None


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=? LIMIT 1",
        (name,),
    ).fetchone()
    return row is not None


def _norm_code6(symbol: str | None) -> str:
    s = str(symbol or "").strip().upper()
    if "." in s:
        s = s.split(".", 1)[0]
    digits = "".join(ch for ch in s if ch.isdigit())
    return digits[:6] if len(digits) >= 6 else digits


def _code6_to_ts_candidates(code6: str) -> tuple[str, ...]:
    if not code6 or len(code6) != 6:
        return ()
    if code6.startswith(("6", "9")):
        return (f"{code6}.SH", f"{code6}.BJ")
    if code6.startswith(("0", "3")):
        return (f"{code6}.SZ",)
    if code6.startswith(("4", "8")):
        return (f"{code6}.BJ", f"{code6}.SZ")
    return (f"{code6}.SH", f"{code6}.SZ", f"{code6}.BJ")


def _is_main_universe_ts(ts_code: str) -> bool:
    """剔除科创(688)与北交(4/8/920)，与选股器主宇宙口径对齐。"""
    if not ts_code or len(ts_code) < 6:
        return False
    if ts_code.endswith(".BJ"):
        return False
    code6 = ts_code[:6]
    if code6.startswith(("688", "689", "4", "8", "920")):
        return False
    return True


def _limit_down_threshold(code6: str) -> float:
    return -19.5 if code6.startswith(("300", "301", "688", "689")) else -9.5


def _parse_json_float_list(raw: Any) -> list[float | None]:
    if not raw:
        return []
    try:
        arr = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return []
    if not isinstance(arr, list):
        return []
    out: list[float | None] = []
    for item in arr:
        if item is None:
            out.append(None)
        else:
            try:
                out.append(float(item))
            except (TypeError, ValueError):
                out.append(None)
    return out


def _git_short_hash() -> str:
    global _CODE_HASH_CACHE
    if _CODE_HASH_CACHE is not None:
        return _CODE_HASH_CACHE
    try:
        root = Path(__file__).resolve().parent.parent
        res = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
        val = res.stdout.strip()
        _CODE_HASH_CACHE = val if res.returncode == 0 and val else "unknown"
    except Exception:
        _CODE_HASH_CACHE = "unknown"
    return _CODE_HASH_CACHE


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _norm_ppf(p: float) -> float:
    """Acklam 近似标准正态分位函数（误差 < 1.15e-9，零 scipy 依赖）。"""
    p = min(max(float(p), 1e-12), 1.0 - 1e-12)
    a = (
        -3.969683028665376e01, 2.209460984245205e02,
        -2.759285104469687e02, 1.383577518672690e02,
        -3.066479806614716e01, 2.506628277459239e00,
    )
    b = (
        -5.447609879822406e01, 1.615858368580409e02,
        -1.556989798598866e02, 6.680131188771972e01,
        -1.328068155288572e01,
    )
    c = (
        -7.784894002430293e-03, -3.223964580411365e-01,
        -2.400758277161838e00, -2.549732539343734e00,
        4.374664141464968e00, 2.938163982698783e00,
    )
    d = (
        7.784695709041462e-03, 3.224671290700398e-01,
        2.445134137142996e00, 3.754408661907416e00,
    )
    plow = 0.02425
    phigh = 1.0 - plow
    if p < plow:
        q = math.sqrt(-2.0 * math.log(p))
        return (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / (
            ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q) + 1.0
        )
    if p <= phigh:
        q = p - 0.5
        r = q * q
        return (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5]) * q / (
            (((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r) + 1.0
        )
    q = math.sqrt(-2.0 * math.log(1.0 - p))
    return -(((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / (
        ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q) + 1.0
    )


# ---------------------------------------------------------------------------
# 1. 核心统计推断引擎（与 scripts/edge_audit.py 单源共享）
# ---------------------------------------------------------------------------

def cluster_arrays(
    pairs: list[tuple[str, float]],
    cost: float = DEFAULT_COST,
) -> tuple[list[str], np.ndarray, np.ndarray]:
    """按交易日聚合净收益和与笔数，按日期升序返回。"""
    sums: dict[str, float] = defaultdict(float)
    counts: dict[str, int] = defaultdict(int)
    for day, value in pairs:
        sums[str(day)] += float(value) - float(cost)
        counts[str(day)] += 1
    days = sorted(sums)
    return (
        days,
        np.array([sums[d] for d in days], dtype=float),
        np.array([counts[d] for d in days], dtype=float),
    )


def cluster_ci(
    sums: np.ndarray,
    counts: np.ndarray,
    alpha: float,
    *,
    boot: int = BOOT,
    seed: int = SEED,
) -> tuple[float, float]:
    """按交易日聚类 Bootstrap 置信区间（固定种子可复现）。"""
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(sums), size=(boot, len(sums)))
    means = sums[idx].sum(axis=1) / counts[idx].sum(axis=1)
    return float(np.quantile(means, alpha / 2.0)), float(np.quantile(means, 1.0 - alpha / 2.0))


def stationary_block_ci(
    day_means: np.ndarray,
    alpha: float = 0.05,
    *,
    avg_block: float = 3.0,
    boot: int = BOOT,
    seed: int = SEED + 17,
) -> tuple[float, float]:
    """Politis-Romano Stationary Block Bootstrap，处理多日情绪周期自相关。"""
    t = len(day_means)
    if t < 2:
        val = float(day_means[0]) if t == 1 else 0.0
        return val, val
    p_restart = min(max(1.0 / max(avg_block, 1.0), 1e-6), 1.0)
    rng = np.random.default_rng(seed)
    starts = rng.integers(0, t, size=(boot, t))
    restarts = rng.random((boot, t)) < p_restart
    restarts[:, 0] = True
    idx = np.empty((boot, t), dtype=np.int64)
    idx[:, 0] = starts[:, 0]
    for col in range(1, t):
        cont = (idx[:, col - 1] + 1) % t
        idx[:, col] = np.where(restarts[:, col], starts[:, col], cont)
    means = day_means[idx].mean(axis=1)
    return float(np.quantile(means, alpha / 2.0)), float(np.quantile(means, 1.0 - alpha / 2.0))


def cluster_p_value(
    sums: np.ndarray,
    counts: np.ndarray,
    *,
    boot: int = BOOT,
    seed: int = SEED + 31,
) -> float:
    """零假设中心化（H0: 期望=0）的交易日聚类双侧经验 p 值。"""
    total_count = float(counts.sum())
    if len(sums) < 2 or total_count <= 0:
        return 1.0
    obs = float(sums.sum()) / total_count
    centered_sums = sums - obs * counts
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(sums), size=(boot, len(sums)))
    null_means = centered_sums[idx].sum(axis=1) / counts[idx].sum(axis=1)
    extreme = int(np.sum(np.abs(null_means) >= abs(obs) - 1e-12))
    return float((extreme + 1) / (boot + 1))


def benjamini_hochberg(p_values: list[float | None]) -> list[float | None]:
    """Benjamini-Hochberg FDR 校正 q 值（保留原索引与 None 位置）。"""
    indexed = [(i, float(p)) for i, p in enumerate(p_values) if p is not None]
    m = len(indexed)
    out: list[float | None] = [None] * len(p_values)
    if m == 0:
        return out
    indexed.sort(key=lambda kv: kv[1])
    q_sorted = [0.0] * m
    running_min = 1.0
    for rank_rev in range(m - 1, -1, -1):
        rank = rank_rev + 1
        raw_q = indexed[rank_rev][1] * m / rank
        running_min = min(running_min, raw_q, 1.0)
        q_sorted[rank_rev] = running_min
    for (orig_idx, _), q in zip(indexed, q_sorted):
        out[orig_idx] = round(q, 4)
    return out


def deflated_sharpe_ratio(day_means: np.ndarray, n_trials: int) -> float | None:
    """Bailey & López de Prado (2014) 闭式 Deflated Sharpe Ratio (0~1 概率)。"""
    t = len(day_means)
    if t < 5:
        return None
    mean = float(np.mean(day_means))
    sd = float(np.std(day_means, ddof=1))
    if sd <= 1e-12:
        return None
    sr = mean / sd
    z = (day_means - mean) / sd
    skew = float(np.mean(z ** 3))
    kurt = float(np.mean(z ** 4))  # 原始峰度（正态=3）
    n = max(1, int(n_trials))
    if n <= 1:
        sr0 = 0.0
    else:
        euler_gamma = 0.5772156649
        z1 = _norm_ppf(1.0 - 1.0 / n)
        z2 = _norm_ppf(1.0 - 1.0 / (n * math.e))
        # 零假设下每日 SR 的横截面标准差约为 1 / sqrt(T - 1)
        sr0 = ((1.0 - euler_gamma) * z1 + euler_gamma * z2) / math.sqrt(max(t - 1, 1))
    var_factor = 1.0 - skew * sr + ((kurt - 1.0) / 4.0) * (sr ** 2)
    if var_factor <= 1e-12:
        return None
    sigma_sr = math.sqrt(var_factor / max(t - 1, 1))
    return round(_norm_cdf((sr - sr0) / sigma_sr), 4)


def needed_days(sums: np.ndarray, counts: np.ndarray) -> int | None:
    """区间下/上限越过 0 约需的独立交易日数（按日均值方差粗估）。"""
    if len(sums) < 2:
        return None
    day_means = sums / counts
    mean = float(sums.sum() / counts.sum())
    sd = float(day_means.std(ddof=1))
    if abs(mean) <= 1e-12 or sd <= 1e-12:
        return None
    return int(np.ceil((1.96 * sd / abs(mean)) ** 2))


def compute_pair_stats(
    pairs: list[tuple[str, float]],
    cost: float = DEFAULT_COST,
    n_tests: int = 1,
    *,
    boot: int = BOOT,
    seed: int = SEED,
) -> dict[str, Any]:
    """单源统计计算：同时满足 scripts/edge_audit.py 与前端实证法庭。"""
    v = np.asarray([float(p[1]) for p in pairs], dtype=float) - float(cost)
    n = len(v)
    out: dict[str, Any] = {"n": n}
    if n < 2:
        return out
    _, sums, counts = cluster_arrays(pairs, cost)
    days = len(sums)
    out["days"] = days
    if days < 2:
        return out
    day_means = sums / counts
    wins, losses = v[v > 0], v[v <= 0]
    lo, hi = cluster_ci(sums, counts, 0.05, boot=boot, seed=seed)
    blo, bhi = cluster_ci(sums, counts, 0.05 / max(1, int(n_tests)), boot=boot, seed=seed)
    block_lo, block_hi = stationary_block_ci(day_means, 0.05, avg_block=3.0, boot=boot, seed=seed + 17)
    p_val = cluster_p_value(sums, counts, boot=boot, seed=seed + 31)

    v_sorted = np.sort(v)
    # 去妖股稳健期望：n>=10 时剔除前 5%（至少 1 笔）最高极端正收益
    trimmed_mean: float | None = None
    if n >= 10:
        drop_k = max(1, int(math.floor(n * 0.05)))
        if n - drop_k >= 1:
            trimmed_mean = float(v_sorted[:-drop_k].mean())

    tail_k = max(1, int(math.ceil(n * 0.05)))
    cvar5 = float(v_sorted[:tail_k].mean())

    pos_sum = float(wins.sum()) if len(wins) else 0.0
    if len(wins) >= 1 and pos_sum > 1e-12:
        top3_sum = float(np.sort(wins)[-3:].sum())
        top3_share_pct = round(min(top3_sum / pos_sum * 100.0, 100.0), 1)
    else:
        top3_share_pct = None

    sd_v = float(np.std(v, ddof=1)) if n >= 3 else 0.0
    skew = float(np.mean(((v - float(v.mean())) / sd_v) ** 3)) if sd_v > 1e-12 else None

    out.update(
        mean=float(v.mean()),
        day_mean=float(day_means.mean()),
        median=float(np.median(v)),
        lo=lo,
        hi=hi,
        blo=blo,
        bhi=bhi,
        block_lo=block_lo,
        block_hi=block_hi,
        p_value=round(p_val, 4),
        win=float(len(wins) / n * 100.0),
        avg_win=float(wins.mean()) if len(wins) else None,
        avg_loss=float(losses.mean()) if len(losses) else None,
        needed=needed_days(sums, counts),
        trimmed_mean=trimmed_mean,
        cvar5=cvar5,
        top3_share_pct=top3_share_pct,
        skew=round(skew, 3) if skew is not None else None,
        dsr=deflated_sharpe_ratio(day_means, max(1, int(n_tests))),
    )
    if out["avg_win"] is not None and out["avg_loss"]:
        out["payoff"] = float(out["avg_win"]) / abs(float(out["avg_loss"]))
    return out


def audit_verdict(st: dict[str, Any], lo: str = "lo", hi: str = "hi") -> str:
    """兼容 scripts/edge_audit.py 与 tests/test_radar_ledger_v3.py 的严格裁决字串。"""
    if st.get("n", 0) < MIN_N or st.get("days", 0) < MIN_DAYS or lo not in st:
        return "样本不足"
    if st[lo] > 0:
        return "有 edge"
    if st[hi] < 0:
        return "该退役"
    return "证据不足"


def court_verdict(st: dict[str, Any]) -> dict[str, Any]:
    """法庭结构化裁决（前端硬锁与单源裁判使用）。"""
    n = int(st.get("n") or 0)
    days = int(st.get("days") or 0)
    if n < MIN_N or days < MIN_DAYS or "lo" not in st:
        return {
            "code": "insufficient",
            "label": "样本不足·锁死",
            "locked": True,
            "reason": f"需同时满足 n≥{MIN_N} 且 交易日≥{MIN_DAYS}（当前 {n} 笔 / {days} 日）",
        }
    blo = float(st["blo"])
    lo = float(st["lo"])
    hi = float(st["hi"])
    trimmed = st.get("trimmed_mean")
    if blo > 0 and trimmed is not None and trimmed > 0:
        return {
            "code": "strong_edge",
            "label": "强证有Edge",
            "locked": False,
            "reason": "通过多重检验校正且剔除前5%极值后净期望仍为正",
        }
    if lo > 0:
        tail_warn = "（注意：剔除前5%极值后期望转负）" if (trimmed is not None and trimmed <= 0) else ""
        return {
            "code": "prelim_edge",
            "label": "初步有Edge",
            "locked": False,
            "reason": f"聚类95%区间下界>0，但尚未通过全家族多重检验校正{tail_warn}",
        }
    if hi < 0:
        return {
            "code": "retire",
            "label": "证伪·该退役",
            "locked": False,
            "reason": "扣成本后聚类95%区间上界<0，统计显著负期望",
        }
    return {
        "code": "inconclusive",
        "label": "证据不足",
        "locked": False,
        "reason": "聚类95%区间跨越0，无法排除纯随机波动",
    }


# ---------------------------------------------------------------------------
# 2. 原始底表微观结构（MFE/MAE、执行损耗瀑布、同基线等权反事实）
# ---------------------------------------------------------------------------

def _load_archive_calendar(conn: sqlite3.Connection) -> list[str]:
    if not _table_exists(conn, "stock_daily_archive"):
        return []
    rows = conn.execute(
        "SELECT DISTINCT trade_date FROM stock_daily_archive ORDER BY trade_date"
    ).fetchall()
    return [str(r[0]) for r in rows if r[0]]


def _load_minute_coverage_set(conn: sqlite3.Connection) -> set[tuple[str, str]]:
    """返回 {(trade_date_iso, code6)} 集合（不解压 blob，毫秒级）。"""
    if not _table_exists(conn, "minute_bar_archive"):
        return set()
    rows = conn.execute(
        "SELECT trade_date, code FROM minute_bar_archive"
    ).fetchall()
    return {(str(r[0]), _norm_code6(r[1])) for r in rows if r[0] and r[1]}


def _fetch_archive_bars_for_picks(
    conn: sqlite3.Connection,
    needed_dates: set[str],
    needed_ts: set[str],
) -> dict[tuple[str, str], tuple[float, float, float, float]]:
    """仅查实际涉及的 (trade_date, ts_code) 索引键，返回 {(td, ts): (high, low, close, adj)}。"""
    if not needed_dates or not needed_ts or not _table_exists(conn, "stock_daily_archive"):
        return {}
    date_list = sorted(needed_dates)
    ts_list = sorted(needed_ts)
    out: dict[tuple[str, str], tuple[float, float, float, float]] = {}
    # 分块避免 SQLite 999 变量上限
    ts_chunk_size = 400
    date_chunk_size = 120
    for di in range(0, len(date_list), date_chunk_size):
        d_chunk = date_list[di:di + date_chunk_size]
        d_ph = ",".join("?" for _ in d_chunk)
        for ti in range(0, len(ts_list), ts_chunk_size):
            t_chunk = ts_list[ti:ti + ts_chunk_size]
            t_ph = ",".join("?" for _ in t_chunk)
            sql = (
                f"SELECT trade_date, ts_code, high, low, close, adj_factor "
                f"FROM stock_daily_archive "
                f"WHERE trade_date IN ({d_ph}) AND ts_code IN ({t_ph})"
            )
            for td, ts, hi, lo, cl, adj in conn.execute(sql, (*d_chunk, *t_chunk)).fetchall():
                if hi and lo and cl and adj and hi > 0 and lo > 0 and cl > 0 and adj > 0:
                    out[(str(td), str(ts))] = (float(hi), float(lo), float(cl), float(adj))
    return out


def _compute_ew_market_returns(
    conn: sqlite3.Connection,
    date_pairs: set[tuple[str, str]],
) -> dict[tuple[str, str], float]:
    """计算每个 (T0_compact, TN_compact) 对的全市场主宇宙等权 t0_close 收益（%）。

    单股收益截尾 [-35%, +50%] 防脏点；严格只做只读查询。
    """
    if not date_pairs or not _table_exists(conn, "stock_daily_archive"):
        return {}
    all_dates = sorted({d for pair in date_pairs for d in pair})
    by_date: dict[str, dict[str, float]] = {d: {} for d in all_dates}
    chunk_size = 60
    for i in range(0, len(all_dates), chunk_size):
        chunk = all_dates[i:i + chunk_size]
        ph = ",".join("?" for _ in chunk)
        sql = (
            f"SELECT trade_date, ts_code, close, adj_factor "
            f"FROM stock_daily_archive WHERE trade_date IN ({ph}) "
            f"AND close > 0 AND adj_factor > 0"
        )
        for td, ts, cl, adj in conn.execute(sql, chunk).fetchall():
            ts_s = str(ts)
            if _is_main_universe_ts(ts_s):
                by_date[str(td)][ts_s] = float(cl) * float(adj)

    result: dict[tuple[str, str], float] = {}
    for d0, dn in sorted(date_pairs):
        m0 = by_date.get(d0)
        mn = by_date.get(dn)
        if not m0 or not mn:
            continue
        common = m0.keys() & mn.keys()
        if len(common) < 2:
            continue
        rets = []
        for ts in common:
            p0 = m0[ts]
            pn = mn[ts]
            if p0 > 0 and pn > 0:
                r = (pn / p0 - 1.0) * 100.0
                if -35.0 <= r <= 50.0:
                    rets.append(r)
        if rets:
            result[(d0, dn)] = float(np.mean(rets))
    return result


def _build_microstructure_and_counterfactual(
    conn: sqlite3.Connection,
    live_picks_by_sid: dict[int, list[dict[str, Any]]],
    unbuyable_counts_by_sid: dict[int, int],
    *,
    cost: float,
    stop_loss_pct: float,
    boot: int,
) -> tuple[dict[int, dict[str, Any]], dict[int, dict[str, Any]], str | None]:
    """统一计算各器的执行损耗瀑布、MFE/MAE 路径风险与同基线 t0_close 等权反事实基准。"""
    archive_dates = _load_archive_calendar(conn)
    archive_max_date = archive_dates[-1] if archive_dates else None
    date_to_idx = {d: i for i, d in enumerate(archive_dates)}
    minute_set = _load_minute_coverage_set(conn)

    # 第一遍：收集所需 (trade_date, ts_code) 与 (T0, TN) 日期对
    needed_dates: set[str] = set()
    needed_ts: set[str] = set()
    ew_pairs: set[tuple[str, str]] = set()
    pick_plans: dict[int, list[dict[str, Any]]] = defaultdict(list)

    for sid, rows in live_picks_by_sid.items():
        for r in rows:
            code6 = _norm_code6(r["symbol"])
            sig_iso = str(r["entry_trade_date"] or r["pick_date"] or "")
            sig_compact = sig_iso.replace("-", "")
            day_rets = _parse_json_float_list(r["day_returns"])
            end_ret = float(r["end_return_pct"])
            t0_idx = date_to_idx.get(sig_compact)
            target_dates: list[str] = []
            archive_eligible = False
            if t0_idx is not None and day_rets:
                end_idx = t0_idx + len(day_rets)
                if end_idx < len(archive_dates):
                    target_dates = archive_dates[t0_idx + 1:end_idx + 1]
                    # 严格防停更截断：所有目标日必须 <= archive_max_date
                    if len(target_dates) == len(day_rets) and all(
                        d <= archive_max_date for d in target_dates
                    ):
                        archive_eligible = True
                        needed_dates.add(sig_compact)
                        needed_dates.update(target_dates)
                        cands = _code6_to_ts_candidates(code6)
                        needed_ts.update(cands)
                        ew_pairs.add((sig_compact, target_dates[-1]))
            # 检查 T+1 日分钟线是否被 minute_bar_archive 覆盖
            t1_iso = (
                f"{target_dates[0][:4]}-{target_dates[0][4:6]}-{target_dates[0][6:8]}"
                if target_dates else ""
            )
            has_minute = bool(t1_iso and (t1_iso, code6) in minute_set)
            pick_plans[sid].append({
                "pick_date": str(r["pick_date"]),
                "sig_compact": sig_compact,
                "code6": code6,
                "cands": _code6_to_ts_candidates(code6),
                "day_rets": day_rets,
                "end_ret": end_ret,
                "target_dates": target_dates,
                "archive_eligible": archive_eligible,
                "has_minute": has_minute,
            })

    bar_map = _fetch_archive_bars_for_picks(conn, needed_dates, needed_ts)
    ew_map = _compute_ew_market_returns(conn, ew_pairs)

    micro_by_sid: dict[int, dict[str, Any]] = {}
    cf_by_sid: dict[int, dict[str, Any]] = {}

    for sid, plans in pick_plans.items():
        total_n = len(plans)
        unbuyable_n = int(unbuyable_counts_by_sid.get(sid, 0))
        denom_with_unbuyable = total_n + unbuyable_n
        paper_rets = [p["end_ret"] for p in plans]
        paper_mean = float(np.mean(paper_rets)) if paper_rets else None

        mfe_list: list[float] = []
        mae_list: list[float] = []
        open_gaps: list[float] = []
        high_open_count = 0
        ex_chase_rets: list[float] = []
        limit_down_count = 0
        stop_hits: dict[float, int] = {lvl: 0 for lvl in STOP_LOSS_LEVELS}
        stop_adj_rets: list[float] = []
        minute_covered = sum(1 for p in plans if p["has_minute"])

        cf_pick_t0: list[float] = []
        cf_mkt_ew: list[float] = []
        cf_alpha_pairs: list[tuple[str, float]] = []

        for p in plans:
            if not p["archive_eligible"]:
                continue
            # 解析该票在 stock_daily_archive 中的唯一 ts_code
            matched_ts = None
            for cand in p["cands"]:
                if (p["target_dates"][0], cand) in bar_map:
                    matched_ts = cand
                    break
            if not matched_ts:
                continue

            high_rets: list[float] = []
            low_rets: list[float] = []
            all_days_ok = True
            for d_k, r_k in zip(p["target_dates"], p["day_rets"]):
                if r_k is None:
                    all_days_ok = False
                    break
                bar = bar_map.get((d_k, matched_ts))
                if bar is None:
                    all_days_ok = False
                    break
                hi, lo, cl, _ = bar
                # 除权不变恒等式：同日 high/close 与 low/close 抵消 adj_factor
                factor = 1.0 + r_k / 100.0
                high_rets.append((factor * (hi / cl) - 1.0) * 100.0)
                low_rets.append((factor * (lo / cl) - 1.0) * 100.0)
            if not all_days_ok or not high_rets:
                continue

            mfe = max(high_rets)
            mae = min(low_rets)
            mfe_list.append(mfe)
            mae_list.append(mae)
            for lvl in STOP_LOSS_LEVELS:
                if mae <= lvl:
                    stop_hits[lvl] += 1
            if mae <= stop_loss_pct:
                stop_adj_rets.append(stop_loss_pct - cost)
            else:
                stop_adj_rets.append(p["end_ret"] - cost)

            # T+1 开盘跳空（需 T0 与 T+1 都在日档）
            b0 = bar_map.get((p["sig_compact"], matched_ts))
            b1 = bar_map.get((p["target_dates"][0], matched_ts))
            if b0 and b1 and p["day_rets"][0] is not None and (1.0 + p["day_rets"][0] / 100.0) > 1e-6:
                t0_to_t1_close = (b1[2] * b1[3]) / (b0[2] * b0[3])
                gap = (t0_to_t1_close / (1.0 + p["day_rets"][0] / 100.0) - 1.0) * 100.0
                open_gaps.append(gap)
                if gap >= HIGH_OPEN_CHASE_PCT:
                    high_open_count += 1
                else:
                    ex_chase_rets.append(p["end_ret"] - cost)

            # 终日跌停锁死检测
            last_d = p["target_dates"][-1]
            prev_d = p["target_dates"][-2] if len(p["target_dates"]) >= 2 else p["sig_compact"]
            b_last = bar_map.get((last_d, matched_ts))
            b_prev = bar_map.get((prev_d, matched_ts))
            if b_last and b_prev:
                _, lo_last, cl_last, adj_last = b_last
                _, _, cl_prev, adj_prev = b_prev
                day_chg = ((cl_last * adj_last) / (cl_prev * adj_prev) - 1.0) * 100.0
                if cl_last <= lo_last * 1.0005 and day_chg <= _limit_down_threshold(p["code6"]):
                    limit_down_count += 1

            # 同基线 t0_close 反事实全市场等权对比
            bn = bar_map.get((last_d, matched_ts))
            ew_ret = ew_map.get((p["sig_compact"], last_d))
            if b0 and bn and ew_ret is not None:
                pick_t0_ret = ((bn[2] * bn[3]) / (b0[2] * b0[3]) - 1.0) * 100.0
                cf_pick_t0.append(pick_t0_ret)
                cf_mkt_ew.append(ew_ret)
                cf_alpha_pairs.append((p["pick_date"], pick_t0_ret - ew_ret))

        covered_n = len(mfe_list)
        coverage_pct = round(covered_n / total_n * 100.0, 1) if total_n else 0.0
        gap_n = len(open_gaps)
        micro_by_sid[sid] = {
            "total_n": total_n,
            "archive_covered_n": covered_n,
            "archive_coverage_pct": coverage_pct,
            "archive_max_date": archive_max_date,
            "minute_covered_n": minute_covered,
            "minute_coverage_pct": round(minute_covered / total_n * 100.0, 1) if total_n else 0.0,
            "minute_note": "minute_bar_archive 仅覆盖抽样与自选池，只作覆盖率披露、禁止外推",
            "mfe_median": round(float(np.median(mfe_list)), 2) if mfe_list else None,
            "mfe_mean": round(float(np.mean(mfe_list)), 2) if mfe_list else None,
            "mae_median": round(float(np.median(mae_list)), 2) if mae_list else None,
            "mae_mean": round(float(np.mean(mae_list)), 2) if mae_list else None,
            "stop_hit_rates": {
                f"{int(abs(lvl))}": round(stop_hits[lvl] / covered_n * 100.0, 1) if covered_n else None
                for lvl in STOP_LOSS_LEVELS
            },
            "waterfall": {
                "paper_mean": round(paper_mean, 2) if paper_mean is not None else None,
                "unbuyable_count": unbuyable_n,
                "unbuyable_rate_pct": round(unbuyable_n / denom_with_unbuyable * 100.0, 1) if denom_with_unbuyable else 0.0,
                "high_open_covered_n": gap_n,
                "high_open_chase_rate_pct": round(high_open_count / gap_n * 100.0, 1) if gap_n else None,
                "ex_chase_net_mean": round(float(np.mean(ex_chase_rets)), 2) if ex_chase_rets else None,
                "cost_drag": round(-float(cost), 2),
                "limit_down_exit_count": limit_down_count,
                "limit_down_exit_rate_pct": round(limit_down_count / covered_n * 100.0, 1) if covered_n else None,
                "stop_loss_pct": float(stop_loss_pct),
                "stop_adjusted_net_mean": round(float(np.mean(stop_adj_rets)), 2) if stop_adj_rets else None,
                "net_expectancy": round(paper_mean - float(cost), 2) if paper_mean is not None else None,
            },
        }

        cf_n = len(cf_alpha_pairs)
        cf_lo: float | None = None
        cf_hi: float | None = None
        if cf_n >= 2:
            _, cf_sums, cf_counts = cluster_arrays(cf_alpha_pairs, 0.0)
            if len(cf_sums) >= 2:
                lo_v, hi_v = cluster_ci(cf_sums, cf_counts, 0.05, boot=min(boot, 4000), seed=SEED + 53)
                cf_lo, cf_hi = round(lo_v, 2), round(hi_v, 2)
        cf_by_sid[sid] = {
            "basis": "t0_close",
            "basis_note": "同票 t0_close→T+N_close 减全市场主宇宙等权 t0_close→T+N_close（同基线对比，不与 t1_open 混减）",
            "covered_n": cf_n,
            "total_n": total_n,
            "coverage_pct": round(cf_n / total_n * 100.0, 1) if total_n else 0.0,
            "pick_t0_mean": round(float(np.mean(cf_pick_t0)), 2) if cf_pick_t0 else None,
            "market_ew_mean": round(float(np.mean(cf_mkt_ew)), 2) if cf_mkt_ew else None,
            "alpha_vs_ew_mean": round(float(np.mean([p[1] for p in cf_alpha_pairs])), 2) if cf_alpha_pairs else None,
            "ci_lo": cf_lo,
            "ci_hi": cf_hi,
        }

    return micro_by_sid, cf_by_sid, archive_max_date


# ---------------------------------------------------------------------------
# 3. 跨器重叠度、滚动样本外衰退（Walk-Forward）、实盘复盘对账
# ---------------------------------------------------------------------------

def _compute_overlap(
    live_picks_by_sid: dict[int, list[dict[str, Any]]],
    active_sids: set[int],
    *,
    cost: float,
) -> dict[int, dict[str, Any]]:
    """计算每个选股器与其余活跃器的同日同票重叠率及独占票净期望。"""
    active_hit_map: dict[tuple[str, str], set[int]] = defaultdict(set)
    for sid in active_sids:
        for r in live_picks_by_sid.get(sid, []):
            active_hit_map[(str(r["pick_date"]), _norm_code6(r["symbol"]))].add(sid)

    out: dict[int, dict[str, Any]] = {}
    for sid, rows in live_picks_by_sid.items():
        if not rows:
            out[sid] = {"overlap_rate_pct": None, "unique_n": 0, "unique_mean_net": None}
            continue
        overlap_n = 0
        unique_nets: list[float] = []
        for r in rows:
            others = active_hit_map.get((str(r["pick_date"]), _norm_code6(r["symbol"])), set()) - {sid}
            if others:
                overlap_n += 1
            else:
                unique_nets.append(float(r["end_return_pct"]) - float(cost))
        out[sid] = {
            "overlap_rate_pct": round(overlap_n / len(rows) * 100.0, 1),
            "unique_n": len(unique_nets),
            "unique_mean_net": round(float(np.mean(unique_nets)), 2) if unique_nets else None,
        }
    return out


def _compute_walk_forward(
    pairs: list[tuple[str, float]],
    *,
    cost: float,
    window_days: int = 10,
) -> dict[str, Any]:
    """按独立交易日升序拆分 early/recent 及无泄漏滚动窗，监控 Alpha 衰退。"""
    days, sums, counts = cluster_arrays(pairs, cost)
    n_days = len(days)
    if n_days < 6:
        return {
            "days": n_days,
            "early_half_mean": None,
            "recent_half_mean": None,
            "delta_recent_minus_early": None,
            "decay_status": "insufficient",
            "decay_label": "交易日不足",
            "windows": [],
        }
    mid = n_days // 2
    early_mean = float(sums[:mid].sum() / counts[:mid].sum())
    recent_mean = float(sums[mid:].sum() / counts[mid:].sum())
    delta = recent_mean - early_mean
    if n_days < MIN_DAYS:
        status, label = "insufficient", "观察中(未满20日)"
    elif delta <= -1.0 and recent_mean < 0:
        status, label = "decaying", "近期衰退"
    elif delta >= 1.0 and recent_mean > 0:
        status, label = "improving", "近期增强"
    else:
        status, label = "stable", "相对稳定"

    windows = []
    for start in range(0, n_days, window_days):
        end = min(start + window_days, n_days)
        w_n = int(counts[start:end].sum())
        w_mean = float(sums[start:end].sum() / counts[start:end].sum())
        windows.append({
            "start_date": days[start],
            "end_date": days[end - 1],
            "days": end - start,
            "n": w_n,
            "net_mean": round(w_mean, 2),
        })
    return {
        "days": n_days,
        "early_half_mean": round(early_mean, 2),
        "recent_half_mean": round(recent_mean, 2),
        "delta_recent_minus_early": round(delta, 2),
        "decay_status": status,
        "decay_label": label,
        "windows": windows,
    }


def _compute_execution_reconciliation(
    conn: sqlite3.Connection,
    live_picks_by_sid: dict[int, list[dict[str, Any]]],
) -> dict[str, Any]:
    """将 reviews 实盘入场成本与 screener_picks 理论开盘入场价对账。"""
    if not _table_exists(conn, "reviews"):
        return {
            "total_reviews": 0,
            "matched_n": 0,
            "avg_entry_slippage_pct": None,
            "tolerance_pct": RECON_TOLERANCE_PCT,
            "min_trades": RECON_MIN_TRADES,
            "status": "insufficient_reviews",
            "status_label": f"实盘样本不足(0/{RECON_MIN_TRADES})",
            "by_screener": {},
        }
    rev_rows = conn.execute(
        """SELECT id, symbol, name, entry_date, review_date, holding_cost, exit_price
           FROM reviews WHERE holding_cost IS NOT NULL AND holding_cost > 0"""
    ).fetchall()
    total_reviews = len(rev_rows)

    # 建索引：code6 -> [(pick_date, sid, entry_close)]
    picks_by_code: dict[str, list[tuple[str, int, float]]] = defaultdict(list)
    for sid, rows in live_picks_by_sid.items():
        for r in rows:
            ec = r.get("entry_close")
            if ec and float(ec) > 0:
                picks_by_code[_norm_code6(r["symbol"])].append(
                    (str(r["pick_date"]), sid, float(ec))
                )

    all_slippages: list[float] = []
    slip_by_sid: dict[int, list[float]] = defaultdict(list)
    matched_review_ids: set[int] = set()

    for rv in rev_rows:
        code6 = _norm_code6(rv["symbol"])
        entry_d = str(rv["entry_date"] or rv["review_date"] or "")
        if not code6 or len(entry_d) < 10:
            continue
        try:
            ed_dt = datetime.strptime(entry_d[:10], "%Y-%m-%d")
        except ValueError:
            continue
        cost_px = float(rv["holding_cost"])
        best_match: tuple[int, int, float] | None = None  # (day_diff, sid, slippage)
        for p_date, sid, entry_close in picks_by_code.get(code6, []):
            try:
                pd_dt = datetime.strptime(p_date[:10], "%Y-%m-%d")
            except ValueError:
                continue
            diff = (ed_dt - pd_dt).days
            if 0 <= diff <= 3:
                slip = (cost_px - entry_close) / entry_close * 100.0
                if best_match is None or diff < best_match[0]:
                    best_match = (diff, sid, slip)
        if best_match is not None:
            _, sid, slip = best_match
            matched_review_ids.add(int(rv["id"]))
            all_slippages.append(slip)
            slip_by_sid[sid].append(slip)

    matched_n = len(matched_review_ids)
    avg_slip = round(float(np.mean(all_slippages)), 3) if all_slippages else None
    if matched_n >= RECON_MIN_TRADES:
        within = avg_slip is not None and abs(avg_slip) <= RECON_TOLERANCE_PCT
        status = "calibrated" if within else "drift_alert"
        label = (
            f"实盘已校准({matched_n}笔·均滑点{avg_slip:+.2f}%)"
            if within else f"实盘偏差超容差({matched_n}笔·均滑点{avg_slip:+.2f}%)"
        )
    else:
        status = "insufficient_reviews"
        label = f"实盘样本不足({matched_n}/{RECON_MIN_TRADES}笔)"

    by_screener = {
        sid: {
            "matched_n": len(slips),
            "avg_entry_slippage_pct": round(float(np.mean(slips)), 3),
            "status": "calibrated" if len(slips) >= RECON_MIN_TRADES else "insufficient_reviews",
        }
        for sid, slips in slip_by_sid.items()
    }
    return {
        "total_reviews": total_reviews,
        "matched_n": matched_n,
        "avg_entry_slippage_pct": avg_slip,
        "tolerance_pct": RECON_TOLERANCE_PCT,
        "min_trades": RECON_MIN_TRADES,
        "status": status,
        "status_label": label,
        "by_screener": by_screener,
    }


# ---------------------------------------------------------------------------
# 4. 全家族实证法庭入口 & 单器显微镜详情 & 缓存 / 快照
# ---------------------------------------------------------------------------

def _round_opt(val: float | None, nd: int = 2) -> float | None:
    return round(float(val), nd) if val is not None else None


def evaluate_court(
    conn: sqlite3.Connection,
    *,
    cost: float = DEFAULT_COST,
    include_archived: bool = False,
    stop_loss_pct: float = DEFAULT_STOP_LOSS_PCT,
    boot: int = BOOT,
) -> dict[str, Any]:
    """只读计算全家族选股器实证法庭结果（单源内核）。"""
    conn.row_factory = sqlite3.Row
    use_batches = has_scan_batches_table(conn)
    has_pulse = _table_exists(conn, "market_pulse_history")
    posture_map = (
        {str(r[0]): str(r[1] or "") for r in conn.execute(
            "SELECT trade_date, posture_class FROM market_pulse_history"
        ).fetchall()}
        if has_pulse else {}
    )

    screeners_rows = (
        conn.execute(
            "SELECT id, name, hold_days, benchmark, archived, sort_order FROM screeners ORDER BY archived, sort_order, id"
        ).fetchall()
        if _table_exists(conn, "screeners")
        else []
    )
    meta: dict[int, dict[str, Any]] = {
        int(r["id"]): {
            "id": int(r["id"]),
            "name": str(r["name"]),
            "hold_days": int(r["hold_days"] or 2),
            "benchmark": str(r["benchmark"] or "000300.SH"),
            "archived": int(r["archived"] or 0),
        }
        for r in screeners_rows
    }

    if not _table_exists(conn, "screener_picks"):
        pick_rows = []
    elif use_batches:
        pick_rows = conn.execute(
            """SELECT p.screener_id, p.pick_date, p.entry_trade_date, p.symbol,
                      p.entry_close, p.day_returns, p.end_return_pct, p.next_day_return_pct,
                      p.end_excess_pct, p.settled, p.unbuyable, p.note,
                      COALESCE(b.sample_kind, 'none') AS sample_kind
               FROM screener_picks p
               LEFT JOIN scan_batches b
                 ON b.screener_id = p.screener_id AND b.pick_date = p.pick_date"""
        ).fetchall()
    else:
        pick_rows = conn.execute(
            """SELECT screener_id, pick_date, entry_trade_date, symbol,
                      entry_close, day_returns, end_return_pct, next_day_return_pct,
                      end_excess_pct, settled, unbuyable, note
               FROM screener_picks"""
        ).fetchall()

    live_pairs: dict[int, list[tuple[str, float]]] = defaultdict(list)
    live_rows: dict[int, list[dict[str, Any]]] = defaultdict(list)
    shadow_pairs: dict[int, list[tuple[str, float]]] = defaultdict(list)
    unbuyable_counts: dict[int, int] = defaultdict(int)
    by_posture: dict[int, dict[str, list[tuple[str, float]]]] = defaultdict(lambda: defaultdict(list))
    excluded_counts: dict[int, dict[str, int]] = defaultdict(lambda: defaultdict(int))

    for r in pick_rows:
        sid = int(r["screener_id"])
        if sid not in meta:
            continue
        is_live = (not use_batches) or str(r["sample_kind"] or "") == "live"
        reason = exclusion_reason(r)
        if reason == "shadow" and is_live and int(r["settled"] or 0) and not int(r["unbuyable"] or 0) and r["end_return_pct"] is not None:
            shadow_pairs[sid].append((str(r["pick_date"]), float(r["end_return_pct"])))
        if reason == "unbuyable" and is_live and int(r["settled"] or 0):
            unbuyable_counts[sid] += 1
        if not in_scope(r, require_settled=True, require_live=use_batches):
            key = reason or ("non_live" if not is_live else "unsettled")
            excluded_counts[sid][key] += 1
            continue
        if r["end_return_pct"] is None:
            excluded_counts[sid]["missing_return"] += 1
            continue
        day = str(r["pick_date"])
        ret = float(r["end_return_pct"])
        live_pairs[sid].append((day, ret))
        live_rows[sid].append(dict(r))
        post = posture_map.get(day) or "unlabeled"
        by_posture[sid][post].append((day, ret))

    # 全生命周期试验空间（含已退役器！防幸存者偏差）
    all_trial_sids = [sid for sid, pairs in live_pairs.items() if len(pairs) > 0]
    total_trials = max(1, len(all_trial_sids))
    active_sids = {sid for sid, m in meta.items() if m["archived"] == 0}
    archived_trial_count = sum(1 for sid in all_trial_sids if meta[sid]["archived"] == 1)

    raw_stats: dict[int, dict[str, Any]] = {}
    for sid in meta:
        raw_stats[sid] = compute_pair_stats(live_pairs.get(sid, []), cost, total_trials, boot=boot)

    # 跨全试验空间计算 BH-FDR q 值
    ordered_sids = list(meta.keys())
    p_list = [raw_stats[sid].get("p_value") for sid in ordered_sids]
    q_list = benjamini_hochberg(p_list)
    q_map = dict(zip(ordered_sids, q_list))

    micro_map, cf_map, archive_max_date = _build_microstructure_and_counterfactual(
        conn, live_rows, unbuyable_counts, cost=cost, stop_loss_pct=stop_loss_pct, boot=boot,
    )
    overlap_map = _compute_overlap(live_rows, active_sids, cost=cost)
    recon = _compute_execution_reconciliation(conn, live_rows)

    verdict_rank = {
        "strong_edge": 0,
        "prelim_edge": 1,
        "inconclusive": 2,
        "insufficient": 3,
        "retire": 4,
    }

    items: list[dict[str, Any]] = []
    for sid in ordered_sids:
        m = meta[sid]
        if not include_archived and m["archived"] == 1:
            continue
        st = raw_stats[sid]
        v = court_verdict(st)
        wf = _compute_walk_forward(live_pairs.get(sid, []), cost=cost)
        micro = micro_map.get(sid) or {
            "total_n": 0, "archive_covered_n": 0, "archive_coverage_pct": 0.0,
            "archive_max_date": archive_max_date, "minute_covered_n": 0, "minute_coverage_pct": 0.0,
            "minute_note": "minute_bar_archive 仅覆盖抽样与自选池，只作覆盖率披露、禁止外推",
            "mfe_median": None, "mfe_mean": None, "mae_median": None, "mae_mean": None,
            "stop_hit_rates": {"3": None, "5": None, "7": None},
            "waterfall": {
                "paper_mean": None, "unbuyable_count": unbuyable_counts.get(sid, 0),
                "unbuyable_rate_pct": 0.0, "high_open_covered_n": 0,
                "high_open_chase_rate_pct": None, "ex_chase_net_mean": None,
                "cost_drag": round(-float(cost), 2), "limit_down_exit_count": 0,
                "limit_down_exit_rate_pct": None, "stop_loss_pct": float(stop_loss_pct),
                "stop_adjusted_net_mean": None, "net_expectancy": None,
            },
        }
        cf = cf_map.get(sid) or {
            "basis": "t0_close",
            "basis_note": "同票 t0_close→T+N_close 减全市场主宇宙等权 t0_close→T+N_close（同基线对比，不与 t1_open 混减）",
            "covered_n": 0, "total_n": 0, "coverage_pct": 0.0,
            "pick_t0_mean": None, "market_ew_mean": None, "alpha_vs_ew_mean": None,
            "ci_lo": None, "ci_hi": None,
        }
        ov = overlap_map.get(sid) or {"overlap_rate_pct": None, "unique_n": 0, "unique_mean_net": None}

        # 按 posture 分桶（仅在满足最小样本时给结论）
        posture_buckets = {}
        for post_key in ("attack", "trial", "defend"):
            p_pairs = by_posture[sid].get(post_key, [])
            if len(p_pairs) >= 2:
                pst = compute_pair_stats(p_pairs, cost, total_trials, boot=min(boot, 2000))
                posture_buckets[post_key] = {
                    "n": pst["n"],
                    "days": pst.get("days", 0),
                    "mean": _round_opt(pst.get("mean")),
                    "lo": _round_opt(pst.get("lo")),
                    "hi": _round_opt(pst.get("hi")),
                    "eligible": pst["n"] >= 20 and pst.get("days", 0) >= MIN_DAYS,
                }
            else:
                posture_buckets[post_key] = {
                    "n": len(p_pairs), "days": len({d for d, _ in p_pairs}),
                    "mean": None, "lo": None, "hi": None, "eligible": False,
                }

        sh_pairs = shadow_pairs.get(sid, [])
        sh_st = compute_pair_stats(sh_pairs, cost, total_trials, boot=min(boot, 2000)) if len(sh_pairs) >= 2 else {"n": len(sh_pairs), "days": len({d for d, _ in sh_pairs})}
        items.append({
            "screener_id": sid,
            "name": m["name"],
            "hold_days": m["hold_days"],
            "benchmark": m["benchmark"],
            "archived": bool(m["archived"]),
            "verdict": v,
            "audit_verdict": audit_verdict(st),
            "audit_verdict_bonf": audit_verdict(st, "blo", "bhi"),
            "shadow": {
                "n": sh_st.get("n", 0),
                "days": sh_st.get("days", 0),
                "mean": _round_opt(sh_st.get("mean")),
                "lo": _round_opt(sh_st.get("lo")),
                "hi": _round_opt(sh_st.get("hi")),
            },
            "stats": {
                "n": st.get("n", 0),
                "days": st.get("days", 0),
                "mean": _round_opt(st.get("mean")),
                "day_mean": _round_opt(st.get("day_mean")),
                "median": _round_opt(st.get("median")),
                "lo": _round_opt(st.get("lo")),
                "hi": _round_opt(st.get("hi")),
                "blo": _round_opt(st.get("blo")),
                "bhi": _round_opt(st.get("bhi")),
                "block_lo": _round_opt(st.get("block_lo")),
                "block_hi": _round_opt(st.get("block_hi")),
                "p_value": st.get("p_value"),
                "q_value": q_map.get(sid),
                "dsr": st.get("dsr"),
                "win": _round_opt(st.get("win"), 1),
                "avg_win": _round_opt(st.get("avg_win")),
                "avg_loss": _round_opt(st.get("avg_loss")),
                "payoff": _round_opt(st.get("payoff")),
                "trimmed_mean": _round_opt(st.get("trimmed_mean")),
                "cvar5": _round_opt(st.get("cvar5")),
                "top3_share_pct": st.get("top3_share_pct"),
                "skew": st.get("skew"),
                "needed_days": st.get("needed"),
            },
            "microstructure": micro,
            "counterfactual": cf,
            "overlap": ov,
            "walk_forward": wf,
            "posture_buckets": posture_buckets,
            "excluded": dict(excluded_counts.get(sid, {})),
        })

    items.sort(
        key=lambda it: (
            verdict_rank.get(it["verdict"]["code"], 9),
            -(it["stats"]["mean"] if it["stats"]["mean"] is not None else -999.0),
            -it["stats"]["n"],
        )
    )

    return {
        "contract_version": CONTRACT_VERSION,
        "code_hash": _git_short_hash(),
        "params": {
            "cost": float(cost),
            "costs_sensitivity": list(COSTS),
            "min_n": MIN_N,
            "min_days": MIN_DAYS,
            "boot": int(boot),
            "seed": SEED,
            "stop_loss_pct": float(stop_loss_pct),
            "high_open_chase_pct": HIGH_OPEN_CHASE_PCT,
        },
        "trial_space": {
            "active_count": len(active_sids),
            "archived_count": len(meta) - len(active_sids),
            "archived_with_live_trials": archived_trial_count,
            "total_trials": total_trials,
            "archive_max_date": archive_max_date,
            "use_live_batches_filter": use_batches,
        },
        "reconciliation": recon,
        "items": items,
    }


def evaluate_screener_court_detail(
    conn: sqlite3.Connection,
    screener_id: int,
    *,
    cost: float = DEFAULT_COST,
    stop_loss_pct: float = DEFAULT_STOP_LOSS_PCT,
    boot: int = BOOT,
) -> dict[str, Any] | None:
    """单选股器深度显微镜：复用法庭全局 n_trials 与全套微观结构指标 + 三档成本敏感性。"""
    court = evaluate_court(
        conn, cost=cost, include_archived=True, stop_loss_pct=stop_loss_pct, boot=boot,
    )
    target = next((it for it in court["items"] if it["screener_id"] == screener_id), None)
    if target is None:
        return None
    use_batches = has_scan_batches_table(conn)
    if not _table_exists(conn, "screener_picks"):
        rows = []
    elif use_batches:
        rows = conn.execute(
            """SELECT p.pick_date, p.end_return_pct, p.settled, p.unbuyable, p.note,
                      COALESCE(b.sample_kind, 'none') AS sample_kind
               FROM screener_picks p
               LEFT JOIN scan_batches b
                 ON b.screener_id = p.screener_id AND b.pick_date = p.pick_date
               WHERE p.screener_id=?""",
            (screener_id,),
        ).fetchall()
    else:
        rows = conn.execute(
            """SELECT pick_date, end_return_pct, settled, unbuyable, note
               FROM screener_picks WHERE screener_id=?""",
            (screener_id,),
        ).fetchall()
    pairs = [
        (str(r["pick_date"]), float(r["end_return_pct"]))
        for r in rows
        if in_scope(r, require_settled=True, require_live=use_batches) and r["end_return_pct"] is not None
    ]
    total_trials = court["trial_space"]["total_trials"]
    cost_sensitivity = []
    for c in COSTS:
        st = compute_pair_stats(pairs, c, total_trials, boot=min(boot, 4000))
        cost_sensitivity.append({
            "cost": c,
            "mean": _round_opt(st.get("mean")),
            "lo": _round_opt(st.get("lo")),
            "hi": _round_opt(st.get("hi")),
            "verdict": court_verdict(st),
        })
    return {
        "contract_version": court["contract_version"],
        "code_hash": court["code_hash"],
        "trial_space": court["trial_space"],
        "params": court["params"],
        "reconciliation": court["reconciliation"],
        "screener_reconciliation": court["reconciliation"]["by_screener"].get(screener_id),
        "item": target,
        "cost_sensitivity": cost_sensitivity,
    }


def _db_fingerprint(conn: sqlite3.Connection) -> tuple:
    p = conn.execute(
        "SELECT COUNT(*), COALESCE(MAX(updated_at), ''), COALESCE(SUM(settled), 0) FROM screener_picks"
    ).fetchone()
    a = (
        conn.execute("SELECT COUNT(*), COALESCE(MAX(trade_date), '') FROM stock_daily_archive").fetchone()
        if _table_exists(conn, "stock_daily_archive") else (0, "")
    )
    r = (
        conn.execute("SELECT COUNT(*) FROM reviews").fetchone()
        if _table_exists(conn, "reviews") else (0,)
    )
    s = conn.execute("SELECT COUNT(*), COALESCE(SUM(archived), 0) FROM screeners").fetchone()
    return (int(p[0]), str(p[1]), int(p[2]), int(a[0]), str(a[1]), int(r[0]), int(s[0]), int(s[1]))


def get_cached_court(
    conn: sqlite3.Connection,
    *,
    cost: float = DEFAULT_COST,
    include_archived: bool = False,
    stop_loss_pct: float = DEFAULT_STOP_LOSS_PCT,
    boot: int = BOOT,
) -> dict[str, Any]:
    """基于数据库内容指纹的只读进程内缓存，避免前端 GET 重复触发全量重算。"""
    fp = _db_fingerprint(conn)
    cache_key = (round(float(cost), 4), bool(include_archived), round(float(stop_loss_pct), 2), int(boot))
    with _CACHE_LOCK:
        hit = _COURT_CACHE.get(cache_key)
        if hit is not None and hit[0] == fp:
            return hit[1]
    result = evaluate_court(
        conn, cost=cost, include_archived=include_archived, stop_loss_pct=stop_loss_pct, boot=boot,
    )
    with _CACHE_LOCK:
        _COURT_CACHE[cache_key] = (fp, result)
    return result


def clear_court_cache() -> None:
    with _CACHE_LOCK:
        _COURT_CACHE.clear()


def canonical_digest(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def record_court_snapshot(
    conn: sqlite3.Connection,
    *,
    cost: float = DEFAULT_COST,
    snapshot_date: str | None = None,
    boot: int = BOOT,
) -> dict[str, Any]:
    """写入不可变前向预注册快照（仅限显式写入口/CLI，严禁在 GET 中调用）。"""
    payload = evaluate_court(conn, cost=cost, include_archived=True, boot=boot)
    digest = canonical_digest(payload)
    snap_date = snapshot_date or datetime.now().strftime("%Y-%m-%d")
    cur = conn.execute(
        """INSERT INTO screener_court_snapshots
           (snapshot_date, contract_version, code_hash, total_trials, payload_json, sha256_digest)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (
            snap_date,
            payload["contract_version"],
            payload["code_hash"],
            int(payload["trial_space"]["total_trials"]),
            json.dumps(payload, ensure_ascii=False, sort_keys=True),
            digest,
        ),
    )
    conn.commit()
    return {
        "id": int(cur.lastrowid),
        "snapshot_date": snap_date,
        "contract_version": payload["contract_version"],
        "code_hash": payload["code_hash"],
        "total_trials": int(payload["trial_space"]["total_trials"]),
        "sha256_digest": digest,
    }


def list_court_snapshots(conn: sqlite3.Connection, limit: int = 20) -> list[dict[str, Any]]:
    if not _table_exists(conn, "screener_court_snapshots"):
        return []
    rows = conn.execute(
        """SELECT id, snapshot_date, contract_version, code_hash, total_trials,
                  sha256_digest, created_at
           FROM screener_court_snapshots
           ORDER BY id DESC LIMIT ?""",
        (max(1, min(int(limit), 100)),),
    ).fetchall()
    return [dict(r) for r in rows]
