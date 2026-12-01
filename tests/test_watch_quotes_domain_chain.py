"""盯单快照行情域链与资金缺源披露（2026-10-22「主力今/占盘不见了」复盘）。

背景：当日东财族级封锁，_batch_quotes 双主域全挂 → 腾讯兜底（f62/f184/f22
东财专有字段缺省）→ 主力今/占盘/涨速整列 --。两个修复的回归锁：
1. ulist 域链扩成五域（双主域 + 1/12/15 编号域，f62 齐全）单轮逐域；
2. 腾讯兜底时 source_gaps 披露 fund_flow（页面状态条显示「主力资金」缺源，
   不再静默 --）。
"""
import unittest
from unittest import mock

from watchlist_monitor import _ULIST_HOSTS, _batch_quotes, _quotes_fund_gap


class UlistDomainChainTest(unittest.TestCase):
    def test_chain_covers_numbered_domains(self):
        hosts = list(_ULIST_HOSTS)
        self.assertEqual(len(hosts), 5)
        for numbered in ("1.push2.eastmoney.com", "12.push2.eastmoney.com", "15.push2.eastmoney.com"):
            self.assertTrue(any(numbered in host for host in hosts), numbered)

    def test_batch_quotes_single_pass_over_five_domains(self):
        """单轮逐域：一次 get_json_first_ok 收到 5 个 URL（域间即重试，不再双轮）"""
        captured: dict = {}

        def fake_first_ok(urls, *, params=None, timeout=12.0, **_):
            captured["urls"] = list(urls)
            return {"data": {"diff": [{"f12": "002980", "f2": 98.82, "f62": 123456789.0}]}}

        with mock.patch.object(__import__("emhttp"), "get_json_first_ok", side_effect=fake_first_ok):
            quotes = _batch_quotes(["002980"])
        self.assertEqual(len(captured["urls"]), 5)
        self.assertTrue(any("1.push2.eastmoney.com" in url for url in captured["urls"]))
        self.assertEqual(quotes["002980"]["f62"], 123456789.0)

    def test_chain_all_down_falls_back_to_tencent(self):
        """五域全挂 → 腾讯整批兜底（quote_source=tencent），不再抛错"""

        def fake_tencent(codes):
            return {code: {"f12": code, "f2": 10.0, "quote_source": "tencent"} for code in codes}

        with mock.patch.object(
            __import__("emhttp"), "get_json_first_ok", side_effect=RuntimeError("remote closed")
        ), mock.patch.object(
            __import__("watchlist_monitor"), "_batch_quotes_tencent", side_effect=fake_tencent
        ):
            quotes = _batch_quotes(["002980", "600519"])
        self.assertEqual(quotes["600519"]["quote_source"], "tencent")

    def test_tencent_down_still_raises(self):
        with mock.patch.object(
            __import__("emhttp"), "get_json_first_ok", side_effect=RuntimeError("remote closed")
        ), mock.patch.object(
            __import__("watchlist_monitor"), "_batch_quotes_tencent", return_value={}
        ):
            with self.assertRaises(RuntimeError):
                _batch_quotes(["002980"])


class FundFlowGapTest(unittest.TestCase):
    def test_any_tencent_row_flags_gap(self):
        quotes = {
            "002980": {"f2": 1.0, "quote_source": "tencent"},
            "600519": {"f2": 1.0},
        }
        self.assertTrue(_quotes_fund_gap(quotes, ["002980", "600519"]))

    def test_pure_eastmoney_rows_no_gap(self):
        quotes = {"002980": {"f2": 1.0, "f62": 1.0}, "600519": {"f2": 1.0}}
        self.assertFalse(_quotes_fund_gap(quotes, ["002980", "600519"]))
        # 空表/缺行也不误报
        self.assertFalse(_quotes_fund_gap({}, []))




class ThsMainnetFallbackTest(unittest.TestCase):
    """ths wencai 逐股主力兜底（2026-10-22 根治「主力今不见了」）：数据补上，
    不是只披露。列名格式 `{prefix}[YYYYMMDD]`（同 _auction_column 契约）。"""

    TODAY = "2026-10-22"
    ROWS = [
        {"股票代码": "002980.SZ", "特大单净额[20261022]": "-21931669.9", "dde大单净额[20261022]": "-46301161.0"},
        {"股票代码": "600519.SH", "特大单净额[20261022]": "1000000.0", "dde大单净额[20261022]": "2000000.0"},
        {"股票代码": "830001.BJ", "特大单净额[20261022]": "1.0", "dde大单净额[20261022]": "1.0"},  # 北交所剔除
        {"股票代码": "000636.SZ", "特大单净额[20261022]": None, "dde大单净额[20261022]": "1.0"},  # 档缺整行跳过
    ]

    def _patch_query(self):
        import ths_session
        return mock.patch.object(ths_session, "ths_query", return_value=list(self.ROWS))

    def setUp(self):
        import watchlist_monitor as wm
        wm._ths_mainnet_cache.update({"at": 0.0, "day": "", "map": None})

    def test_map_builds_per_stock_super_plus_large(self):
        import watchlist_monitor as wm
        with self._patch_query():
            mapping = wm._ths_mainnet_map(self.TODAY)
        self.assertIsNotNone(mapping)
        self.assertAlmostEqual(mapping["002980"], -21931669.9 + -46301161.0)
        self.assertAlmostEqual(mapping["600519"], 3000000.0)
        self.assertNotIn("830001", mapping)
        self.assertNotIn("000636", mapping)

    def test_map_cached_within_ttl(self):
        import watchlist_monitor as wm
        with self._patch_query() as q:
            wm._ths_mainnet_map(self.TODAY)
            wm._ths_mainnet_map(self.TODAY)
        self.assertEqual(q.call_count, 1)  # 60s TTL 内不重打游客会话池

    def test_map_fail_closed_on_query_error(self):
        import watchlist_monitor as wm
        import ths_session
        with mock.patch.object(ths_session, "ths_query", side_effect=RuntimeError("session dead")):
            self.assertIsNone(wm._ths_mainnet_map(self.TODAY))

    def test_inject_fills_only_when_em_missing(self):
        import watchlist_monitor as wm
        row = {"code": "002980", "main_net": None, "amount": 5e8, "float_mv": 1e10}
        wm._inject_ths_mainnet(row, {"002980": -6.8e7})
        self.assertEqual(row["main_net"], -6.8e7)
        self.assertEqual(row["main_net_source"], "ths_dde")
        self.assertAlmostEqual(row["main_net_pct"], -13.6)      # 占额=-0.68亿/5亿
        self.assertAlmostEqual(row["net_to_float_pct"], -0.68)  # 占盘=-0.68亿/100亿
        # 东财有值不覆盖；map 无此票不动；map=None 不动
        em_row = {"code": "002980", "main_net": 1.0}
        wm._inject_ths_mainnet(em_row, {"002980": -6.8e7})
        self.assertEqual(em_row["main_net"], 1.0)
        absent = {"code": "999999", "main_net": None}
        wm._inject_ths_mainnet(absent, {"002980": -6.8e7})
        self.assertIsNone(absent.get("main_net"))
        wm._inject_ths_mainnet({"code": "002980", "main_net": None}, None)


if __name__ == "__main__":
    unittest.main()
