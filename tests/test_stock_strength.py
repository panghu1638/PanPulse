import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import stock_strength as ss  # noqa: E402
import tushare_client as tc  # noqa: E402


def _mf_record(net, blg=0, slg=0, belg=0, selg=0, bsm=0, ssm=0, date="2026-08-01"):
    return {
        "date": date, "net_mf_amount": net,
        "buy_lg_amount": blg, "sell_lg_amount": slg,
        "buy_elg_amount": belg, "sell_elg_amount": selg,
        "buy_sm_amount": bsm, "sell_sm_amount": ssm,
    }


class HelperTests(unittest.TestCase):
    def test_period_return(self):
        self.assertEqual(ss._period_return([10, 11, 12], 1), round((12 - 11) / 11 * 100, 2))
        self.assertEqual(ss._period_return([10, 11, 12], 2), round((12 - 10) / 10 * 100, 2))
        self.assertIsNone(ss._period_return([10, 11], 5))

    def test_percentile(self):
        self.assertEqual(ss._percentile([1, 2, 3, 4, 5], 5), 100.0)
        self.assertEqual(ss._percentile([1, 2, 3, 4, 5], 1), 0.0)
        self.assertIsNone(ss._percentile([1], 1))

    def test_clean_name_strips_roman_suffix(self):
        self.assertEqual(ss._clean_name("银行Ⅱ"), "银行")
        self.assertEqual(ss._clean_name(" 化学制药 Ⅱ "), "化学制药")


class MoneyflowBlockTests(unittest.TestCase):
    def setUp(self):
        # 7 日，旧→新，单位万元。net_mf_amount=主动性净额（辅助）；主力净额=大单+特大单。
        self.records = [
            _mf_record(100, blg=100, date="2026-07-24"),    # 主力=100
            _mf_record(200, blg=200, date="2026-07-25"),    # 主力=200
            _mf_record(-50, slg=50, date="2026-07-28"),     # 主力=-50
            _mf_record(300, blg=300, date="2026-07-29"),    # 主力=300
            _mf_record(150, blg=150, date="2026-07-30"),    # 主力=150
            _mf_record(80, blg=80, date="2026-07-31"),      # 主力=80
            _mf_record(120, blg=70, belg=50, bsm=10, ssm=60, date="2026-08-01"),  # 主力=120、特大单=50、小单=-50
        ]

    def test_windows_and_inflow_days(self):
        block = ss._moneyflow_block(self.records, "stock")
        self.assertAlmostEqual(block["today_net_yi"], 0.01, places=2)
        self.assertAlmostEqual(block["net_5d_yi"], 0.06, places=2)   # -50+300+150+80+120
        self.assertEqual(block["inflow_days_5d"], 4)
        self.assertEqual(block["state"], "sustained_inflow")

    def test_structure_main_in_retail_out(self):
        block = ss._moneyflow_block(self.records, "stock")
        # 最后一日主力(大单+特大单)净=120、特大单净=50、小单净=-50
        self.assertEqual(block["structure"], "主力进散户出")
        self.assertGreater(block["large_net_yi_today"], 0)
        self.assertLess(block["retail_net_yi_today"], 0)

    def test_etf_degrades_to_insufficient(self):
        block = ss._moneyflow_block([], "etf")
        self.assertEqual(block["state"], "insufficient")
        self.assertEqual(block["daily"], [])


class MatchSectorItemTests(unittest.TestCase):
    def test_industry_matches_board_name_with_roman_suffix(self):
        items = [{"sector": "化学制药", "board_name": "化学制药Ⅱ"}]
        matched = ss._match_sector_item("化学制药", "创新药", items)
        self.assertIsNotNone(matched)
        self.assertEqual(matched["sector"], "化学制药")

    def test_canonical_substring_match(self):
        items = [{"sector": "有色", "board_name": "有色金属Ⅱ"}]
        matched = ss._match_sector_item("有色金属", "有色金属", items)
        self.assertIsNotNone(matched)

    def test_no_match_returns_none(self):
        items = [{"sector": "电池", "board_name": "电池Ⅱ"}]
        self.assertIsNone(ss._match_sector_item("白酒", "白酒", items))


class StockBlockTests(unittest.TestCase):
    def test_price_ma_and_volume(self):
        # 25 根递增 K 线：close 从 10 线性升到 12，成交额递增（今日放量）
        n = 25
        closes = [round(10 + 2 * i / (n - 1), 4) for i in range(n)]
        amounts = [1e5 * (1 + 0.1 * i) for i in range(n)]  # 千元
        kline = [{"date": f"2026-07-{i+1:02d}", "close": closes[i], "amount": amounts[i]} for i in range(n)]
        block = ss._stock_block(kline, [3000 + i for i in range(n)])
        self.assertEqual(block["close"], closes[-1])
        self.assertIsNotNone(block["pct_chg_today"])
        self.assertTrue(block["above_ma20"])          # 递增 → 收盘为最高
        self.assertGreater(block["amount_vs_20d_pct"], 0)  # 今日成交 > 前20日均量


class VerdictTests(unittest.TestCase):
    def test_strong_tags_and_risk_tags(self):
        stock = {"pct_chg_today": 2.0, "amount_vs_20d_pct": 40, "above_ma10": True,
                 "above_ma20": True, "vs_market_5d": 1.5}
        mf = {"state": "sustained_inflow", "today_net_yi": 0.5, "net_3d_yi": 0.3,
              "inflow_days_5d": 4, "structure": "主力进散户出"}
        sector = {"pct_chg_today": 2.0, "up_ratio": 60, "lifecycle": "mainline",
                  "matched": True, "rank_percentile": 85}
        verdict = ss._verdict(stock, mf, sector)
        self.assertIn("板块强势", verdict["tags"])
        self.assertIn("主力今日净流入", verdict["tags"])
        self.assertIn("放量", verdict["tags"])
        self.assertEqual(verdict["risk_tags"], [])

    def test_break_ma20_is_risk(self):
        stock = {"pct_chg_today": -1.0, "amount_vs_20d_pct": -40,
                 "above_ma10": False, "above_ma20": False, "vs_market_5d": -4}
        mf = {"state": "persistent_outflow", "today_net_yi": -0.5, "net_3d_yi": -0.3,
              "inflow_days_5d": 1, "structure": "主力出散户进"}
        verdict = ss._verdict(stock, mf, None)
        self.assertIn("跌破MA20", verdict["risk_tags"])
        self.assertIn("主力今日净流出", verdict["risk_tags"])
        self.assertIn("缩量", verdict["risk_tags"])


def _daily_frame():
    return pd.DataFrame([
        {"ts_code": "600519.SH", "pct_chg": 1.5, "amount": 3e6, "close": 1700, "high": 1710, "low": 1690},
        {"ts_code": "600520.SH", "pct_chg": 2.0, "amount": 1e6, "close": 10, "high": 10.2, "low": 9.8},
        {"ts_code": "000001.SZ", "pct_chg": -1.0, "amount": 2e6, "close": 12, "high": 12.2, "low": 11.8},
    ])


def _stock_list():
    return pd.DataFrame([
        {"ts_code": "600519.SH", "industry": "半导体", "name": "甲股", "symbol": "600519"},
        {"ts_code": "600520.SH", "industry": "半导体", "name": "乙股", "symbol": "600520"},
        {"ts_code": "000001.SZ", "industry": "银行", "name": "丙股", "symbol": "000001"},
    ])


class GetStockStrengthTests(unittest.TestCase):
    def _kline(self):
        closes = [10, 10.5, 11, 10.8, 11.2, 11.5, 11.3, 11.6, 11.8, 12.0]
        return [{"date": f"2026-07-{i+10:02d}", "close": closes[i], "amount": 2e5} for i in range(10)]

    def _patchers(self, asset_type="stock", latest=True, snapshot_items=None):
        cal = "20260801"
        def resolve(date_iso=None):
            return cal if latest or date_iso is None else "20260101"
        return [
            patch.object(tc, "resolve_calendar_trade_date", side_effect=resolve),
            # as_of_latest 按「已发布日线口径」判定，与日历口径分开解析
            patch.object(tc, "resolve_trade_date", side_effect=resolve),
            patch.object(tc, "get_asset_profile", return_value={
                "symbol": "600519", "name": "甲股", "asset_type": asset_type,
                "industry": "半导体" if asset_type == "stock" else "ETF", "sector": "半导体",
            }),
            patch.object(tc, "get_kline", return_value=self._kline()),
            patch.object(tc, "get_moneyflow", return_value=[] if asset_type == "etf" else [
                _mf_record(100, date="2026-07-28"), _mf_record(200, date="2026-07-29"),
                _mf_record(150, date="2026-07-30"), _mf_record(80, date="2026-07-31"),
                _mf_record(120, blg=300, slg=100, belg=200, selg=50, bsm=10, ssm=60, date="2026-08-01"),
            ]),
            patch.object(tc, "get_index_daily", return_value=[
                {"date": f"2026-07-{i+10:02d}", "close": 3000 + i} for i in range(10)
            ]),
            patch.object(tc, "_get_stock_daily_frame", return_value=_daily_frame()),
            patch.object(tc, "_get_stock_list", return_value=_stock_list()),
            patch.object(tc.market_sources, "get_eastmoney_sector_fund_snapshot", return_value={
                "status": "ready", "items": snapshot_items or [],
            }),
        ]

    def test_latest_day_matches_rich_sector(self):
        items = [{"sector": "半导体", "board_name": "半导体Ⅱ", "board_kind": "industry",
                  "pct_chg": 2.5, "up_ratio": 70, "amount_yi": 500, "turnover_pct": 3.0,
                  "today_net_yi": 12.0, "five_day_net_yi": 40.0, "ten_day_net_yi": 80.0,
                  "state": "sustained_inflow", "state_label": "持续流入",
                  "lifecycle": "mainline", "lifecycle_label": "主线", "score": 75,
                  "conclusion": "资金价格共振"}]
        for p in self._patchers(latest=True, snapshot_items=items):
            p.start()
        try:
            result = ss.get_stock_strength("600519", "2026-08-01")
        finally:
            patch.stopall()
        self.assertTrue(result["as_of_latest"])
        self.assertIsNotNone(result["sector"])
        self.assertTrue(result["sector"]["matched"])
        self.assertEqual(result["sector"]["today_net_yi"], 12.0)
        self.assertEqual(result["sector"]["lifecycle"], "mainline")
        self.assertIsNotNone(result["sector"]["rank_percentile"])
        self.assertFalse(any("历史" in n for n in result["notes"]))  # 最新日命中，无历史降级说明

    def test_historical_day_degrades_sector_to_price_only(self):
        for p in self._patchers(latest=False, snapshot_items=[]):
            p.start()
        try:
            result = ss.get_stock_strength("600519", "2026-01-01")
        finally:
            patch.stopall()
        self.assertFalse(result["as_of_latest"])
        self.assertIsNotNone(result["sector"])          # 价格强度仍在
        self.assertFalse(result["sector"]["matched"])   # 但无富信息
        self.assertIsNone(result["sector"]["today_net_yi"])
        self.assertTrue(any("历史" in n or "仅最新" in n for n in result["notes"]))

    def test_etf_moneyflow_insufficient(self):
        for p in self._patchers(asset_type="etf", latest=True, snapshot_items=[]):
            p.start()
        try:
            result = ss.get_stock_strength("159999", "2026-08-01")
        finally:
            patch.stopall()
        self.assertEqual(result["moneyflow"]["state"], "insufficient")
        self.assertEqual(result["asset_type"], "etf")


if __name__ == "__main__":
    unittest.main()
