# -*- coding: utf-8 -*-
"""主题家族映射回归：关键词顺序是承重墙（消费电子不得被裸「消费」抢走）。"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from sector_family import family_of


class FamilyOfTest(unittest.TestCase):
    def test_broad_consumer_board_maps_to_consumption_family(self):
        # 2026-09-03 拍板：宽基「消费」板（#13 消费票 0/7 来源板）此前不含
        # 任何消费关键词、自成伪家族——家族判词聚合漏掉它
        for name in ("消费", "新消费", "文娱消费", "可选消费", "主要消费"):
            self.assertEqual(family_of(name), "消费白酒", name)

    def test_rule_order_protects_electronics_and_building(self):
        self.assertEqual(family_of("消费电子"), "半导体电子")
        self.assertEqual(family_of("集成电路封测"), "半导体电子")
        self.assertEqual(family_of("消费建材"), "基建制造")

    def test_unmapped_name_stays_single_board_family(self):
        # 未映射板块自成单板家族是设计（绝不并入"其他"）
        # 农化制品 2026-09-14 拍板归资源周期（化工链，见 test_2026_09_14_mapping_batch）
        self.assertEqual(family_of("某某未映射板块"), "某某未映射板块")
        # 农药兽药含「药」字先命中医药规则（既有口径，非伪家族）；若要改归
        # 种植业/化工链另拍板，勿顺手改
        self.assertEqual(family_of("农药兽药"), "医药医疗")

    def test_agrarian_line_maps_to_planting_family(self):
        # 2026-09-03 拍板：种植线各板归种植业家族（此前各自伪家族，
        # 判词库实存 农业种植/生态农业/土地流转/粮食概念）
        # 9/04 拍板拆分：饲料/渔业/养殖 移入养殖业（见 test_livestock_line_is_own_family）
        for name in ("农业种植", "生态农业", "土地流转", "粮食概念", "种植业",
                     "林业", "农业综合", "种业"):
            self.assertEqual(family_of(name), "种植业", name)

    def test_agri_machinery_stays_in_construction_family(self):
        # 顺序保护：农用机械先命中基建制造（机械在前），化肥仍归资源周期
        self.assertEqual(family_of("农用机械"), "基建制造")
        self.assertEqual(family_of("化肥"), "资源周期")


if __name__ == "__main__":
    unittest.main()

class FamilyVerdictMapUmbrellaTest(unittest.TestCase):
    """2026-09-03：伞/属性伪家族不进家族判词（确认主线/#12/hot_money 消费面）。"""

    def test_umbrella_family_excluded_from_verdict_map(self):
        import decision_engine as de

        rows = [
            {"trade_date": "2026-09-02", "family": "乡村振兴", "sector": "乡村振兴",
             "decision_state": "mainline", "five_day_net_yi": 5.0, "sector_pct": 3.0},
            {"trade_date": "2026-09-02", "family": "通信算力", "sector": "CPO",
             "decision_state": "mainline", "five_day_net_yi": 8.0, "sector_pct": 4.0},
        ]
        original = de._load_history_rows
        de._load_history_rows = lambda trade_date, days=2: rows
        try:
            result = de.get_family_verdict_map("2026-09-02")
        finally:
            de._load_history_rows = original
        self.assertIn("通信算力", result)
        self.assertNotIn("乡村振兴", result)

    def test_military_line_maps_to_defense_family(self):
        # 2026-09-03 拍板（板块角色页实锤）：军民融合/航母概念/地面兵装Ⅱ
        # 字面不含「军工/航空」此前各自伪家族，军工线归军工航天家族
        for name in ("军民融合", "航母概念", "地面兵装Ⅱ", "航天航空", "大飞机"):
            self.assertEqual(family_of(name), "军工航天", name)
        # 非军工的带军字/材料板块不受牵连
        self.assertEqual(family_of("水利建设"), "水利建设")
        self.assertEqual(family_of("非金属材料Ⅱ"), "非金属材料Ⅱ")

    def test_brokerage_line_maps_to_own_family(self):
        # 2026-09-03 拍板（用户实锤）：券商/证券是独立交易线，不并金融地产
        for name in ("券商概念", "证券", "券商"):
            self.assertEqual(family_of(name), "券商", name)
        # 银行/保险/地产留在金融地产；互联网金融未拍板保持单板
        for name in ("银行", "保险", "房地产开发", "多元金融"):
            self.assertEqual(family_of(name), "金融地产", name)
        self.assertEqual(family_of("互联网金融"), "互联网金融")

    def test_power_supply_maps_to_new_energy_family(self):
        # 2026-09-03 拍板：其他电源设备Ⅱ 归新能源电力（电源≠电力字面漏匹配）；
        # 顺序保护：电源芯片仍归半导体电子
        self.assertEqual(family_of("其他电源设备Ⅱ"), "新能源电力")
        self.assertEqual(family_of("电源设备"), "新能源电力")
        self.assertEqual(family_of("电源芯片"), "半导体电子")

    def test_livestock_line_is_own_family(self):
        # 2026-09-04 拍板（用户实锤「猪/鸡是养殖」）：养殖线从种植业拆出独立家族
        for name in ("猪肉概念", "鸡肉概念", "养殖", "饲料", "渔业", "牧业"):
            self.assertEqual(family_of(name), "养殖业", name)
        # 转基因归种植；种植线成员不受拆分影响
        for name in ("转基因", "农业种植", "土地流转", "粮食概念", "种植业"):
            self.assertEqual(family_of(name), "种植业", name)

    def test_consumer_four_boards_stay_independent(self):
        # 2026-09-04 拍板：谷子经济/广告营销/快手概念/跨境电商 独立成线，
        # 不并入消费白酒（哨兵白名单口径）
        for name in ("谷子经济", "广告营销", "快手概念", "跨境电商"):
            self.assertEqual(family_of(name), name)

    def test_digital_line_maps_to_compute_family(self):
        # 2026-09-04 拍板：Web3.0/数据要素/虚拟数字人 归通信算力；
        # 数字经济/数字货币等宽标签仍不收（ChatGPT概念未拍板保持单板）
        for name in ("Web3.0", "数据要素", "虚拟数字人"):
            self.assertEqual(family_of(name), "通信算力", name)
        self.assertEqual(family_of("数字经济"), "数字经济")
        self.assertEqual(family_of("ChatGPT概念"), "ChatGPT概念")

    def test_2026_09_14_mapping_batch(self):
        # 2026-09-14 拍板：哨兵候选批量归位
        cases = {
            "MLCC": "半导体电子", "VPN": "通信算力",
            "橡胶": "资源周期", "环氧丙烷": "资源周期",
            "草甘膦": "资源周期", "农化制品": "资源周期",
            "航海装备Ⅱ": "军工航天",
        }
        for name, family in cases.items():
            self.assertEqual(family_of(name), family, name)
        # 合成生物/培育钻石 拍板独立（哨兵白名单口径）
        self.assertEqual(family_of("合成生物"), "合成生物")
        self.assertEqual(family_of("培育钻石"), "培育钻石")

    def test_2026_09_14_umbrella_variant_roots(self):
        # 京津冀/上海自贸 变体绕过收口（9/8 经京津冀入选两只票实锤）
        from concept_overlay import is_umbrella_concept
        for name in ("京津冀", "京津冀一体化", "上海自贸", "上海自贸区", "海南自贸区"):
            self.assertTrue(is_umbrella_concept(name), name)
        for name in ("液冷概念", "AI应用", "粮食概念"):
            self.assertFalse(is_umbrella_concept(name), name)
        # 属性三连
        for name in ("破发股", "反转股", "科创板做市商"):
            self.assertTrue(is_umbrella_concept(name), name)

    def test_2026_09_15_mapping_batch(self):
        # 2026-09-15 拍板：半导体/电池链字面漏配三连归位
        for name, family in {
            "中芯概念": "半导体电子", "先进封装": "半导体电子",
            "复合集流体": "新能源电力",
        }.items():
            self.assertEqual(family_of(name), family, name)

    def test_2026_09_16_mapping_batch(self):
        # 2026-09-16 拍板：氮化镓/蓝宝石归半导体电子；磁悬浮概念成分跨行业
        # （新筑·基建+中科电气·锂电）按合成生物先例独立成线（哨兵白名单）
        self.assertEqual(family_of("氮化镓"), "半导体电子")
        self.assertEqual(family_of("蓝宝石"), "半导体电子")
        self.assertEqual(family_of("磁悬浮概念"), "磁悬浮概念")

    def test_2026_09_17_mapping_batch(self):
        # 2026-09-17 拍板：婴童概念→消费白酒（母婴零售链）；裸眼3D→半导体电子
        # （显示技术链，用全名防误伤 3D打印）
        self.assertEqual(family_of("婴童概念"), "消费白酒")
        self.assertEqual(family_of("裸眼3D"), "半导体电子")
        # 顺序保护：3D打印仍是机械制造，不被裸眼3D顺带吞入
        self.assertEqual(family_of("3D打印"), "3D打印")
