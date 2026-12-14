# -*- coding: utf-8 -*-
"""DXC 两层清单离线单测：自身历史分位、中债降级、半年池与硬事件。"""
import math
import os
import sqlite3
import sys
import unittest
from contextlib import closing
from datetime import date
from pathlib import Path
from unittest.mock import Mock, patch

import pandas as pd

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import dxc_screener as dxc


def _row(sym="600001", name="甲", *, industry="银行", list_date="20100101", pe=10.0,
         pb=1.0, dv=5.0, mv_yi=200.0, ts_code="", div_warning=None):
    return {
        "symbol": sym, "name": name, "industry": industry, "list_date": list_date,
        "pe": pe, "pb": pb, "dv": dv, "total_mv": mv_yi * 10000,
        "ts_code": ts_code or f"{sym}.SH",
        "div_streak_5y": 5, "div_warning": div_warning,
    }


class PercentileTest(unittest.TestCase):
    def test_current_value_uses_own_history_only(self):
        self.assertEqual(dxc.percentile_rank([1, 2, 3, 4], 3), 75.0)

    def test_nan_history_and_current_are_guarded(self):
        self.assertIsNone(dxc.percentile_rank([1, 2, math.nan], math.nan))
        self.assertEqual(dxc.percentile_rank([1, math.nan, 3], 1), 50.0)

    def test_insufficient_history_is_not_ranked(self):
        self.assertFalse(dxc.history_sufficient([1] * 1199))
        self.assertTrue(dxc.history_sufficient([1] * 1200))

    def test_history_gate_uses_only_metrics_required_by_zone(self):
        import pandas as pd
        pool_row = {"industry": "煤炭开采"}
        current = {"pe": 10.0, "pb": 0.1, "dv": 5.0, "total_mv": 1000000.0}
        cyclical_history = pd.DataFrame({
            "pe_ttm": [None] * 1300, "pb": [0.5] * 1300,
            "dv_ttm": [None] * 1300,
        })
        cyclical = dxc._metric_row(pool_row, current, cyclical_history, 1.0)
        self.assertEqual(cyclical["cheap_zone"], "buy")

        noncyclical_history = pd.DataFrame({
            "pe_ttm": [10.0] * 1300, "pb": [None] * 1300,
            "dv_ttm": [5.0] * 1300,
        })
        noncyclical = dxc._metric_row(
            {"industry": "银行"}, current, noncyclical_history, 1.0
        )
        self.assertEqual(noncyclical["cheap_zone"], "insufficient")

    def test_cyclical_uses_pb_only_noncyclical_takes_max(self):
        self.assertEqual(dxc.valuation_percentile(90, 30, True), 30)
        self.assertEqual(dxc.valuation_percentile(30, 90, False), 90)
        self.assertIsNone(dxc.valuation_percentile(None, 90, False))


class ZoneBoundaryTest(unittest.TestCase):
    def test_buy_rich_and_hold_boundaries(self):
        self.assertEqual(dxc.cheap_zone(20.0, 1.0), "buy")
        self.assertEqual(dxc.cheap_zone(20.1, 1.0), "hold")
        self.assertEqual(dxc.cheap_zone(80.0, 1.0), "rich")
        self.assertEqual(dxc.cheap_zone(70.0, -0.01), "rich")

    def test_missing_bond_degrades_to_percentile_only(self):
        self.assertEqual(dxc.cheap_zone(20.0, None), "buy")
        self.assertEqual(dxc.cheap_zone(70.0, None), "hold")

    def test_insufficient_zone(self):
        self.assertEqual(dxc.cheap_zone(None, 5.0), "insufficient")


class PoolRuleTest(unittest.TestCase):
    def test_mainboard_and_hard_conditions(self):
        self.assertEqual(dxc.market_of("600001"), "sh")
        self.assertEqual(dxc.market_of("000001"), "sz")
        self.assertIsNone(dxc.market_of("300001"))
        pool = dxc.build_pool([_row()], "20250101", 17.0, 1.5)
        self.assertEqual(len(pool), 1)
        self.assertEqual(pool[0]["tier"], "broad")

    def test_core_tier_and_nan_guard(self):
        pool = dxc.build_pool([_row(mv_yi=1000)], "20250101", 17.0, 1.5)
        self.assertEqual(pool[0]["tier"], "core")
        bad = _row(pe=math.nan)
        self.assertEqual(dxc.build_pool([bad], "20250101", 17.0, 1.5), [])

    def test_legacy_valuation_hard_conditions_remain(self):
        self.assertEqual(dxc.build_pool(
            [_row(dv=3.9)], "20250101", 17.0, 1.5), [])
        self.assertEqual(dxc.build_pool(
            [_row(pe=17.1)], "20250101", 17.0, 1.5), [])
        self.assertEqual(dxc.build_pool(
            [_row(pb=1.6)], "20250101", 17.0, 1.5), [])
        self.assertEqual(dxc.build_pool(
            [_row()], "20250101", None, 1.5), [])

    def test_dividend_quality_and_industry_cap(self):
        shrinking = _row("600002", div_warning="shrinking")
        self.assertEqual(dxc.build_pool([shrinking], "20250101", 17.0, 1.5), [])
        rows = [_row(f"60000{i}", dv=8.5 - i) for i in range(6)]
        self.assertEqual([r["symbol"] for r in dxc.build_pool(rows, "20250101", 17.0, 1.5)],
                         ["600000", "600001", "600002", "600003", "600004"])

    def test_rescreen_period_and_hard_exit(self):
        self.assertEqual(dxc._pool_period_key(date(2026, 10, 24)), "2026-09-01")
        self.assertEqual(dxc._pool_period_key(date(2026, 3, 1)), "2025-09-01")
        self.assertEqual(dxc.hard_exit_reason("ST甲", None), "name_changed_st")
        self.assertEqual(dxc.hard_exit_reason("甲", "shrinking"), "dividend_shrinking")
        self.assertIsNone(dxc.hard_exit_reason("甲", None))


class BondTest(unittest.TestCase):
    def test_quarter_windows_never_use_full_year(self):
        self.assertEqual(dxc._quarter_windows("2026-01-01", "2026-12-31"), [
            ("2026-01-01", "2026-04-01"), ("2026-04-01", "2026-07-01"),
            ("2026-07-01", "2026-10-01"), ("2026-10-01", "2026-12-31"),
        ])
        self.assertEqual(dxc._quarter_windows("2026-10-23", "2026-10-23"), [
            ("2026-10-23", "2026-10-23"),
        ])

    def test_real_shape_html_exact_row_and_value(self):
        html = """<html><body>
          <table><tr><td>查询条件</td><td>占位</td></tr></table>
          <table>
            <tr><td>曲线名称</td><td>日期</td><td>10年</td></tr>
            <tr><td>中债国债收益率曲线</td><td>2021-03-31</td><td>3.1887</td></tr>
            <tr><td>中债国债收益率曲线</td><td>2021-03-01</td><td>3.2475</td></tr>
          </table>
        </body></html>"""
        values = dxc.parse_bond_yield_html(html)
        self.assertEqual(values["2021-03-31"], 3.1887)
        self.assertEqual(values["2021-03-01"], 3.2475)

    def test_bad_value_or_header_rejects(self):
        with self.assertRaises(RuntimeError):
            dxc.parse_bond_yield_html(
                "<table><tr><td>曲线名称</td><td>日期</td><td>10年</td></tr>"
                "<tr><td>中债国债收益率曲线</td><td>2026-10-23</td><td>99</td></tr></table>"
            )

    def test_bond_html_collects_all_government_curve_dates(self):
        html = """<html><body>
          <table>
            <tr><td>曲线名称</td><td>日期</td><td>3月</td><td>6月</td><td>1年</td><td>3年</td><td>5年</td><td>7年</td><td>10年</td></tr>
            <tr><td>中债国债收益率曲线</td><td>2026-10-21</td><td>1.5</td><td>1.55</td><td>1.6</td><td>1.61</td><td>1.62</td><td>1.63</td><td>1.6412</td></tr>
            <tr><td>中债国债收益率曲线</td><td>2026-10-22</td><td>1.5</td><td>1.55</td><td>1.6</td><td>1.61</td><td>1.62</td><td>1.63</td><td>1.6414</td></tr>
            <tr><td>中债商业银行普通债收益率曲线(AAA)</td><td>2026-10-21</td><td>1.5</td><td>1.55</td><td>1.6</td><td>1.61</td><td>1.62</td><td>1.63</td><td>2.1</td></tr>
            <tr><td>中债国债收益率曲线</td><td>2026-10-23</td><td>1.5</td><td>1.55</td><td>1.6</td><td>1.61</td><td>1.62</td><td>1.63</td><td>1.6400</td></tr>
          </table>
        </body></html>"""
        self.assertEqual(dxc.parse_bond_yield_html(html), {
            "2026-10-21": 1.6412,
            "2026-10-22": 1.6414,
            "2026-10-23": 1.64,
        })

    def test_exact_header_html_is_accepted_without_placeholder_columns(self):
        html = """<html><body><table>
          <tr><td>曲线名称</td><td>日期</td><td>10年</td></tr>
          <tr><td>中债国债收益率曲线</td><td>2021-03-31</td><td>3.1887</td></tr>
          <tr><td>中债国债收益率曲线</td><td>2021-03-01</td><td>3.2475</td></tr>
        </table></body></html>"""
        self.assertEqual(dxc.parse_bond_yield_html(html), {
            "2021-03-31": 3.1887,
            "2021-03-01": 3.2475,
        })

    def test_market_frame_rejects_when_complete_valuations_fall_below_80pct(self):
        import pandas as pd
        from unittest.mock import patch

        codes = [f"{i:06d}.SH" for i in range(4000)]
        snap = pd.DataFrame({
            "ts_code": codes, "close": 1.0, "pe_ttm": 5.0, "pb": 0.5,
            "dv_ttm": 5.0, "total_mv": 1_000_000.0,
        })
        snap.loc[snap.index[-900:], ["pe_ttm", "pb", "dv_ttm"]] = math.nan
        basic = pd.DataFrame({
            "ts_code": codes, "symbol": [c[:6] for c in codes],
            "name": "甲", "list_date": "20100101", "industry": "银行",
        })
        with patch.object(dxc.tc.pro, "daily_basic", return_value=snap), \
             patch.object(dxc.tc.pro, "stock_basic", return_value=basic):
            with self.assertRaisesRegex(Exception, "DXC PE/PB/DV 覆盖率不足"):
                dxc.fetch_market_rows("20261023")

    def _market_frames(self, pe_null: int, pb_null: int, dv_null: int):
        import pandas as pd

        codes = [f"{i:06d}.SH" for i in range(4000)]
        snap = pd.DataFrame({
            "ts_code": codes, "close": 1.0, "pe_ttm": 5.0, "pb": 0.5,
            "dv_ttm": 5.0, "total_mv": 1_000_000.0,
        })
        snap.loc[snap.index[:pe_null], "pe_ttm"] = math.nan
        snap.loc[snap.index[-pb_null:] if pb_null else [], "pb"] = math.nan
        snap.loc[snap.index[-dv_null:] if dv_null else [], "dv_ttm"] = math.nan
        basic = pd.DataFrame({
            "ts_code": codes, "symbol": [c[:6] for c in codes],
            "name": "甲", "list_date": "20100101", "industry": "银行",
        })
        return snap, basic

    def test_market_frame_accepts_structural_nulls_of_loss_makers_and_non_payers(self):
        # 实测 2026-11-03：pe_ttm 69% / pb 99% / dv_ttm 67%，四列全齐仅 60%——
        # 亏损股无 PE、不分红无股息是业务空值，不是数据缺失。
        # P0-3（2026-12-09）：fetch_market_rows 保留全部 4000 行（缺项置 None），
        # 供池内硬事件与周期股日更使用；新入池仍由 pool_eligible_without_dividends 滤出有效行。
        from unittest.mock import patch

        snap, basic = self._market_frames(pe_null=1240, pb_null=44, dv_null=1320)
        with patch.object(dxc.tc.pro, "daily_basic", return_value=snap), \
             patch.object(dxc.tc.pro, "stock_basic", return_value=basic), \
             patch.object(dxc, "_index_valuation_base", return_value=(15.0, 1.4)):
            rows, pe_base, pb_base = dxc.fetch_market_rows("20261103")
        self.assertEqual(len(rows), 4000)
        self.assertIsNone(rows[0]["pe"])
        self.assertIsNone(rows[-1]["dv"])
        eligible = [r for r in rows if dxc.pool_eligible_without_dividends(r, "20251103")]
        self.assertEqual(len(eligible), 4000 - 1240 - 1320)
        self.assertEqual((pe_base, pb_base), (15.0, 1.4))

    def test_market_frame_allows_small_stock_basic_sync_lag_under_2pct(self):
        # P1-1（2026-12-09）：12-02 线上因 1 只新股同步差连坐阻塞 2.5 小时；
        # 匹配率 >=98% 应放行，大面积缺档(<98%)才拒收。
        codes = [f"{i:06d}.SH" for i in range(4500)]
        snap = pd.DataFrame({
            "ts_code": codes, "close": 1.0, "pe_ttm": 5.0, "pb": 0.5,
            "dv_ttm": 5.0, "total_mv": 1_000_000.0,
        })
        basic = pd.DataFrame({
            "ts_code": codes, "symbol": [c[:6] for c in codes],
            "name": "甲", "list_date": "20100101", "industry": "银行",
        })
        basic_lag = basic.iloc[:-5].copy()  # 缺失 5/4500 = 0.11%（仍 >= MIN_MARKET_ROWS=4000）
        with patch.object(dxc.tc.pro, "daily_basic", return_value=snap), \
             patch.object(dxc.tc.pro, "stock_basic", return_value=basic_lag), \
             patch.object(dxc, "_index_valuation_base", return_value=(15.0, 1.4)):
            rows, _, _ = dxc.fetch_market_rows("20261202")
        self.assertEqual(len(rows), 4495)

        basic_broken = basic.iloc[:-120].copy()  # 缺失 2.67% > 2%
        with patch.object(dxc.tc.pro, "daily_basic", return_value=snap), \
             patch.object(dxc.tc.pro, "stock_basic", return_value=basic_broken):
            with self.assertRaisesRegex(Exception, "DXC 股票信息覆盖不足"):
                dxc.fetch_market_rows("20261202")

    def test_bond_html_supports_standard_thead_table(self):
        # P1-5（2026-12-09）：标准 <thead> 表头应直接解析成功。
        html = """<html><body><table>
          <thead><tr><th>曲线名称</th><th>日期</th><th>10年</th></tr></thead>
          <tbody>
            <tr><td>中债国债收益率曲线</td><td>2026-12-09</td><td>1.5368</td></tr>
          </tbody>
        </table></body></html>"""
        self.assertEqual(dxc.parse_bond_yield_html(html), {"2026-12-09": 1.5368})

    def test_market_frame_rejects_when_dividend_column_drops_out(self):
        from unittest.mock import patch

        snap, basic = self._market_frames(pe_null=1200, pb_null=0, dv_null=4000)
        with patch.object(dxc.tc.pro, "daily_basic", return_value=snap), \
             patch.object(dxc.tc.pro, "stock_basic", return_value=basic):
            with self.assertRaisesRegex(Exception, "DXC PE/PB/DV 覆盖率不足.*dv_ttm"):
                dxc.fetch_market_rows("20261103")


class SyncAndApiTest(unittest.TestCase):
    def setUp(self):
        path = Path("/tmp") / "dxc-redesign-test.db"
        if path.exists():
            path.unlink()
        def connect():
            conn = sqlite3.connect(path)
            conn.row_factory = sqlite3.Row
            return conn
        self.connect = connect
        self._orig = dxc.get_conn
        self._original_functions = {
            name: getattr(dxc, name)
            for name in (
                "fetch_bond_yields", "fetch_market_rows", "_enrich_with_dividends",
                "ensure_bond_yield", "_recent_trade_dates", "_fetch_history",
                "_first_trade_date_on_or_after",
            )
        }
        dxc.get_conn = connect

    def tearDown(self):
        dxc.get_conn = self._orig
        for name, value in self._original_functions.items():
            setattr(dxc, name, value)
        Path("/tmp/dxc-redesign-test.db").unlink(missing_ok=True)

    def test_sync_builds_pool_metrics_and_bond_fallback(self):
        current = _row(ts_code="600001.SH", dv=5.0)
        import pandas as pd
        history = pd.DataFrame({
            "pe_ttm": [8] * 1300, "pb": [.8] * 1300, "dv_ttm": [5] * 1300,
        })
        dxc.fetch_market_rows = Mock(return_value=([current], 17.0, 1.5))
        dxc._enrich_with_dividends = Mock(side_effect=lambda rows, **kw: (rows, 0))
        dxc.ensure_bond_yield = Mock(return_value=(1.5, "2026-10-24", False))
        dxc._recent_trade_dates = Mock(return_value=["2026-10-24"])
        dxc._first_trade_date_on_or_after = Mock(return_value="2027-05-06")
        dxc._fetch_history = Mock(return_value=history)
        with closing(self.connect()) as conn:
            conn.execute(dxc._BOND_CREATE_SQL)
            conn.execute("INSERT INTO dxc_bond_yield(date,y10) VALUES ('2026-10-24',1.5)")
            conn.commit()
        result = dxc.sync_dxc("20261024")
        self.assertEqual(result["date"], "2026-10-24")
        self.assertEqual(result["total"], 1)
        # P1-2：get_dxc_overview 必须纯只读，绝不调外部 trade_cal / _recent_trade_dates
        dxc._recent_trade_dates = Mock(side_effect=AssertionError("read path must not call trade_cal"))
        overview = dxc.get_dxc_overview()
        self.assertEqual(overview["pool"][0]["symbol"], "600001")
        self.assertEqual(overview["pool"][0]["market"], "sh")
        self.assertEqual(overview["next_rescreen"], "2027-05-06")
        self.assertEqual(overview["bond_y10"], 1.5)
        self.assertFalse(overview["bond_stale"])

    def test_hard_exits_remove_every_hit_and_log_correct_columns(self):
        import pandas as pd
        a = _row("600001", "甲")
        b = _row("600002", "乙", industry="电力")
        history = pd.DataFrame({
            "pe_ttm": [8] * 1300, "pb": [.8] * 1300, "dv_ttm": [5] * 1300,
        })
        dxc._enrich_with_dividends = Mock(side_effect=lambda rows, **kw: (rows, 0))
        dxc.ensure_bond_yield = Mock(return_value=(1.5, "2026-10-24", False))
        dxc._first_trade_date_on_or_after = Mock(return_value="2027-05-06")
        dxc._fetch_history = Mock(return_value=history)
        dxc.fetch_market_rows = Mock(return_value=([a, b], 17.0, 1.5))
        dxc.sync_dxc("20261024")

        # P0-3：即使股票同时亏损(pe=None)与停息(dv=None)，变 ST 仍必须被硬事件检出并移出
        st_a = {**a, "name": "ST甲", "pe": None, "dv": None}
        st_b = {**b, "name": "*ST乙", "pe": None}
        dxc.fetch_market_rows = Mock(return_value=([st_a, st_b], 17.0, 1.5))
        dxc.sync_dxc("20261103")

        with closing(self.connect()) as conn:
            status = dict(conn.execute("SELECT symbol,status FROM dxc_pool").fetchall())
            changes = conn.execute(
                "SELECT symbol,name,direction,detail FROM dxc_changes "
                "WHERE trade_date='2026-11-03' ORDER BY symbol"
            ).fetchall()
        self.assertEqual(status, {"600001": "removed", "600002": "removed"})
        self.assertEqual([tuple(c) for c in changes], [
            ("600001", "甲", "out", "name_changed_st"),
            ("600002", "乙", "out", "name_changed_st"),
        ])

    def test_bond_fallback_limits_five_trade_dates(self):
        dxc.fetch_bond_yields = Mock(return_value={})
        dxc._recent_trade_dates = Mock(return_value=[
            "2026-10-16", "2026-10-19", "2026-10-20", "2026-10-22", "2026-10-23",
        ])
        with closing(self.connect()) as conn:
            conn.execute(dxc._BOND_CREATE_SQL)
            conn.executemany("INSERT INTO dxc_bond_yield(date,y10) VALUES (?,?)", [
                ("2026-10-01", 2.0), ("2026-10-02", 2.1), ("2026-10-03", 2.2),
                ("2026-10-06", 2.3), ("2026-10-07", 2.4), ("2026-10-20", 2.5),
            ])
            conn.commit()
        value, bond_date, stale = dxc.ensure_bond_yield("2026-10-24")
        self.assertEqual((value, bond_date, stale), (2.5, "2026-10-20", False))

    def test_stale_bond_cache_is_rejected(self):
        dxc.fetch_bond_yields = Mock(return_value={})
        calendar = ["2026-10-16", "2026-10-19", "2026-10-20", "2026-10-22", "2026-10-23"]
        dxc._recent_trade_dates = Mock(return_value=calendar)
        with closing(self.connect()) as conn:
            conn.execute(dxc._BOND_CREATE_SQL)
            conn.execute("INSERT INTO dxc_bond_yield(date,y10) VALUES ('2026-10-01',2.0)")
            conn.commit()
        self.assertEqual(
            dxc.ensure_bond_yield("2026-10-23"), (2.0, "2026-10-01", True)
        )

    def test_cold_start_rejects_stale_archive_before_freshness_check(self):
        dxc.fetch_bond_yields = Mock(return_value={})
        original_path = dxc.BOND_ARCHIVE_PATH
        archive = Path("/tmp/dxc-stale-bond-archive.csv")
        archive.write_text("date,y10\n2016-01-04,2.8710\n", encoding="utf-8")
        dxc.BOND_ARCHIVE_PATH = archive
        dxc._recent_trade_dates = Mock(return_value=["2026-10-16", "2026-10-19", "2026-10-20", "2026-10-22", "2026-10-23"])
        try:
            self.assertEqual(
                dxc.ensure_bond_yield("2026-10-23"), (None, None, True)
            )
            with closing(self.connect()) as conn:
                self.assertIsNone(conn.execute(
                    "SELECT 1 FROM dxc_bond_yield LIMIT 1"
                ).fetchone())
        finally:
            dxc.BOND_ARCHIVE_PATH = original_path
            archive.unlink(missing_ok=True)

    def test_cold_start_checks_archive_against_runtime_day(self):
        archive = Path("/tmp/dxc-runtime-day-archive.csv")
        archive.write_text("date,y10\n2016-01-04,2.8710\n", encoding="utf-8")
        calls = []

        def trade_cal(**kwargs):
            calls.append(kwargs["end_date"])
            if kwargs["end_date"] == "20160104":
                return pd.DataFrame({"cal_date": ["20160104"]})
            if kwargs["end_date"] == "20261023":
                return pd.DataFrame({"cal_date": [
                    "20261016", "20261019", "20261020", "20261022", "20261023",
                ]})
            return pd.DataFrame({"cal_date": []})

        class FixedDate(date):
            @classmethod
            def today(cls):
                return cls(2026, 10, 23)

        try:
            with patch.object(dxc, "date", FixedDate), \
                 patch.object(dxc.tc.pro, "trade_cal", side_effect=trade_cal):
                with self.assertRaisesRegex(RuntimeError, "中债历史档案过期"):
                    dxc.seed_bond_yields_from_archive(archive)
            self.assertIn("20261023", calls)
        finally:
            archive.unlink(missing_ok=True)

    def test_rescreen_blocks_dividend_failure_rate_above_five_percent(self):
        rows = [_row(f"600{i:03d}", ts_code=f"600{i:03d}.SH") for i in range(21)]
        with patch.object(dxc, "fetch_market_rows", return_value=(rows, 17.0, 1.5)), \
             patch.object(dxc, "_enrich_with_dividends", return_value=(rows, 2)):
            with self.assertRaisesRegex(Exception, "DXC 分红接口失败率过高"):
                dxc.sync_dxc("20261024")

    def test_rescreen_blocks_pool_shrink_over_half(self):
        old_rows = [
            {"symbol": f"600{i:03d}", "ts_code": f"600{i:03d}.SH",
             "name": f"旧{i}", "industry": "银行", "tier": "broad"}
            for i in range(4)
        ]
        dxc._store_pool(old_rows, date(2026, 5, 10), "old-pool")
        current = [_row(f"600{i:03d}", ts_code=f"600{i:03d}.SH") for i in range(4)]
        with patch.object(dxc, "fetch_market_rows", return_value=(current, 17.0, 1.5)), \
             patch.object(dxc, "_enrich_with_dividends", return_value=(current, 0)), \
             patch.object(dxc, "build_pool", return_value=[]):
            with self.assertRaisesRegex(Exception, "DXC 重筛池规模异常缩水"):
                dxc.sync_dxc("20261024")

    def test_dividend_failures_are_counted_and_do_not_pollute_cache(self):
        rows = [_row(ts_code="600001.SH")]
        with closing(self.connect()) as conn:
            conn.execute(dxc._DIVIDEND_CACHE_CREATE_SQL)
            conn.commit()
        with patch.object(
            dxc.tc.pro, "dividend", return_value=None
        ) as dividend:
            enriched, failed = dxc._enrich_with_dividends(rows)
            self.assertEqual(failed, 1)
            self.assertIsNone(enriched[0]["div_warning"])
            self.assertEqual(dividend.call_count, 1)
        with closing(self.connect()) as conn:
            self.assertIsNone(conn.execute(
                "SELECT 1 FROM dxc_dividend_cache WHERE ts_code='600001.SH'"
            ).fetchone())

    def test_bond_timeout_matches_prd(self):
        self.assertEqual(dxc.BOND_TIMEOUT_SECONDS, 90)

    def test_stale_bond_never_leaks_into_spread_or_zone(self):
        # P0-2（2026-12-09）：bond_stale=True 时，即使返回了旧锚值，落库 spread 必须为 None，
        # cheap_zone 退化为只看估值分位。
        current = _row(ts_code="600001.SH", dv=0.5, pe=5.0, pb=0.5)
        # 故意把 dv 设为 0.5（低于过期锚 2.0，如果错误用旧锚算 spread=-1.5 会把 buy 判成 rich！）
        history = pd.DataFrame({
            "pe_ttm": [10.0] * 1300, "pb": [1.0] * 1300, "dv_ttm": [5.0] * 1300,
        })
        dxc._store_pool([current | {"tier": "broad"}], date(2026, 9, 1), "p1")
        dxc.fetch_market_rows = Mock(return_value=([current], 17.0, 1.5))
        dxc._enrich_with_dividends = Mock(side_effect=lambda rows, **kw: (rows, 0))
        dxc.ensure_bond_yield = Mock(return_value=(2.0, "2026-10-01", True))
        dxc._first_trade_date_on_or_after = Mock(return_value="2027-05-06")
        dxc._fetch_history = Mock(return_value=history)
        dxc.sync_dxc("20261209")
        overview = dxc.get_dxc_overview()
        self.assertTrue(overview["bond_stale"])
        self.assertIsNone(overview["pool"][0]["spread"])
        self.assertEqual(overview["pool"][0]["cheap_zone"], "buy")

    def test_cyclical_stock_missing_pe_still_produces_pb_zone_and_div_quality(self):
        # P0-3 + P1-4：周期股某季亏损(pe=None)仍可按 PB 算分位并透传分红质量标记。
        cyc = _row("600019", "宝钢", industry="普钢", pe=None, pb=0.6, dv=5.0)
        cyc["div_warning"] = "special"
        cyc["div_note"] = None
        cyc["div_streak_5y"] = 5
        history = pd.DataFrame({
            "pe_ttm": [10.0] * 1300, "pb": [0.9] * 1300, "dv_ttm": [4.0] * 1300,
        })
        dxc._store_pool([cyc | {"tier": "core"}], date(2026, 9, 1), "p1")
        dxc.fetch_market_rows = Mock(return_value=([cyc], 17.0, 1.5))
        dxc._enrich_with_dividends = Mock(side_effect=lambda rows, **kw: (rows, 0))
        dxc.ensure_bond_yield = Mock(return_value=(1.5, "2026-12-09", False))
        dxc._first_trade_date_on_or_after = Mock(return_value="2027-05-06")
        dxc._fetch_history = Mock(return_value=history)
        dxc.sync_dxc("20261209")
        overview = dxc.get_dxc_overview()
        row = overview["pool"][0]
        self.assertEqual(row["cheap_zone"], "buy")
        self.assertIsNone(row["pe"])
        self.assertEqual(row["div_warning"], "special")
        self.assertEqual(row["div_streak_5y"], 5)

    def test_daily_metrics_coverage_gate_protects_existing_snapshot(self):
        # P1-3（2026-12-09）：池内 10 只票，若 2 只拉历史失败(覆盖率 80% < 90%)，
        # 必须抛 ScanDataUnavailable 且不清空旧快照。
        pool = [_row(f"60000{i}", f"票{i}", ts_code=f"60000{i}.SH") for i in range(10)]
        dxc._store_pool([r | {"tier": "broad"} for r in pool], date(2026, 9, 1), "p1")
        dxc._store_metrics("2026-12-09", [
            ("2026-12-09", r["symbol"], 8.0, 0.8, 5.0, 200.0, 10.0, 10.0, 80.0, 3.5, "buy", 0, None, None, 5)
            for r in pool
        ])
        history = pd.DataFrame({"pe_ttm": [10.0] * 1300, "pb": [1.0] * 1300, "dv_ttm": [5.0] * 1300})
        def flaky_hist(ts_code, _td):
            if ts_code in {"600008.SH", "600009.SH"}:
                raise RuntimeError("tushare limit")
            return history
        dxc.fetch_market_rows = Mock(return_value=(pool, 17.0, 1.5))
        dxc._enrich_with_dividends = Mock(side_effect=lambda rows, **kw: (rows, 0))
        dxc.ensure_bond_yield = Mock(return_value=(1.5, "2026-12-09", False))
        dxc._fetch_history = flaky_hist
        with self.assertRaisesRegex(Exception, "DXC 每日指标覆盖不足"):
            dxc.sync_dxc("20261209")
        with closing(self.connect()) as conn:
            cnt = conn.execute(
                "SELECT count(*) FROM dxc_daily_metrics WHERE trade_date='2026-12-09'"
            ).fetchone()[0]
        self.assertEqual(cnt, 10)

    def test_bond_fetch_window_backfills_recent_gap_automatically(self):
        # P1-5（2026-12-09）：库内止于 12-07，12-09 运行应自动拉 12-08~12-09 补洞。
        with closing(self.connect()) as conn:
            conn.execute(dxc._BOND_CREATE_SQL)
            conn.execute("INSERT INTO dxc_bond_yield(date,y10) VALUES ('2026-12-07', 1.5484)")
            conn.commit()
        self.assertEqual(dxc._bond_fetch_window("2026-12-09"), ("2026-12-08", "2026-12-09"))


class DividendPersistenceRegressionTest(unittest.TestCase):
    """P0-1 / P2-1 分红清洗、完整年与送转复权防退化回归测试。"""

    def test_filters_only_implemented_rows_and_deduplicates(self):
        # 复现 600741 华域汽车 2026-11-03 误杀：2022~2024 各有预案/股东大会/实施3行，
        # 2025 实际涨息至 1.00 元但仅 1 条实施行，修复后绝不能判 shrinking。
        rows = [
            {"end_date": "20251231", "div_proc": "实施", "cash_div_tax": 1.0, "ex_date": "20260728"},
            {"end_date": "20241231", "div_proc": "预案", "cash_div_tax": 0.8, "ex_date": "nan"},
            {"end_date": "20241231", "div_proc": "股东大会通过", "cash_div_tax": 0.8, "ex_date": "nan"},
            {"end_date": "20241231", "div_proc": "实施", "cash_div_tax": 0.8, "ex_date": "20250725"},
            {"end_date": "20241231", "div_proc": "实施", "cash_div_tax": 0.8, "ex_date": "20250725"},  # 重复实施行
            {"end_date": "20231231", "div_proc": "预案", "cash_div_tax": 0.75, "ex_date": "nan"},
            {"end_date": "20231231", "div_proc": "实施", "cash_div_tax": 0.75, "ex_date": "20240712"},
            {"end_date": "20221231", "div_proc": "预案", "cash_div_tax": 0.88, "ex_date": "nan"},
            {"end_date": "20221231", "div_proc": "实施", "cash_div_tax": 0.88, "ex_date": "20230714"},
            {"end_date": "20211231", "div_proc": "实施", "cash_div_tax": 0.85, "ex_date": "20220715"},
        ]
        res = dxc.dividend_persistence(rows, today="2026-11-03")
        self.assertEqual(res["div_streak_5y"], 5)
        self.assertIsNone(res["div_warning"])

    def test_interim_dividend_over_90_days_is_not_treated_as_full_year(self):
        # 复现 601318 中国平安（2026-12-10 险被误杀）与 000672 上峰材料（2026-12-08 已被误杀）：
        # 2026 年仅发了中报(20260630)且除权日满 90 天，绝不能拿半年分红与前 3 年全年比较！
        rows = [
            {"end_date": "20260630", "div_proc": "预案", "cash_div_tax": 0.98, "ex_date": "20260910"},
            {"end_date": "20260630", "div_proc": "实施", "cash_div_tax": 0.98, "ex_date": "20260910"},
            {"end_date": "20251231", "div_proc": "实施", "cash_div_tax": 1.75, "ex_date": "20260610"},
            {"end_date": "20250630", "div_proc": "实施", "cash_div_tax": 0.95, "ex_date": "20251024"},
            {"end_date": "20241231", "div_proc": "实施", "cash_div_tax": 1.62, "ex_date": "20250630"},
            {"end_date": "20240630", "div_proc": "实施", "cash_div_tax": 0.93, "ex_date": "20241018"},
            {"end_date": "20231231", "div_proc": "实施", "cash_div_tax": 1.50, "ex_date": "20240726"},
            {"end_date": "20230630", "div_proc": "实施", "cash_div_tax": 0.93, "ex_date": "20231025"},
            {"end_date": "20221231", "div_proc": "实施", "cash_div_tax": 1.50, "ex_date": "20230715"},
        ]
        # 2026-12-10 时 20260910 已满 91 天，但 2026 年报未出，必须不判 shrinking
        res_dec = dxc.dividend_persistence(rows, today="2026-12-10")
        self.assertIsNone(res_dec["div_warning"])

        # 若到 2027-09-01 仍未发 2026 年报（真缩水：全年只剩 0.98 vs 前3年均 ~2.56），才识别为 shrinking
        res_next_sep = dxc.dividend_persistence(rows, today="2027-09-01")
        self.assertEqual(res_next_sep["div_warning"], "shrinking")

    def test_stock_dividend_split_adjustment_avoids_false_shrinking(self):
        # P2-1：10送10(stk_div=1.0) 后每股现金从 1.0 变 0.5（派息总额未降），不应判 shrinking。
        rows = [
            {"end_date": "20251231", "div_proc": "实施", "cash_div_tax": 0.5, "stk_div": 0.0, "ex_date": "20260601"},
            {"end_date": "20241231", "div_proc": "实施", "cash_div_tax": 1.0, "stk_div": 1.0, "ex_date": "20250601"},
            {"end_date": "20231231", "div_proc": "实施", "cash_div_tax": 1.0, "stk_div": 0.0, "ex_date": "20240601"},
            {"end_date": "20221231", "div_proc": "实施", "cash_div_tax": 1.0, "stk_div": 0.0, "ex_date": "20230601"},
        ]
        res = dxc.dividend_persistence(rows, today="2026-11-01")
        self.assertIsNone(res["div_warning"])

    def test_special_dividend_triggers_cleanly_after_deduplication(self):
        # 去重后分子(recent_12m)与分母(avg_prev3)同为 1x 口径，特别分红正常触发。
        rows = [
            {"end_date": "20260630", "div_proc": "预案", "cash_div_tax": 1.0, "ex_date": "nan"},
            {"end_date": "20260630", "div_proc": "实施", "cash_div_tax": 1.0, "ex_date": "20261015"},
            {"end_date": "20251231", "div_proc": "实施", "cash_div_tax": 0.3, "ex_date": "20260520"},
            {"end_date": "20241231", "div_proc": "预案", "cash_div_tax": 0.3, "ex_date": "nan"},
            {"end_date": "20241231", "div_proc": "实施", "cash_div_tax": 0.3, "ex_date": "20250520"},
            {"end_date": "20231231", "div_proc": "预案", "cash_div_tax": 0.3, "ex_date": "nan"},
            {"end_date": "20231231", "div_proc": "实施", "cash_div_tax": 0.3, "ex_date": "20240520"},
            {"end_date": "20221231", "div_proc": "实施", "cash_div_tax": 0.3, "ex_date": "20230520"},
        ]
        res = dxc.dividend_persistence(rows, today="2026-12-09")
        self.assertEqual(res["div_warning"], "special")


if __name__ == "__main__":
    unittest.main()
