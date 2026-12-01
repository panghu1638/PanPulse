# -*- coding: utf-8 -*-
"""企稳·支撑低吸选股器单测：纯规则函数 evaluate_left_consolidation 各分支 + 两分排序（不卡名单）。"""
import unittest

from left_consolidation_screener import (
    ANCHOR_DAYS, RECENT_DAYS,
    evaluate_left_consolidation, last_bar_is_scan_date, mark_main_picks,
    rank_picks,
)


def _bar(low, high, close, vol, amount_yi=1.0):
    return {"low": low, "high": high, "close": close, "vol": vol,
            "amount": amount_yi * 1e5}  # 千元


def _base_rows():
    """经典左侧企稳：锚定窗从 10.0 跌到 8.0（-20%），最近3天在 8.2-8.7 横住。"""
    rows = []
    for i in range(ANCHOR_DAYS):
        t = i / (ANCHOR_DAYS - 1)
        high = 10.0 - 1.2 * t
        low = 9.6 - 1.6 * t
        close = 9.8 - 1.4 * t
        rows.append(_bar(round(low, 2), round(high, 2), round(close, 2), 100))
    # 最后一天锚定：low=8.0, high=8.8, close=8.2
    rows[-1] = _bar(8.0, 8.8, 8.2, 100)
    # 最近3天：低点 8.1 / 8.05 / 8.1，横住且最后一天不创3日内新低
    rows.append(_bar(8.10, 8.55, 8.45, 110))
    rows.append(_bar(8.05, 8.60, 8.50, 120))
    rows.append(_bar(8.10, 8.70, 8.60, 130))
    return rows


class EvaluateLeftConsolidationTest(unittest.TestCase):
    def test_classic_hold_passes(self):
        out = evaluate_left_consolidation(_base_rows())
        self.assertIsNotNone(out)
        self.assertEqual(out["anchor_low"], 8.0)
        self.assertTrue(out["off_low"] <= 15)
        self.assertTrue(out["off_high"] <= -10)
        self.assertTrue(0.6 <= out["vol_ratio"] <= 2.5)

    def test_to_few_bars_returns_none(self):
        self.assertIsNone(evaluate_left_consolidation(_base_rows()[:20]))

    def test_new_low_in_recent_days_rejected(self):
        rows = _base_rows()
        rows[-1] = _bar(7.9, 8.5, 8.1, 130)  # 破锚定支撑
        self.assertIsNone(evaluate_left_consolidation(rows))

    def test_descending_recent_low_rejected(self):
        rows = _base_rows()
        rows[-1] = _bar(8.00, 8.5, 8.1, 130)  # 创3日内新低（<8.05）但未破锚定
        self.assertIsNone(evaluate_left_consolidation(rows))

    def test_suspended_day_rejected(self):
        rows = _base_rows()
        rows[-2]["vol"] = 0
        self.assertIsNone(evaluate_left_consolidation(rows))

    def test_wide_range_rejected(self):
        rows = _base_rows()
        rows[-3] = _bar(8.05, 8.95, 8.90, 110)  # 3日振幅 >8%
        self.assertIsNone(evaluate_left_consolidation(rows))

    def test_dead_calm_range_rejected(self):
        # 2026-08-31 实证：振幅<4% 桶平均超额-0.16% 胜率3/11，死水剔除
        rows = _base_rows()
        rows[-3] = _bar(8.30, 8.45, 8.40, 110)
        rows[-2] = _bar(8.31, 8.46, 8.41, 120)
        rows[-1] = _bar(8.30, 8.47, 8.42, 130)  # 振幅≈2%
        self.assertIsNone(evaluate_left_consolidation(rows))

    def test_bounced_too_far_off_low_rejected(self):
        rows = _base_rows()
        for i in range(1, RECENT_DAYS + 1):
            b = rows[-i]
            rows[-i] = _bar(b["low"] * 1.02, b["high"] * 1.14, b["close"] * 1.14, b["vol"])
        out = evaluate_left_consolidation(rows)
        # 弹离支撑出带（>12%）或已超离压力上限都应被拒
        self.assertTrue(out is None or out["off_low"] > 12)

    def test_glued_to_support_rejected(self):
        # 2026-08-31 扫描：贴支撑<5%弹不动，弹离带下限硬化。
        # 构造：低点8.05不破锚定8.0且不低于前两日低点，振幅4.3%合规，close=8.10
        # → off_low=1.25%<5%，仅弹离带下限拒。
        rows = _base_rows()
        rows[-1] = _bar(8.05, 8.40, 8.10, 130)
        self.assertIsNone(evaluate_left_consolidation(rows))

    def test_near_high_rejected(self):
        rows = _base_rows()
        # 锚定窗改为浅回调（<12%）
        for i in range(ANCHOR_DAYS):
            t = i / (ANCHOR_DAYS - 1)
            rows[i] = _bar(round(9.3 - 0.2 * t, 2), round(9.6 - 0.15 * t, 2),
                           round(9.45 - 0.18 * t, 2), 100)
        rows[-1] = _bar(9.12, 9.45, 9.28, 100)
        self.assertIsNone(evaluate_left_consolidation(rows))

    def test_shrunk_volume_below_floor_rejected(self):
        rows = _base_rows()
        for i in range(1, RECENT_DAYS + 1):
            rows[-i]["vol"] = 50  # 量比 0.5 < 0.6
        self.assertIsNone(evaluate_left_consolidation(rows))

    def test_explosion_volume_rejected(self):
        rows = _base_rows()
        for i in range(1, RECENT_DAYS + 1):
            rows[-i]["vol"] = 300  # 量比 3.0 > 2.5
        self.assertIsNone(evaluate_left_consolidation(rows))

    def test_thin_amount_rejected(self):
        rows = _base_rows()
        for i in range(1, RECENT_DAYS + 1):
            rows[-i]["amount"] = 1000  # 1000千元=100万，远低于5000万
        self.assertIsNone(evaluate_left_consolidation(rows))

    @staticmethod
    def _drop_rows(anchor_low):
        """锚定自高点10.0跌至 anchor_low（其余条件全部合规），只让回调深度变化。"""
        rows = []
        for i in range(ANCHOR_DAYS):
            t = i / (ANCHOR_DAYS - 1)
            rows.append(_bar(
                round(9.6 - (9.6 - anchor_low) * t, 2),
                round(10.0 - (10.0 - anchor_low - 0.5) * t, 2),
                round(9.8 - (9.8 - anchor_low - 0.3) * t, 2),
                100))
        rows[-1] = _bar(anchor_low, anchor_low + 0.5, anchor_low + 0.3, 100)
        rows.append(_bar(anchor_low + 0.05, anchor_low + 0.45, anchor_low + 0.40, 110))
        rows.append(_bar(anchor_low + 0.05, anchor_low + 0.50, anchor_low + 0.42, 120))
        rows.append(_bar(anchor_low + 0.10, anchor_low + 0.55, anchor_low + 0.45, 130))
        return rows

    def test_deep_drop_rejected_shallow_passes(self):
        # 2026-09-02 结算分桶硬化：回调 20~30% 桶 44%/+0.04% 死区，>20% 坠落刀剔除；
        # 同构夹具仅回调深度不同，25% 拒 / 18% 过，证明确实是回调上限在起作用
        self.assertIsNone(evaluate_left_consolidation(self._drop_rows(7.5)))    # drop 25%
        self.assertIsNotNone(evaluate_left_consolidation(self._drop_rows(8.2)))  # drop 18%


class LastBarIsScanDateTest(unittest.TestCase):
    """2026-09-01 审查补的纵深防御：当日停牌票最后K线≠扫描日，旧信号不记今日票。"""

    def test_last_bar_equals_scan_date_passes(self):
        rows = [{"date": "20260829"}, {"date": "20260901"}]
        self.assertTrue(last_bar_is_scan_date(rows, "20260901"))

    def test_stale_last_bar_rejected(self):
        rows = [{"date": "20260829"}, {"date": "20260831"}]  # 扫描日 9/1 停牌
        self.assertFalse(last_bar_is_scan_date(rows, "20260901"))

    def test_empty_rows_rejected(self):
        self.assertFalse(last_bar_is_scan_date([], "20260901"))


class RankPicksTest(unittest.TestCase):
    @staticmethod
    def _pick(code, off_low, vol_ratio, mv):
        return {"code": code, "off_low": off_low, "vol_ratio": vol_ratio,
                "total_mv": mv}

    def test_two_flag_ranking_and_no_cap(self):
        # 两分（≤80亿 + 带量≥1.05）降序；2026-08-31 起不卡名单全量返回
        picks = [
            self._pick("000001", 8.0, 0.9, 150),   # 0分
            self._pick("000002", 8.0, 1.2, 70),    # 2分
            self._pick("000003", 7.0, 0.9, 150),   # 0分
            self._pick("000004", 12.0, 1.1, 50),   # 2分
        ] + [self._pick(f"{i:06d}", 9.0, 1.2, 60) for i in range(30)]
        ranked = rank_picks(picks)
        self.assertEqual(len(ranked), len(picks))            # 不截断
        self.assertEqual(ranked[0]["code"], "000002")        # 同分贴支撑优先
        self.assertEqual({r["code"] for r in ranked[-2:]}, {"000001", "000003"})

    def test_same_score_prefers_closer_support_and_volume(self):
        picks = [
            self._pick("000005", 9.0, 0.9, 60),   # 小市值
            self._pick("000006", 6.0, 1.3, 150),  # 带量，贴支撑且带量
        ]
        self.assertEqual(rank_picks(picks)[0]["code"], "000006")


class MarkMainPicksTest(unittest.TestCase):
    """2026-09-02 主选标记：两分排序前10 标 is_main（78%/+2.38% vs 其余67%/+1.71%）。"""

    def test_first_ten_marked_rest_not(self):
        picks = [{"code": f"{i:06d}"} for i in range(12)]
        out = mark_main_picks(picks)
        self.assertTrue(all(p["is_main"] for p in out[:10]))
        self.assertFalse(any(p["is_main"] for p in out[10:]))

    def test_small_batch_all_main(self):
        picks = [{"code": f"{i:06d}"} for i in range(5)]
        self.assertTrue(all(p["is_main"] for p in mark_main_picks(picks)))


if __name__ == "__main__":
    unittest.main()
