# -*- coding: utf-8 -*-
"""#22 埋伏·资金吸筹：吸筹判定的纯规则锁（v2 资金自证口径）。

校准样本取自 2026-09-08 落地当天的真实数据（Tushare moneyflow 实拉）：
- 剑桥科技 9/4（涨停前一交易日）：近5日主力净额 [-3.21, +0.02, -0.32,
  +4.58, +3.33] 亿、小单 -1.57 亿、成交额 493.3 亿 → 判据全过（9/7 涨停
  日被「当日涨幅≤7%」排除，见 test_limit_up_day_rejected）；
- 三环集团 9/7：规则层同样通过，但其 2148 亿流通市值在扫描层被市值上限
  拦下——用户 9/8 明示三环型温和回流不要，该防线在 scan 不在 evaluate。
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))

from fund_accumulation_screener import evaluate_accumulation


# 剑桥 9/4 基准（主力序列/小单/成交额为实拉真值；特大单与 8/28 收盘为构造）
JQ_MAIN = [-32100, 200, -3200, 45800, 33300]        # 万元，旧→新（8/31~9/4）
JQ_SM = -15700                                       # 小单 -1.57 亿
JQ_ELG = 20000                                       # 特大单构造（占 60%）
JQ_AMT_TODAY = 4933134.0                             # 千元（9/4 真值）
JQ_AMT_5D = 3168877 + 4014584 + 2652828 + 4745556 + 4933135
JQ_CLOSES = [180.0, 187.6, 184.52, 180.0, 186.31, 188.37]  # 8/28 构造 + 真值


class EvaluateAccumulationTest(unittest.TestCase):
    def _run(self, main=None, sm=JQ_SM, elg=JQ_ELG, amt_today=JQ_AMT_TODAY,
             amt5=JQ_AMT_5D, closes=None, mv=519.0):
        return evaluate_accumulation(
            JQ_MAIN if main is None else main,
            sm, elg, amt_today, amt5,
            JQ_CLOSES if closes is None else closes,
            circ_mv=mv,
        )

    def test_jianqiao_t_minus_1_passes(self):
        """剑桥 9/4（涨停前一日）真值校准：判据全过，指标正确。"""
        out = self._run()
        self.assertIsNotNone(out)
        self.assertEqual(out["inflow_days"], 3)
        self.assertEqual(out["today_main_yi"], 3.33)
        self.assertEqual(out["net5_yi"], 4.4)
        self.assertAlmostEqual(out["ratio_today_pct"], 6.8, places=1)
        self.assertAlmostEqual(out["pct_today"], 1.1, places=1)

    def test_sanhuan_rule_level_passes(self):
        """三环 9/7 真值：规则层通过（市值防线在 scan 层，2148亿>800亿被拦）。"""
        out = self._run(
            main=[-32600, -52400, 16500, 5000, 73000],
            sm=-53300, elg=40800,
            amt_today=6399192.0,
            amt5=4368549 + 3591543 + 4712157 + 3831704 + 6399193,
            closes=[115.0, 109.22, 107.87, 110.91, 108.4, 114.92],
        )
        self.assertIsNotNone(out)
        self.assertEqual(out["inflow_days"], 3)
        self.assertAlmostEqual(out["elg_share_pct"], 56.0, places=0)
        self.assertAlmostEqual(out["ratio_today_pct"], 11.4, places=1)

    def test_today_below_abs_floor_rejected(self):
        """今日净额<5000万（大票档）：小钱流入不是「主力净流入」。"""
        self.assertIsNone(self._run(main=[-32100, 200, 1000, 45800, 4000]))

    def test_abs_floor_tiered_by_market_cap(self):
        """绝对门市值分层（9/8 校准）：小票 2500万 是真参与，大票同额无意义。

        小票画像：60亿市值、3亿成交、今日+2500万（8.3%）、4/5日流入。"""
        small = dict(
            main=[-2000, 500, 800, 2000, 2500], sm=-800.0, elg=1500.0,
            amt_today=300000.0, amt5=1200000.0,
            closes=[10.0, 10.2, 10.1, 10.3, 10.4, 10.5],
        )
        self.assertIsNotNone(self._run(mv=60.0, **small))
        self.assertIsNone(self._run(mv=600.0, **small))  # 大票档 5000万线拦下

    def test_yesterday_not_positive_rejected(self):
        """昨日净额≤0：单日脉冲是异动不是吸筹，两连进是入围前提。"""
        self.assertIsNone(self._run(main=[-32100, 200, 1000, 0.0, 33300]))
        self.assertIsNone(self._run(main=[-32100, 200, 1000, -50.0, 33300]))

    def test_limit_up_day_rejected(self):
        """当日涨幅>7%（含涨停日）：埋伏器不追板（剑桥 9/7 即被此线排除）。"""
        closes = JQ_CLOSES[:-1] + [186.31 * 1.099]  # 当日 +9.9%
        self.assertIsNone(self._run(closes=closes))

    def test_insufficient_inflow_days(self):
        self.assertIsNone(self._run(main=[-32100, -200, -3200, 45800, 33300]))

    def test_net5_negative_rejected(self):
        self.assertIsNone(self._run(main=[-80000, 200, -3200, 45800, 33300]))

    def test_retail_same_direction_rejected(self):
        """散户同向进场（小单>0）：不是吸筹画像。"""
        self.assertIsNone(self._run(sm=1000.0))

    def test_elg_share_below_threshold(self):
        """特大单占主力净额<50%：游资对倒嫌疑，拒。"""
        self.assertIsNone(self._run(elg=15000.0))

    def test_elg_negative_rejected(self):
        self.assertIsNone(self._run(elg=-100.0))

    def test_ratio_below_threshold(self):
        """净额/成交额<5%：量级不够，比率归一后大票小票同线。"""
        self.assertIsNone(self._run(amt_today=20000000.0))

    def test_runaway_5d_rejected(self):
        """近5日累计涨幅>20%：已兑现区间，埋伏变追高。"""
        closes = [150.0, 160.0, 168.0, 172.0, 180.0, 188.37]
        self.assertIsNone(self._run(closes=closes))

    def test_window_too_short(self):
        self.assertIsNone(self._run(main=JQ_MAIN[:4]))

    def test_down_day_inflow_passes(self):
        """逆势吸筹：当日下跌但资金画像齐整 → 放行。"""
        closes = [115.0, 112.0, 110.0, 111.5, 112.8, 109.0]  # 当日 -3.4%
        out = self._run(closes=closes)
        self.assertIsNotNone(out)
        self.assertLess(out["pct_today"], 0)


if __name__ == "__main__":
    unittest.main()
