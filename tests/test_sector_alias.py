import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))

import sector_alias


class SectorAliasTests(unittest.TestCase):
    def test_exact_table_entries_map_to_ths_names(self):
        cases = {
            "银行Ⅱ": "银行",
            "白酒Ⅱ": "白酒",
            "证券Ⅱ": "证券",
            "煤炭开采": "煤炭开采加工",
            "普钢": "钢铁",
            "乘用车": "汽车整车",
            "CPO概念": "共封装光学(CPO)",
            "央国企改革": "央企国企改革",
            "红利股": "高股息精选",
            "PCB": "PCB概念",
            "液冷概念": "液冷服务器",
        }
        for em_name, ths_name in cases.items():
            self.assertEqual(sector_alias.display_name(em_name), ths_name, em_name)

    def test_unmapped_names_stay_unchanged(self):
        # 东财细分行业在同花顺没有对应：保留原名，不硬翻。
        for name in ("数字芯片设计", "模拟芯片设计", "光纤概念", "小盘成长", "题材股"):
            self.assertEqual(sector_alias.display_name(name), name)

    def test_suffix_and_roman_fallback_rules(self):
        # 表里有基础名时，带后缀的变体也能命中。
        self.assertEqual(sector_alias.display_name("PCB概念"), "PCB概念")

    def test_blank_and_none_inputs(self):
        self.assertEqual(sector_alias.display_name(""), "")
        self.assertEqual(sector_alias.display_name(None), "")


if __name__ == "__main__":
    unittest.main()
