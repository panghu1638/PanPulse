"""T+N 前向评估共享引擎契约测试（2026-08-28 引擎统一）。

锁两类既有口径：picks 的 T+1 开盘基线 + 无基准超额退化；雷达的 T0 收盘
基线 + 缺基准即清空超额（不许伪造）。
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import eval_engine

BARS = [
    {"date": "2026-07-10", "close": 100.0},
    {"date": "2026-07-11", "open": 101.0, "close": 103.0},
    {"date": "2026-07-12", "open": 104.0, "close": 102.0},
    {"date": "2026-07-13", "open": 102.0, "close": 106.0},
]

# 10-05 口径：引擎按市场交易日定位 T+1..T+N，这里把合成 bars 的日期序列
# 当作连续交易日注入（缺日历会保守返回 None，见 unresolvable 组）
CAL_AFTER = ["2026-07-11", "2026-07-12", "2026-07-13"]
ELAPSED = "2026-07-13"


def test_t1_open_baseline_matches_pick_contract():
    result = eval_engine.evaluate_forward(
        BARS, "2026-07-10", 3, None,
        baseline="t1_open",
        trade_dates_after=CAL_AFTER, elapsed_through=ELAPSED,
    )
    # 基线 = T+1 开盘 101.0：T+1 收盘 +1.98%，T+2 +0.99%，T+3 +4.95%
    assert result.baseline_price == 101.0
    assert result.day_returns == [1.98, 0.99, 4.95]
    assert result.settled is True
    # 无基准：超额清空不许伪造（F1 修复后统一口径，惰性评估补齐后回填）
    assert result.day_excess == []
    assert result.max_drawdown is None


def test_t0_close_baseline_matches_signal_contract():
    result = eval_engine.evaluate_forward(
        BARS, "2026-07-10", 3, {},
        baseline="t0_close", want_drawdown=True,
        trade_dates_after=CAL_AFTER, elapsed_through=ELAPSED,
    )
    # 基线 = T0 收盘 100.0：+3.0 / +2.0 / +6.0；缺基准超额清空
    assert result.baseline_price == 100.0
    assert result.day_returns == [3.0, 2.0, 6.0]
    assert result.day_excess == []
    assert result.max_drawdown == round((1.02 / 1.03 - 1) * 100, 2)


def test_benchmark_excess_both_contracts():
    bench = {
        "2026-07-10": 200.0, "2026-07-11": 202.0,
        "2026-07-12": 204.0, "2026-07-13": 205.0,
    }
    pick = eval_engine.evaluate_forward(
        BARS, "2026-07-10", 3, bench,
        baseline="t1_open",
        trade_dates_after=CAL_AFTER, elapsed_through=ELAPSED,
    )
    # bench 传标量结构 {date: close}：open 查找按兼容规则退化为同一数值
    # （真实调用方 screener_api 的基准是 {open, close} 双字段结构）
    assert pick.baseline_price == 101.0
    signal = eval_engine.evaluate_forward(
        BARS, "2026-07-10", 3, bench,
        baseline="t0_close",
        trade_dates_after=CAL_AFTER, elapsed_through=ELAPSED,
    )
    # 信号口径：bench_base = T0 收盘 200 → T+1 超额 3.0-1.0=2.0，
    # T+2 2.0-2.0=0.0，T+3 6.0-2.5=3.5
    assert signal.day_excess == [2.0, 0.0, 3.5]


def test_unresolvable_cases_return_none():
    assert eval_engine.evaluate_forward(BARS, "2026-07-14", 3, None) is None  # 信号日不在 bars
    no_next_day = [{"date": "2026-07-10", "close": 100.0}]
    assert eval_engine.evaluate_forward(
        no_next_day, "2026-07-10", 3, None, baseline="t1_open",
        trade_dates_after=CAL_AFTER, elapsed_through=ELAPSED,
    ) is None  # T+1（日历 07-11）无当日K线：不可评估不顺延
    assert eval_engine.evaluate_forward([], "2026-07-10", 3, None) is None
    assert eval_engine.evaluate_forward(
        BARS, "2026-07-10", 3, None, trade_dates_after=[],
    ) is None  # 缺日历：保守不可评估
