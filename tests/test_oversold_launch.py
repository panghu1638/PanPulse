import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))

import pandas as pd

from oversold_launch_screener import (
    launch_signal,
    scan_oversold_launch,
)
from screener_base import ScanDataUnavailable


class LaunchSignalTest(unittest.TestCase):
    """地量启动日判定纯函数：全过案例 + 各腿独立拒绝（与 Phase 0 参数逐条同参）。"""

    def _base(self):
        return dict(
            drop_pct=-30.0, prev5_avg_amt=8.0, prev20_avg_amt=20.0,
            today_amt=12.0, pct_today=5.0, limit_today=10.0,
            close_pos=0.8, fund_pos_days=2,
        )

    def test_full_pass(self):
        out = launch_signal(**self._base())
        self.assertTrue(out["ok"])
        self.assertIn("超跌-30%", out["reason"])
        self.assertIn("主力2/3日", out["reason"])

    def test_reject_limit_up(self):
        kw = self._base(); kw["pct_today"] = 9.9
        self.assertFalse(launch_signal(**kw)["ok"])

    def test_reject_out_of_band(self):
        for p in (2.9, 7.1):
            kw = self._base(); kw["pct_today"] = p
            self.assertFalse(launch_signal(**kw)["ok"], f"{p} 不该过")

    def test_reject_low_close_pos(self):
        kw = self._base(); kw["close_pos"] = 0.45
        self.assertFalse(launch_signal(**kw)["ok"])

    def test_reject_shallow_drop(self):
        kw = self._base(); kw["drop_pct"] = -24.9
        self.assertFalse(launch_signal(**kw)["ok"])

    def test_reject_no_shrink(self):
        kw = self._base(); kw["prev5_avg_amt"] = 14.0  # 14 > 20*0.65=13
        self.assertFalse(launch_signal(**kw)["ok"])

    def test_reject_no_volume_expansion(self):
        kw = self._base(); kw["today_amt"] = 9.0  # < 8*1.2=9.6
        self.assertFalse(launch_signal(**kw)["ok"])

    def test_reject_no_fund_stay(self):
        kw = self._base(); kw["fund_pos_days"] = 1
        self.assertFalse(launch_signal(**kw)["ok"])


TD = "20260923"
WINDOW = ["20260828", "20260829"] + [f"2026090{i}" for i in range(1, 10)] + [
    "20260910", "20260911", "20260914", "20260915", "20260916", "20260917", "20260918", "20260921", "20260922",
]  # 20 个历史交易日（末5日=9/16..9/22 地量段）

# 角色票设计（历史 20 日窗，末 5 日为地量段）：
# 600001 全过：历史高 40（首日）→ 今收 28 = -30%；末5日额8×5，前20日额 前段20+末段8→均14.2
# 600002 超跌不足：历史高 30 → 今收 28 = -6.7%
# 600003 地量不足：末5日额=前段额
# 600004 主力仅1日：fund 3 日只有 1 天净流入
ROLES = {
    "600001": {"h": [40.0] + [32.0] * 19, "a_pre": 20.0, "a_post": 8.0, "fund": [+5.0, +5.0, -1.0]},
    "600002": {"h": [30.0] + [29.5] * 19, "a_pre": 20.0, "a_post": 8.0, "fund": [+5.0, +5.0, +5.0]},
    "600003": {"h": [40.0] + [32.0] * 19, "a_pre": 8.0, "a_post": 8.0, "fund": [+5.0, +5.0, +5.0]},
    "600004": {"h": [40.0] + [32.0] * 19, "a_pre": 20.0, "a_post": 8.0, "fund": [-1.0, +5.0, -1.0]},
}


def _hist_day(day: str) -> pd.DataFrame:
    i = WINDOW.index(day)
    rows = []
    for sym, r in ROLES.items():
        amt = r["a_post"] if i >= 15 else r["a_pre"]  # 末 5 日走地量段
        rows.append((f"{sym}.SH", r["h"][i], amt * 1e5))
    # 填充票过 _day_map 的 1000 行完整性闸（生产=全市场；填充票今日不在启动带不会出票）
    rows += [(f"{600100 + j}.SH", 12.0, 1500.0) for j in range(1100)]
    return pd.DataFrame(rows, columns=["ts_code", "high", "amount"])


def _today_df() -> pd.DataFrame:
    rows = [
        # sym, td, open, high, low, close, pct, amount(千元)：60000x 全部 +5% 收位 0.8
        ("600001.SH", TD, 27.0, 29.5, 27.0, 29.0, 5.0, 12.0 * 1e5),
        ("600002.SH", TD, 27.0, 29.5, 27.0, 29.0, 5.0, 12.0 * 1e5),
        ("600003.SH", TD, 27.0, 29.5, 27.0, 29.0, 5.0, 12.0 * 1e5),
        ("600004.SH", TD, 27.0, 29.5, 27.0, 29.0, 5.0, 12.0 * 1e5),
    ]
    rows += [(f"{600100 + i}.SH", TD, 10.0, 10.5, 10.0, 10.2, 0.5, 1000.0) for i in range(4100)]
    return pd.DataFrame(rows, columns=["ts_code", "trade_date", "open", "high", "low", "close", "pct_chg", "amount"])


def _mf(day: str) -> pd.DataFrame:
    i = [TD, WINDOW[-1], WINDOW[-2]].index(day)  # fund 序列末位=当日
    rows = []
    for sym, r in ROLES.items():
        v = r["fund"][2 - i] * 1e4  # 万元
        rows.append((f"{sym}.SH", v, 0.0, v, 0.0))
    rows += [(f"{600100 + i2}.SH", 0.0, 0.0, 0.0, 0.0) for i2 in range(1200)]
    return pd.DataFrame(rows, columns=["ts_code", "buy_elg_amount", "sell_elg_amount", "buy_lg_amount", "sell_lg_amount"])


def _basic() -> pd.DataFrame:
    rows = [(f"{s}.SH", 500000.0) for s in ROLES]  # 50 亿
    rows += [(f"{600100 + i}.SH", 500000.0) for i in range(1200)]
    return pd.DataFrame(rows, columns=["ts_code", "circ_mv"])


def _install():
    import tushare_client as tc

    def fake_daily(**kw):
        d = kw.get("trade_date")
        if "open" in (kw.get("fields") or ""):
            return _today_df()
        return _hist_day(d)

    stocks = pd.DataFrame({
        "ts_code": [f"{s}.SH" for s in list(ROLES) + [str(600100 + i) for i in range(3)]],
        "name": ["甲", "乙", "丙", "丁", "戊", "己", "庚"],
    })
    return (
        mock.patch.object(tc.pro, "daily", side_effect=fake_daily),
        mock.patch.object(tc.pro, "moneyflow", side_effect=lambda **kw: _mf(kw.get("trade_date"))),
        mock.patch.object(tc.pro, "daily_basic", side_effect=lambda **kw: _basic()),
        mock.patch.object(tc, "_recent_trade_dates", return_value=WINDOW + [TD]),
        mock.patch.object(tc, "_get_stock_list", return_value=stocks),
    )


class ScanOversoldLaunchTest(unittest.TestCase):
    """集成：全过票出票、各腿拒票；数据缺失抛错走链重试。"""

    def test_scan_picks_only_full_pass(self):
        p = _install()
        with p[0], p[1], p[2], p[3], p[4]:
            out = scan_oversold_launch("2026-09-23")
        syms = [r["code"] for r in out["results"]]
        self.assertEqual(syms, ["600001"])  # 002浅跌/003无地量/004无留守 全拒
        pick = out["results"][0]
        self.assertEqual(pick["fund_pos"], 2)
        self.assertAlmostEqual(pick["drop_pct"], -27.5, places=1)  # 今收29/历史高40
        self.assertEqual(out["funnel"]["funded"], 1)

    def test_missing_history_raises(self):
        import tushare_client as tc

        p = _install()
        with p[1], p[2], p[3], p[4]:
            def broken(**kw):
                if "open" in (kw.get("fields") or ""):
                    return _today_df()
                return pd.DataFrame(columns=["ts_code", "high", "amount"])  # 历史窗缺数
            with mock.patch.object(tc.pro, "daily", side_effect=broken):
                with self.assertRaises(ScanDataUnavailable):
                    scan_oversold_launch("2026-09-23")

    def test_missing_moneyflow_raises(self):
        import tushare_client as tc

        p = _install()
        with p[0], p[2], p[3], p[4]:
            with mock.patch.object(tc.pro, "moneyflow", side_effect=lambda **kw: pd.DataFrame()):
                with self.assertRaises(ScanDataUnavailable):
                    scan_oversold_launch("2026-09-23")


if __name__ == "__main__":
    unittest.main()
