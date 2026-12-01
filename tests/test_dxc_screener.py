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
        from unittest.mock import patch

        snap, basic = self._market_frames(pe_null=1240, pb_null=44, dv_null=1320)
        with patch.object(dxc.tc.pro, "daily_basic", return_value=snap), \
             patch.object(dxc.tc.pro, "stock_basic", return_value=basic), \
             patch.object(dxc, "_index_valuation_base", return_value=(15.0, 1.4)):
            rows, pe_base, pb_base = dxc.fetch_market_rows("20261103")
        self.assertEqual(len(rows), 4000 - 1240 - 1320)
        self.assertEqual((pe_base, pb_base), (15.0, 1.4))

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
        dxc._enrich_with_dividends = Mock(side_effect=lambda rows: (rows, 0))
        dxc.ensure_bond_yield = Mock(return_value=(1.5, "2026-10-24", False))
        dxc._recent_trade_dates = Mock(return_value=["2026-10-24"])
        dxc._fetch_history = Mock(return_value=history)
        with closing(self.connect()) as conn:
            conn.execute(dxc._BOND_CREATE_SQL)
            conn.execute("INSERT INTO dxc_bond_yield(date,y10) VALUES ('2026-10-24',1.5)")
            conn.commit()
        result = dxc.sync_dxc("20261024")
        self.assertEqual(result["date"], "2026-10-24")
        self.assertEqual(result["total"], 1)
        overview = dxc.get_dxc_overview()
        self.assertEqual(overview["pool"][0]["symbol"], "600001")
        self.assertEqual(overview["pool"][0]["market"], "sh")
        self.assertEqual(overview["next_rescreen"], "2027-05-01")
        self.assertEqual(overview["bond_y10"], 1.5)
        self.assertFalse(overview["bond_stale"])

    def test_hard_exits_remove_every_hit_and_log_correct_columns(self):
        import pandas as pd
        a = _row("600001", "甲")
        b = _row("600002", "乙", industry="电力")
        history = pd.DataFrame({
            "pe_ttm": [8] * 1300, "pb": [.8] * 1300, "dv_ttm": [5] * 1300,
        })
        dxc._enrich_with_dividends = Mock(side_effect=lambda rows: (rows, 0))
        dxc.ensure_bond_yield = Mock(return_value=(1.5, "2026-10-24", False))
        dxc._fetch_history = Mock(return_value=history)
        dxc.fetch_market_rows = Mock(return_value=([a, b], 17.0, 1.5))
        dxc.sync_dxc("20261024")

        st_a, st_b = {**a, "name": "ST甲"}, {**b, "name": "*ST乙"}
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


if __name__ == "__main__":
    unittest.main()
