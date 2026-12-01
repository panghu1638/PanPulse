import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd


ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

os.environ.setdefault("TUSHARE_TOKEN", "test-token")

import tushare_client


class StyleRotationEngineTests(unittest.TestCase):
    def test_core_industry_groups_are_exclusive_and_keep_electricity_separate(self):
        self.assertEqual(
            [group[1] for group in tushare_client._CORE_INDUSTRY_GROUPS],
            ["科技", "金融", "周期资源", "消费", "医药", "新能源", "军工", "汽车", "电力"],
        )
        stocks = pd.DataFrame([
            {"ts_code": "TECH", "industry": "半导体"},
            {"ts_code": "BANK", "industry": "银行"},
            {"ts_code": "COAL", "industry": "煤炭开采"},
            {"ts_code": "LIQUOR", "industry": "白酒"},
            {"ts_code": "DRUG", "industry": "化学制药"},
            {"ts_code": "SOLAR", "industry": "电气设备"},
            {"ts_code": "MIL", "industry": "航空"},
            {"ts_code": "AUTO", "industry": "汽车整车"},
            {"ts_code": "POWER", "industry": "火力发电"},
        ])

        groups = tushare_client._core_industry_group_codes(stocks)

        self.assertEqual(groups["__core_finance__"], {"BANK"})
        self.assertEqual(groups["__core_cyclical__"], {"COAL"})
        self.assertEqual(groups["__core_electricity__"], {"POWER"})
        assigned = [code for codes in groups.values() for code in codes]
        self.assertEqual(len(assigned), len(set(assigned)))

    def test_builds_seven_day_core_industry_rotation(self):
        dates = [f"202607{day:02d}" for day in range(23, 30)]
        group_codes = {
            f"__core_{key}__": {key}
            for key, _, _ in tushare_client._CORE_INDUSTRY_GROUPS
        }
        sector_stats = {
            date: {
                group: {
                    "sector_pct_chg": 1.0,
                    "sector_up_ratio": 60.0,
                    "sector_stocks": 10,
                }
                for group in group_codes
            }
            for date in dates
        }
        active_flows = {
            date: {
                group: {
                    "large_order_net_yi": float(index + 1),
                    "large_order_net_ratio": 0.5,
                    "large_order_coverage": 90.0,
                }
                for group in group_codes
            }
            for index, date in enumerate(dates)
        }

        result = tushare_client._build_core_industry_rotation(
            dates, sector_stats, active_flows, group_codes,
        )

        self.assertEqual(result["trade_dates"], ["2026-07-23", "2026-07-24", "2026-07-25", "2026-07-26", "2026-07-27", "2026-07-28", "2026-07-29"])
        # 九类 + 其他（未分类兜底行：环保/建筑/工程机械等此前静默丢失）
        self.assertEqual(len(result["groups"]), 10)
        self.assertEqual(result["groups"][-1]["label"], "其他（未分类）")
        self.assertEqual(result["groups"][0]["flow_7d_yi"], 28.0)
        self.assertEqual(result["groups"][0]["flow_3d_yi"], 18.0)
        self.assertEqual(result["groups"][0]["inflow_days"], 7)
        self.assertEqual(len(result["groups"][0]["days"]), 7)

    def test_drilldown_sorts_by_seven_day_flow_and_carries_rest_rows(self):
        # 8/26 审查实锤：今日口径挑前8会把七日强线（黄金式）整条折叠——
        # 排序键必须是7日，且其余行业整行随包返回供前端展开。
        dates = [f"202607{day:02d}" for day in range(20, 27)]
        flows_by_industry = {
            "黄金": [15, 15, 15, 15, 15, 15, -5],  # 7日85 但今日-5：今日口径会沉底
            "铜": [10] * 7,
            "铝": [9] * 7,
            "铅锌": [8] * 7,
            "小金属": [7] * 7,
            "煤炭开采": [6] * 7,
            "石油开采": [5] * 7,
            "普钢": [0, 0, 0, 0, 0, 0, 30],  # 今日+30最猛但7日仅30
            "特种钢": [4] * 7,
            "钢加工": [3] * 7,
        }
        drilldown_meta = []
        sector_stats = {}
        active_flows = {}
        for index, (industry, flows) in enumerate(flows_by_industry.items()):
            key = f"__ind_{index}__"
            drilldown_meta.append({"key": key, "industry": industry, "owner": "__core_cyclical__"})
            for date, value in zip(dates, flows):
                sector_stats.setdefault(date, {})[key] = {"sector_stocks": 5, "sector_pct_chg": 1.0}
                active_flows.setdefault(date, {})[key] = {"large_order_net_yi": float(value), "large_order_net_ratio": 0.5}

        result = tushare_client._build_core_industry_rotation(
            dates, sector_stats, active_flows,
            {"__core_cyclical__": {"X"}},
            drilldown_meta,
        )
        cyclical = next(g for g in result["groups"] if g["label"] == "周期资源")
        dd = cyclical["drilldown"]

        self.assertEqual(dd["industries"][0]["industry"], "黄金")  # 7日最强优先，不因今日-5沉底
        self.assertEqual(dd["industries"][7]["industry"], "普钢")
        self.assertEqual(dd["rest_count"], 2)
        self.assertEqual([r["industry"] for r in dd["rest_industries"]], ["特种钢", "钢加工"])
        self.assertEqual(dd["rest_flow_7d_yi"], 49.0)
        self.assertEqual(dd["rest_flow_3d_yi"], 21.0)

    def test_rotation_evidence_uses_five_technology_and_three_defense_groups(self):
        self.assertEqual(
            [group[1] for group in tushare_client._TECHNOLOGY_EVIDENCE_GROUPS],
            ["半导体产业链", "算力硬件", "AI应用", "智能制造", "电子终端"],
        )
        self.assertEqual(
            [group[1] for group in tushare_client._DEFENSE_EVIDENCE_GROUPS],
            ["资源防守", "高股息", "消费防守"],
        )
        ai_group = next(
            group for group in tushare_client._TECHNOLOGY_EVIDENCE_GROUPS
            if group[0] == "ai_application"
        )
        self.assertEqual(ai_group[2], ("人工智能", "计算机"))

    def test_group_market_stats_prefer_deduplicated_union(self):
        stats = tushare_client._rotation_group_market_stats(
            {
                "人工智能": {"sector_pct_chg": 6.0, "sector_up_ratio": 80.0},
                "计算机": {"sector_pct_chg": 2.0, "sector_up_ratio": 40.0},
                "__technology_ai_application__": {
                    "sector_pct_chg": 2.5,
                    "sector_up_ratio": 55.0,
                    "sector_stocks": 120,
                },
            },
            "__technology_ai_application__",
        )

        self.assertEqual(stats["sector_pct_chg"], 2.5)
        self.assertEqual(stats["sector_up_ratio"], 55.0)
        self.assertEqual(stats["sector_stocks"], 120)

    def test_group_market_stats_do_not_average_overlapping_children(self):
        stats = tushare_client._rotation_group_market_stats(
            {
                "人工智能": {"sector_pct_chg": 6.0, "sector_up_ratio": 80.0},
                "计算机": {"sector_pct_chg": 2.0, "sector_up_ratio": 40.0},
            },
            "__technology_ai_application__",
        )

        self.assertIsNone(stats)

    def test_rotation_group_codes_union_overlapping_members_once(self):
        stocks = pd.DataFrame([
            {"ts_code": "000001.SZ", "industry": "软件服务"},
            {"ts_code": "000002.SZ", "industry": "互联网"},
            {"ts_code": "000003.SZ", "industry": "IT设备"},
        ])
        with patch.object(tushare_client, "_get_dividend_index_codes", return_value=set()):
            codes = tushare_client._rotation_group_codes(stocks, "20260730")

        self.assertEqual(
            codes["__technology_ai_application__"],
            codes["人工智能"] | codes["计算机"],
        )
        self.assertEqual(len(codes["__technology_ai_application__"]), 3)

    def test_classifies_technology_takeover_from_composite_scores(self):
        state, label = tushare_client._classify_style_scores(48, 5, 88)

        self.assertEqual(state, "technology_rotation")
        self.assertEqual(label, "科技接管")

    def test_etf_flow_is_validation_not_core_style_score(self):
        self.assertNotIn("etf_flow", tushare_client._STYLE_SCORE_WEIGHTS)
        self.assertEqual(
            tushare_client._STYLE_SCORE_WEIGHTS,
            {
                "price": 0.30,
                "breadth": 0.25,
                "active_flow": 0.35,
                "leadership": 0.10,
            },
        )

    def test_missing_moneyflow_is_not_treated_as_zero_flow(self):
        daily = pd.DataFrame([
            {"ts_code": "000001.SZ", "amount": 100000},
            {"ts_code": "000002.SZ", "amount": 100000},
        ])
        moneyflow = pd.DataFrame([
            {
                "ts_code": "000001.SZ",
                "buy_lg_amount": 100,
                "sell_lg_amount": 0,
                "buy_elg_amount": 0,
                "sell_elg_amount": 0,
            },
        ])

        result = tushare_client._build_rotation_active_flow_stats(
            moneyflow,
            daily,
            {"technology": {"000001.SZ", "000002.SZ"}},
        )["technology"]

        self.assertEqual(result["large_order_coverage"], 50.0)
        self.assertEqual(result["large_order_net_yi"], 0.01)
        self.assertEqual(result["large_order_net_ratio"], 1.0)
        self.assertEqual(result["covered_amount_yi"], 1.0)

    def test_camp_distribution_ranks_nine_camps_by_composite_score(self):
        # 2026-10-15：第三出口退役，由九类互斥行业阵营分布承接「钱往哪去」；
        # 三成分等权（大单主动率/当日涨跌/广度），按当日分降序，另带3日均分。
        core_rotation = {
            "groups": [
                {
                    "key": "technology",
                    "label": "科技",
                    "stock_count": 120,
                    "flow_3d_yi": 30.0,
                    "flow_7d_yi": 60.0,
                    "trend": "inflow",
                    "trend_label": "持续流入",
                    "days": [
                        {"flow_ratio": 1.0, "sector_pct": 1.5, "up_ratio": 62.0, "flow_yi": 12.0},
                        {"flow_ratio": 1.2, "sector_pct": 2.0, "up_ratio": 70.0, "flow_yi": 15.0},
                        {"flow_ratio": 1.4, "sector_pct": 2.2, "up_ratio": 74.0, "flow_yi": 18.0},
                    ],
                },
                {
                    "key": "cyclical",
                    "label": "周期资源",
                    "stock_count": 200,
                    "flow_3d_yi": -20.0,
                    "flow_7d_yi": -40.0,
                    "trend": "outflow",
                    "trend_label": "持续流出",
                    "days": [
                        {"flow_ratio": -1.0, "sector_pct": -2.0, "up_ratio": 30.0, "flow_yi": -8.0},
                        {"flow_ratio": -1.2, "sector_pct": -2.5, "up_ratio": 26.0, "flow_yi": -9.0},
                        {"flow_ratio": -1.4, "sector_pct": -3.0, "up_ratio": 22.0, "flow_yi": -10.0},
                    ],
                },
            ]
        }

        result = tushare_client.style_rotation._build_camp_distribution(core_rotation)

        self.assertTrue(result["available"])
        self.assertEqual(result["dominant_label"], "科技")
        self.assertEqual(result["camps"][0]["label"], "科技")
        self.assertGreater(result["camps"][0]["score"], 0)
        self.assertLess(result["camps"][1]["score"], 0)
        self.assertIsNotNone(result["camps"][0]["score_3d"])
        self.assertEqual(result["camps"][0]["flow_yi"], 18.0)
        self.assertEqual(result["camps"][0]["trend_label"], "持续流入")

    def test_state_hysteresis_extends_states_through_mixed_days(self):
        # 升级前实锤：近20日切换10次/平均持续1.8天；mixed 兼容日应延续未失效
        # 的前序状态（joint_risk_off：两侧未同时回到-12以上即延续）。
        from style_rotation import _apply_state_hysteresis

        days = [
            {"technology_score": -80.0, "defense_score": -30.0, "spread": -50.0,
             "state": "joint_risk_off", "state_label": "科技/价值 · 同步走弱"},
            {"technology_score": -2.7, "defense_score": -14.5, "spread": 11.8,
             "state": "mixed", "state_label": "均衡震荡 · 方向未确认"},
            {"technology_score": -72.9, "defense_score": 0.5, "spread": -73.4,
             "state": "mixed", "state_label": "均衡震荡 · 方向未确认"},
        ]

        _apply_state_hysteresis(days)

        self.assertEqual([day["state"] for day in days], ["joint_risk_off"] * 3)
        self.assertTrue(all(day["state_label"] == "科技/价值 · 同步走弱" for day in days))

        # 明确失效（两侧同时回到 -12 以上）后不再延续
        days.append({"technology_score": -1.0, "defense_score": -5.0, "spread": 4.0,
                     "state": "mixed", "state_label": "均衡震荡 · 方向未确认"})
        _apply_state_hysteresis(days)
        self.assertEqual(days[-1]["state"], "mixed")

    def test_risk_appetite_index_reports_continuous_reading_and_zone(self):
        # 风险偏好指数：全A广度0.40+两篮子强度均值0.30+大单主动率0.30；
        # 宽幅下跌日应落收缩区且为负值，不带二元标签只有五档区划。
        from style_rotation import _risk_appetite_zone

        self.assertEqual(_risk_appetite_zone(-62), ("deep_risk_off", "深度收缩"))
        self.assertEqual(_risk_appetite_zone(-25), ("risk_off", "收缩"))
        self.assertEqual(_risk_appetite_zone(0), ("neutral", "中性"))
        self.assertEqual(_risk_appetite_zone(30), ("risk_on", "扩张"))
        self.assertEqual(_risk_appetite_zone(70), ("deep_risk_on", "亢奋"))

    def test_builds_twenty_day_score_history_and_lifecycle(self):
        dates = [f"202607{day:02d}" for day in range(1, 21)]
        sector_stats_by_date = {}
        active_flow_by_date = {}
        flow_lookup = {}
        sector_etf_counts = {}
        for date in dates:
            daily = {"__all_a__": {"sector_pct_chg": 0.0}}
            for sector in tushare_client._TECHNOLOGY_FLOW_SECTORS:
                daily[sector] = {"sector_pct_chg": 1.0, "sector_up_ratio": 72.0}
                flow_lookup[(sector, date)] = {"flow": 1.0, "valid_etf_count": 1}
                sector_etf_counts[sector] = 1
            for sector in tushare_client._DEFENSE_FLOW_SECTORS:
                daily[sector] = {"sector_pct_chg": -1.0, "sector_up_ratio": 28.0}
                flow_lookup[(sector, date)] = {"flow": -1.0, "valid_etf_count": 1}
                sector_etf_counts[sector] = 1
            sector_stats_by_date[date] = daily
            active_flow_by_date[date] = {
                "__technology__": {
                    "large_order_net_yi": 20.0,
                    "large_order_net_ratio": 2.0,
                    "large_order_coverage": 100.0,
                },
                "__defense__": {
                    "large_order_net_yi": -10.0,
                    "large_order_net_ratio": -2.0,
                    "large_order_coverage": 100.0,
                },
            }

        result = tushare_client._build_style_rotation_engine(
            dates,
            sector_stats_by_date,
            active_flow_by_date,
            flow_lookup,
            sector_etf_counts,
        )

        self.assertEqual(result["history_days"], 20)
        self.assertEqual(len(result["score_days"]), 20)
        self.assertEqual(result["current_state"], "technology_rotation")
        self.assertEqual(result["technology"]["lifecycle_label"], "回流确认")
        self.assertGreater(result["technology"]["score"], 20)
        self.assertLess(result["defense"]["score"], 0)
        # 2026-10-15：风险偏好指数随引擎返回（连续读数 + 五档区划 + 昨日对照）
        risk = result["risk_appetite"]
        self.assertIsNotNone(risk["value"])
        self.assertIn(risk["zone"], ("deep_risk_off", "risk_off", "neutral", "risk_on", "deep_risk_on"))
        self.assertTrue(result["score_days"][-1]["risk_appetite"] is None or isinstance(result["score_days"][-1]["risk_appetite"], float))
        self.assertIn("价值侧强度", result["conclusion"])


if __name__ == "__main__":
    unittest.main()
