"""量价形态回测研究脚本（只读 reviews.db，不写生产表）。

规则固定为施工令口径，不做参数搜索。Tushare open/vol 与指数缓存在本目录，
可重复运行；价格按每只股票窗口末日复权因子归一，量用原始股数口径。
"""
from __future__ import annotations

import argparse
import json
import math
import sqlite3
import sys
import time
from collections import defaultdict
from contextlib import closing
from datetime import datetime
from pathlib import Path
from statistics import median

import pandas as pd
import numpy as np

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from tushare_client import pro  # noqa: E402


DB_PATH = Path(__file__).resolve().parents[1] / "reviews.db"
CACHE_DIR = Path(__file__).resolve().parent / "cache"
DEFAULT_START = "20251216"
DEFAULT_END = "20261023"

UPTREND_LOOKBACK = 30
UPTREND_MIN_GAIN = 15.0
PULLBACK_MIN_DAYS = 3
PULLBACK_MAX_DAYS = 10
PULLBACK_MIN_DRAWDOWN = 5.0
PULLBACK_MAX_DRAWDOWN = 20.0
VOLUME_SHRINK_MAX = 0.6
VOLUME_EXPAND_MIN = 1.0
BREAKOUT_MIN_GAIN = 3.0
BREAKOUT_VOLUME_MIN = 1.5
C_ENTRY_BUY_DAYS = 10
HOLD_DAYS = (1, 3, 5, 10)
RULE_HOLD_DAYS = 10
UNBUYABLE_GAIN_BUFFER = 0.2
MIN_LISTING_DAYS = 60


def _retry(method, **kwargs):
    last = None
    for attempt in range(5):
        try:
            return method(**kwargs)
        except Exception as exc:  # Tushare transient faults keep their text.
            last = exc
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(str(last)) from last


def _cache_daily(start: str, end: str) -> pd.DataFrame:
    path = CACHE_DIR / f"tushare_daily_{start}_{end}.csv.gz"
    if path.exists():
        return pd.read_csv(path, dtype={"trade_date": str, "ts_code": str})

    calendar = _retry(
        pro.trade_cal,
        exchange="SSE", start_date=start, end_date=end,
        fields="cal_date,is_open",
    )
    dates = sorted(calendar.loc[calendar["is_open"] == 1, "cal_date"].astype(str))
    frames = []
    for count, trade_date in enumerate(dates, 1):
        frame = _retry(
            pro.daily,
            trade_date=trade_date,
            fields="ts_code,trade_date,open,high,low,close,vol",
        )
        if frame is None or frame.empty:
            raise RuntimeError(f"Tushare daily 空返回：{trade_date}")
        frames.append(frame.astype({"trade_date": str, "ts_code": str}))
        if count % 10 == 0 or count == len(dates):
            print(f"daily fetch: {count}/{len(dates)}", flush=True)
        time.sleep(0.35)

    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    result = pd.concat(frames, ignore_index=True)
    result.to_csv(path, index=False, compression="gzip")
    return result


def _cache_stock_basic() -> pd.DataFrame:
    path = CACHE_DIR / "tushare_stock_basic.csv.gz"
    if path.exists():
        return pd.read_csv(path, dtype=str)
    frame = _retry(pro.stock_basic, fields="ts_code,name,list_date")
    frame = frame.astype(str)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    frame.to_csv(path, index=False, compression="gzip")
    return frame


def _cache_sh_index(start: str, end: str) -> pd.DataFrame:
    path = CACHE_DIR / "tushare_index_000001.SH.csv.gz"
    if path.exists():
        return pd.read_csv(path, dtype={"trade_date": str})
    frame = _retry(
        pro.index_daily,
        ts_code="000001.SH", start_date=start, end_date=end,
        fields="trade_date,open,close",
    )
    frame = frame.astype({"trade_date": str}).sort_values("trade_date")
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    frame.to_csv(path, index=False, compression="gzip")
    return frame


def _excluded(ts_code: str, name: str, first_date: str, dates: list[str]) -> bool:
    symbol = ts_code.split(".")[0]
    listing_index = next((i for i, d in enumerate(dates) if d >= first_date), len(dates))
    if first_date <= dates[0]:
        listing_index = 0
    insufficient_history = listing_index > 0 and listing_index < MIN_LISTING_DAYS
    return (
        symbol.startswith(("4", "8", "92"))
        or "ST" in name.upper()
        or "退" in name
        or not first_date
        or insufficient_history
    )


def _build_series(daily: pd.DataFrame, archive: pd.DataFrame) -> dict[str, list[dict]]:
    """Merge archive factors/prices with daily open/vol, preserving archive rows."""
    merged = archive.merge(
        daily[["trade_date", "ts_code", "open", "vol"]],
        on=["trade_date", "ts_code"], how="left", validate="one_to_one",
    )
    series: dict[str, list[dict]] = defaultdict(list)
    for row in merged.itertuples(index=False):
        series[str(row.ts_code)].append({
            "date": str(row.trade_date), "high": float(row.high),
            "low": float(row.low), "close": float(row.close),
            "open": float(row.open) if pd.notna(row.open) else None,
            "vol": float(row.vol) if pd.notna(row.vol) else None,
            "factor": float(row.adj_factor),
        })
    return series


def _adjusted(symbol: str, rows: list[dict]) -> list[dict] | None:
    factor = rows[-1]["factor"]
    if any(not math.isfinite(r["factor"]) or r["factor"] <= 0 for r in rows):
        return None
    out = []
    for row in rows:
        scale = row["factor"] / factor
        out.append({
            **row,
            "high": row["high"] * scale,
            "low": row["low"] * scale,
            "close": row["close"] * scale,
            "open": row["open"] * scale if row["open"] is not None else None,
        })
    return out


def _uptrend_candidates(rows: list[dict], t: int) -> list[tuple[int, int]]:
    first = max(0, t - UPTREND_LOOKBACK)
    result = []
    for high_i in range(first, t):
        prior = rows[first:high_i]
        if not prior:
            continue
        low_i = first + min(range(len(prior)), key=lambda i: prior[i]["close"])
        gain = (rows[high_i]["close"] / rows[low_i]["close"] - 1) * 100
        if gain >= UPTREND_MIN_GAIN:
            result.append((low_i, high_i))
    return result


def _pullback_end(rows: list[dict], high_i: int, t: int) -> tuple[int, bool] | None:
    for j in range(high_i + PULLBACK_MIN_DAYS, min(t, high_i + PULLBACK_MAX_DAYS) + 1):
        drawdown = (1 - rows[j]["close"] / rows[high_i]["close"]) * 100
        if PULLBACK_MIN_DRAWDOWN <= drawdown <= PULLBACK_MAX_DRAWDOWN:
            return j, True
        if drawdown < PULLBACK_MIN_DRAWDOWN:
            continue
        return None
    return None


def _is_limit_up_open(rows: list[dict], signal_i: int, entry_i: int) -> bool:
    prior, row = rows[signal_i], rows[entry_i]
    if any(row[key] is None for key in ("open", "high", "low")):
        return False
    if prior["close"] <= 0:
        return False
    symbol = str(row.get("symbol", "")).split(".")[0]
    limit = 19.8 if symbol.startswith(("30", "68")) else 9.8
    return row["high"] == row["low"] and (
        row["open"] / prior["close"] - 1
    ) * 100 >= limit - UNBUYABLE_GAIN_BUFFER


def _volume_mean(rows: list[dict], start: int, end: int) -> float | None:
    values = [rows[i]["vol"] for i in range(start, end + 1)]
    return sum(values) / len(values) if values and None not in values else None


def detect_patterns(rows: list[dict]) -> list[dict]:
    """Return A/B/C candidates. C rows are independent until outcome classification."""
    out = []
    used_uptrends: set[tuple[int, int]] = set()
    for t in range(1, len(rows)):
        for low_i, high_i in _uptrend_candidates(rows, t):
            if (low_i, high_i) in used_uptrends:
                continue
            pullback = _pullback_end(rows, high_i, t)
            if pullback is None:
                continue
            pb_i, _ = pullback
            v_up = _volume_mean(rows, low_i, high_i)
            v_down = _volume_mean(rows, high_i + 1, pb_i)
            if not v_up or not v_down:
                continue
            ratio = v_down / v_up
            breakout = (
                rows[t]["close"] > rows[high_i]["close"]
                and (rows[t]["close"] / rows[t - 1]["close"] - 1) * 100 >= BREAKOUT_MIN_GAIN
                and rows[t]["vol"] is not None
                and rows[t]["vol"] >= BREAKOUT_VOLUME_MIN * v_down
            )
            if breakout and ratio <= VOLUME_SHRINK_MAX:
                out.append({"group": "A", "t": t, "low_i": low_i, "high_i": high_i,
                            "pb_i": pb_i, "v_up": v_up, "v_down": v_down})
                used_uptrends.add((low_i, high_i))
            elif breakout and ratio >= VOLUME_EXPAND_MIN:
                out.append({"group": "B", "t": t, "low_i": low_i, "high_i": high_i,
                            "pb_i": pb_i, "v_up": v_up, "v_down": v_down})
                used_uptrends.add((low_i, high_i))
    return out


def detect_c_candidates(rows: list[dict]) -> list[dict]:
    """C: after a low-volume pullback, buy the first yang bar without waiting for H."""
    out = []
    used_uptrends: set[tuple[int, int]] = set()
    for t in range(1, len(rows)):
        if t == 0 or rows[t]["close"] <= rows[t - 1]["close"]:
            continue
        for low_i, high_i in _uptrend_candidates(rows, t):
            if (low_i, high_i) in used_uptrends:
                continue
            pullback = _pullback_end(rows, high_i, t)
            if pullback is None:
                continue
            pb_i, _ = pullback
            v_up = _volume_mean(rows, low_i, high_i)
            v_down = _volume_mean(rows, high_i + 1, pb_i)
            if not v_up or not v_down or v_down > VOLUME_SHRINK_MAX * v_up:
                continue
            out.append({"group": "C", "t": t, "low_i": low_i, "high_i": high_i,
                        "pb_i": pb_i, "v_up": v_up, "v_down": v_down})
            used_uptrends.add((low_i, high_i))
    return out


def _entry_exits(rows: list[dict], signal: dict) -> dict | None:
    t = signal["t"]
    if t + 1 >= len(rows) or rows[t + 1]["open"] is None:
        return None
    signal = {**signal, "symbol": rows[t].get("symbol", "")}
    if _is_limit_up_open(rows, t, t + 1):
        return {"unbuyable": True}
    entry = rows[t + 1]["open"]
    result: dict = {"entry": entry, "unbuyable": False, "returns": {}, "benchmarks": {}}
    for days in HOLD_DAYS:
        exit_i = t + 1 + days
        result["returns"][days] = (
            rows[exit_i]["close"] / entry - 1
        ) if exit_i < len(rows) else None
    stop_exit = None
    stop_exit_i = None
    for i in range(t + 1, min(t + 1 + RULE_HOLD_DAYS, len(rows))):
        if rows[i]["close"] < signal["high_close"]:
            stop_exit_i = min(i + 1, len(rows) - 1)
            if stop_exit_i <= i or rows[stop_exit_i]["open"] is None:
                break
            stop_exit = rows[stop_exit_i]["open"]
            break
    if stop_exit is not None:
        result["rule_return"] = stop_exit / entry - 1
        result["rule_days"] = stop_exit_i - (t + 1)
    else:
        final_i = min(t + 1 + RULE_HOLD_DAYS, len(rows) - 1)
        result["rule_return"] = (
            rows[final_i]["close"] / entry - 1 if final_i > t + 1 else None
        )
        result["rule_days"] = final_i - (t + 1)
    return result


def _posture_map(conn: sqlite3.Connection) -> dict[str, str]:
    rows = conn.execute(
        "SELECT trade_date, posture_class FROM market_pulse_history"
    ).fetchall()
    return {str(d).replace("-", ""): str(p or "unknown") for d, p in rows}


def _ma20_map(index_frame: pd.DataFrame) -> dict[str, bool]:
    values = index_frame.sort_values("trade_date")["close"].astype(float)
    dates = index_frame.sort_values("trade_date")["trade_date"].astype(str)
    ma20 = values.rolling(20).mean()
    return {date: bool(close < avg) for date, close, avg in zip(dates, values, ma20)}


def _summary(signals: list[dict], returns_key: str) -> dict:
    settled = [s for s in signals if s.get(returns_key) is not None]
    values = [float(s[returns_key]) for s in settled]
    clustered = defaultdict(list)
    for signal in settled:
        clustered[signal["date"]].append(float(signal[returns_key]))
    day_means = [sum(v) / len(v) for v in clustered.values()]
    mean = sum(values) / len(values) if values else None
    # t 值必须与按日聚类的 SE 同口径：分子用聚类均值，逐票均值只用于 mean_pct 展示
    cluster_mean = sum(day_means) / len(day_means) if day_means else None
    se = (
        math.sqrt(sum((x - cluster_mean) ** 2 for x in day_means) / len(day_means))
        / math.sqrt(len(day_means)) if len(day_means) > 1 else None
    )
    peak = trough = 0.0
    cumulative = 0.0
    for value in values:
        cumulative += value
        peak = max(peak, cumulative)
        trough = min(trough, cumulative - peak)
    return {
        "samples": len(values), "signal_count": len(signals),
        "win_rate_pct": round(100 * sum(v > 0 for v in values) / len(values), 2) if values else None,
        "mean_pct": round(100 * mean, 2) if mean is not None else None,
        "median_pct": round(100 * median(values), 2) if values else None,
        "cluster_mean_pct": round(100 * cluster_mean, 2) if cluster_mean is not None else None,
        "cluster_se_pct": round(100 * se, 2) if se is not None else None,
        "t_stat": round(cluster_mean / se, 2) if cluster_mean is not None and se else None,
        "max_drawdown_pct": round(100 * trough, 2) if values else None,
    }


def _pair_difference(left: list[dict], right: list[dict], key: str) -> dict:
    """Compare date-clustered means; pair only dates present in both groups."""
    def by_date(items):
        grouped = defaultdict(list)
        for item in items:
            if item.get(key) is not None:
                grouped[item["date"]].append(float(item[key]))
        return grouped

    a, b = by_date(left), by_date(right)
    shared = sorted(set(a) & set(b))
    # 分子分母同为「按日差异」口径：mean 就是聚类均值，se 是逐日差异的标准误，无需再换分子
    values = [sum(a[d]) / len(a[d]) - sum(b[d]) / len(b[d]) for d in shared]
    mean = sum(values) / len(values) if values else None
    se = (
        math.sqrt(sum((v - mean) ** 2 for v in values) / len(values))
        / math.sqrt(len(values)) if len(values) > 1 else None
    )
    return {
        "shared_days": len(shared),
        "mean_diff_pct": round(100 * mean, 2) if mean is not None else None,
        "se_pct": round(100 * se, 2) if se is not None else None,
        "t_stat": round(mean / se, 2) if mean is not None and se else None,
    }


def _split_summary(signals: list[dict], key: str) -> dict:
    """Return date-clustered stats and the common two-period direction check."""
    main = _summary(signals, key)
    dates = sorted({s["date"] for s in signals if s.get(key) is not None})
    if not dates:
        return {**main, "early_mean_pct": None, "late_mean_pct": None, "direction_consistent": None}
    cut = dates[max(0, math.floor(len(dates) * 0.6) - 1)]
    early = [s for s in signals if s["date"] <= cut]
    late = [s for s in signals if s["date"] > cut]
    early_stats, late_stats = _summary(early, key), _summary(late, key)
    return {
        **main,
        "early_mean_pct": early_stats["cluster_mean_pct"],
        "late_mean_pct": late_stats["cluster_mean_pct"],
        "direction_consistent": (
            early_stats["cluster_mean_pct"] is not None
            and late_stats["cluster_mean_pct"] is not None
            and (early_stats["cluster_mean_pct"] > 0)
            == (late_stats["cluster_mean_pct"] > 0)
        ),
    }


def _rule_benchmark(signal: dict, dates: list[str], closes: dict[str, float]) -> float | None:
    """Benchmark for the rule exit uses the same entry/exit trading dates."""
    t1 = dates.index(signal["date"]) + 1
    exit_i = t1 + signal.get("rule_days", RULE_HOLD_DAYS)
    entry, exit_close = closes.get(dates[t1]), closes.get(dates[exit_i])
    return exit_close / entry - 1 if entry and exit_close else None


def _equal_weight_paths(
    symbols: dict[str, dict[str, list[float | None]]], dates: list[str]
) -> dict[tuple[int, int], float]:
    """Daily-rebalanced equal-weight growth from each date's open to later closes."""
    date_count = len(dates)
    open_grid = np.full((date_count, len(symbols)), np.nan, dtype=float)
    close_grid = np.full_like(open_grid, np.nan)
    for symbol_i, rows in enumerate(symbols.values()):
        for date_i, (open_price, close_price) in enumerate(
            zip(rows["open"], rows["close"])
        ):
            if open_price is not None and close_price is not None:
                open_grid[date_i, symbol_i] = open_price
                close_grid[date_i, symbol_i] = close_price

    out: dict[tuple[int, int], float] = {}
    for entry_i in range(date_count):
        valid = np.isfinite(open_grid[entry_i]) & np.isfinite(close_grid[entry_i])
        if not valid.any():
            continue
        first_return = float(np.mean(
            close_grid[entry_i, valid] / open_grid[entry_i, valid] - 1
        ))
        growth = 1 + first_return
        out[(entry_i, entry_i)] = first_return
        # Equal-weight each daily return, not each price ratio. Rebalancing keeps
        # a long window comparable across stocks with very different price levels.
        for exit_i in range(entry_i + 1, date_count):
            valid &= np.isfinite(close_grid[exit_i]) & np.isfinite(close_grid[exit_i - 1])
            tradable = valid
            if not tradable.any():
                break
            daily = float(np.mean(
                close_grid[exit_i, tradable] / close_grid[exit_i - 1, tradable] - 1
            ))
            growth *= 1 + daily
            out[(entry_i, exit_i)] = growth - 1
    return out


def run(start: str = DEFAULT_START, end: str = DEFAULT_END, *, dry_run: bool = False) -> dict:
    with closing(sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)) as conn:
        archive = pd.read_sql(
            "SELECT trade_date,ts_code,high,low,close,adj_factor "
            "FROM stock_daily_archive WHERE trade_date BETWEEN ? AND ? ORDER BY trade_date",
            conn, params=(start, end),
        )
        posture = _posture_map(conn)
    daily = _cache_daily(start, end)
    basic = _cache_stock_basic()
    index = _cache_sh_index(start, end)
    archive = archive.astype({"trade_date": str, "ts_code": str})
    daily = daily.astype({"trade_date": str, "ts_code": str})
    basic = basic.astype(str)
    dates = sorted(archive["trade_date"].unique().tolist())
    first_date = {d: i for i, d in enumerate(dates)}
    name_map = dict(zip(basic["ts_code"], basic["name"]))
    list_map = dict(zip(basic["ts_code"], basic["list_date"]))
    benchmark_close = dict(zip(index["trade_date"], index["close"].astype(float)))
    below_ma20 = _ma20_map(index)
    # Cache close/H metadata once; no future data participates in signal detection.
    close_by_symbol: dict[str, list[float]] = {}
    high_close_by_signal: dict[tuple[str, int], float] = {}
    benchmark_series: dict[str, dict[str, list[float | None]]] = {}

    series = _build_series(daily, archive)
    signals: list[dict] = []
    excluded_count = 0
    invalid_count = 0
    for symbol, raw_rows in series.items():
        name = name_map.get(symbol, "")
        listed = str(list_map.get(symbol, ""))
        if _excluded(symbol, name, listed, dates):
            excluded_count += 1
            continue
        rows = _adjusted(symbol, raw_rows)
        if not rows or any(r["open"] is None or r["vol"] is None for r in rows):
            invalid_count += 1
            continue
        for row in rows:
            row["symbol"] = symbol
        close_by_symbol[symbol] = [row["close"] for row in rows]
        benchmark_series[symbol] = {
            "open": [row["open"] for row in rows],
            "close": [row["close"] for row in rows],
        }
        candidates = detect_patterns(rows)
        for candidate in candidates:
            candidate["symbol"] = symbol
            candidate["high_close"] = rows[candidate["high_i"]]["close"]
            candidate["low_close"] = rows[candidate["low_i"]]["close"]
            candidate["date"] = rows[candidate["t"]]["date"]
            high_close_by_signal[(symbol, candidate["t"])] = candidate["high_close"]
            entry = _entry_exits(rows, candidate)
            candidate.update(entry or {})
            candidate["posture"] = posture.get(candidate["date"], "unknown")
            candidate["below_ma20"] = below_ma20.get(candidate["date"])
            signals.append(candidate)

        for candidate in detect_c_candidates(rows):
            candidate["symbol"] = symbol
            candidate["high_close"] = rows[candidate["high_i"]]["close"]
            candidate["low_close"] = rows[candidate["low_i"]]["close"]
            candidate["date"] = rows[candidate["t"]]["date"]
            high_close_by_signal[(symbol, candidate["t"])] = candidate["high_close"]
            entry = _entry_exits(rows, candidate)
            candidate.update(entry or {})
            candidate["posture"] = posture.get(candidate["date"], "unknown")
            candidate["below_ma20"] = below_ma20.get(candidate["date"])
            # D = no close above H within 10 trading days after C signal.
            candidate["is_d"] = not any(
                row["close"] > candidate["high_close"]
                for row in rows[candidate["t"] + 1:candidate["t"] + 1 + C_ENTRY_BUY_DAYS]
            )
            signals.append(candidate)

    market_paths = _equal_weight_paths(benchmark_series, dates)

    if dry_run:
        return {"dry_run": True, "window": {"start": start, "end": end},
                "signal_counts": {
                    group: sum(s["group"] == group for s in signals)
                    for group in ("A", "B", "C")
                },
                "unbuyable": sum(bool(s.get("unbuyable")) for s in signals)}

    for signal in signals:
        signal["signal_date_index"] = dates.index(signal["date"])
        if signal.get("unbuyable"):
            signal["excess_rule"] = None
            continue
        t1 = dates.index(signal["date"]) + 1
        for days in HOLD_DAYS:
            exit_i = t1 + days
            if exit_i >= len(dates):
                continue
            stock = signal["returns"][days]
            base = benchmark_close.get(dates[t1])
            exit_close = benchmark_close.get(dates[exit_i])
            signal["returns"][days] = stock
            index_return = exit_close / base - 1 if base and exit_close else None
            signal["benchmarks"][days] = market_paths.get((t1, exit_i))
            signal["index_benchmarks"] = signal.get("index_benchmarks", {})
            signal["index_benchmarks"][days] = index_return
            signal[f"excess_{days}"] = (
                signal["returns"][days] - signal["benchmarks"][days]
                if signal["returns"][days] is not None
                and signal["benchmarks"][days] is not None
                else None
            )
        rule_exit = t1 + signal.get("rule_days", RULE_HOLD_DAYS)
        signal["excess_rule"] = (
            signal.get("rule_return") - market_paths.get((t1, rule_exit))
            if signal.get("rule_return") is not None
            and market_paths.get((t1, rule_exit)) is not None else None
        )
        signal["index_excess_rule"] = (
            signal.get("rule_return") - _rule_benchmark(signal, dates, benchmark_close)
            if signal.get("rule_return") is not None else None
        )
        for days in HOLD_DAYS:
            if signal.get(f"excess_{days}") is not None and signal["index_benchmarks"].get(days) is not None:
                signal[f"index_excess_{days}"] = (
                    signal["returns"][days] - signal["index_benchmarks"][days]
                )

    groups = {"A": [s for s in signals if s["group"] == "A"],
              "B": [s for s in signals if s["group"] == "B"],
              "C": [s for s in signals if s["group"] == "C" and not s["is_d"]],
              "D": [s for s in signals if s["group"] == "C" and s["is_d"]]}
    report = {"tool": "pattern_breakout_backtest", "generated_at": datetime.now().isoformat(timespec="seconds"),
              "window": {"start": start, "end": end}, "coverage": {
                  "symbols_total": len(series), "symbols_excluded": excluded_count,
                  "symbols_invalid": invalid_count, "signals": len(signals),
                  "unbuyable": sum(bool(s.get("unbuyable")) for s in signals)}}
    for group, items in groups.items():
        report[group] = {}
        for horizon in (*HOLD_DAYS, "rule"):
            key = "excess_rule" if horizon == "rule" else f"excess_{horizon}"
            report[group][str(horizon)] = _split_summary(items, key)
            index_key = "index_excess_rule" if horizon == "rule" else f"index_excess_{horizon}"
            report[group][f"index_{horizon}"] = _split_summary(items, index_key)
        report[group]["fake_breakout_pct"] = round(100 * sum(
            (date_i := s["signal_date_index"] + 1) < len(close_by_symbol[s["symbol"]]) and
            s.get("returns", {}).get(1) is not None and
            close_by_symbol[s["symbol"]][date_i] <
            high_close_by_signal[(s["symbol"], s["t"])]
            for s in items
        ) / max(1, sum(s.get("returns", {}).get(1) is not None for s in items)), 2)
    report["contrasts"] = {
        "A_minus_B_5d": _pair_difference(groups["A"], groups["B"], "excess_5"),
        "A_minus_D_5d": _pair_difference(groups["A"], groups["D"], "excess_5"),
        "A_minus_B_rule": _pair_difference(groups["A"], groups["B"], "excess_rule"),
        "A_minus_D_rule": _pair_difference(groups["A"], groups["D"], "excess_rule"),
    }
    report["benchmark"] = {
        "primary": "same-day all-A equal-weight, open to close",
        "secondary": "SSE Composite 000001.SH",
    }
    report["slices"] = {"ma20": {}, "posture": {}, "period": {}}
    for dimension in ("below_ma20", "posture"):
        values = sorted({str(s.get(dimension)) for s in signals})
        slice_name = "ma20" if dimension == "below_ma20" else dimension
        for value in values:
            selected = [s for s in signals if str(s.get(dimension)) == value]
            report["slices"][slice_name][value] = {
                group: {
                    str(horizon): _split_summary(
                        [s for s in selected if _group_of(s) == group],
                        "excess_rule" if horizon == "rule" else f"excess_{horizon}",
                    )
                    for horizon in (*HOLD_DAYS, "rule")
                }
                for group in ("A", "B", "C", "D")
            }
    dates_with_signals = sorted({s["date"] for s in signals})
    if dates_with_signals:
        cut = dates_with_signals[max(0, math.floor(len(dates_with_signals) * 0.6) - 1)]
        for label, selected in (
            ("first_60", [s for s in signals if s["date"] <= cut]),
            ("last_40", [s for s in signals if s["date"] > cut]),
        ):
            report["slices"]["period"][label] = {
                group: {
                    str(horizon): _split_summary(
                        [s for s in selected if _group_of(s) == group],
                        "excess_rule" if horizon == "rule" else f"excess_{horizon}",
                    )
                    for horizon in (*HOLD_DAYS, "rule")
                }
                for group in ("A", "B", "C", "D")
            }
    return report


def _group_of(signal: dict) -> str:
    return "D" if signal["group"] == "C" and signal["is_d"] else signal["group"]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", default=DEFAULT_START)
    parser.add_argument("--end", default=DEFAULT_END)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--output", default="docs/research/pattern-breakout-backtest-2026-10-24.json")
    args = parser.parse_args()
    result = run(args.start, args.end, dry_run=args.dry_run)
    if args.dry_run:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
