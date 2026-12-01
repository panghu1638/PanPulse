# -*- coding: utf-8 -*-
"""#8 点火·超跌首板单测（2026-09-02 审查修复配套）。

覆盖四个修复点：①回检满3根K线才判（跨周末不再单根草率判定）；
②回检基准取同一条 qfq 序列的 entry 收盘（不信东财池裸价参数）；
④指标计算走 qfq、当日无K线不凑数；排序与上限。
"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))

import oversold_rebound_screener as obs


def _bar(d, close, vol=100, high=None, low=None):
    return {"date": d, "open": close, "close": close,
            "high": high if high is not None else close,
            "low": low if low is not None else close,
            "vol": vol, "amount": 0}


class CheckResistanceTest(unittest.TestCase):
    def _run(self, bars):
        with mock.patch.object(obs.tc, "get_kline", return_value=bars):
            return obs.check_resistance("600000", "2026-08-21", 10.0)

    def test_premature_window_returns_empty(self):
        # 8/21(周五) 出票，到 8/24(周一) 只有 1 根K线——不判定（旧逻辑曾用
        # 单根收盘把秦安股份误标"放弃"，实际到期 +10.8%）
        bars = [_bar("2026-08-21", 10.0)] + [_bar("2026-08-24", 9.0)]
        self.assertEqual(self._run(bars), {})

    def test_two_bars_still_insufficient(self):
        bars = [_bar("2026-08-21", 10.0), _bar("2026-08-24", 9.0), _bar("2026-08-25", 9.2)]
        self.assertEqual(self._run(bars), {})

    def test_full_window_resist_pass(self):
        bars = [_bar("2026-08-21", 10.0)] + [
            _bar("2026-08-24", 9.8), _bar("2026-08-25", 9.9), _bar("2026-08-26", 10.1),
        ]
        out = self._run(bars)
        self.assertTrue(out["is_resistant"])          # 最低 9.8 = -2% ≥ -3% 容错
        self.assertFalse(out["is_core"])
        self.assertEqual(out["resist_pct"], -2.0)

    def test_full_window_resist_fail(self):
        bars = [_bar("2026-08-21", 10.0)] + [
            _bar("2026-08-24", 9.4), _bar("2026-08-25", 9.5), _bar("2026-08-26", 9.6),
        ]
        out = self._run(bars)
        self.assertFalse(out["is_resistant"])         # 最低 9.4 = -6% 破容错

    def test_core_requires_15pct_bounce(self):
        bars = [_bar("2026-08-21", 10.0)] + [
            _bar("2026-08-24", 11.0), _bar("2026-08-25", 11.5), _bar("2026-08-26", 11.6),
        ]
        out = self._run(bars)
        self.assertTrue(out["is_resistant"])
        self.assertTrue(out["is_core"])               # 窗口末 +16%

    def test_baseline_from_series_not_stored_price(self):
        # 序列里 entry 收盘 10（qfq），传入的 entry_close=5 是东财池裸价：
        # 必须用序列基准——最低 9.0 相对 10 是 -10%（不抗跌），相对 5 是 +80%
        bars = [_bar("2026-08-21", 10.0)] + [
            _bar("2026-08-24", 9.0), _bar("2026-08-25", 9.1), _bar("2026-08-26", 9.2),
        ]
        with mock.patch.object(obs.tc, "get_kline", return_value=bars):
            out = obs.check_resistance("600000", "2026-08-21", 5.0)
        self.assertFalse(out["is_resistant"])


class ComputeMetricsTest(unittest.TestCase):
    def _bars(self):
        # 21 根：前 20 根从 10 跌到 8.2 区间，末根（目标日）收 8.2、高 10、低 8
        bars = []
        for i in range(20):
            c = 10.0 - 0.09 * i
            bars.append(_bar(f"2026-08-{i + 1:02d}", round(c, 2), vol=100,
                             high=round(c + 0.1, 2), low=round(c - 0.1, 2)))
        bars.append(_bar("2026-08-21", 8.2, vol=200, high=10.0, low=8.0))
        return bars

    def test_missing_target_bar_returns_none(self):
        bars = self._bars()[:-1]  # 末根（目标日）缺失 → 不拿旧K线凑数
        with mock.patch.object(obs.tc, "get_kline", return_value=bars):
            out = obs._compute_metrics("600000", "n", "20260821", 8.2, 50, "x")
        # 2026-09-23 P1-F：由静默 None 改为 no_bar 标记，供扫描循环识别
        # 「数据未就绪」并在全部候选均无当日K线时拒绝落库
        self.assertIsNotNone(out)
        self.assertEqual(out.get("no_bar"), "600000")

    def test_metrics_math_and_display_close(self):
        with mock.patch.object(obs.tc, "get_kline", return_value=self._bars()):
            out = obs._compute_metrics("600000", "n", "20260821", 8.21, 50, "行业")
        self.assertIsNotNone(out)
        self.assertEqual(out["close"], 8.21)          # 展示价=东财池裸价
        self.assertLessEqual(out["drop_20d"], -17.0)  # 8.2/10-1 = -18%
        self.assertEqual(out["vol_ratio"], 2.0)       # 200 / 100


class PoolRowParseTest(unittest.TestCase):
    def test_price_unit_li_to_yuan(self):
        # 东财池 p 单位=厘(元×1000)：9/7 实锤百合花 p=58040、真实收盘 58.04 元。
        # 漏除 1000 时 entry_close 以 1000 倍入库，未结算期间选股跟踪页
        # 「入选 58040」直出（评估机要等 T+1 开盘价回写才自愈）。
        rows = obs._zt_pool_to_df_rows([{
            "c": "603823", "n": "百合花", "p": 58040, "amount": 777548480,
            "ltsz": 24165981540.16, "tshare": 24165982004.48,
            "lbc": 1, "hybk": "化学制品", "zttj": {"days": 1, "ct": 1},
            "fbt": 93409, "zbc": 1,
        }])
        self.assertEqual(rows[0]["close"], 58.04)
        self.assertAlmostEqual(rows[0]["circ_mv"], 241.66, places=1)  # ltsz/1e8 亿


class RankAndCapTest(unittest.TestCase):
    def test_bounce_desc_and_cap(self):
        picks = [{"code": f"{i:06d}", "bounce_from_low": i, "vol_ratio": 1.0}
                 for i in range(25)]
        ranked = obs.rank_and_cap_picks(picks)
        self.assertEqual(len(ranked), obs.MAX_DAILY_PICKS)
        self.assertEqual(ranked[0]["bounce_from_low"], 24)


if __name__ == "__main__":
    unittest.main()
