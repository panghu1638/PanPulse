# -*- coding: utf-8 -*-
"""#23 右坡·V形确认：纯规则锁（v_rebound_state）。

校准样本取自 stock_daily_archive 2026-09-09 档的真实 qfq 序列（华盛昌
002980，v_rebound_calib_002980.py）：
- 华盛昌 8/19 首次确认：2/9 峰 136 一带 → 8/3 谷 62.06（-54%）→ 8/19 收
  ~100（V起+53%、距前高-30%）站上拐头 MA20，峰前 60 根 13 根大阳（前期
  妖股身份）。确认后到 9/9 再涨 ~+34%——「半路发现」的校准锚点；
- 经纬股份 301390（同日会话另一主角）：峰前 60 根最大单日涨幅仅 +4.9%，
  零大阳身份——身份门是它唯一挂掉的判据（设计行为：43% 的 V 赢家没有
  前期大阳身份；该画像不能证明身份门提高收益。本次保留注册阈值，
  有效性需要同口径对照及样本外验证，不为单票调参）。
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))

from v_rebound_screener import v_rebound_state
from v_rebound_calib_002980 import DATES, HIGHS, LOWS, CLOSES


def _synthetic_v(*, prior_yangs=2, crash_to=60.0, final=80.0):
    """合成 V 序列（165 根，谷底 bar129 落在「近40根」搜索窗 [125..164] 内）：
    0..29 平盘100 → 2根大阳 → 缓爬到123 → 峰125（bar60）→ 55根跌到
    crash_to → 谷底横盘14根（low 打极值）→ 29根爬到 final → 尾段温和续涨。
    峰日涨幅 ~1.6%，保证峰前大阳数 == prior_yangs（不掺峰日本身）。"""
    closes: list[float] = [100.0] * 30
    for _ in range(prior_yangs):
        closes.append(closes[-1] * 1.10)
    n_after = 60 - len(closes)
    start = closes[-1]
    for k in range(1, n_after + 1):
        closes.append(start + (123.0 - start) * k / n_after)
    closes.append(125.0)  # bar 60 = 峰日
    for k in range(1, 56):                          # bars 61..115 下跌腿
        closes.append(125.0 + (crash_to - 125.0) * k / 55.0)
    closes += [crash_to] * 14                       # bars 116..129 谷底横盘
    for k in range(1, 30):                          # bars 130..158 右坡
        closes.append(crash_to + (final - crash_to) * k / 29.0)
    while len(closes) < 165:                        # 尾段温和续涨
        closes.append(final * (1 + 0.002 * (len(closes) - 158) / 6.0))
    highs = [v * 1.005 for v in closes]
    lows = [v * 0.995 for v in closes]
    lows[129] = crash_to * 0.967                    # 谷底根 low 极值
    return highs, lows, closes


class VReboundStateTest(unittest.TestCase):
    # ---- 真实校准：华盛昌 ----

    def test_huasheng_fire_on_20260819(self):
        """华盛昌 8/19（右坡首次确认日）真实序列：全判据通过，指标锁定。"""
        i = DATES.index("20260819")
        out = v_rebound_state(HIGHS, LOWS, CLOSES, i)
        self.assertIsNotNone(out)
        self.assertEqual(out["crash_pct"], -54)
        self.assertEqual(out["rebound_pct"], 53)
        self.assertAlmostEqual(out["gap_pct"], -30.3, places=1)
        self.assertEqual(out["prior_yang"], 13)
        self.assertEqual(out["style"], "点火式")
        self.assertEqual(DATES[out["trough_i"]], "20260803")

    def test_huasheng_no_fire_on_prev_day(self):
        """8/18 未确认——首次确认语义的前半（扫描层今日成立/昨日不成立才出票）。"""
        i = DATES.index("20260818")
        self.assertIsNone(v_rebound_state(HIGHS, LOWS, CLOSES, i))

    def test_huasheng_holds_but_not_new_on_20260909(self):
        """9/9 条件仍成立（仍在右坡、未越前高）——扫描层据此判「非首次」
        抑制重复出票（数据源：9/9 全市场实跑 26 只新确认中无华盛昌）。"""
        i = DATES.index("20260909")
        self.assertIsNotNone(v_rebound_state(HIGHS, LOWS, CLOSES, i))
        self.assertIsNotNone(v_rebound_state(HIGHS[:-1], LOWS[:-1], CLOSES[:-1], i - 1))

    # ---- 身份门（经纬型设计行为）----

    def test_identity_gate_blocks_grind_only_v(self):
        """峰前 60 根大阳 <2 根：无前期强势身份的纯阴跌慢推 V 不出票
        （经纬股份 8/11 唯一挂点，设计行为）。"""
        h, l, c = _synthetic_v(prior_yangs=1)
        self.assertIsNone(v_rebound_state(h, l, c, len(c) - 1))
        h, l, c = _synthetic_v(prior_yangs=0)
        self.assertIsNone(v_rebound_state(h, l, c, len(c) - 1))

    # ---- 拒绝分支（合成序列）----

    def test_full_shape_passes(self):
        h, l, c = _synthetic_v()
        out = v_rebound_state(h, l, c, len(c) - 1)
        self.assertIsNotNone(out)
        self.assertEqual(out["prior_yang"], 2)
        self.assertEqual(out["style"], "慢推式")  # 右坡无大阳
        self.assertGreaterEqual(out["leg_bars"], 15)

    def test_shallow_crash_rejected(self):
        """深跌不足：谷底低点距峰仅 -35% 一带（final 抬到 105 保反弹达标，
        挂点唯一落在深跌门）。"""
        h, l, c = _synthetic_v(crash_to=85.0, final=105.0)
        self.assertIsNone(v_rebound_state(h, l, c, len(c) - 1))

    def test_weak_rebound_rejected(self):
        """V起不足：距谷底仅 +12%（深跌 -54% 达标，挂点唯一在反弹门）。"""
        h, l, c = _synthetic_v(final=65.0)
        self.assertIsNone(v_rebound_state(h, l, c, len(c) - 1))

    def test_above_peak_rejected(self):
        """已越前高=V完成段，右坡「半路」语义不成立。"""
        h, l, c = _synthetic_v(final=135.0)
        self.assertIsNone(v_rebound_state(h, l, c, len(c) - 1))

    def test_short_leg_rejected(self):
        """下跌腿 <15 根：插针式闪崩+反抽（其余判据全过）不是 V 的下跌腿。
        构造：缓爬+2根大阳 → 峰125（bar140）→ 10根直坠 → 谷58（bar150）
        → 14根反弹到80——深跌/反弹/身份/前高全达标，唯一挂点是腿长10根。"""
        closes = [100.0] * 30
        closes.append(110.0)
        closes.append(121.0)
        for k in range(1, 108):        # bars 32..139 缓爬 121→124
            closes.append(121.0 + 3.0 * k / 107.0)
        closes.append(125.0)           # bar 140 峰
        for k in range(1, 11):         # 141..150 十根直坠到 60
            closes.append(125.0 - 6.5 * k)
        for k in range(1, 15):         # 151..164 反弹回 ~80
            closes.append(60.0 + 20.0 * k / 14.0)
        highs = [v * 1.005 for v in closes]
        lows = [v * 0.995 for v in closes]
        lows[150] = 58.0
        self.assertIsNone(v_rebound_state(highs, lows, closes, len(closes) - 1))

    def test_index_too_early_rejected(self):
        h, l, c = _synthetic_v()
        self.assertIsNone(v_rebound_state(h, l, c, 100))

    def test_ma20_flat_rejected(self):
        """尾段走平 ≥25 根：MA20 窗口整体持平，站不上拐头线。"""
        h, l, c = _synthetic_v()
        flat = c[len(c) - 26]
        for j in range(len(c) - 25, len(c)):
            c[j] = flat
            h[j] = flat * 1.005
            l[j] = flat * 0.995
        self.assertIsNone(v_rebound_state(h, l, c, len(c) - 1))


if __name__ == "__main__":
    unittest.main()
