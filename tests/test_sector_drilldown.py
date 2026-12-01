"""板块个股下钻测试（2026-09-30 拍板：图谱点板块→个股列表→个股分析）。

口径：
- 输入是板块名（图谱 payload 里只有名没有 BK 码）——经
  concept_overlay.get_concept_board_code 查码，查不到时降级
  concept_board_map.json 存档，仍查不到返回 not_found（不猜）；
- 个股来自东财板块成分接口（get_market_board_stocks 同源），每股带
  涨幅 pct_chg 与主力净流入 fund_net_yi（f62，亿）——排序在前端做，
  后端给全量字段；
- name→code 解析是纯映射，单测覆盖降级链与 not_found。
"""
from __future__ import annotations

import unittest
from unittest import mock


class SectorDrilldownTests(unittest.TestCase):
    archive_map = {
        "光通信模块": "BK1136",
        "银行Ⅱ": "BK0475",
        "普钢": "BK1226",
        "CPO概念": "BK1128",
        "贵金属": "BK0732",
        "煤炭开采": "BK1250",
        "乘用车": "BK1262",
        "油气开采Ⅱ": "BK1276",
        "中药Ⅱ": "BK1040",
        "光伏设备": "BK1031",
        "航空装备Ⅱ": "BK1231",
        "航天装备Ⅱ": "BK1232",
    }

    def _lookup_from_archive(self, sector_name):
        import sector_linkage as sl

        with mock.patch.dict(sl._drilldown_map_cache, {"archive": self.archive_map}), \
             mock.patch.object(
                 sl.tc,
                 "resolve_calendar_trade_date",
                 side_effect=RuntimeError("network unavailable"),
             ):
            return sl.lookup_board_code_for_drilldown(sector_name)

    def test_lookup_board_code_from_archive(self):
        """存档映射可用：光通信模块→BK1136（东财概念名精确命中）。"""
        code = self._lookup_from_archive("光通信模块")
        self.assertEqual(code, "BK1136")

    def test_lookup_unknown_returns_none(self):
        """未知板块名返回 None（不猜码）。"""
        import sector_linkage as sl

        self.assertIsNone(sl.lookup_board_code_for_drilldown("不存在的板块xyz"))

    def test_lookup_ths_name_via_alias_and_heuristics(self):
        """同花顺口径名（图谱来源）经别名/启发式命中东财码。

        图谱板块名来自 sector_radar（同花顺口径），存档键是东财名——
        银行 vs 银行Ⅱ、钢铁 vs 普钢、CPO vs CPO概念。反向别名表 +
        后缀启发式（name+概念 / name+Ⅱ）补齐口径差。
        """
        # 反向别名（同花顺名 → 东财名）：来自 _EM_TO_THS_EXACT 反推 + 手工补
        self.assertEqual(self._lookup_from_archive("银行"), "BK0475")      # 银行Ⅱ
        self.assertEqual(self._lookup_from_archive("钢铁"), "BK1226")      # 普钢
        self.assertEqual(self._lookup_from_archive("CPO"), "BK1128")       # CPO概念（手工表）
        self.assertEqual(self._lookup_from_archive("黄金"), "BK0732")      # 贵金属（有成分日档；黄金概念无档）
        self.assertEqual(self._lookup_from_archive("煤炭"), "BK1250")      # 煤炭开采（手工表）
        self.assertEqual(self._lookup_from_archive("汽车"), "BK1262")      # 乘用车（手工表）
        self.assertEqual(self._lookup_from_archive("石油"), "BK1276")      # 油气开采Ⅱ（手工表）
        # 后缀启发式：name→name+Ⅱ / name+概念 查存档
        self.assertEqual(self._lookup_from_archive("中药"), "BK1040")      # 中药Ⅱ
        # 光伏：手工表指光伏设备 BK1031（有成分日档；光伏概念 BK0588 无档）
        self.assertEqual(self._lookup_from_archive("光伏"), "BK1031")
        self.assertEqual(self._lookup_from_archive("航空装备"), "BK1231")  # 航空装备Ⅱ
        self.assertEqual(self._lookup_from_archive("航天装备"), "BK1232")  # 航天装备Ⅱ
        # 无对应的真不猜（消费/有色金属/集成电路封测 无东财单板）
        self.assertIsNone(self._lookup_from_archive("消费"))
        self.assertIsNone(self._lookup_from_archive("有色金属"))

    def test_normalize_stock_rows_keeps_fields(self):
        """个股行归一：fund_net_yi 从原始 f62 元转亿，pct_chg 保留。"""
        import sector_linkage as sl

        raw = [
            {"symbol": "600001", "ts_code": "600001.SH", "name": "甲",
             "pct_chg": 5.2, "amount_yi": 12.3, "fund_net": 8.9e7,
             "turnover_pct": 3.1, "vol_multiple": 1.8},
            {"symbol": "000002", "ts_code": "000002.SZ", "name": "乙",
             "pct_chg": -1.2, "amount_yi": 4.5, "fund_net": -2.3e7,
             "turnover_pct": 1.0, "vol_multiple": 0.6},
        ]
        rows = sl.normalize_drilldown_stocks(raw)
        self.assertEqual(len(rows), 2)
        self.assertAlmostEqual(rows[0]["fund_net_yi"], 0.89, places=6)
        self.assertEqual(rows[0]["pct_chg"], 5.2)
        self.assertAlmostEqual(rows[1]["fund_net_yi"], -0.23, places=6)
        # 字段完备：前端排序与展示所需
        for r in rows:
            for key in ("symbol", "ts_code", "name", "pct_chg",
                        "amount_yi", "fund_net_yi", "turnover_pct", "vol_multiple"):
                self.assertIn(key, r)


if __name__ == "__main__":
    unittest.main()
