"""选股跟踪评估机与单日上限单测。

锚点（2026-08-15 审查）：周五凌晨打开页面会把 evaluated_at 提前盖成当天
（此时收盘数据未落地），旧口径「同日已评即跳过」把当晚正式评估挤掉——
08-12 趋势票的 T+2 冻结到周一。修法：章记「数据截止日」（基准最新收盘），
且逐日收益没覆盖到数据截止日的行永远允许重评（旧坏章自动治愈）。
"""
from __future__ import annotations

import sqlite3
import unittest
from unittest import mock

import screener_api
import oversold_rebound_screener as oversold
import trend_confirm_screener as trend


def _conn_with_rows(rows: list[dict]):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        """CREATE TABLE screener_picks (
            id INTEGER PRIMARY KEY, screener_id INTEGER, settled INTEGER DEFAULT 0,
            day_excess TEXT DEFAULT '', evaluated_at TEXT DEFAULT '',
            day_returns TEXT DEFAULT '', entry_trade_date TEXT DEFAULT ''
        )""",
    )
    for i, row in enumerate(rows, start=1):
        conn.execute(
            "INSERT INTO screener_picks (id, screener_id, settled, day_excess, evaluated_at, day_returns, entry_trade_date) "
            "VALUES (?, 11, ?, ?, ?, ?, ?)",
            (i, row.get("settled", 0), row.get("day_excess", "[-1.0]"),
             row.get("evaluated_at", ""), row.get("day_returns", ""),
             row.get("entry_trade_date", "")),
        )
    return conn


class SubsequentCloseCountTest(unittest.TestCase):
    def test_counts_close_dates_after_entry(self):
        dates = ["2026-08-12", "2026-08-13", "2026-08-14"]
        self.assertEqual(
            screener_api._subsequent_close_count(dates, "2026-08-12", "2026-08-14"), 2,
        )
        self.assertEqual(
            screener_api._subsequent_close_count(dates, "2026-08-13", "2026-08-14"), 1,
        )
        self.assertEqual(
            screener_api._subsequent_close_count(dates, "2026-08-14", "2026-08-14"), 0,
        )
        self.assertEqual(
            screener_api._subsequent_close_count(dates, "", "2026-08-14"), 0,
        )


class EnsureEvaluatedStampTest(unittest.TestCase):
    """章=数据截止日；覆盖不足的行必进 pending（凌晨坏章自愈）。"""

    BENCH = {
        "2026-08-13": {"open": 1.0, "close": 1.0},
        "2026-08-14": {"open": 1.0, "close": 1.0},
    }

    def _run(self, rows, today="2026-08-14", bench=None):
        conn = _conn_with_rows(rows)
        captured = {}
        with mock.patch.object(
            screener_api, "_compute_pick_updates",
            side_effect=lambda pending, hold, stamp, b: captured.update(
                pending=pending, stamp=stamp,
            ) or [],
        ), mock.patch.object(screener_api, "_apply_pick_updates"):
            screener_api._ensure_in_progress_evaluated(
                conn, 11, 8, today, self.BENCH if bench is None else bench,
            )
        conn.close()
        return captured

    def test_premature_stamp_heals_when_returns_short(self):
        # 凌晨盖了 08-14 的章，但 08-12 入选只有 1 天收益（应有 2 天）→ 重评
        captured = self._run([{
            "evaluated_at": "2026-08-14", "day_returns": "[-3.69]",
            "entry_trade_date": "2026-08-12",
        }])
        self.assertEqual(len(captured["pending"]), 1)
        self.assertEqual(captured["stamp"], "2026-08-14")

    def test_covered_row_skipped(self):
        # 08-13 入选、1 天收益、章=数据截止日 → 跳过
        captured = self._run([{
            "evaluated_at": "2026-08-14", "day_returns": "[-1.0]",
            "entry_trade_date": "2026-08-13",
        }])
        self.assertEqual(captured["pending"], [])

    def test_stale_stamp_repicked(self):
        # 章落后于数据截止日（08-13 < 08-14）→ 重评补章
        captured = self._run([{
            "evaluated_at": "2026-08-13", "day_returns": "[-1.0, -2.0]",
            "entry_trade_date": "2026-08-12",
        }])
        self.assertEqual(len(captured["pending"]), 1)

    def test_entry_today_not_due_skipped(self):
        captured = self._run([{
            "evaluated_at": "2026-08-14", "day_returns": "",
            "entry_trade_date": "2026-08-14",
        }])
        self.assertEqual(captured["pending"], [])

    def test_settled_empty_excess_refilled_when_bench_covers(self):
        """F1（2026-09-08 外部审查）：已结算但超额为空（'[]'，基准当时缺失），
        基准现已覆盖窗口 → 章再新也要强制重算补真超额。"""
        captured = self._run([{
            "settled": 1, "day_excess": "[]", "evaluated_at": "2026-08-14",
            "day_returns": str([-1.0] * 8), "entry_trade_date": "2026-08-12",
        }])
        self.assertEqual(len(captured["pending"]), 1)

    def test_settled_empty_excess_skipped_when_bench_empty(self):
        """基准整表拿不到（bench_dates 空）时不空转重算。"""
        captured = self._run([{
            "settled": 1, "day_excess": "[]", "evaluated_at": "2026-08-14",
            "day_returns": str([-1.0] * 8), "entry_trade_date": "2026-08-12",
        }], bench={})
        self.assertEqual(captured["pending"], [])

    def test_empty_bench_falls_back_to_today(self):
        captured = self._run(
            [{"evaluated_at": "2026-08-14", "day_returns": "[-1.0]",
              "entry_trade_date": "2026-08-13"}],
            bench={},
        )
        self.assertEqual(captured["stamp"], "2026-08-14")


class StockExclusionTest(unittest.TestCase):
    """科创板(688/689含CDR)/北交所/ST 统一排除——两类不进胜率样本。"""

    def test_excluded(self):
        from sector_screener import _is_stock_excluded

        for symbol in ("688519", "689009", "430047", "832566", "920001"):
            self.assertTrue(_is_stock_excluded(symbol), symbol)
        for name in ("ST易联众", "*ST新海", "ST"):
            self.assertTrue(_is_stock_excluded("002418", name), name)

    def test_normal_pass(self):
        from sector_screener import _is_stock_excluded

        for symbol, name in (("600186", "莲花控股"), ("002418", "康盛股份"),
                             ("300017", "网宿科技"), ("603618", "杭电股份")):
            self.assertFalse(_is_stock_excluded(symbol, name), name)


class DailyPickCapTest(unittest.TestCase):
    def test_trend_cap_keeps_strongest_first(self):
        picks = [
            {"above_ma5": 3, "ret_5d": 5, "name": f"弱{n}"} for n in range(15)
        ] + [
            {"above_ma5": 9, "ret_5d": 15, "name": f"强{n}"} for n in range(10)
        ]
        capped = trend.rank_and_cap_picks(picks)
        self.assertEqual(len(capped), trend.MAX_DAILY_PICKS)
        self.assertTrue(all(p["above_ma5"] >= 8 for p in capped))
        # 8/28 整改：132票负期望实录，单日上限 20 -> 5
        self.assertEqual(trend.MAX_DAILY_PICKS, 5)

    def test_oversold_cap_by_bounce(self):
        picks = [
            {"bounce_from_low": 5 + i, "vol_ratio": 1.0, "name": f"票{i}"}
            for i in range(30)
        ]
        capped = oversold.rank_and_cap_picks(picks)
        self.assertEqual(len(capped), oversold.MAX_DAILY_PICKS)
        self.assertEqual(capped[0]["bounce_from_low"], 34)
        self.assertEqual(capped[-1]["bounce_from_low"], 15)


def _full_conn_with_rows(rows: list[dict]):
    """带 UPDATE 全列的内存表：让 _apply_pick_updates 真正落到库里。"""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        """CREATE TABLE screener_picks (
            id INTEGER PRIMARY KEY, screener_id INTEGER, pick_date TEXT DEFAULT '',
            symbol TEXT DEFAULT '', name TEXT DEFAULT '',
            entry_close REAL, entry_trade_date TEXT DEFAULT '',
            day_returns TEXT DEFAULT '', max_return_pct REAL, end_return_pct REAL,
            next_day_return_pct REAL, day_excess TEXT DEFAULT '',
            max_excess_pct REAL, end_excess_pct REAL, next_day_excess_pct REAL,
            settled INTEGER DEFAULT 0, evaluated_at TEXT DEFAULT '',
            created_at TEXT DEFAULT '', updated_at TEXT DEFAULT '',
            unbuyable INTEGER DEFAULT 0, note TEXT DEFAULT ''
        )""",
    )
    for i, row in enumerate(rows, start=101):
        conn.execute(
            "INSERT INTO screener_picks (id, screener_id, pick_date, symbol, entry_close,"
            " entry_trade_date, day_returns, day_excess, evaluated_at, settled, unbuyable, note)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (row.get("id", i), 13, row.get("pick_date", "2026-08-31"),
             row.get("symbol", f"60000{i}"), row.get("entry_close", 10.0),
             row.get("entry_trade_date", "2026-08-31"), row.get("day_returns", ""),
             row.get("day_excess", ""), row.get("evaluated_at", ""),
             row.get("settled", 0), row.get("unbuyable", 0), row.get("note", "")),
        )
    return conn


class ApplyPickUpdatesRegressionTest(unittest.TestCase):
    """端到端落库回归（2026-09-01 结算冻结事故）。

    0181bb5 给 UPDATE 加 unbuyable/note 两列时用 [u+(u[-2],)] 补参数，
    WHERE id 绑到了 unbuyable 值（0/1）上——每条评估更新静默匹配 0 行，
    8-31 起全部批次零结算。旧测试只 mock _compute_pick_updates，从未
    穿透到真实 executemany，故漏网。本组测试必须走真 UPDATE。
    """

    BENCH = {
        "2026-08-28": {"open": 4000.0, "close": 4010.0},
        "2026-08-31": {"open": 4010.0, "close": 4020.0},
        "2026-09-01": {"open": 4020.0, "close": 4030.0},
    }

    def _eval_result(self, **over):
        base = {
            "day_returns": [1.5, 2.5], "max_ret": 2.5, "end_ret": 2.5, "next_ret": 1.5,
            "day_excess": [0.5, 1.0], "max_exc": 1.0, "end_exc": 1.0, "next_exc": 0.5,
            "settled": False, "entry_price": 10.2, "unbuyable": False,
        }
        base.update(over)
        return (
            base["day_returns"], base["max_ret"], base["end_ret"], base["next_ret"],
            base["day_excess"], base["max_exc"], base["end_exc"], base["next_exc"],
            base["settled"], base["entry_price"], base["unbuyable"],
        )

    def test_update_lands_on_the_right_row_id(self):
        conn = _full_conn_with_rows([
            {"id": 201, "symbol": "600001", "day_returns": "", "evaluated_at": ""},
            {"id": 202, "symbol": "600002", "day_returns": "", "evaluated_at": ""},
        ])
        with mock.patch.object(
            screener_api, "_evaluate_pick",
            side_effect=lambda *a, **k: self._eval_result(),
        ):
            screener_api._ensure_in_progress_evaluated(
                conn, 13, 3, "2026-09-01", self.BENCH,
            )
        rows = {
            r["id"]: r for r in conn.execute(
                "SELECT * FROM screener_picks"
            ).fetchall()
        }
        for rid in (201, 202):
            row = rows[rid]
            self.assertEqual(row["day_returns"], "[1.5, 2.5]", f"id={rid} 收益必须落库")
            self.assertEqual(row["evaluated_at"], "2026-09-01", f"id={rid} 章必须落库")
            self.assertEqual(row["entry_close"], 10.2)
            self.assertEqual(row["settled"], 0)
        conn.close()

    def test_unbuyable_annotated_and_flagged(self):
        conn = _full_conn_with_rows([
            {"id": 301, "symbol": "600301", "day_returns": "", "evaluated_at": "",
             "note": "主线前排样本"},
        ])
        with mock.patch.object(
            screener_api, "_evaluate_pick",
            side_effect=lambda *a, **k: self._eval_result(
                day_returns=[], unbuyable=True, entry_price=None, settled=True,
            ),
        ):
            screener_api._ensure_in_progress_evaluated(
                conn, 13, 3, "2026-09-01", self.BENCH,
            )
        row = conn.execute(
            "SELECT * FROM screener_picks WHERE id=301"
        ).fetchone()
        self.assertEqual(int(row["unbuyable"]), 1, "一字未买标志必须落库")
        self.assertIn("一字未买(不计战绩)", row["note"], "note 必须追加标注")
        conn.close()


if __name__ == "__main__":
    unittest.main()


class ScreenerPickOutSchemaRegressionTest(unittest.TestCase):
    """响应模型字段回归（2026-09-01 第三处 0181bb5 漏网）。

    _pick_out 加了 unbuyable 但 ScreenerPickOut 没加——FastAPI response_model
    静默剥字段，前端从未收到，一字未买状态渲染无从谈起。
    """

    def test_schema_carries_unbuyable(self):
        from schemas import ScreenerPickOut

        out = ScreenerPickOut(
            id=1, screener_id=18, pick_date="2026-08-28", symbol="000560",
            unbuyable=True, settled=True,
        )
        self.assertTrue(out.unbuyable, "响应模型必须携带 unbuyable 字段")

    def test_schema_passes_null_position_placeholders(self):
        """10-05 口径：停牌/缺价日在 day_returns/day_excess 里存 null 占位，
        response_model 不得因元素为 None 拒绝/丢弃（否则评估链一写 null，
        picks 接口就 500）。"""
        from schemas import RadarSignalOut, ScreenerPickOut

        pick = ScreenerPickOut(
            id=2, screener_id=13, pick_date="2026-10-09", symbol="000001",
            day_returns=[1.5, None, 3.0], day_excess=[0.5, None, 1.5],
        )
        self.assertEqual(pick.day_returns, [1.5, None, 3.0])
        self.assertEqual(pick.day_excess, [0.5, None, 1.5])

        signal = RadarSignalOut(
            id=3, ts_code="510300.SH", signal_date="2026-10-09",
            day_returns=[0.8, None], day_excess=[],
        )
        self.assertEqual(signal.day_returns, [0.8, None])
        self.assertEqual(signal.day_excess, [])
