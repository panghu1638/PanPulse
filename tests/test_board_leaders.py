"""板块内龙头成分核验单测（board_leaders）。

锚点（2026-08-15 用户质询）：煤炭行显示「中国稀土 · 成都路桥」——
稀土/建筑股不是煤炭股，是家族涨停池挂在代表板名下的展示错位。
修法：工作台组装时按本板 BK 成分过滤出 board_leaders；接口失败不写字段。
"""
from __future__ import annotations

import unittest
from unittest import mock

import decision_engine


def _leader(symbol: str, name: str) -> dict:
    return {"ts_code": f"{symbol}.SH", "symbol": symbol, "name": name,
            "streak": 1, "pct_chg": 10.0, "concept": None}


LEADERS = {
    "煤炭": [_leader("000831", "中国稀土"), _leader("002628", "成都路桥")],
    "通信": [_leader("600025", "华能通讯"), _leader("600026", "真通信股")],
}

ENRICHED = [
    {"sector": "煤炭", "board_code": "BK1250", "leaders": list(LEADERS["煤炭"])},
    {"sector": "通信", "board_code": "BK0448", "leaders": list(LEADERS["通信"])},
]


class AttachBoardLeadersTest(unittest.TestCase):
    def test_filters_non_members(self):
        with mock.patch(
            "concept_overlay.get_board_constituents",
            side_effect=lambda code, date: {
                "BK1250": ["601088", "600188"],          # 煤炭成分，无涨停 → board_leaders=[]
                "BK0448": ["600026"],                     # 通信成分含真通信股
            }.get(code, []),
        ):
            decision_engine._attach_board_leaders(ENRICHED, LEADERS, "2026-08-14")
        coal = next(i for i in ENRICHED if i["sector"] == "煤炭")
        comm = next(i for i in ENRICHED if i["sector"] == "通信")
        # 煤炭：池内无一在成分 → board_leaders=[]（前端回退家族前排标注）
        self.assertEqual(coal["board_leaders"], [])
        # leaders 字段保持家族池口径不动（选股器/入池按家族算）
        self.assertEqual([l["name"] for l in coal["leaders"]], ["中国稀土", "成都路桥"])
        # 通信：只留成分内的真通信股
        self.assertEqual([l["name"] for l in comm["board_leaders"]], ["真通信股"])

    def test_fetch_failure_writes_nothing(self):
        enriched = [dict(item) for item in ENRICHED]
        with mock.patch(
            "concept_overlay.get_board_constituents", return_value=[],
        ):
            decision_engine._attach_board_leaders(enriched, LEADERS, "2026-08-14")
        for item in enriched:
            self.assertNotIn("board_leaders", item)

    def test_no_board_code_skipped(self):
        enriched = [{"sector": "纳米银", "board_code": ""}]
        with mock.patch("concept_overlay.get_board_constituents") as fetch:
            decision_engine._attach_board_leaders(enriched, {"纳米银": [_leader("000001", "X")]}, "2026-08-14")
        fetch.assert_not_called()


class MarketBoardStocksBeijingFilterTest(unittest.TestCase):
    """板块成分领涨榜剔除北交所（用户 2026-08-17 在板块决策视图发现 920181 赛英电子）。

    北交所 30% 涨跌幅常霸榜，挤占沪深名额且与全局资金口径不一致，过滤后再取前 N。
    """

    @staticmethod
    def _response(payload):
        import io
        import json as jsonlib

        class _Fake:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, *args):
                return io.BytesIO(jsonlib.dumps(payload).encode()).read()

        return _Fake()

    def test_beijing_rows_excluded_and_do_not_consume_slots(self):
        import tushare_client as tc

        payload = {
            "data": {
                "total": 3,
                "diff": [
                    {"f12": "920181", "f14": "赛英电子", "f13": 0, "f2": 21.5, "f3": 29.98,
                     "f5": 12345.0, "f6": 2.4e8, "f8": 15.2, "f100": "电子元件"},
                    {"f12": "600519", "f14": "贵州茅台", "f13": 1, "f2": 1450.0, "f3": 3.2,
                     "f5": 45000.0, "f6": 8.1e9, "f8": 0.8, "f100": "白酒"},
                    {"f12": "000001", "f14": "平安银行", "f13": 0, "f2": 11.2, "f3": 1.1,
                     "f5": 90000.0, "f6": 5.0e8, "f8": 0.4, "f100": "银行"},
                ],
            }
        }
        with mock.patch.object(tc, "urlopen", return_value=self._response(payload)), \
             mock.patch.object(tc, "_cache_get", return_value=None), \
             mock.patch.object(tc, "_cache_set"), \
             mock.patch.object(tc, "_attach_vol_multiple", side_effect=lambda stocks: stocks):
            result = tc.get_market_board_stocks("BK0917", limit=2)
        self.assertEqual([s["symbol"] for s in result["stocks"]], ["600519", "000001"])
        self.assertEqual(result["total"], 3)


if __name__ == "__main__":
    unittest.main()
