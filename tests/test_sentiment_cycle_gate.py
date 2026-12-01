"""P1-1（2026-11-03 全局优化路线图）：情绪周期开仓闸纯函数。

cycle_cap_factor 只做纯计算不碰库：冰点 0.0 / 退潮或炸板率缺档 0.5 /
健康 1.0；快照缺日档或日期不一致 → ValueError（调用方转 400）。
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from sentiment_cycle import cycle_cap_factor


def _snapshot(pool=60, top_streak=5, broken_rate=20.0, streak_delta=0,
              trade_date="2026-11-03", sentiment=None):
    return {
        "trade_date": trade_date,
        "sentiment": sentiment if sentiment is not None else {
            "pool": pool, "top_streak": top_streak, "lianban": 20,
            "broken": 10, "broken_rate": broken_rate,
            "streak_delta": streak_delta,
        },
    }


class CycleCapFactorTests(unittest.TestCase):
    # 健康：factor 1.0 无原因
    def test_healthy_day_full_cap(self):
        factor, reasons = cycle_cap_factor(_snapshot(), "2026-11-03")
        self.assertEqual(factor, 1.0)
        self.assertEqual(reasons, [])

    # 冰点边界：pool 19/20 × top_streak 2/3 四向锁定
    def test_ice_point_boundaries(self):
        factor, _ = cycle_cap_factor(_snapshot(pool=19, top_streak=2), "2026-11-03")
        self.assertEqual(factor, 0.0)
        factor, _ = cycle_cap_factor(_snapshot(pool=19, top_streak=3), "2026-11-03")
        self.assertEqual(factor, 1.0)
        factor, _ = cycle_cap_factor(_snapshot(pool=20, top_streak=2), "2026-11-03")
        self.assertEqual(factor, 1.0)
        factor, _ = cycle_cap_factor(_snapshot(pool=18, top_streak=1), "2026-11-03")
        self.assertEqual(factor, 0.0)

    # 冰点优先于退潮：冰点 + 炸板率 50% 同时命中 → 仍是 0.0
    def test_ice_point_outranks_halve(self):
        factor, reasons = cycle_cap_factor(
            _snapshot(pool=10, top_streak=2, broken_rate=50.0), "2026-11-03",
        )
        self.assertEqual(factor, 0.0)
        self.assertTrue(any("冰点" in r for r in reasons))

    # 炸板率边界：39.9 → 1.0；40.0 → 0.5
    def test_broken_rate_boundaries(self):
        factor, reasons = cycle_cap_factor(_snapshot(broken_rate=39.9), "2026-11-03")
        self.assertEqual(factor, 1.0)
        self.assertEqual(reasons, [])
        factor, reasons = cycle_cap_factor(_snapshot(broken_rate=40.0), "2026-11-03")
        self.assertEqual(factor, 0.5)
        self.assertTrue(any("炸板率" in r for r in reasons))

    # 最高板衰减边界：-1 → 1.0；-2 → 0.5
    def test_streak_decay_boundaries(self):
        factor, _ = cycle_cap_factor(_snapshot(streak_delta=-1), "2026-11-03")
        self.assertEqual(factor, 1.0)
        factor, reasons = cycle_cap_factor(_snapshot(streak_delta=-2), "2026-11-03")
        self.assertEqual(factor, 0.5)
        self.assertTrue(any("最高板" in r for r in reasons))

    # 两条退潮信号同时命中 → 只减半一次（0.5，reasons 两条）
    def test_both_halve_signals_hit_once(self):
        factor, reasons = cycle_cap_factor(
            _snapshot(broken_rate=45.0, streak_delta=-3), "2026-11-03",
        )
        self.assertEqual(factor, 0.5)
        self.assertEqual(len(reasons), 2)

    # streak_delta None（首日无前日）→ 不衰减
    def test_none_streak_delta_not_halved(self):
        factor, reasons = cycle_cap_factor(_snapshot(streak_delta=None), "2026-11-03")
        self.assertEqual(factor, 1.0)
        self.assertEqual(reasons, [])

    # 炸板率缺档 → 0.5 保守减半
    def test_missing_broken_rate_halves(self):
        factor, reasons = cycle_cap_factor(_snapshot(broken_rate=None), "2026-11-03")
        self.assertEqual(factor, 0.5)
        self.assertTrue(any("缺档" in r for r in reasons))

    # 日档缺失 / 日期不一致 / 缺池量 → ValueError
    def test_missing_snapshot_raises(self):
        with self.assertRaises(ValueError):
            cycle_cap_factor({"trade_date": "2026-11-03", "sentiment": None}, "2026-11-03")
        with self.assertRaises(ValueError):
            cycle_cap_factor(None, "2026-11-03")

    def test_date_mismatch_raises(self):
        with self.assertRaises(ValueError):
            cycle_cap_factor(_snapshot(trade_date="2026-11-02"), "2026-11-03")

    def test_missing_pool_raises(self):
        broken = {"top_streak": 5, "broken_rate": 20.0, "streak_delta": 0}
        with self.assertRaises(ValueError):
            cycle_cap_factor(
                {"trade_date": "2026-11-03", "sentiment": broken}, "2026-11-03",
            )


if __name__ == "__main__":
    unittest.main()
