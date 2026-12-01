"""日特征宽表（2026-09-27 最终方案第 1 步）单测。

纯函数层：稳住跑路判定、节前天数、回吐量；聚合层的回填幂等与滞后回填。
"""
from __future__ import annotations

import sqlite3
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

import daily_regime_features as drf  # noqa: E402


class GivebackTest(unittest.TestCase):
    """稳住跑路（预注册候选）：9/22 实证画像 +1037 → -408 = 回吐 1445 亿。"""

    def test_giveback_pct_basic(self):
        self.assertEqual(drf.giveback_pct(1037.0, -408.0), 1445.0)
        self.assertIsNone(drf.giveback_pct(None, -408.0))
        self.assertIsNone(drf.giveback_pct(1037.0, None))

    def test_is_giveback_day(self):
        # 9/22 画像：峰值 1037≥300 且回吐 1445/1037=139% ≥ 60% → 跑路日
        self.assertTrue(drf.is_giveback_day(1037.0, -408.0))
        # 9/17 对照：峰值可能高但收盘未大幅回吐
        self.assertFalse(drf.is_giveback_day(700.0, 650.0))
        # 峰值不足门槛（早盘没稳住过，谈不上跑路）
        self.assertFalse(drf.is_giveback_day(200.0, -500.0))
        # 缺档
        self.assertFalse(drf.is_giveback_day(None, -400.0))


class PreHolidayTest(unittest.TestCase):
    def test_last_trading_day_before_holiday(self):
        # 序列尽头且次日非交易日 → 第1日
        self.assertEqual(drf.pre_holiday_day(["0925", "0926"], "0926", False), 1)

    def test_inside_window(self):
        # 0923 之后还有 0924/0925/0926 三个交易日=3 天后休市 → 今天是第4日
        self.assertEqual(drf.pre_holiday_day(["0922", "0923", "0924", "0925", "0926"], "0923", False), 4)
        # 0925 之后只剩 0926 → 第2日
        self.assertEqual(drf.pre_holiday_day(["0922", "0923", "0924", "0925", "0926"], "0925", False), 2)

    def test_outside_window(self):
        self.assertIsNone(drf.pre_holiday_day(["a", "b", "c", "d", "e", "f", "g"], "a", True))

    def test_sequence_end_but_next_is_trading(self):
        # 序列尽头但次日是交易日（序列未覆盖）→ 无法判定
        self.assertIsNone(drf.pre_holiday_day(["0925", "0926"], "0926", True))

    def test_target_missing(self):
        self.assertIsNone(drf.pre_holiday_day(["0925"], "0999", False))


class PreHolidayCalendarTest(unittest.TestCase):
    """节前判定日历口径（2026-10-08 审查 P1-1 修复的行为锁）。

    生产实证背景：此前用 resolve_trade_date（bar 发布解析器）探测未来
    开市日恒失败，全 5 行错标 1——含 10/8 节后首日。判定必须来自日历。"""

    def _cal_2026_national_day(self) -> list[str]:
        # 2026 国庆实证日历：9/24(四) 9/25(五) 9/28-9/30 开市，
        # 10/1-10/7 休市，10/8(四) 开市
        return ["20260925", "20260928", "20260929", "20260930",
                "20261008", "20261009"]

    def test_national_day_sequence(self):
        cal = self._cal_2026_national_day()
        # 语义：第N日 = target 之后到长假边界前的开市日数 + 1（1=最后交易日）
        # 9/24 后还有 25/28/29/30 四个开市日 → 第 5 日
        self.assertEqual(drf.pre_holiday_from_calendar("20260924", cal), 5)
        # 9/25 后还有 28/29/30 → 第 4 日
        self.assertEqual(drf.pre_holiday_from_calendar("20260925", cal), 4)
        # 9/28 后还有 29/30 → 第 3 日
        self.assertEqual(drf.pre_holiday_from_calendar("20260928", cal), 3)
        # 9/29 后还有 30 → 第 2 日
        self.assertEqual(drf.pre_holiday_from_calendar("20260929", cal), 2)
        # 9/30 下一开市日 10/8 差 8 天 ≥4 → 休市前最后交易日
        self.assertEqual(drf.pre_holiday_from_calendar("20260930", cal), 1)

    def test_post_holiday_first_day_is_none(self):
        # 10/8 节后首日：之后无长假边界（普通周）→ 非节前窗口（此前被错标 1）
        cal = ["20261009", "20261012", "20261013", "20261014"]
        self.assertIsNone(drf.pre_holiday_from_calendar("20261008", cal))

    def test_ordinary_week_is_none(self):
        # 普通周三：相邻开市日差 ≤3（周末），无长假边界 → None
        self.assertIsNone(
            drf.pre_holiday_from_calendar("20260929",
                                          ["20260930", "20261001", "20261002"]))

    def test_ordinary_friday_is_none(self):
        # 普通周五：下周一差 3 <4，不是长假边界 → None
        self.assertIsNone(
            drf.pre_holiday_from_calendar("20260918", ["20260921", "20260922"]))

    def test_empty_calendar_returns_none(self):
        # 日历未覆盖/异常：宁可漏标不可错标
        self.assertIsNone(drf.pre_holiday_from_calendar("20260930", []))


class PersistGateTest(unittest.TestCase):
    """写闸（2026-10-08 审查 P3#1）：缺省（判词链增量路径）盘中不放行；
    显式日期（backfill 回填路径）不走闸。"""

    def test_default_path_denied_when_not_persistable(self):
        with mock.patch.object(drf.tc, "resolve_trade_date", return_value="20261009"), \
             mock.patch.object(drf.tc, "may_persist_trade_date", return_value=False), \
             mock.patch.object(drf, "build_daily_features") as build:
            result = drf.sync_daily_features()
        self.assertEqual(result, {})
        build.assert_not_called()  # 闸拒绝即早退，不触聚合不触库

    def test_explicit_backfill_bypasses_gate(self):
        feats = {"trade_date": "2026-09-30", "pre_holiday_day": 1,
                 "next_index_pct": None, "next_open_reception": None,
                 "own_index_pct": 0.1, "open_reception": 5}
        cal_col = mock.Mock()
        cal_col.tolist.return_value = ["20261008", "20261009"]
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "gate.db")
            gate = mock.patch.object(drf.tc, "may_persist_trade_date", return_value=False)
            with mock.patch.object(drf, "build_daily_features", return_value=feats), \
                 mock.patch.object(drf.tc, "pro") as pro, \
                 mock.patch.object(drf, "get_conn") as get_conn, gate as gate_mock:
                pro.trade_cal.return_value = {"cal_date": cal_col}

                def _conn():
                    import sqlite3
                    c = sqlite3.connect(db_path)
                    c.row_factory = sqlite3.Row
                    return c

                get_conn.side_effect = _conn
                drf.sync_daily_features("20260930")
                gate_mock.assert_not_called()  # 显式回填路径不走闸
            import sqlite3
            conn = sqlite3.connect(db_path)
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT pre_holiday_day FROM daily_regime_features WHERE trade_date=?",
                ("2026-09-30",)).fetchone()
            conn.close()
        self.assertIsNotNone(row)
        self.assertEqual(row["pre_holiday_day"], 1)  # 日历口径：10/8 差 8 天 ≥4



    """聚合层：建表幂等、回填幂等、次日列滞后回填。用内存库隔离。"""

    def _conn(self):
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.execute("""CREATE TABLE market_limit_snapshots (
            trade_date TEXT, bucket_ts TEXT, direction TEXT, total INTEGER,
            symbols TEXT, streaks TEXT, updated_at TEXT,
            PRIMARY KEY (trade_date, bucket_ts, direction))""")
        conn.execute("""CREATE TABLE market_pulse_history (
            trade_date TEXT PRIMARY KEY, amount_yi REAL, promotion_rate REAL)""")
        conn.execute("""CREATE TABLE market_sector_snapshots (
            trade_date TEXT, snapshot_key TEXT, source TEXT, payload TEXT)""")
        return conn

    def test_upsert_idempotent(self):
        conn = self._conn()
        feats = {"trade_date": "2026-09-24", "open_reception": 5,
                 "intraday_rally_pct": 0.01, "close_width": 52, "top_streak": 5,
                 "amount_yi": 15000.0, "vol_ratio": 0.88, "promotion_rate": 12.0,
                 "main_net_yi": -2268.6, "morning_peak_yi": 300.0,
                 "tail_giveback_pct": 2568.6, "pre_holiday_day": 2,
                 "next_index_pct": None, "next_open_reception": None}
        drf._ensure_table(conn)
        drf.upsert_features(conn, feats)
        drf.upsert_features(conn, feats)  # 幂等重跑
        row = conn.execute("SELECT * FROM daily_regime_features").fetchone()
        self.assertEqual(row["trade_date"], "2026-09-24")
        self.assertEqual(row["open_reception"], 5)
        self.assertAlmostEqual(row["main_net_yi"], -2268.6)
        conn.close()

    def test_giveback_from_cumulative_fund(self):
        """聚合的资金轨迹：9/22 式 +631→+1037→...→-408 应产出峰值与回吐。"""
        cum = [631.0, 1010.0, 1037.0, 861.0, 590.0, 140.0, -50.0, -252.0, -408.0]
        peak = max(cum)
        close = cum[-1]
        self.assertEqual(peak, 1037.0)
        self.assertTrue(drf.is_giveback_day(peak, close))


if __name__ == "__main__":
    unittest.main()
