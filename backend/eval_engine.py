"""T+N 前向评估共享引擎（2026-08-28 重复审查收敛）。

此前 screener_api._evaluate_pick（选股 picks）与 radar_ledger._evaluate_signal
（雷达信号）是两份独立演化的同构实现，约 70 行骨架逐字相同，口径差异隐藏
在复制粘贴里。统一后差异显性化为 evaluate_forward 的关键字参数：

- baseline="t1_open"（picks：T+1 开盘买入） | "t0_close"（雷达：T0 收盘基准）
- bench_lookup 与 baseline 对齐（开盘基线用基准开盘，收盘基线用基准收盘）
- 超额口径统一「任一日基准缺失即整体清空，不许伪造」（2026-09-08 外部审查
  F1 修复：原 picks 走 zero_fallback 把绝对收益记成超额且照常 settled 落章，
  惰性重评的 WHERE（settled=0 OR 超额为空）永远捞不回，指数闪断窗口结算的
  票超额口径被永久污染；清空后存 '[]'，由惰性评估在基准补齐后重算补真超额）
- want_drawdown（雷达记录最大回撤，picks 不记）

bars 获取与 bar 源选择留在调用方（个股 K 线 / 板块 K 线 / force_refresh
各不相同），本模块只做纯计算。
"""
from __future__ import annotations

from datetime import datetime
from typing import NamedTuple

import tushare_client as tc


class ForwardEval(NamedTuple):
    day_returns: list[float | None]   # T+1..T+N 按市场交易日定位；缺价日为 None 占位
    max_ret: float | None
    end_ret: float | None
    next_ret: float | None
    day_excess: list[float | None]    # 与 day_returns 同位置对齐；基准缺失整条清空为 []
    max_exc: float | None
    end_exc: float | None
    next_exc: float | None
    max_drawdown: float | None
    settled: bool
    baseline_price: float  # t1_open 口径即买入价；t0_close 口径即信号日收盘


def kline_days_needed(hold_days: int, entry_iso: str) -> int:
    """按信号日距今天数放大 K 线拉取窗口，保证旧信号也能补齐评估。"""
    days_needed = int(hold_days * 2 + 30)
    try:
        today_td = tc.resolve_calendar_trade_date(None)
        if today_td:
            entry_d = datetime.strptime(entry_iso, "%Y-%m-%d")
            today_d = datetime.strptime(today_td, "%Y%m%d")
            span = max((today_d - entry_d).days, 0)
            days_needed = max(days_needed, int(span / 1.8) + hold_days + 15)
    except Exception:
        pass
    return days_needed


def find_bar_index(bars: list[dict], date_iso: str) -> int | None:
    for i, bar in enumerate(bars):
        if bar.get("date") == date_iso:
            return i
    return None


def max_drawdown_from_returns(day_returns: list[float | None]) -> float | None:
    """逐日累计收益序列（%）的最大回撤（%）；None 占位日跳过，全空返回 None。"""
    values = [float(value) for value in day_returns if value is not None]
    if not values:
        return None
    peak = 1.0
    worst = 0.0
    for value in [0.0, *values]:
        equity = 1.0 + value / 100.0
        peak = max(peak, equity)
        if peak > 0:
            worst = min(worst, (equity / peak - 1.0) * 100.0)
    return round(worst, 2)


def market_trade_dates_after(after_iso: str, count: int) -> list[str]:
    """after_iso 之后 count 个市场交易日（ISO 升序，可含未来已排程日）。

    失败返回 []：调用方据此走「缺日历保守不可评估」，不拿K线邻位凑数。
    """
    if not after_iso or count <= 0:
        return []
    try:
        return tc.next_trade_dates(after_iso, count)
    except Exception:
        return []


def latest_elapsed_trade_date_iso() -> str:
    """已发生的最新市场交易日（ISO）；取不到返回空串（缺日历保守）。"""
    try:
        td = tc.resolve_calendar_trade_date(None)
        return f"{td[:4]}-{td[4:6]}-{td[6:8]}" if td else ""
    except Exception:
        return ""


def _resolve_bench(by_date: dict, target_date: str):
    """按日期精确查基准条目；缺失时等待补齐，不借用前日行情。

    兼容两种历史结构：{date: close}（radar_ledger）与
    {date: {"open": o, "close": c}}（screener_api）。
    """
    if not by_date or not target_date:
        return None
    return by_date.get(target_date)


def _bench_value(entry, key: str):
    if entry is None:
        return None
    val = entry.get(key) if isinstance(entry, dict) else entry
    return val if val and val > 0 else None


def lookup_bench_close(by_date: dict, target_date: str):
    return _bench_value(_resolve_bench(by_date, target_date), "close")


def lookup_bench_open(by_date: dict, target_date: str):
    return _bench_value(_resolve_bench(by_date, target_date), "open")


def evaluate_forward(
    bars: list[dict],
    signal_date_iso: str,
    hold_days: int,
    bench_by_date: dict | None = None,
    *,
    baseline: str = "t0_close",        # "t0_close" | "t1_open"
    want_drawdown: bool = False,
    trade_dates_after: list[str] | None = None,
    elapsed_through: str | None = None,
) -> ForwardEval | None:
    """按市场交易日定位 T+1..T+N 的前向评估（10-05 口径修复）。

    不可评估（缺信号日/缺日历/缺基线价/T+1 未发生或无当日K线）返回 None。
    目标日缺价/无效价：day_returns 该位置保留 None 占位——不压缩、不顺延、
    不伪造；更晚K线绝不顶替目标日。settled=窗口内每个市场交易日都有
    有效收盘且全部已发生。峰/末/首只在有效值上取。

    t1_open 口径：T+1 = 信号日后的首个市场交易日，以该日开盘价买入，
    day_returns[0] = T+1 收盘相对开盘的涨幅。t0_close 口径：T0 收盘为
    基准，T+1..T+N 收盘相对 T0 收盘。

    日历注入（测试/调用方可显式传）：trade_dates_after=信号日之后的
    市场交易日序列（可含未来），elapsed_through=已发生的最新市场交易日；
    缺省时经 tushare 日历解析，缺日历同样保守返回 None。
    """
    idx = find_bar_index(bars, signal_date_iso)
    if idx is None:
        return None
    if trade_dates_after is None:
        targets = market_trade_dates_after(signal_date_iso, hold_days)
    else:
        targets = list(trade_dates_after)[:hold_days]
    if len(targets) < hold_days:
        return None  # 缺日历/日历看不见 T+N：不可评估，不拿更近日期凑
    elapsed = elapsed_through if elapsed_through is not None else latest_elapsed_trade_date_iso()
    if not elapsed:
        return None  # 缺日历（最新已发生交易日未知）：保守不可评估
    by_date = {str(bar.get("date")): bar for bar in bars}
    if baseline == "t1_open":
        t1 = targets[0]
        if t1 > elapsed:
            return None  # 未成熟：T+1 市场交易日尚未发生
        buy_bar = by_date.get(t1)
        if buy_bar is None:
            return None  # T+1 已到但无当日K线（停牌/缺行情）：不顺延、不借更晚K线
        baseline_price = buy_bar.get("open")
        if not baseline_price or baseline_price <= 0:
            return None
        bench_base = lookup_bench_open(bench_by_date or {}, t1)
    else:
        baseline_price = bars[idx].get("close")
        if not baseline_price or baseline_price <= 0:
            return None
        bench_base = lookup_bench_close(bench_by_date or {}, signal_date_iso)

    benchmark_available = bool(bench_base and bench_base > 0)
    day_returns: list[float | None] = []
    day_excess: list[float | None] = []
    for target in targets:
        if target > elapsed:
            break  # 未成熟：只评已发生的市场交易日，位置到窗口尾白为止
        bar = by_date.get(target)
        close = (bar or {}).get("close")
        if close is None or close <= 0:
            day_returns.append(None)
            day_excess.append(None)
            continue
        stock_ret = (close - baseline_price) / baseline_price * 100
        day_returns.append(round(stock_ret, 2))
        if not benchmark_available:
            day_excess.append(None)
            continue
        bench_close = lookup_bench_close(bench_by_date or {}, target)
        if bench_close:
            bench_ret = (bench_close - bench_base) / bench_base * 100
            day_excess.append(round(stock_ret - bench_ret, 2))
        else:
            benchmark_available = False                  # 某日基准缺失：sticky 失效
            day_excess.append(None)
    if not benchmark_available:
        day_excess = []
    settled = len(day_returns) == hold_days and all(value is not None for value in day_returns)

    def valid(series: list[float | None]) -> list[float]:
        return [value for value in series if value is not None]

    valid_returns = valid(day_returns)
    valid_excess = valid(day_excess)
    return ForwardEval(
        day_returns,
        max(valid_returns) if valid_returns else None,
        valid_returns[-1] if valid_returns else None,
        day_returns[0] if day_returns and day_returns[0] is not None else None,
        day_excess,
        max(valid_excess) if valid_excess else None,
        valid_excess[-1] if valid_excess else None,
        day_excess[0] if day_excess and day_excess[0] is not None else None,
        max_drawdown_from_returns(day_returns) if want_drawdown else None,
        settled, baseline_price,
    )
