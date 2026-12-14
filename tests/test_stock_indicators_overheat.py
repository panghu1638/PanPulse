"""2026-12-09 主图波段风控升级单测：过热防追高轨、真阳/分歧倍量分类与 vol_ma5==0 防 inf。"""
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import stock_indicators  # noqa: E402


def _make_records(n=40, *, base=10.0, last_close=None, last_open=None, last_high=None, last_low=None, vols=None):
    rows = []
    for i in range(n):
        c = base
        o = base
        h = base + 0.1
        l = base - 0.1
        v = 1000.0 if vols is None else float(vols[i])
        if i == n - 1:
            if last_close is not None:
                c = last_close
            if last_open is not None:
                o = last_open
            if last_high is not None:
                h = last_high
            if last_low is not None:
                l = last_low
        rows.append({
            "date": f"2026-{(i // 28) + 1:02d}-{(i % 28) + 1:02d}",
            "open": o,
            "high": h,
            "low": l,
            "close": c,
            "vol": v,
        })
    return rows


class StockIndicatorsOverheatTests(unittest.TestCase):
    def test_overheat_threshold_by_board_tier(self):
        self.assertEqual(stock_indicators._overheat_threshold_pct("600519"), 12.0)
        self.assertEqual(stock_indicators._overheat_threshold_pct("000001"), 12.0)
        self.assertEqual(stock_indicators._overheat_threshold_pct("300570"), 18.0)
        self.assertEqual(stock_indicators._overheat_threshold_pct("688981"), 18.0)
        self.assertEqual(stock_indicators._overheat_threshold_pct("920001"), 22.0)
        self.assertEqual(stock_indicators._overheat_threshold_pct("830799"), 22.0)

    def test_overheat_rail_and_vol_kind_classification(self):
        # 1) 主板横盘 10 元后末日暴涨至 11.5（+15% > 12% 过热轨）且 3 倍放量真阳
        vols = [1000.0] * 39 + [3000.0]
        recs = _make_records(40, base=10.0, last_open=10.2, last_high=11.6, last_low=10.1, last_close=11.5, vols=vols)
        with mock.patch.object(stock_indicators.tc, "get_kline", return_value=recs):
            res = stock_indicators.get_stock_indicators("600519", days=40)
        self.assertEqual(res["overheat_threshold_pct"], 12.0)
        self.assertTrue(res["latest_is_overheat"])
        self.assertGreater(res["latest_dev_pct"], 12.0)
        last = res["items"][-1]
        self.assertEqual(last["vol_kind"], "yang_surge")
        self.assertGreater(last["overheat"], last["x3"])
        self.assertEqual(res["limit_up_20d"], 1)

        # 2) 长上影假阳倍量 → diverge_surge（警惕高位派发）
        recs_div = _make_records(40, base=10.0, last_open=10.0, last_high=11.0, last_low=10.0, last_close=10.2, vols=vols)
        with mock.patch.object(stock_indicators.tc, "get_kline", return_value=recs_div):
            res_div = stock_indicators.get_stock_indicators("600519", days=40)
        self.assertEqual(res_div["items"][-1]["vol_kind"], "diverge_surge")

    def test_zero_vol_ma5_never_produces_inf_and_is_json_safe(self):
        # 连续 6 日零量后复牌放量：vol_ma5==0 不得生成 inf，必须安全 JSON 序列化
        vols = [0.0] * 39 + [5000.0]
        recs = _make_records(40, base=10.0, vols=vols)
        with mock.patch.object(stock_indicators.tc, "get_kline", return_value=recs):
            res = stock_indicators.get_stock_indicators("000001", days=40)
        last = res["items"][-1]
        self.assertIsNone(last["vol_multiple"])
        self.assertEqual(last["vol_kind"], "normal")
        # 严格 JSON 序列化（allow_nan=False）：存在 inf/nan 会立即抛 ValueError
        dumped = json.dumps(res, allow_nan=False)
        self.assertIn('"vol_multiple": null', dumped)


if __name__ == "__main__":
    unittest.main()
