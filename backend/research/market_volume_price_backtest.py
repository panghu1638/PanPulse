"""Market volume-price state backtest (read-only; fixed parameters)."""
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
from statistics import NormalDist

import numpy as np
import pandas as pd

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from tushare_client import pro  # noqa: E402


START = "20150101"
END = "20261023"
CACHE_DIR = Path(__file__).resolve().parent / "cache"
DB_PATH = BACKEND / "reviews.db"
RECENT_DAILY_CACHE = CACHE_DIR / "tushare_daily_20251216_20261023.csv.gz"

VOLUME_WINDOW = 20
EXPANDING_VOLUME = 1.2
SHRINKING_VOLUME = 0.8
PRICE_MOVE = 0.5
TREND_WINDOW = 20
BREAKOUT_WINDOW = 60
RECOVERY_WINDOW = 10
COMPOSITE_WINDOW = 5
COMPOSITE_SHRINK_DAYS = 3
HOLD_DAYS = (1, 3, 5, 10)
PERIODS = (
    ("2015-2019", "20150101", "20191231"),
    ("2020-2023", "20200101", "20231231"),
    ("2024-now", "20240101", "20991231"),
)
GRID_TESTS = 9 * len(HOLD_DAYS)
BONFERRONI_ALPHA = 0.05 / GRID_TESTS
SENSITIVITY_VOLUME = {
    "low": (1.1, 0.7),
    "base": (1.2, 0.8),
    "high": (1.3, 0.9),
}


def _retry(method, **kwargs):
    last = None
    for attempt in range(5):
        try:
            return method(**kwargs)
        except Exception as exc:
            last = exc
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(str(last)) from last


def _cache_index() -> pd.DataFrame:
    path = CACHE_DIR / "market-index-000001-399001-20150101-20261023.csv.gz"
    if path.exists():
        return pd.read_csv(path, dtype={"trade_date": str})
    frames = []
    for code in ("000001.SH", "399001.SZ"):
        frame = _retry(
            pro.index_daily,
            ts_code=code,
            start_date=START,
            end_date=END,
            fields="ts_code,trade_date,close,pct_chg,vol,amount",
        )
        if frame is None or frame.empty:
            raise RuntimeError(f"index_daily 空返回：{code}")
        frames.append(frame.astype({"trade_date": str, "ts_code": str}))
    result = pd.concat(frames, ignore_index=True).sort_values("trade_date")
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    result.to_csv(path, index=False, compression="gzip")
    return result


def volume_label(ratio: float, *, expanding=EXPANDING_VOLUME,
                 shrinking=SHRINKING_VOLUME) -> str:
    if ratio >= expanding:
        return "放量"
    if ratio <= shrinking:
        return "缩量"
    return "平量"


def price_label(pct: float) -> str:
    if pct >= PRICE_MOVE:
        return "涨"
    if pct <= -PRICE_MOVE:
        return "跌"
    return "平"


def add_states(frame: pd.DataFrame, *, expanding=EXPANDING_VOLUME,
               shrinking=SHRINKING_VOLUME) -> pd.DataFrame:
    result = frame.sort_values("trade_date").copy()
    result["amount_yi"] = result["amount"].astype(float) / 100000
    result["ratio"] = result["amount_yi"] / result["amount_yi"].rolling(VOLUME_WINDOW).mean().shift(1)
    result["ma20"] = result["close"].rolling(TREND_WINDOW).mean()
    result["prior_high"] = result["close"].rolling(BREAKOUT_WINDOW).max().shift(1)
    result["volume_state"] = result["ratio"].map(
        lambda x: volume_label(float(x), expanding=expanding, shrinking=shrinking)
    )
    result["price_state"] = result["pct_chg"].map(price_label)
    result["grid"] = result["volume_state"] + result["price_state"]
    result["above_ma20"] = result["close"] >= result["ma20"]
    result["breakout_60d"] = result["close"] > result["prior_high"]
    high_rel = result["close"].rolling(BREAKOUT_WINDOW).apply(
        lambda x: int(np.argmax(x)), raw=True
    ).shift(1)
    # rolling(60) 在 i-1 行的 argmax 是窗口内相对下标（0=窗口首根 i-60，59=昨日 i-1），
    # 距前高天数 = BREAKOUT_WINDOW - 相对下标。原代码用「绝对行号 - 相对下标」，
    # 差值随行号线性放大，导致 pullback_unrecovered_10d 几乎恒真（2597/2867）。
    result["days_since_high"] = BREAKOUT_WINDOW - high_rel
    result["pullback_unrecovered_10d"] = (
        (result["days_since_high"] >= RECOVERY_WINDOW)
        & (result["close"] < result["prior_high"])
    )
    shrink_days = result["ratio"].le(shrinking).shift(1).rolling(COMPOSITE_WINDOW).sum()
    close_change = result["close"].shift(1) / result["close"].shift(COMPOSITE_WINDOW + 1) - 1
    result["composite_rule"] = (
        (shrink_days >= COMPOSITE_SHRINK_DAYS)
        & (close_change < 0)
        & (result["volume_state"] == "放量")
        & (result["price_state"] == "涨")
    )
    return result


def newey_west_slope(
    x: list[float] | np.ndarray, y: list[float] | np.ndarray, lag: int
) -> dict:
    """OLS slope with HAC covariance; lag is in trading observations."""
    x_values = np.asarray(x, dtype=float)
    y_values = np.asarray(y, dtype=float)
    n = len(y_values)
    denominator = float(np.dot(x_values - x_values.mean(), x_values - x_values.mean()))
    if n <= 2 or denominator == 0:
        return {"slope": None, "se": None, "t_stat": None, "p_value": None}
    x_mean, y_mean = x_values.mean(), y_values.mean()
    centered_x = x_values - x_mean
    slope = float(np.dot(centered_x, y_values - y_mean) / np.dot(centered_x, centered_x))
    fitted = y_mean + slope * centered_x
    residual = y_values - fitted
    meat = float(np.dot(centered_x * residual, centered_x * residual))
    max_lag = min(int(lag), n - 1)
    for lags in range(1, max_lag + 1):
        weight = 1 - lags / (max_lag + 1)
        gamma = float(np.dot(
            centered_x[lags:] * residual[lags:],
            centered_x[:-lags] * residual[:-lags],
        ))
        meat += 2 * weight * gamma
    correction = n / max(1, n - max_lag - 1)
    variance = meat / denominator**2 * correction
    se = math.sqrt(max(0.0, variance))
    t_stat = slope / se if se else None
    p_value = 2 * NormalDist().cdf(-abs(t_stat)) if t_stat is not None else None
    return {
        "slope": slope,
        "se": se,
        "t_stat": t_stat,
        "p_value": p_value,
    }


def _future_returns(close: pd.Series, horizon: int) -> pd.Series:
    return close.shift(-horizon) / close - 1


def _state_summary(
    data: pd.DataFrame, state: str, horizon: int, target: str
) -> dict:
    valid = data[["grid", target]].dropna()
    indicator = (valid["grid"] == state).astype(float)
    values = valid[target].astype(float)
    unconditional = float(values.mean())
    excess = values - unconditional
    regression = newey_west_slope(indicator, excess, horizon)
    selected = values[indicator == 1]
    return {
        "samples": int(indicator.sum()),
        "mean_pct": round(float(selected.mean()) * 100, 3) if len(selected) else None,
        "win_rate_pct": round(float((selected > 0).mean()) * 100, 2) if len(selected) else None,
        "unconditional_pct": round(unconditional * 100, 3),
        "excess_pct": round(regression["slope"] * 100, 3) if regression["slope"] is not None else None,
        "nw_se_pct": round(regression["se"] * 100, 3) if regression["se"] is not None else None,
        "t_stat": round(regression["t_stat"], 3) if regression["t_stat"] is not None else None,
        "p_value": regression["p_value"],
        "bonferroni_significant": (
            regression["p_value"] is not None
            and regression["p_value"] < BONFERRONI_ALPHA
        ),
        "insufficient_samples": int(indicator.sum()) < 30,
    }


def _other_state_summary(data: pd.DataFrame, state: str, horizon: int, target: str) -> dict:
    valid = data[[state, target]].dropna()
    indicator = valid[state].astype(bool).astype(float)
    values = valid[target].astype(float)
    regression = newey_west_slope(indicator, values - values.mean(), horizon)
    selected = values[indicator == 1]
    return {
        "samples": int(indicator.sum()),
        "mean_pct": round(float(selected.mean()) * 100, 3) if len(selected) else None,
        "win_rate_pct": round(float((selected > 0).mean()) * 100, 2) if len(selected) else None,
        "unconditional_pct": round(float(values.mean()) * 100, 3),
        "excess_pct": round(regression["slope"] * 100, 3) if regression["slope"] is not None else None,
        "nw_se_pct": round(regression["se"] * 100, 3) if regression["se"] is not None else None,
        "t_stat": round(regression["t_stat"], 3) if regression["t_stat"] is not None else None,
        "p_value": regression["p_value"],
        "bonferroni_significant": (
            regression["p_value"] is not None
            and regression["p_value"] < BONFERRONI_ALPHA
        ),
        "insufficient_samples": int(indicator.sum()) < 30,
    }


def _equal_weight_returns() -> pd.DataFrame:
    daily = pd.read_csv(
        RECENT_DAILY_CACHE,
        dtype={"trade_date": str, "ts_code": str},
        usecols=["trade_date", "ts_code", "close"],
    )
    pivot = daily.pivot(index="trade_date", columns="ts_code", values="close").sort_index()
    returns = pivot.pct_change(fill_method=None).mean(axis=1)
    return pd.DataFrame({
        "trade_date": returns.index,
        "ew_close_index": 1 + returns.fillna(0).cumsum(),
    }).reset_index(drop=True)


def _pulse_consistency(sh_index: pd.DataFrame) -> dict:
    with closing(sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)) as conn:
        pulse = pd.read_sql(
            "SELECT trade_date,amount_yi FROM market_pulse_history",
            conn,
        )
    pulse["trade_date"] = pulse["trade_date"].str.replace("-", "", regex=False)
    merged = sh_index[["trade_date", "amount_yi"]].merge(
        pulse, on="trade_date", suffixes=("_index", "_pulse")
    )
    if len(merged) < 2:
        return {"overlap_days": int(len(merged)), "correlation": None}
    correlation = float(merged["amount_yi_index"].corr(merged["amount_yi_pulse"]))
    return {"overlap_days": int(len(merged)), "correlation": round(correlation, 4)}


def run(*, dry_run: bool = False) -> dict:
    raw = _cache_index()
    amount = raw.groupby("trade_date", as_index=False)["amount"].sum()
    sh = raw[raw["ts_code"] == "000001.SH"][
        ["trade_date", "close", "pct_chg"]
    ].merge(amount, on="trade_date", validate="one_to_one")
    data = add_states(sh)
    if data["trade_date"].min() > "20150601" or data.dropna(subset=["ratio"]).shape[0] < 2400:
        raise RuntimeError("样本起点或交易日数不满足施工令")

    report: dict = {
        "tool": "market_volume_price_backtest",
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "window": {"start": data["trade_date"].min(), "end": data["trade_date"].max()},
        "trade_days": int(len(data)),
        "params": {
            "volume_window": VOLUME_WINDOW,
            "expanding_volume": EXPANDING_VOLUME,
            "shrinking_volume": SHRINKING_VOLUME,
            "price_move_pct": PRICE_MOVE,
            "trend_window": TREND_WINDOW,
            "breakout_window": BREAKOUT_WINDOW,
            "recovery_window": RECOVERY_WINDOW,
        },
        "multiple_testing": {
            "tests": GRID_TESTS,
            "bonferroni_alpha": BONFERRONI_ALPHA,
        },
        "amount_consistency": _pulse_consistency(data),
        "equal_weight_note": "全市场等权仅覆盖近一年缓存；主结论使用上证收益。",
    }
    if dry_run:
        return {
            "dry_run": True,
            "window": report["window"],
            "trade_days": report["trade_days"],
            "grid_counts": data.groupby("grid").size().astype(int).to_dict(),
        }

    horizons = {}
    for days in HOLD_DAYS:
        data[f"sh_{days}"] = _future_returns(data["close"], days)
        horizons[days] = f"sh_{days}"

    grid_states = [f"{volume}{price}" for volume in ("放量", "平量", "缩量") for price in ("涨", "平", "跌")]
    summaries: dict[str, dict] = {}
    bonferroni_items = []
    for days, target in horizons.items():
        summaries[f"{days}d"] = {
            state: _state_summary(data, state, days, target)
            for state in grid_states
        }
        for state in grid_states:
            stats = summaries[f"{days}d"][state]
            if stats["bonferroni_significant"]:
                bonferroni_items.append({"state": state, "horizon": days, **stats})

    other_states = {
        "above_ma20": data["above_ma20"],
        "below_ma20": ~data["above_ma20"],
        "breakout_60d": data["breakout_60d"],
        "pullback_unrecovered_10d": data["pullback_unrecovered_10d"],
        "composite_rule": data["composite_rule"],
    }
    for name, values in other_states.items():
        data[name] = values
        summaries[name] = {
            f"{days}d": _other_state_summary(data, name, days, target)
            for days, target in horizons.items()
        }

    periods = {}
    for name, start, end in PERIODS:
        part = data[(data["trade_date"] >= start) & (data["trade_date"] <= end)]
        periods[name] = {
            state: {
                f"{days}d": (
                    _state_summary(part, state, days, target)
                    if state in grid_states
                    else _other_state_summary(part, state, days, target)
                )
                for days, target in horizons.items()
            }
            for state in grid_states + list(other_states)
        }

    ew = _equal_weight_returns()
    recent = data.merge(ew, on="trade_date", how="inner")
    recent_indicator = recent["grid"]
    for days in HOLD_DAYS:
        recent[f"ew_{days}"] = _future_returns(recent["ew_close_index"], days)
    equal_weight = {
        state: {
            f"{days}d": (
                _other_state_summary(
                    recent.assign(_state=(recent_indicator == state) if state in grid_states else recent[state]),
                    "_state", days, f"ew_{days}",
                )
            )
            for days in HOLD_DAYS
        }
        for state in grid_states + list(other_states)
    }

    latest = data.dropna(subset=["grid"]).iloc[-1]
    latest_state = str(latest["grid"])
    current = {
        "trade_date": str(latest["trade_date"]),
        "grid": latest_state,
        "ratio": round(float(latest["ratio"]), 3),
        "above_ma20": bool(latest["above_ma20"]),
        "breakout_60d": bool(latest["breakout_60d"]),
        "pullback_unrecovered_10d": bool(latest["pullback_unrecovered_10d"]),
        "composite_rule": bool(latest["composite_rule"]),
        # 只放当前这一格自己的历史；整张 summaries 曾让报告把「放量涨」的数字
        # 当成当前格「平量涨」的历史（数字张冠李戴）
        "history": {
            f"{days}d": summaries[f"{days}d"][latest_state] for days in HOLD_DAYS
        },
    }

    sensitivity = {}
    for label, (expanding, shrinking) in SENSITIVITY_VOLUME.items():
        sample = add_states(sh, expanding=expanding, shrinking=shrinking)
        for days in HOLD_DAYS:
            sample[f"sh_{days}"] = _future_returns(sample["close"], days)
        # 两层结构 state → horizon；原推导写成单层，四个期限互相覆盖只剩 10 日
        sensitivity[label] = {
            state: {
                f"{days}d": _state_summary(sample, state, days, f"sh_{days}")
                for days in HOLD_DAYS
            }
            for state in [f"{volume}{price}" for volume in ("放量", "平量", "缩量") for price in ("涨", "平", "跌")]
        }
        sample_latest = sample.dropna(subset=["ratio"]).iloc[-1]
        sample_state = str(sample_latest["grid"])
        sensitivity[label]["current"] = {
            "trade_date": str(sample_latest["trade_date"]),
            "grid": sample_state,
            "ratio": round(float(sample_latest["ratio"]), 3),
            "history": {
                f"{days}d": sensitivity[label][sample_state][f"{days}d"]
                for days in HOLD_DAYS
            },
        }

    report.update({
        "states": summaries,
        "periods": periods,
        "equal_weight_recent": equal_weight,
        "current": current,
        "bonferroni_significant": bonferroni_items,
        "sensitivity": sensitivity,
    })
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--output", default="docs/research/market-volume-price-backtest-2026-10-24.json")
    args = parser.parse_args()
    result = run(dry_run=args.dry_run)
    if args.dry_run:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return
    path = Path(args.output)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
