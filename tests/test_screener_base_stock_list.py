"""10-21 事故回归锁：stock_basic 陈旧缓存 → bulk_mv_and_names 强刷一次再核对。

昨晚 #22/#23 全晚 146 次重试全败于「市值对应的股票名称缺失」——daily_basic
（当日 mv）含新股而 _stock_list 缓存（24h）无它，重试永远命中同一旧缓存。
修复后：subset 失败 → 置 None 强刷重拉 → 仍缺才 fail-closed。
"""
from __future__ import annotations

import unittest
from unittest import mock

import pandas as pd

import screener_base
from screener_base import ScanDataUnavailable, bulk_mv_and_names


class StaleStockListRefreshTest(unittest.TestCase):
    def _daily(self, codes):
        return pd.DataFrame({"ts_code": codes,
                             "circ_mv": [100.0] * len(codes)})

    def _basic(self, codes):
        return pd.DataFrame({
            "ts_code": codes, "name": ["名"] * len(codes),
            "industry": ["行"] * len(codes), "list_date": ["20200101"] * len(codes),
        })

    def test_stale_cache_triggers_refresh_and_recovers(self):
        """旧缓存缺新股 → 强刷后名单齐 → 不抛，名称回填成功。"""
        calls = {"n": 0}

        def fake_list():
            calls["n"] += 1
            return self._basic(["000001.SZ"]) if calls["n"] == 1 \
                else self._basic(["000001.SZ", "301999.SZ"])

        with mock.patch.object(screener_base, "tc") as mtc, \
                mock.patch.object(screener_base, "require_market_frame"):
            mtc.pro.daily_basic.return_value = self._daily(
                ["000001.SZ", "301999.SZ"])
            mtc._get_stock_list.side_effect = fake_list
            mtc._stock_list = mock.Mock()  # 被置 None 的占位
            out = bulk_mv_and_names("20261021",
                                    expected_codes=["000001.SZ", "301999.SZ"])
        self.assertEqual(calls["n"], 2)          # 强刷生效
        self.assertEqual(out["301999.SZ"]["name"], "名")

    def test_refresh_still_missing_fails_closed(self):
        """强刷后仍缺 → 照旧 fail-closed 抛 ScanDataUnavailable。"""

        def fake_list():
            return self._basic(["000001.SZ"])

        with mock.patch.object(screener_base, "tc") as mtc, \
                mock.patch.object(screener_base, "require_market_frame"):
            mtc.pro.daily_basic.return_value = self._daily(
                ["000001.SZ", "301999.SZ"])
            mtc._get_stock_list.side_effect = fake_list
            with self.assertRaises(ScanDataUnavailable):
                bulk_mv_and_names("20261021",
                                  expected_codes=["000001.SZ", "301999.SZ"])


if __name__ == "__main__":
    unittest.main()
