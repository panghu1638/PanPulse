"""腾讯分时备源解析与回退逻辑测试（2026-09-30 push2 全主机掐 Python TLS 指纹事故）。

覆盖：
1. _parse_tx_minute_rows：时间格式（HHMM int / "HHMM" str）、累计量额差分（2026-11-20）、
   均价线计算、午休缺口剔除、科创板累计量「股」口径归一（2026-12-10）
2. get_stock_intraday 腾讯备源回退：东财三主机全挂时走腾讯、腾讯也挂时保持
   原降级语义（available=false + reason）
"""
import unittest
from unittest import mock

import emhttp
import stock_indicators


def _tx_row(hhmm, price, vol_shares, amount):
    return f"{hhmm} {price} {vol_shares} {amount}"


class ParseTxMinuteRowsTest(unittest.TestCase):
    def test_basic_parse_price_vol_unit(self):
        # 腾讯量额是当日累计值（2026-11-20 600519 实测），解析须差分还原逐分钟；单位手/元
        rows = [
            _tx_row("0930", "10.00", "310", "310000.00"),      # 累计 310 手 / 310000 元
            _tx_row("0931", "10.10", "427", "428170.00"),      # 累计 427 手 → 当分钟 117 手 / 118170 元
        ]
        out = stock_indicators._parse_tx_minute_rows(rows)
        self.assertEqual(len(out), 2)
        first = out[0]
        self.assertEqual(first["time"], "09:30")
        self.assertEqual(first["price"], 10.00)
        self.assertEqual(first["vol"], 310.0)  # 手，原生单位
        self.assertEqual(first["amount"], 310000.00)
        self.assertEqual(first["avg"], 10.00)
        self.assertEqual(out[1]["vol"], 117.0)
        self.assertAlmostEqual(out[1]["amount"], 118170.00)
        # 均价线 = 累计成交额 / 累计成交量（手×100 股）
        self.assertAlmostEqual(out[1]["avg"], round(428170.00 / (427 * 100), 3))

    def test_real_600519_cumulative_rows_match_eastmoney(self):
        # 2026-11-20 真实行：东财 0931 当分钟 1111 手 / 161616816 元，均价 1454.032
        rows = [
            "0930 1450.89 235 34095914.67",
            "0931 1452.90 1346 195712740.10",
            "1530 1485.75 67241 9798036465.92",  # 盘后行剔除
        ]
        out = stock_indicators._parse_tx_minute_rows(rows)
        self.assertEqual([m["time"] for m in out], ["09:30", "09:31"])
        self.assertEqual(out[1]["vol"], 1111.0)
        self.assertAlmostEqual(out[1]["amount"], 195712740.10 - 34095914.67, places=2)
        self.assertAlmostEqual(out[1]["avg"], 1454.032, delta=0.05)  # 旧逻辑把累计再累加，均价被前段权重带偏

    def test_star_market_shares_rows_avg_not_shrunk_100x(self):
        # 2026-12-10 修复：腾讯 minute 对科创板 688 累计量按「股」返回（688811 实测 0931 收 15.18、
        # 当分钟 62700 股 / 950129 元；生产库 644/644 行实证），主板才是「手」。旧逻辑写死 ×100 把股
        # 当手 → 均价缩水 100 倍（0.1515）。现按量纲整组判定：科创板 vol /100 归一为手，
        # cum_shares = 累计量（不再 ×100），avg 与真实价格一致；主板用例（600519）口径不变。
        rows = [
            _tx_row("0930", "15.10", "3600", "54360.00"),      # 累计 3600 股 → 36 手
            _tx_row("0931", "15.18", "66300", "1004489.00"),   # 当分钟 62700 股 / 950129 元 → 627 手
            _tx_row("0932", "15.06", "114309", "1728981.00"),  # 当分钟 48009 股 / 724492 元 → 480.09 手
        ]
        out = stock_indicators._parse_tx_minute_rows(rows)
        self.assertEqual([m["time"] for m in out], ["09:30", "09:31", "09:32"])
        self.assertEqual([m["vol"] for m in out[:2]], [36.0, 627.0])   # 统一「手」
        self.assertAlmostEqual(out[2]["vol"], 480.09)
        self.assertAlmostEqual(out[1]["amount"], 950129.00)
        self.assertAlmostEqual(out[0]["avg"], 15.10)
        self.assertAlmostEqual(out[1]["avg"], round(1004489.00 / 66300, 3))   # 15.148（旧逻辑 0.1515）
        self.assertAlmostEqual(out[2]["avg"], round(1728981.00 / 114309, 3))
        self.assertTrue(all(15.0 < m["avg"] < 15.2 for m in out))          # 均价落在当日价格带内

    def test_int_time_and_string_time_both_accepted(self):
        rows = [
            _tx_row(930, "10.00", "1000", "10000"),
            _tx_row("0931", "10.05", "1000", "10050"),
        ]
        out = stock_indicators._parse_tx_minute_rows(rows)
        self.assertEqual([m["time"] for m in out], ["09:30", "09:31"])

    def test_lunch_gap_and_bad_rows_skipped(self):
        rows = [
            _tx_row("0930", "10.00", "1000", "10000"),
            "garbage line",
            _tx_row("1300", "10.20", "1000", "10200"),
        ]
        out = stock_indicators._parse_tx_minute_rows(rows)
        self.assertEqual([m["time"] for m in out], ["09:30", "13:00"])

    def test_empty_input(self):
        self.assertEqual(stock_indicators._parse_tx_minute_rows([]), [])


class IntradayTxSourceFallbackTest(unittest.TestCase):
    def setUp(self):
        # _fetch_trends 的 60s 进程缓存会让后续用例命中缓存绕过 mock，必须清
        stock_indicators._trends_cache.clear()
        # tushare 第三备源也有跨用例缓存；清空后才能验证“两源全挂”的降级。
        with stock_indicators._stk_mins_lock:
            stock_indicators._stk_mins_cache.clear()

    def _tx_payload(self):
        return {
            "code": 0,
            "data": {
                "sh600519": {
                    "data": {
                        "date": "20260929",
                        "data": [
                            _tx_row("0930", "10.00", "3100", "31000.00"),
                            _tx_row("0931", "10.01", "1169", "11702.69"),
                        ],
                    },
                },
            },
        }

    def test_falls_back_to_tx_when_em_all_fail(self):
        em_call = mock.Mock(side_effect=RuntimeError("Remote end closed"))
        tx_payload = self._tx_payload()
        tx_call = mock.Mock(return_value=tx_payload)
        with mock.patch.object(emhttp, "get_json_first_ok", em_call), \
             mock.patch.object(emhttp, "get_json", tx_call):
            result = stock_indicators.get_stock_intraday("600519", "2026-09-29")
        self.assertTrue(result["available"])
        self.assertEqual(result["trade_date"], "2026-09-29")
        self.assertEqual(len(result["minutes"]), 2)
        self.assertEqual(result["minutes"][0]["time"], "09:30")
        self.assertIn("backup_source", result)
        self.assertEqual(result["backup_source"], "tencent")

    def test_star_market_tx_fallback_avg_is_real_price(self):
        # 2026-12-10：东财断供走腾讯备源时，科创板（累计量为「股」）均价不得缩水 100 倍
        em_call = mock.Mock(side_effect=RuntimeError("Remote end closed"))
        payload = {
            "code": 0,
            "data": {
                "sh688811": {
                    "data": {
                        "date": "20260929",
                        "data": [
                            _tx_row("0930", "15.10", "3600", "54360.00"),
                            _tx_row("0931", "15.18", "66300", "1004489.00"),
                        ],
                    },
                    "qt": {"sh688811": [None, None, None, "15.18", "15.00"]},
                },
            },
        }
        tx_call = mock.Mock(return_value=payload)
        with mock.patch.object(emhttp, "get_json_first_ok", em_call), \
             mock.patch.object(emhttp, "get_json", tx_call):
            result = stock_indicators.get_stock_intraday("688811", "2026-09-29")
        self.assertTrue(result["available"])
        self.assertEqual(result["backup_source"], "tencent")
        self.assertEqual(result["prev_close"], 15.0)
        last = result["minutes"][-1]
        self.assertEqual(last["vol"], 627.0)                              # 手
        self.assertAlmostEqual(last["avg"], round(1004489.00 / 66300, 3))   # 15.148，非 0.1515

    def test_still_unavailable_when_both_sources_fail(self):
        em_call = mock.Mock(side_effect=RuntimeError("Remote end closed"))
        tx_call = mock.Mock(side_effect=RuntimeError("tx down"))
        with mock.patch.object(emhttp, "get_json_first_ok", em_call), \
             mock.patch.object(emhttp, "get_json", tx_call):
            result = stock_indicators.get_stock_intraday("600519", "2026-09-29")
        self.assertFalse(result["available"])
        self.assertEqual(result["reason"], "分时数据源暂不可用")

    def test_no_tx_fallback_when_em_succeeds(self):
        em_payload = {"data": {"trends": [
            "2026-09-29 09:30,1244.60,0,1244.60,3112,31127,38740664,1244.60",
            "2026-09-29 09:31,1242.00,0,1242.00,1169,116924,145322780,1242.50",
        ], "preClose": 1250.0}}
        em_call = mock.Mock(return_value=em_payload)
        tx_call = mock.Mock()
        with mock.patch.object(emhttp, "get_json_first_ok", em_call), \
             mock.patch.object(emhttp, "get_json", tx_call):
            result = stock_indicators.get_stock_intraday("600519", "2026-09-29")
        self.assertTrue(result["available"])
        tx_call.assert_not_called()
        self.assertNotIn("backup_source", result)

    def test_tx_date_mismatch_reports_no_data_for_that_day(self):
        # 腾讯只有当日分时；请求历史日且东财挂时，不能拿当日数据冒充历史日
        payload = self._tx_payload()  # date=20260929
        em_call = mock.Mock(side_effect=RuntimeError("em down"))
        tx_call = mock.Mock(return_value=payload)
        with mock.patch.object(emhttp, "get_json_first_ok", em_call), \
             mock.patch.object(emhttp, "get_json", tx_call):
            result = stock_indicators.get_stock_intraday("600519", "2026-09-22")
        self.assertFalse(result["available"])
        self.assertNotEqual(result["reason"], "分时数据源暂不可用")
        self.assertIn("不可回溯", result["reason"])


if __name__ == "__main__":
    unittest.main()
