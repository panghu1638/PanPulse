# -*- coding: utf-8 -*-
"""涨停池行业认知归一（cognitive_industry）单测。

2026-08-25 用户质询驱动：美锦能源（焦炭Ⅱ）该进煤炭、白银有色该进贵金属、
中药Ⅱ这类申万后缀上屏像坏数据、老存档截断名（汽车零部）读取时展开。
"""
import sys
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(ROOT / "backend"))

import tushare_client as tc  # noqa: E402


class CognitiveIndustryTests(unittest.TestCase):
    def test_coal_family_merges(self):
        self.assertEqual(tc.cognitive_industry("000001", "焦炭Ⅱ"), "煤炭")
        self.assertEqual(tc.cognitive_industry("000001", "煤炭开采"), "煤炭")
        self.assertEqual(tc.cognitive_industry("000001", "焦炭"), "煤炭")

    def test_steel_family_merges(self):
        self.assertEqual(tc.cognitive_industry("000001", "普钢"), "钢铁")
        self.assertEqual(tc.cognitive_industry("000001", "特钢Ⅱ"), "钢铁")
        self.assertEqual(tc.cognitive_industry("000001", "冶钢原料"), "钢铁")

    def test_swan_suffix_stripped(self):
        self.assertEqual(tc.cognitive_industry("000001", "中药Ⅱ"), "中药")
        self.assertEqual(tc.cognitive_industry("000001", "IT服务Ⅱ"), "IT服务")
        self.assertEqual(tc.cognitive_industry("000001", "燃气Ⅲ"), "燃气")

    def test_truncated_archive_names_expand(self):
        self.assertEqual(tc.cognitive_industry("000001", "汽车零部"), "汽车零部件")

    def test_chemical_names_disambiguated(self):
        # 化学制品/化学原料 → 化工前缀，与医药线「化学制药」一字之差消歧
        self.assertEqual(tc.cognitive_industry("000001", "化学制品"), "化工制品")
        self.assertEqual(tc.cognitive_industry("000001", "化学原料"), "化工原料")
        # 医药线不动
        self.assertEqual(tc.cognitive_industry("000001", "化学制药"), "化学制药")

    def test_jewelry_merges_into_precious_metals(self):
        # 装饰黄金是贵金属下游：深中华A（饰品·黄金概念）与白银矿票同组
        self.assertEqual(tc.cognitive_industry("000017", "饰品"), "贵金属")

    def test_stock_override_wins(self):
        # 白银有色：东财归工业金属，用户认知=贵金属（个股覆盖最高优先）
        self.assertEqual(tc.cognitive_industry("601212", "工业金属"), "贵金属")
        # 未覆盖的工业金属票保持行业口径，不受个股覆盖株连
        self.assertEqual(tc.cognitive_industry("600362", "工业金属"), "工业金属")
        # 天洋新材：行业=塑料（胶膜太泛），真实交易身份=光模块胶
        self.assertEqual(tc.cognitive_industry("603330", "塑料"), "光模块")
        # 其他塑料票不受株连
        self.assertEqual(tc.cognitive_industry("000001", "塑料"), "塑料")

    def test_cpo_line_overrides(self):
        # 青山纸业（纸壳炒CPO，theme 20日过期）+ 星网锐捷（主业CPO交换机，identity）
        # 2026-09-02 用户拍板「明明是CPO」；未覆盖的造纸/通信设备票不受株连
        self.assertEqual(tc.cognitive_industry("600103", "造纸", "2026-09-05"), "CPO")
        self.assertEqual(tc.cognitive_industry("002396", "通信设备"), "CPO")
        self.assertEqual(tc.cognitive_industry("600308", "造纸"), "造纸")
        self.assertEqual(tc.cognitive_industry("000063", "通信设备"), "通信设备")

    def test_theme_override_survives_compact_as_of(self):
        # 2026-09-02 P1 回归锁：池构建路径传紧凑 as_of(20260901)，与 since 的
        # ISO 字典序错配曾把 theme 覆盖全部误判过期（金字火腿等的池内身份
        # 从未生效过）——归一后两种格式都必须生效
        self.assertEqual(tc.cognitive_industry("600103", "造纸", "20260901"), "CPO")
        self.assertEqual(tc.cognitive_industry("600103", "造纸", "2026-09-01"), "CPO")
        self.assertEqual(tc.cognitive_industry("002515", "食品加工", "20260901"), "CPO")
        self.assertIn("002515", tc.active_stock_override_symbols("20260901"))

    def test_liquid_cooling_line_overrides(self):
        # 液冷线五票：东财行业打散在五个泛行业，同花顺全部标液冷服务器
        # （8/25 用户拍板汇通能源，对照同花顺补全；东财F10漏标汇通液冷）
        self.assertEqual(tc.cognitive_industry("600605", "一般零售"), "液冷服务器")  # 汇通能源
        self.assertEqual(tc.cognitive_industry("002837", "专用设备"), "液冷服务器")  # 英维克
        self.assertEqual(tc.cognitive_industry("603912", "通用设备"), "液冷服务器")  # 佳力图
        self.assertEqual(tc.cognitive_industry("002418", "家电零部件"), "液冷服务器")  # 康盛股份
        self.assertEqual(tc.cognitive_industry("003018", "包装印刷"), "液冷服务器")  # 金富科技
        # 真零售票不受株连
        self.assertEqual(tc.cognitive_industry("600821", "一般零售"), "一般零售")

    def test_crossover_investment_stocks(self):
        # 跨界投资转型票：金字火腿参股中晟微（CPO光芯片）+算力资产，市场按
        # CPO 定价（8/25 用户拍板）；真食品票不受株连
        self.assertEqual(tc.cognitive_industry("002515", "食品加工"), "CPO")
        self.assertEqual(tc.cognitive_industry("000895", "食品加工"), "食品加工")

    def test_pcb_and_solid_state_identity_overrides(self):
        # 8/26 用户拍板：同宇新材=PCB概念、上海洗霸=固态电池身份线；
        # 同行业其他票不受株连
        self.assertEqual(tc.cognitive_industry("301630", "电子化学品"), "PCB概念")
        self.assertEqual(tc.cognitive_industry("603200", "环境治理"), "固态电池")
        self.assertEqual(tc.cognitive_industry("000001", "电子化学品"), "电子化学品")
        self.assertEqual(tc.cognitive_industry("000001", "环境治理"), "环境治理")

    def test_active_stock_override_symbols(self):
        # 覆盖保护集：identity 永续，theme 过期剔除；与 cognitive_industry 同口径
        self.assertIn("301630", tc.active_stock_override_symbols("2026-08-26"))
        self.assertIn("603200", tc.active_stock_override_symbols("2026-08-26"))
        self.assertIn("601212", tc.active_stock_override_symbols("2027-06-01"))
        with unittest.mock.patch.object(tc, "_trading_days_between", return_value=20):
            self.assertNotIn("002515", tc.active_stock_override_symbols("2026-09-23"))

    def test_unrelated_industries_untouched(self):
        # 医药系/农业系/电子系细分是不同交易线，不归并（用户认细分行业）
        for name in ("化学制药", "种植业", "养殖业", "半导体", "化学制药Ⅱ"):
            expect = name[:-1] if name.endswith("Ⅱ") else name
            self.assertEqual(tc.cognitive_industry("000001", name), expect)

    def test_identity_override_never_expires(self):
        # 身份型（白银有色·白银冶炼）永久生效，as_of 再晚也不回落
        self.assertEqual(tc.cognitive_industry("601212", "工业金属", as_of="2027-06-01"), "贵金属")

    def test_theme_override_active_within_ttl_and_kept_without_as_of(self):
        # 行情型（金字火腿→CPO）：寿命内生效；as_of 缺失=无法判过期，保守保留
        with unittest.mock.patch.object(tc, "_trading_days_between", return_value=3):
            self.assertEqual(tc.cognitive_industry("002515", "食品加工", as_of="2026-08-28"), "CPO")
        self.assertEqual(tc.cognitive_industry("002515", "食品加工"), "CPO")

    def test_theme_override_expires_after_ttl(self):
        # 行情型自 since 起 20 个交易日后过期：live 建档回落认知行业
        # （存档读取传存档日，历史口径不回写——见 cognitive_industry docstring）
        with unittest.mock.patch.object(tc, "_trading_days_between", return_value=20):
            self.assertEqual(tc.cognitive_industry("002515", "食品加工", as_of="2026-09-23"), "食品加工")
            self.assertEqual(tc.cognitive_industry("600605", "一般零售", as_of="2026-09-23"), "一般零售")

    def test_trading_days_between_counts_open_days_only(self):
        # 日历计数：start 不含、end 含；start>=end 为 0；全程不触网（注入缓存）
        old = tc._trade_days_cache
        tc._trade_days_cache = ["2026-08-21", "2026-08-24", "2026-08-25", "2026-08-26"]
        try:
            self.assertEqual(tc._trading_days_between("2026-08-25", "2026-08-26"), 1)
            self.assertEqual(tc._trading_days_between("2026-08-24", "2026-08-26"), 2)
            self.assertEqual(tc._trading_days_between("2026-08-26", "2026-08-25"), 0)
        finally:
            tc._trade_days_cache = old

    def test_trade_calendar_parses_open_days_only(self):
        # 修复 _ensure_trade_days 的 NameError：原列表推导在 if 里引用生成器
        # 内的 r，每次拉日历都失败（8/26 覆盖保护集实测暴露）
        class FakeCal:
            def iterrows(self):
                return iter([
                    (0, {"cal_date": "20260826", "is_open": 1}),
                    (1, {"cal_date": "20260827", "is_open": 0}),
                ])

        old = tc._trade_days_cache
        tc._trade_days_cache = None
        try:
            with unittest.mock.patch.object(tc.pro, "trade_cal", return_value=FakeCal()):
                self.assertEqual(tc._ensure_trade_days(), ["2026-08-26"])
        finally:
            tc._trade_days_cache = old


if __name__ == "__main__":
    unittest.main()
