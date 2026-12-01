"""板块 → 个股连续下钻：成分股容量与资金覆盖契约。"""
from __future__ import annotations

import unittest
from unittest import mock


RAW_STOCKS = [
    {"symbol": "600001", "ts_code": "600001.SH", "name": "甲股",
     "pct_chg": 3.2, "amount_yi": 12.3, "turnover_pct": 5.4,
     "vol_multiple": 2.1},
    {"symbol": "600002", "ts_code": "600002.SH", "name": "乙股",
     "pct_chg": -1.2, "amount_yi": 3.4, "turnover_pct": 1.2,
     "vol_multiple": 0.8},
    {"symbol": "600003", "ts_code": "600003.SH", "name": "丙股",
     "pct_chg": 0.4, "amount_yi": 1.2, "turnover_pct": 0.7,
     "vol_multiple": 0.5},
]


class SectorDrillAnalysisTests(unittest.TestCase):
    def test_sector_list_requests_200_and_reports_fund_coverage(self):
        import sector_linkage as sl

        calls = {}

        def fake_board(code: str, limit: int = 30):
            calls["stocks"] = (code, limit)
            return {"total": 3, "stocks": RAW_STOCKS}

        with mock.patch.object(sl, "lookup_board_code_for_drilldown", return_value="BK0001"), \
             mock.patch.object(sl.tc, "get_market_board_stocks", side_effect=fake_board), \
             mock.patch.object(sl, "_board_fund_flow_map", return_value={
                 "600001": 1.25, "600002": -0.4,
             }), \
             mock.patch.object(
                 sl.tc, "resolve_calendar_trade_date", return_value="20260930"
             ):
            result = sl.sector_drilldown_stocks("测试板块")

        self.assertEqual(calls["stocks"], ("BK0001", 200))
        self.assertEqual(result["trade_date"], "2026-09-30")
        self.assertEqual(result["total"], 3)
        self.assertTrue(result["fund_available"])
        self.assertEqual(result["fund_coverage"], 2)
        self.assertEqual(result["stocks"][0]["fund_net_yi"], 1.25)

    def test_zero_fund_coverage_is_explicit(self):
        import sector_linkage as sl

        with mock.patch.object(sl, "lookup_board_code_for_drilldown", return_value="BK0001"), \
             mock.patch.object(sl.tc, "get_market_board_stocks", return_value={
                 "total": 3, "stocks": RAW_STOCKS,
             }), \
            mock.patch.object(sl, "_board_fund_flow_map", return_value={}), \
             mock.patch.object(sl.tc, "get_moneyflow_by_date", return_value={}), \
            mock.patch.object(sl.tc, "resolve_calendar_trade_date", return_value="20260930"):
            result = sl.sector_drilldown_stocks("测试板块")

        self.assertFalse(result["fund_available"])
        self.assertEqual(result["fund_coverage"], 0)

    def test_tushare_date_flow_fills_fund_ranking_when_em_fund_is_down(self):
        import sector_linkage as sl

        with mock.patch.object(sl, "lookup_board_code_for_drilldown", return_value="BK0001"), \
             mock.patch.object(sl.tc, "get_market_board_stocks", return_value={
                 "total": 3, "stocks": RAW_STOCKS,
             }), \
             mock.patch.object(sl, "_board_fund_flow_map", return_value={}), \
             mock.patch.object(sl.tc, "get_moneyflow_by_date", return_value={
                 "600001": {"main": 12000}, "600002": {"main": -3000},
             }), \
             mock.patch.object(sl.tc, "resolve_calendar_trade_date", return_value="20260930"):
            result = sl.sector_drilldown_stocks("测试板块")

        self.assertTrue(result["fund_available"])
        self.assertEqual(result["fund_coverage"], 2)
        self.assertEqual(result["stocks"][0]["fund_net_yi"], 1.2)

    def test_tushare_date_flow_also_covers_tencent_constituents(self):
        import sector_linkage as sl

        with mock.patch.object(sl, "lookup_board_code_for_drilldown", return_value="BK0001"), \
             mock.patch.object(sl.tc, "get_market_board_stocks", return_value={
                 "total": 0, "stocks": [],
             }), \
             mock.patch.object(sl, "_tencent_board_stocks", return_value=RAW_STOCKS), \
             mock.patch.object(sl, "_board_fund_flow_map", return_value={}), \
             mock.patch.object(sl.tc, "get_moneyflow_by_date", return_value={
                 "600001": {"main": 8000}, "600003": {"main": -1500},
             }), \
             mock.patch.object(sl.tc, "resolve_calendar_trade_date", return_value="20260930"):
            result = sl.sector_drilldown_stocks("测试板块")

        self.assertEqual(result["source"], "tencent")
        self.assertTrue(result["fund_available"])
        self.assertEqual(result["fund_coverage"], 2)


if __name__ == "__main__":
    unittest.main()
