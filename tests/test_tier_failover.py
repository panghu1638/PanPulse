"""全天资金分层曲线三族独立容灾轨测试（2026-12-18）。

覆盖：
- emhttp 独立熔断桶（em_bkzj / sina_moneyflow）与新浪 Referer 剥离东财头、get_json_list；
- 新浪 MoneyFlow 逐股汇总过滤（去重、仅沪深 A 股 sh60/sh68/sz00/sz30、amount>0、门槛 fail-closed）；
- 新浪分页抓取出错/截断/超预算均 fail-closed（绝不汇总半套市场）；
- 独立容灾轨不污染 tier_totals / tier_source / _snapshot_tier_missing，且 _resolve_intraday_market_breadth 读新浪广度兜底。
"""
from __future__ import annotations

import http.client
import io
import json
import sys
import unittest
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

import emhttp
import market_sources as ms


class _FakeResp:
    def __init__(self, payload_obj):
        self._raw = json.dumps(payload_obj).encode("utf-8")

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class EmhttpFailoverBucketsTest(unittest.TestCase):
    def setUp(self):
        emhttp.reset_circuit()

    def tearDown(self):
        emhttp.reset_circuit()

    def test_em_bkzj_and_sina_buckets_isolated_from_push2(self):
        bkzj_url = "https://data.eastmoney.com/dataapi/bkzj/getbkzj?key=f66&code=m:90+s:4"
        sina_url = ms._SINA_MONEYFLOW_URL
        self.assertEqual(emhttp.circuit_bucket(bkzj_url), "em_bkzj")
        self.assertEqual(emhttp.circuit_bucket(sina_url), "sina_moneyflow")
        self.assertNotEqual(emhttp.circuit_bucket(bkzj_url), "push2")

        seen_headers = {}

        class _Opener:
            def open(self, req, timeout):
                if "push2.eastmoney.com" in req.full_url:
                    raise http.client.RemoteDisconnected("push2 down")
                if "sina.com.cn" in req.full_url:
                    seen_headers.update(dict(req.header_items()))
                    return _FakeResp([{"symbol": "sh600519"}])
                return _FakeResp({"rc": 0, "data": {"diff": []}})

        with mock.patch.object(emhttp, "build_opener", return_value=_Opener()):
            for _ in range(emhttp.CIRCUIT_FAIL_THRESHOLD):
                with self.assertRaises(http.client.RemoteDisconnected):
                    emhttp.get_json("https://push2.eastmoney.com/api/qt/ulist.np/get", timeout=1.0)
            self.assertTrue(emhttp.circuit_state("push2")["open"])
            self.assertEqual(emhttp.get_json(bkzj_url, timeout=1.0)["rc"], 0)
            rows = emhttp.get_json_list(sina_url, params={"page": 1, "num": 1}, timeout=1.0)
            self.assertEqual(rows, [{"symbol": "sh600519"}])
        self.assertEqual(seen_headers.get("Referer"), emhttp.SINA_REFERER)
        self.assertNotIn("eastmoney", (seen_headers.get("Referer") or "").lower())

    def test_sina_429_trips_immediately_and_rejects_non_list(self):
        class _BadTypeOpener:
            def open(self, req, timeout):
                return _FakeResp({"__ERROR": 3})

        with mock.patch.object(emhttp, "build_opener", return_value=_BadTypeOpener()):
            with self.assertRaises(ValueError):
                emhttp.get_json_list(ms._SINA_MONEYFLOW_URL, timeout=1.0)
        # 业务/非 list 响应不误触发熔断
        self.assertFalse(emhttp.circuit_state("sina_moneyflow")["open"])

        class _Waf429Opener:
            def open(self, req, timeout):
                raise HTTPError(req.full_url, 429, "Too Many Requests", {}, io.BytesIO(b""))

        with mock.patch.object(emhttp, "build_opener", return_value=_Waf429Opener()):
            with self.assertRaises(HTTPError):
                emhttp.get_json_list(ms._SINA_MONEYFLOW_URL, timeout=1.0)
            self.assertTrue(emhttp.circuit_state("sina_moneyflow")["open"])
            with self.assertRaises(emhttp.SinaCircuitOpen):
                emhttp.get_json_list(ms._SINA_MONEYFLOW_URL, timeout=1.0)


class SinaAndFallbackTierTest(unittest.TestCase):
    def test_summarize_sina_filters_dedups_and_computes_breadth(self):
        rows = [
            # 有效沪深 A 股（3 只）
            {"symbol": "sh600000", "amount": "100000000", "r0_net": "30000000", "netamount": "50000000", "r3_net": "-5000000", "changeratio": "0.02"},
            {"symbol": "sh600000", "amount": "999999999", "r0_net": "999999999", "netamount": "999999999"},  # 重复剔除
            {"symbol": "sz300001", "amount": "200000000", "r0_net": "-10000000", "netamount": "-40000000", "r3_net": "2000000", "changeratio": "-0.01"},
            {"symbol": "sh688001", "amount": "50000000", "r0_net": "0", "netamount": "0", "changeratio": "0"},
            # 应被剔除：北交所 / ETF / B股 / 0成交 / NaN
            {"symbol": "bj920001", "amount": "500000000", "r0_net": "500000000", "netamount": "500000000"},
            {"symbol": "sh510300", "amount": "500000000", "r0_net": "500000000", "netamount": "500000000"},
            {"symbol": "sh900901", "amount": "500000000", "r0_net": "500000000", "netamount": "500000000"},
            {"symbol": "sz200002", "amount": "500000000", "r0_net": "500000000", "netamount": "500000000"},
            {"symbol": "sz000001", "amount": "0", "r0_net": "100000000", "netamount": "100000000"},
            {"symbol": "sz000002", "amount": "100", "r0_net": "nan", "netamount": "100"},
        ]
        with mock.patch.object(ms, "_SINA_TIER_MIN_ROWS", 3):
            block = ms._summarize_sina_tier_rows(rows, "2026-12-18T11:00:00+08:00")
        self.assertIsNotNone(block)
        self.assertEqual(block["method"], "sina_moneyflow_v1")
        self.assertEqual(block["rows"], 3)
        # main = (0.3 - 0.1 + 0) = 0.20亿; net = (0.5 - 0.4 + 0) = 0.10亿; retail = -0.10亿
        self.assertEqual(block["main_net_yi"], 0.2)
        self.assertEqual(block["total_net_yi"], 0.1)
        self.assertEqual(block["retail_net_yi"], -0.1)
        self.assertEqual(block["raw_small_net_yi"], -0.03)
        self.assertEqual(block["force_gap_yi"], 0.3)
        self.assertEqual(block["market_breadth"]["source"], "sina_full_market")
        self.assertEqual(block["market_breadth"]["up_count"], 1)
        self.assertEqual(block["market_breadth"]["down_count"], 1)
        self.assertEqual(block["market_breadth"]["flat_count"], 1)
        # 门槛不足 fail-closed
        with mock.patch.object(ms, "_SINA_TIER_MIN_ROWS", 4):
            self.assertIsNone(ms._summarize_sina_tier_rows(rows, "2026-12-18T11:00:00+08:00"))

    def test_sina_pagination_fail_closed_on_error_or_truncation(self):
        row = {"symbol": "sh600000", "amount": "100000000", "r0_net": "10000000", "netamount": "10000000", "changeratio": "0.01"}
        with mock.patch.object(ms, "_SINA_PAGE_SIZE", 2), \
             mock.patch.object(ms, "_SINA_MAX_PAGES", 3), \
             mock.patch.object(ms, "_SINA_TIER_MIN_ROWS", 1):
            # 第 2 页抛错 → 整批放弃（不返回第 1 页半套数据）
            with mock.patch.object(emhttp, "get_json_list", side_effect=[[row, {**row, "symbol": "sh600001"}], RuntimeError("boom")]):
                self.assertIsNone(ms._sina_market_tier_totals(deadline=ms.time.monotonic() + 5))
            # 连续满页超过最大页数 → 疑似截断 fail-closed
            with mock.patch.object(emhttp, "get_json_list", return_value=[row, {**row, "symbol": "sh600001"}]):
                self.assertIsNone(ms._sina_market_tier_totals(deadline=ms.time.monotonic() + 5))
            # 已超预算 → 直接返回 None
            with mock.patch.object(emhttp, "get_json_list") as m:
                self.assertIsNone(ms._sina_market_tier_totals(deadline=ms.time.monotonic() - 1))
                m.assert_not_called()

    def test_fallback_track_isolated_from_primary_tier_and_breadth_rescued(self):
        snap_bkzj = {
            "trade_date": "2026-12-18",
            "items": [],
            "stock_level": None,
            "stock_level_fallback": {
                "method": "industry_partition_v1",
                "super_large_net_yi": -20.0,
                "large_net_yi": -80.0,
                "mid_net_yi": -10.0,
                "small_net_yi": 110.0,
            },
            "stock_level_fallback_sina": {
                "method": "sina_moneyflow_v1",
                "main_net_yi": 75.0,
                "retail_net_yi": -190.0,
                "market_breadth": {"source": "sina_full_market", "up_count": 2800, "down_count": 2100, "flat_count": 200, "total_count": 5100, "up_ratio_pct": 54.9, "median_pct_chg": 0.12},
            },
        }
        # 主轨与 _snapshot_tier_missing 仍严格保持 THS 单源（不污染硬闸）
        self.assertTrue(ms._snapshot_tier_missing(snap_bkzj))
        summary = ms._summarize_snapshot(snap_bkzj)
        self.assertIsNone(summary["tier_totals"])
        self.assertIsNone(summary["tier_source"])
        # 容灾轨优先选 L2 bkzj
        self.assertEqual(summary["fallback_tier_source"], "industry_partition_v1")
        self.assertEqual(summary["fallback_tier_totals"]["main_net_yi"], -100.0)
        self.assertEqual(summary["fallback_tier_totals"]["retail_net_yi"], 100.0)
        self.assertEqual(summary["fallback_tier_totals"]["force_gap_yi"], -200.0)

        # bkzj 缺字段时自动回落 L3 新浪
        snap_sina = {
            **snap_bkzj,
            "stock_level_fallback": {"method": "industry_partition_v1", "super_large_net_yi": -20.0},
        }
        summary_s = ms._summarize_snapshot(snap_sina)
        self.assertIsNone(summary_s["tier_source"])
        self.assertEqual(summary_s["fallback_tier_source"], "sina_moneyflow_v1")
        self.assertEqual(summary_s["fallback_tier_totals"]["main_net_yi"], 75.0)
        self.assertEqual(summary_s["fallback_tier_totals"]["retail_net_yi"], -190.0)

        # 广度读端回落新浪全市场广度
        breadth = ms._resolve_intraday_market_breadth({"payload": snap_sina}, "2026-12-18")
        self.assertIsNotNone(breadth)
        self.assertEqual(breadth["source"], "sina_full_market")

        # THS 正常时不输出容灾轨
        snap_ths = {
            **snap_bkzj,
            "stock_level": {"method": "stock_level_union_v4", "market": {
                "tier_method": "ths_market_v1", "total_boards": 1, "covered_boards": 1,
                "super_large_net_yi": 10.0, "large_net_yi": 20.0, "mid_net_yi": -5.0, "small_net_yi": -15.0,
            }},
        }
        summary_t = ms._summarize_snapshot(snap_ths)
        self.assertEqual(summary_t["tier_source"], "ths_market_v1")
        self.assertIsNone(summary_t["fallback_tier_source"])
        self.assertIsNone(summary_t["fallback_tier_totals"])

    def test_snapshot_quality_prefers_recovered_tier_over_extra_board(self):
        # 2026-12-18 线上复现：同为 ready 时，少 1 个动态板块但带 bkzj/THS/新浪的补采快照必须覆盖旧空档
        empty_40 = {"status": "ready", "coverage": 85.7, "items": [{"eligible_for_spotlight": True}] * 40}
        sina_39 = {
            "status": "ready", "coverage": 85.7, "items": [{"eligible_for_spotlight": True}] * 39,
            "stock_level_fallback_sina": {"method": "sina_moneyflow_v1", "main_net_yi": 1.0, "retail_net_yi": -1.0},
        }
        bkzj_39 = {
            "status": "ready", "coverage": 85.7, "items": [{"eligible_for_spotlight": True}] * 39,
            "stock_level_fallback": {"method": "industry_partition_v1", "super_large_net_yi": 1.0, "large_net_yi": 2.0, "mid_net_yi": -1.0, "small_net_yi": -2.0},
        }
        ths_38 = {
            "status": "ready", "coverage": 85.7, "items": [{"eligible_for_spotlight": True}] * 38,
            "stock_level": {"market": {"tier_method": "ths_market_v1", "super_large_net_yi": 1.0, "large_net_yi": 2.0, "mid_net_yi": -1.0, "small_net_yi": -2.0}},
        }
        self.assertLess(ms._snapshot_quality(empty_40), ms._snapshot_quality(sina_39))
        self.assertLess(ms._snapshot_quality(sina_39), ms._snapshot_quality(bkzj_39))
        self.assertLess(ms._snapshot_quality(bkzj_39), ms._snapshot_quality(ths_38))


if __name__ == "__main__":
    unittest.main()
