"""T+N 评估按市场交易日定位的口径契约测试（10-05 任务，AC1）。

旧实现（backend/eval_engine.py:119-154）按股票K线数组位置切窗口，个股
停牌/缺价时有三种坏形态：
  (a) 后续K线被顺延顶进 T+1..T+N 槽位——更晚的涨停可被当成原定买入日
      的一字板（screener_api.py:230 同病，bars[idx+1] 取的是位置而非日期）；
  (b) 缺价 continue 压缩 subsequent 数组，位置整体前移；
  (c) settled 只比截片长度，不比「市场交易日窗口是否全部有效」。

修法（2026-10-12 拍板 R1/R2）：T+1..T+N 一律按市场交易日历定位；
目标日缺价保留 None 占位（不压缩、不顺延、不伪造 0 收益）；
settled = 窗口内全部位置有效；缺日历/未成熟/T+1 缺基准保守处理。

日历注入：trade_dates_after（信号日之后的市场交易日序列，可含未来）
+ elapsed_through（已发生的最新市场交易日）。生产路径由 eval_engine
经 tushare 日历解析（缺日历同样保守 None）；本文件注入纯合成日历。

信号日 S=2026-09-04（周五）；CAL=09-07..09-11（周一至周五）；
周末 09-05/09-06 不在日历内——任何K线/窗口都不得消费非交易日。
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import eval_engine
import screener_api

S = "2026-09-04"  # 信号日（周五）
WEEKEND = ["2026-09-05", "2026-09-06"]
CAL = ["2026-09-07", "2026-09-08", "2026-09-09", "2026-09-10", "2026-09-11"]

# 信号日收盘 10.0；T+1 开盘 9.5；T+1..T+3 收盘 10.5 / 10.4 / 10.8
#   t1_open 基线 9.5  → 逐日 +10.53 / +9.47 / +13.68
#   t0_close 基线 10.0 → 逐日 +5.0 / +4.0 / +8.0
FULL_BARS = [
    {"date": S, "open": 10.0, "high": 10.2, "low": 9.9, "close": 10.0},
    {"date": CAL[0], "open": 9.5, "high": 10.4, "low": 9.4, "close": 10.5},
    {"date": CAL[1], "open": 10.6, "high": 10.7, "low": 10.3, "close": 10.4},
    {"date": CAL[2], "open": 10.4, "high": 10.9, "low": 10.2, "close": 10.8},
]

BENCH = {
    S: {"open": 100.0, "close": 100.0},
    CAL[0]: {"open": 100.0, "close": 101.0},
    CAL[1]: {"open": 101.0, "close": 102.0},
    CAL[2]: {"open": 102.0, "close": 103.0},
}


def evaluate(bars, hold_days, *, baseline="t1_open", bench=None,
             trade_dates_after=None, elapsed_through=None, **extra):
    kwargs = dict(trade_dates_after=trade_dates_after if trade_dates_after is not None else CAL,
                  elapsed_through=elapsed_through if elapsed_through is not None else CAL[2])
    kwargs.update(extra)
    return eval_engine.evaluate_forward(
        bars, S, hold_days, bench, baseline=baseline, **kwargs,
    )


class FullWindowByCalendarTest(unittest.TestCase):
    """① 完整路径：日历驱动的双基线全窗口结算。"""

    def test_t1_open_full_path(self):
        result = evaluate(FULL_BARS, 3, baseline="t1_open")
        self.assertEqual(result.baseline_price, 9.5)
        self.assertEqual(result.day_returns, [10.53, 9.47, 13.68])
        self.assertTrue(result.settled)
        self.assertEqual(result.next_ret, 10.53)
        self.assertEqual(result.end_ret, 13.68)
        self.assertEqual(result.max_ret, 13.68)

    def test_t0_close_full_path(self):
        result = evaluate(FULL_BARS, 3, baseline="t0_close", want_drawdown=True)
        self.assertEqual(result.baseline_price, 10.0)
        self.assertEqual(result.day_returns, [5.0, 4.0, 8.0])
        self.assertTrue(result.settled)
        # 1.05 → 1.04 → 1.08：最大回撤 -0.95%
        self.assertEqual(result.max_drawdown, round((1.04 / 1.05 - 1) * 100, 2))


class WeekendHolidayTest(unittest.TestCase):
    """② 周末/节假日：非交易日绝不进入窗口，即便K线里混进了周末bar。"""

    def test_weekend_bar_never_consumed(self):
        bars = [
            FULL_BARS[0],
            {"date": WEEKEND[0], "open": 11.0, "close": 11.5},   # 混入的周六bar
            FULL_BARS[1],
            FULL_BARS[2],
        ]
        result = evaluate(bars, 2, elapsed_through=CAL[1])
        # 基线必须是 CAL[0]（周一）开盘 9.5，不是周六 11.0
        self.assertEqual(result.baseline_price, 9.5)
        self.assertEqual(result.day_returns, [10.53, 9.47])

    def test_window_after_friday_starts_monday(self):
        bars = [FULL_BARS[0], FULL_BARS[1]]
        result = evaluate(bars, 1, elapsed_through=CAL[0])
        self.assertEqual(result.day_returns, [10.53])
        self.assertTrue(result.settled)


class T1SuspendedTest(unittest.TestCase):
    """③ T+1 停牌/缺基准：不可顺延——更晚K线不能替代原定买入日。"""

    def test_t1_missing_bar_returns_none_even_if_later_bars_exist(self):
        bars = [FULL_BARS[0], FULL_BARS[2]]  # 缺 CAL[0]，有 CAL[1]
        self.assertIsNone(evaluate(bars, 2, elapsed_through=CAL[1]))

    def test_t1_invalid_open_returns_none(self):
        bars = [
            FULL_BARS[0],
            {"date": CAL[0], "open": 0.0, "high": 0.0, "low": 0.0, "close": 10.5},
            FULL_BARS[2],
        ]
        self.assertIsNone(evaluate(bars, 2, elapsed_through=CAL[1]))


class MidWindowMissingPriceTest(unittest.TestCase):
    """④ 中间缺价/无效价：None 占位不压缩，更晚K线不顶进空槽。"""

    def test_t0_close_middle_gap_keeps_position(self):
        bars = [FULL_BARS[0], FULL_BARS[1], FULL_BARS[3]]  # 缺 CAL[1]
        result = evaluate(bars, 3, baseline="t0_close")
        self.assertEqual(result.day_returns, [5.0, None, 8.0])
        self.assertFalse(result.settled)
        # 峰/末/首只在有效值上取：max 8.0、末 8.0、首 5.0
        self.assertEqual(result.max_ret, 8.0)
        self.assertEqual(result.end_ret, 8.0)
        self.assertEqual(result.next_ret, 5.0)

    def test_t1_open_middle_gap_keeps_position(self):
        bars = [FULL_BARS[0], FULL_BARS[1], FULL_BARS[3]]
        result = evaluate(bars, 3, baseline="t1_open")
        self.assertEqual(result.day_returns, [10.53, None, 13.68])
        self.assertFalse(result.settled)

    def test_hold2_old_bug_would_settle_with_shifted_bar(self):
        # 旧口径：bars[idx+1: idx+3] = [CAL[0], CAL[2]] 长度够 → settled=True，
        # CAL[2] 的涨幅（13.68）被错标成 T+2。新口径必须 [10.53, None] 且不结算。
        bars = [FULL_BARS[0], FULL_BARS[1], FULL_BARS[3]]
        result = evaluate(bars, 2, elapsed_through=CAL[4])
        self.assertEqual(result.day_returns, [10.53, None])
        self.assertFalse(result.settled)

    def test_invalid_close_same_as_missing(self):
        bars = [
            FULL_BARS[0], FULL_BARS[1],
            {"date": CAL[1], "open": 10.6, "close": 0},
            FULL_BARS[3],
        ]
        result = evaluate(bars, 3, baseline="t0_close")
        self.assertEqual(result.day_returns, [5.0, None, 8.0])
        self.assertFalse(result.settled)

    def test_drawdown_skips_none_positions(self):
        bars = [FULL_BARS[0], FULL_BARS[1], FULL_BARS[3]]
        result = evaluate(bars, 3, baseline="t0_close", want_drawdown=True)
        # 有效值 [5.0, 8.0]：单调向上，无回撤
        self.assertEqual(result.max_drawdown, 0.0)


class ImmatureWindowTest(unittest.TestCase):
    """⑤ T+N 未成熟：只评已发生的市场交易日，部分窗口不结算。"""

    def test_partial_window_when_elapsed_midway(self):
        result = evaluate(FULL_BARS, 3, elapsed_through=CAL[0])
        self.assertEqual(result.day_returns, [10.53])
        self.assertFalse(result.settled)

    def test_t1_not_yet_elapsed_returns_none(self):
        # 信号日就是最新已发生交易日：还没有 T+1 开盘价，不可评估
        self.assertIsNone(evaluate(FULL_BARS, 2, elapsed_through=S))


class MissingCalendarOrBenchTest(unittest.TestCase):
    """⑥ 缺日历/缺基准的保守处理。"""

    def test_empty_calendar_returns_none(self):
        self.assertIsNone(evaluate(FULL_BARS, 3, trade_dates_after=[]))

    def test_calendar_shorter_than_hold_days_returns_none(self):
        # 日历看不见 T+N（未来排程不足）：保守不可评估，不拿更近的日期凑
        self.assertIsNone(evaluate(FULL_BARS, 3, trade_dates_after=CAL[:2],
                                   elapsed_through=CAL[2]))

    def test_missing_elapsed_through_returns_none(self):
        self.assertIsNone(evaluate(FULL_BARS, 3, elapsed_through=""))

    def test_missing_bench_degrades_to_absolute_not_fake_excess(self):
        result = evaluate(FULL_BARS, 3, baseline="t1_open", bench=None)
        self.assertEqual(result.day_returns, [10.53, 9.47, 13.68])
        self.assertTrue(result.settled)
        self.assertEqual(result.day_excess, [])


class SettledSemanticsTest(unittest.TestCase):
    """⑦ settled=市场交易日窗口内全部位置有效。"""

    def test_all_valid_and_elapsed_settles(self):
        self.assertTrue(evaluate(FULL_BARS, 3, elapsed_through=CAL[2]).settled)

    def test_none_position_blocks_settlement_even_at_full_length(self):
        bars = [FULL_BARS[0], FULL_BARS[1], FULL_BARS[3]]
        result = evaluate(bars, 3, elapsed_through=CAL[4])
        self.assertEqual(len(result.day_returns), 3)  # 位置齐了
        self.assertIn(None, result.day_returns)      # 但有缺价
        self.assertFalse(result.settled)              # 不结算

    def test_partial_window_not_settled_t0_close(self):
        result = evaluate(FULL_BARS, 3, baseline="t0_close", elapsed_through=CAL[1])
        self.assertEqual(result.day_returns, [5.0, 4.0])
        self.assertFalse(result.settled)


class ExcessAlignmentTest(unittest.TestCase):
    """⑧ 超额数组与收益数组同位置对齐；任一日基准缺失整条清空（既有口径）。"""

    def test_excess_aligned_with_none_positions(self):
        bars = [FULL_BARS[0], FULL_BARS[1], FULL_BARS[3]]
        result = evaluate(bars, 3, baseline="t1_open", bench=BENCH)
        # 基准 T+1 开盘 100 → CAL[0/1/2] 收盘 101/102/103：+1/+2/+3
        self.assertEqual(result.day_excess, [10.53 - 1.0, None, 13.68 - 3.0])

    def test_bench_gap_midwindow_clears_excess_only(self):
        bench = {k: v for k, v in BENCH.items() if k != CAL[1]}
        result = evaluate(FULL_BARS, 3, baseline="t1_open", bench=bench)
        self.assertEqual(result.day_excess, [])                 # sticky 清空
        self.assertEqual(result.day_returns, [10.53, 9.47, 13.68])  # 绝对不受影响

    def test_t0_close_excess_full(self):
        result = evaluate(FULL_BARS, 3, baseline="t0_close", bench=BENCH)
        self.assertEqual(result.day_excess, [5.0 - 1.0, 4.0 - 2.0, 8.0 - 3.0])


class UnbuyableUsesCalendarT1Test(unittest.TestCase):
    """⑨ 一字板判断用日历 T+1 当日bar——不能把更晚的涨停判成买入日涨停。"""

    ONE_WORD_T1 = {"date": CAL[0], "open": 11.0, "high": 11.0, "low": 11.0, "close": 11.0}
    ONE_WORD_T2 = {"date": CAL[1], "open": 11.0, "high": 11.0, "low": 11.0, "close": 11.0}

    def _evaluate_pick(self, bars, hold_days=2, elapsed=CAL[1]):
        with mock.patch.object(eval_engine, "kline_days_needed", lambda *_: 60), \
             mock.patch.object(screener_api.tc, "get_kline", lambda *a, **k: bars), \
             mock.patch.object(eval_engine, "market_trade_dates_after",
                               lambda after, count: CAL[:count]), \
             mock.patch.object(eval_engine, "latest_elapsed_trade_date_iso",
                               lambda: elapsed):
            return screener_api._evaluate_pick("600001", S, hold_days, {})

    def test_t1_one_word_board_is_unbuyable(self):
        result = self._evaluate_pick([FULL_BARS[0], self.ONE_WORD_T1, FULL_BARS[2]])
        self.assertIsNotNone(result)
        (day_returns, *_tail, settled, entry_price, unbuyable) = result
        self.assertTrue(unbuyable)
        self.assertTrue(settled)
        self.assertEqual(day_returns, [])
        self.assertEqual(entry_price, 11.0)

    def test_t1_suspended_t2_one_word_is_not_unbuyable(self):
        # 旧口径 bars[idx+1] 位置上是 CAL[1] 一字板 → 误标 unbuyable；
        # 新口径：T+1（CAL[0]）停牌无bar → 整体不可评估，不结算不标记
        bars = [FULL_BARS[0], self.ONE_WORD_T2, FULL_BARS[3]]
        self.assertIsNone(self._evaluate_pick(bars))

    def test_t1_normal_t2_one_word_buyable(self):
        result = self._evaluate_pick([FULL_BARS[0], FULL_BARS[1], self.ONE_WORD_T2])
        self.assertIsNotNone(result)
        day_returns, max_ret, end_ret, next_ret, *_rest, settled, entry_price, unbuyable = result
        self.assertFalse(unbuyable)
        self.assertEqual(entry_price, 9.5)
        # T+2 一字收盘 11.0 相对基线 9.5：+15.79
        self.assertEqual(day_returns, [10.53, round((11.0 / 9.5 - 1) * 100, 2)])
        self.assertTrue(settled)


class StoredSeriesPositionsTest(unittest.TestCase):
    """⑩ 读侧契约：day_returns/day_excess 的 JSON null 保留位置，不压缩。"""

    def test_parse_preserves_none_positions(self):
        self.assertEqual(
            screener_api._parse_day_returns("[1.0, null, 3.0]"), [1.0, None, 3.0],
        )
        self.assertEqual(screener_api._parse_day_returns("[]"), [])
        self.assertEqual(screener_api._parse_day_returns(""), [])
        self.assertEqual(screener_api._parse_day_returns(None), [])


if __name__ == "__main__":
    unittest.main()
