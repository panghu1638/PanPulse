# -*- coding: utf-8 -*-
"""bulk_daily_panel 前复权口径测试（2026-09-01 #11/#13 审查修复）。

除权跳变会让裸价面板的跨日比率失真（假跌幅越门槛、假破 MA），而评估机
结算走 qfq——扫描口径必须对齐。核心断言：
- 除权股按个股自身最新因子归一后跨日比率还原真实收益；
- 因子不全/缺失时中止扫描，等待数据补齐；
- vol/amount 不受复权影响。
"""
import sys
import unittest
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import screener_base  # noqa: E402


def _daily_row(code, d, close):
    return {"ts_code": code, "trade_date": d, "open": close, "high": close,
            "low": close, "close": close, "vol": 100, "amount": close * 100}


class _FakePro:
    def __init__(self, daily_by_date, adj_by_date):
        self._daily = daily_by_date
        self._adj = adj_by_date

    def daily(self, trade_date=None, fields=None, **_kw):
        return self._daily[str(trade_date)]

    def adj_factor(self, trade_date=None, fields=None, **_kw):
        return self._adj[str(trade_date)]


class ApplyAdjFactorTest(unittest.TestCase):
    def _run(self, daily_by_date, adj_by_date, dates):
        screener_base.tc.pro = _FakePro(daily_by_date, adj_by_date)
        panel = screener_base.bulk_daily_panel(dates, iso_dates=False, adjust=True)
        return {code: grp.sort_values("date") for code, grp in panel.groupby("ts_code")}

    def setUp(self):
        self.addCleanup(setattr, screener_base, "MIN_MARKET_ROWS", screener_base.MIN_MARKET_ROWS)
        screener_base.MIN_MARKET_ROWS = 1
        self._orig_pro = screener_base.tc.pro
        self.addCleanup(setattr, screener_base.tc, "pro", self._orig_pro)

    def test_ex_dividend_stock_normalized_to_true_return(self):
        # 000001 除权（10送10）：裸价 10→10→5 假跌 50%；因子 1→1→2，
        # 归一后三日恒为 5——假跌消失
        dates = ["20260828", "20260831", "20260901"]
        daily = {d: pd.DataFrame([_daily_row("000001.SZ", d, c) for c in [10.0, 10.0, 5.0][i:i + 1]])
                 for i, d in enumerate(dates)}
        adj = {d: pd.DataFrame({"ts_code": ["000001.SZ"], "adj_factor": [f]})
               for d, f in zip(dates, [1.0, 1.0, 2.0])}
        groups = self._run(daily, adj, dates)
        closes = groups["000001.SZ"]["close"].tolist()
        self.assertAlmostEqual(closes[0], 5.0)
        self.assertAlmostEqual(closes[1], 5.0)
        self.assertAlmostEqual(closes[2], 5.0)

    def test_incomplete_factor_retries(self):
        # 中间日因子缺失不能降级成裸价信号。
        dates = ["20260828", "20260831", "20260901"]
        closes = [10.0, 9.0, 8.0]
        daily = {d: pd.DataFrame([_daily_row("600000.SH", d, closes[i])])
                 for i, d in enumerate(dates)}
        adj = {
            "20260828": pd.DataFrame({"ts_code": ["600000.SH"], "adj_factor": [1.0]}),
            "20260831": pd.DataFrame({"ts_code": [], "adj_factor": []}),
            "20260901": pd.DataFrame({"ts_code": ["600000.SH"], "adj_factor": [1.5]}),
        }
        with self.assertRaises(screener_base.ScanDataUnavailable):
            self._run(daily, adj, dates)

    def test_stock_absent_from_factors_retries(self):
        dates = ["20260828", "20260901"]
        daily = {d: pd.DataFrame([_daily_row("300364.SZ", d, 20.0)]) for d in dates}
        adj = {d: pd.DataFrame({"ts_code": ["000001.SZ"], "adj_factor": [1.0]}) for d in dates}
        with self.assertRaises(screener_base.ScanDataUnavailable):
            self._run(daily, adj, dates)

    def test_vol_and_amount_untouched(self):
        dates = ["20260828", "20260901"]
        daily = {d: pd.DataFrame([_daily_row("000001.SZ", d, 10.0)]) for d in dates}
        adj = {
            "20260828": pd.DataFrame({"ts_code": ["000001.SZ"], "adj_factor": [1.0]}),
            "20260901": pd.DataFrame({"ts_code": ["000001.SZ"], "adj_factor": [2.0]}),
        }
        groups = self._run(daily, adj, dates)
        grp = groups["000001.SZ"]
        self.assertEqual(grp["vol"].tolist(), [100, 100])
        self.assertEqual(grp["amount"].tolist(), [1000.0, 1000.0])
        # 价格归一到最新因子：10×1/2=5、10×2/2=10
        self.assertEqual(grp["close"].tolist(), [5.0, 10.0])

    def test_adjust_off_keeps_raw_prices(self):
        dates = ["20260901"]
        daily = {d: pd.DataFrame([_daily_row("000001.SZ", d, 10.0)]) for d in dates}
        adj = {d: pd.DataFrame({"ts_code": [], "adj_factor": []}) for d in dates}
        fake = _FakePro(daily, adj)
        screener_base.tc.pro = fake
        panel = screener_base.bulk_daily_panel(dates, iso_dates=False, adjust=False)
        self.assertEqual(panel["close"].tolist(), [10.0])
        self.assertEqual(panel["date"].tolist(), ["20260901"])


if __name__ == "__main__":
    unittest.main()
