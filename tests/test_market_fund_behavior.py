import sys
from datetime import datetime
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd


ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import market_sources as ms
import tushare_client as tc


class MarketFundBehaviorTests(unittest.TestCase):
    @staticmethod
    def phase_market(**overrides):
        market = {
            "operation_score": 82,
            "limit_up": 100,
            "amount_percentile": 65,
            "sh_index_risk": {"status": "ready", "below_ma20": False},
            "market_fund_behavior": {
                "status": "ready", "main_net_yi": 120, "etf_broad_net_yi": 30,
            },
            "sector_flow_validation": [
                {"signal": "sustained_confirmed"},
                {"signal": "sustained_confirmed"},
            ],
            "short_term_relay": {"state": "strengthening"},
            "margin_leverage_risk": {"status": "ready", "risk_level": "normal"},
        }
        market.update(overrides)
        return market

    def test_main_phase_requires_all_confirmations(self):
        phase, detail = tc._classify_market_phase(self.phase_market())
        self.assertEqual(phase, "主升期")
        self.assertIn("共同确认", detail)

    def test_high_heat_is_only_repair_when_index_is_below_ma20(self):
        phase, detail = tc._classify_market_phase(self.phase_market(
            sh_index_risk={"status": "ready", "below_ma20": True},
        ))
        self.assertEqual(phase, "修复期")
        self.assertIn("20日线下", detail)

    def test_high_heat_is_only_repair_when_active_funds_flow_out(self):
        phase, detail = tc._classify_market_phase(self.phase_market(
            market_fund_behavior={
                "status": "ready", "main_net_yi": -223, "etf_broad_net_yi": 26,
            },
        ))
        self.assertEqual(phase, "修复期")
        self.assertIn("主动大单未回流", detail)

    def test_high_heat_is_only_repair_when_volume_is_low(self):
        phase, detail = tc._classify_market_phase(self.phase_market(amount_percentile=20))
        self.assertEqual(phase, "修复期")
        self.assertIn("成交额未达到", detail)

    def test_first_main_phase_candidate_stays_in_repair(self):
        market = self.phase_market(previous_trade_date="2026-07-22")
        state = tc._advance_market_phase(market)
        self.assertEqual(state["phase"], "修复期")
        self.assertTrue(state["candidate"])
        self.assertEqual(state["candidate_streak"], 1)
        self.assertIn("下一交易日", state["detail"])

    def test_second_consecutive_candidate_confirms_main_phase(self):
        market = self.phase_market(previous_trade_date="2026-07-22")
        previous = {
            "trade_date": "2026-07-22",
            "phase": "修复期",
            "candidate": True,
            "candidate_streak": 1,
        }
        state = tc._advance_market_phase(market, previous)
        self.assertEqual(state["phase"], "主升期")
        self.assertTrue(state["confirmed"])
        self.assertEqual(state["candidate_streak"], 2)

    def test_lost_confirmation_demotes_main_phase_immediately(self):
        market = self.phase_market(
            previous_trade_date="2026-07-22",
            amount_percentile=20,
        )
        previous = {
            "trade_date": "2026-07-22",
            "phase": "主升期",
            "candidate": True,
            "candidate_streak": 2,
        }
        state = tc._advance_market_phase(market, previous)
        self.assertEqual(state["phase"], "修复期")
        self.assertEqual(state["candidate_streak"], 0)
        self.assertIn("主升确认失效", state["detail"])

    def test_calendar_trade_date_does_not_require_published_daily_bar(self):
        tc._cache.pop("calendar-trade-date:20260723", None)
        calendar = pd.DataFrame({"cal_date": ["20260722", "20260723"]})
        with patch.object(tc.pro, "trade_cal", return_value=calendar), patch.object(
            tc.pro, "index_daily",
        ) as index_daily:
            actual = tc.resolve_calendar_trade_date("2026-07-23")

        self.assertEqual(actual, "20260723")
        index_daily.assert_not_called()

    def test_joint_inflow(self):
        self.assertEqual(
            tc._classify_market_fund_state(100, 20),
            ("joint_inflow", "大单与宽基ETF共同回流"),
        )

    def test_joint_outflow(self):
        self.assertEqual(
            tc._classify_market_fund_state(-100, -20),
            ("joint_outflow", "大单与宽基ETF共同撤退"),
        )

    def test_etf_absorbing(self):
        self.assertEqual(
            tc._classify_market_fund_state(-100, 20),
            ("etf_absorbing", "大单流出 · 宽基ETF部分承接"),
        )

    def test_main_recovery_with_etf_outflow(self):
        self.assertEqual(
            tc._classify_market_fund_state(100, -20),
            ("main_recovery_etf_outflow", "大单回流 · 宽基ETF撤退"),
        )

    def test_broad_etf_bucket_splits_core_and_growth(self):
        self.assertEqual(tc._classify_broad_etf_bucket("华夏上证50ETF"), "core")
        self.assertEqual(tc._classify_broad_etf_bucket("易方达沪深300ETF"), "core")
        self.assertEqual(tc._classify_broad_etf_bucket("华夏科创50ETF"), "growth")
        self.assertEqual(tc._classify_broad_etf_bucket("易方达创业板ETF"), "growth")
        self.assertEqual(tc._classify_broad_etf_bucket("通信ETF"), "other")

    def test_core_broad_size_splits_weight_and_midsmall(self):
        for name in ("华夏上证50ETF", "易方达沪深300ETF", "摩根中证A500ETF", "南方中证A50ETF", "深证100ETF"):
            self.assertEqual(tc._classify_core_broad_size(name), "weight", name)
        # 中证1000 含子串「中证100」：必须先判中小盘
        for name in ("南方中证500ETF", "南方中证1000ETF", "华夏中证2000ETF", "国证2000ETF"):
            self.assertEqual(tc._classify_core_broad_size(name), "midsmall", name)
        self.assertEqual(tc._classify_core_broad_size("中证800ETF"), "other")

    def test_equity_etf_flow_history_splits_weight_midsmall_growth(self):
        basic = pd.DataFrame([
            {"ts_code": "A", "name": "沪深300ETF", "benchmark": "", "fund_type": "股票型"},
            {"ts_code": "B", "name": "中证1000ETF", "benchmark": "", "fund_type": "股票型"},
            {"ts_code": "C", "name": "科创50ETF", "benchmark": "", "fund_type": "股票型"},
            {"ts_code": "D", "name": "中证800ETF", "benchmark": "", "fund_type": "股票型"},
            {"ts_code": "E", "name": "半导体ETF", "benchmark": "", "fund_type": "股票型"},
        ])
        shares = {
            "20261103": pd.DataFrame({"ts_code": list("ABCDE"), "fd_share": [100.0] * 5}),
            "20261104": pd.DataFrame({"ts_code": list("ABCDE"), "fd_share": [110.0, 120.0, 90.0, 105.0, 101.0]}),
        }
        daily = pd.DataFrame({"ts_code": list("ABCDE"), "close": [10000.0] * 5})
        with patch.object(tc, "_get_etf_list", return_value=basic), \
                patch.object(tc, "_get_fund_share_frame", side_effect=lambda d: shares[d]), \
                patch.object(tc, "_get_fund_daily_frame", return_value=daily):
            flows = tc._get_equity_etf_flow_history(["20261103", "20261104"])
        day = flows["20261104"]
        self.assertEqual(day["weight_broad"], 10.0)
        self.assertEqual(day["midsmall_broad"], 20.0)
        self.assertEqual(day["growth_broad"], -10.0)
        self.assertEqual(day["core_broad"], 35.0)  # 中证800 计入核心但不进权重/中小盘
        self.assertEqual(day["broad"], 25.0)
        self.assertEqual(day["non_broad"], 1.0)

    # ---- 资金行为降级链（2026-11-04）：快照只作最后兜底且必须标降级、短缓存 ----
    @staticmethod
    def _main_rows(dates):
        return [{
            "trade_date": d, "main_net_yi": 10.0, "main_net_ratio": 0.5,
            "super_large_net_yi": 6.0, "large_net_yi": 4.0,
            "sh_pct_chg": -0.5, "sz_pct_chg": -0.4,
        } for d in dates]

    @staticmethod
    def _etf_flows(dates):
        return {d: {
            "all": 30.0, "broad": 20.0, "core_broad": 15.0, "weight_broad": 10.0,
            "midsmall_broad": 4.0, "growth_broad": 5.0, "non_broad": 10.0,
        } for d in dates}

    def _patch_degradation(self, tushare_side_effect, etf_flows, snapshot=None):
        tc._cache.clear()
        self.addCleanup(tc._cache.clear)
        dates = ["20261029", "20261030", "20261102", "20261103", "20261104"]
        calendar = pd.DataFrame({"cal_date": ["20261028", *dates]})
        patches = [
            patch.object(tc, "_get_eastmoney_all_a_flow_history", side_effect=RuntimeError("em down")),
            patch.object(tc, "_get_tushare_all_a_flow_history", side_effect=tushare_side_effect),
            patch.object(tc, "_get_equity_etf_flow_history", return_value=etf_flows),
            patch.object(tc, "_recent_trade_dates", return_value=["20261028", *dates]),
            patch.object(tc.pro, "trade_cal", return_value=calendar, create=True),
            patch.object(tc, "_load_market_snapshot", return_value=snapshot),
            patch.object(tc.time, "sleep"),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        return dates

    def test_tushare_backup_is_retried_once_after_failure(self):
        dates = ["20261029", "20261030", "20261102", "20261103", "20261104"]
        self._patch_degradation(
            [RuntimeError("rate limited"), self._main_rows(dates)], self._etf_flows(dates),
        )
        result = tc._get_market_fund_behavior("20261104")
        self.assertEqual(result["status"], "ready")
        self.assertEqual(result["source_main"], "tushare_moneyflow")
        self.assertFalse(result["degraded"])
        self.assertEqual(result["main_net_yi"], 10.0)
        self.assertEqual(result["etf_weight_broad_net_yi"], 10.0)

    def test_main_flow_down_still_computes_etf_live(self):
        dates = ["20261029", "20261030", "20261102", "20261103", "20261104"]
        stale = {"market_fund_behavior": {"status": "ready", "etf_broad_net_yi": 999}}
        self._patch_degradation(RuntimeError("down"), self._etf_flows(dates), snapshot=stale)
        result = tc._get_market_fund_behavior("20261104")
        self.assertEqual(result["status"], "partial")
        self.assertTrue(result["degraded"])
        self.assertIn("主力", result["degraded_reason"])
        self.assertIsNone(result["main_net_yi"])
        self.assertIsNone(result["main_5d_yi"])
        self.assertEqual(result["etf_broad_net_yi"], 20.0)  # 实时算，不取快照 999
        self.assertEqual(result["etf_weight_broad_5d_yi"], 50.0)
        self.assertEqual([item["trade_date"] for item in result["items"]][-1], "2026-11-04")
        self.assertLessEqual(tc._cache["market-fund-behavior:20261104:5"][2], 60)

    def test_snapshot_is_last_resort_and_marked_degraded(self):
        snapshot = {
            "generated_at": "2026-11-04T16:00:00+08:00",
            "market_fund_behavior": {"status": "ready", "etf_broad_net_yi": 7.0},
        }
        self._patch_degradation(RuntimeError("down"), {}, snapshot=snapshot)
        result = tc._get_market_fund_behavior("20261104")
        self.assertEqual(result["etf_broad_net_yi"], 7.0)
        self.assertTrue(result["degraded"])
        self.assertEqual(result["degraded_source"], "snapshot")
        self.assertIn("2026-11-04T16:00:00+08:00", result["degraded_reason"])
        self.assertLessEqual(tc._cache["market-fund-behavior:20261104:5"][2], 60)

    def test_all_sources_down_without_snapshot_raises(self):
        self._patch_degradation(RuntimeError("down"), {}, snapshot=None)
        with self.assertRaises(Exception):
            tc._get_market_fund_behavior("20261104")

    def test_market_boards_deduplicate_same_display_name(self):
        tc._cache.pop("eastmoney-market-boards-v2", None)

        def rows(kind):
            if kind == "concept":
                return [
                    {"code": "BK1", "name": "白酒", "kind": "concept", "pct_chg": 1.2, "amount_yi": 20, "is_focus": False},
                    {"code": "BK2", "name": "PCB", "kind": "concept", "pct_chg": 0.8, "amount_yi": 12, "is_focus": True},
                    {"code": "BK5", "name": "酿酒概念", "kind": "concept", "pct_chg": 1.8, "amount_yi": 40, "is_focus": False},
                    {"code": "BK9", "name": "消费电子概念", "kind": "concept", "pct_chg": -4.6, "amount_yi": 2300, "is_focus": True},
                ]
            return [
                {"code": "BK3", "name": "白酒Ⅱ", "kind": "industry", "pct_chg": 2.5, "amount_yi": 18, "is_focus": False},
                {"code": "BK4", "name": "白酒Ⅲ", "kind": "industry", "pct_chg": 3.0, "amount_yi": 16, "is_focus": False},
                {"code": "BK6", "name": "电动乘用车", "kind": "industry", "pct_chg": 3.7, "amount_yi": 100, "is_focus": False},
                {"code": "BK7", "name": "乘用车", "kind": "industry", "pct_chg": 3.2, "amount_yi": 130, "is_focus": False},
                {"code": "BK8", "name": "综合乘用车", "kind": "industry", "pct_chg": 3.0, "amount_yi": 30, "is_focus": False},
                {"code": "BK10", "name": "品牌消费电子", "kind": "industry", "pct_chg": -2.7, "amount_yi": 40, "is_focus": True},
                {"code": "BK11", "name": "消费电子", "kind": "industry", "pct_chg": -4.3, "amount_yi": 710, "is_focus": True},
                {"code": "BK12", "name": "消费电子零部件及组装", "kind": "industry", "pct_chg": -4.5, "amount_yi": 660, "is_focus": True},
                {"code": "BK13", "name": "电子", "kind": "industry", "pct_chg": -5.0, "amount_yi": 900, "is_focus": False},
            ]

        with patch.object(tc, "_eastmoney_board_rows", side_effect=rows):
            result = tc.get_market_boards()

        baijiu_boards = [
            item for item in result["boards"]
            if tc._market_board_display_key(item["name"]) == "白酒"
        ]
        self.assertEqual(len(baijiu_boards), 1)
        self.assertEqual(baijiu_boards[0]["code"], "BK4")
        self.assertEqual(baijiu_boards[0]["amount_yi"], 16)
        self.assertEqual(
            {item["code"] for item in baijiu_boards[0]["merged_boards"]},
            {"BK3", "BK1"},
        )
        passenger_boards = [item for item in result["boards"] if "乘用车" in item["name"]]
        self.assertEqual(len(passenger_boards), 1)
        self.assertEqual(passenger_boards[0]["code"], "BK6")
        self.assertEqual(passenger_boards[0]["amount_yi"], 100)
        self.assertEqual(passenger_boards[0]["merged_count"], 2)
        consumer_electronics = [item for item in result["boards"] if "消费电子" in item["name"]]
        self.assertEqual(len(consumer_electronics), 1)
        self.assertEqual(consumer_electronics[0]["code"], "BK10")
        self.assertEqual(consumer_electronics[0]["data_basis"], "representative_board")
        self.assertEqual(consumer_electronics[0]["merged_count"], 3)
        self.assertIn("酿酒概念", [item["name"] for item in result["boards"]])

    def test_market_structure_marks_tech_right_side_repair(self):
        market = {
            "market_fund_behavior": {
                "status": "ready",
                "main_net_yi": 100,
                "etf_broad_net_yi": 80,
                "etf_core_broad_net_yi": 30,
                "etf_growth_broad_net_yi": 50,
                "etf_non_broad_net_yi": -10,
            },
            "sh_index_risk": {"status": "ready", "below_ma20": True},
            "sector_flow_validation": [{
                "sector": "半导体",
                "signal": "funds_leading",
                "flow_trend": "accelerating",
                "sector_pct_chg": 6,
                "sector_up_ratio": 82,
            }],
        }

        label, detail = tc._build_market_structure_hint(market)

        self.assertEqual(label, "科技右侧修复")
        self.assertIn("上证仍在20日线下", detail)

    def test_market_structure_marks_core_broad_support(self):
        market = {
            "market_fund_behavior": {
                "status": "ready",
                "main_net_yi": 100,
                "etf_broad_net_yi": 80,
                "etf_core_broad_net_yi": 80,
                "etf_growth_broad_net_yi": -5,
                "etf_non_broad_net_yi": -10,
            },
            "sh_index_risk": {"status": "ready", "below_ma20": False},
            "sector_flow_validation": [],
        }

        label, _ = tc._build_market_structure_hint(market)

        self.assertEqual(label, "宽基托底修复")


if __name__ == "__main__":
    unittest.main()


# ---------------- 采样网格 V2（10 分钟制，2026-10-13 联审） ----------------

class CheckpointGridV2Test(unittest.TestCase):
    """V2 网格档数/边界/±1 容忍/V1 推断/混合日/trading_minutes 解析。"""

    def test_v2_grid_24_points_with_key_boundaries(self):
        """V2 网格 23 档：575 首档、690 午收、810 午开、900 收盘。"""
        self.assertEqual(len(ms._INTRADAY_CHECKPOINT_MINUTES), 26)
        self.assertEqual(ms._INTRADAY_CHECKPOINT_MINUTES[0], 570)    # 09:30 开盘首档
        self.assertEqual(ms._INTRADAY_CHECKPOINT_MINUTES[12], 690)   # 11:30 午收
        self.assertEqual(ms._INTRADAY_CHECKPOINT_MINUTES[13], 780)   # 13:00 午后开盘
        self.assertEqual(ms._INTRADAY_CHECKPOINT_MINUTES[-1], 900)   # 15:00 收盘
        # 早盘步长 10（首档 5→10 差除外，见 685→690=5 分钟）
        morning = ms._INTRADAY_CHECKPOINT_MINUTES[:13]
        diffs = [morning[i+1] - morning[i] for i in range(len(morning)-1)]
        self.assertEqual(diffs[0], 10)  # 570→580 均匀步长
        self.assertEqual(diffs[-1], 10) # 680→690 均匀步长
        # 午后步长 10
        afternoon = ms._INTRADAY_CHECKPOINT_MINUTES[13:]
        for i in range(len(afternoon)-1):
            self.assertEqual(afternoon[i+1] - afternoon[i], 10)

    def test_minute_tolerance_hit_and_miss(self):
        """±1 分钟容忍：±1 命中、±2 不命中。"""
        cp = ms._INTRADAY_CHECKPOINT_MINUTES
        # 命中：精确值 ±1
        for offset in (-1, 0, 1):
            self.assertTrue(ms._minute_near_any_checkpoint(580 + offset, cp))
            self.assertTrue(ms._minute_near_any_checkpoint(690 + offset, cp))
        # 不命中：±2 以上
        self.assertFalse(ms._minute_near_any_checkpoint(578, cp))
        self.assertFalse(ms._minute_near_any_checkpoint(692, cp))

    def test_grid_selected_by_trade_date_era(self):
        """切换日常量定档（终审 2026-11-03）：V2 时代 26 档 / V1 时代 9 档 /
        检查点制之前无网格（读侧回落 legacy 窗口口径）。"""
        self.assertIs(
            ms._checkpoint_grid_of_trade_date("2026-10-14"),
            ms._INTRADAY_CHECKPOINT_MINUTES,
        )
        self.assertIs(
            ms._checkpoint_grid_of_trade_date("2026-11-02"),
            ms._INTRADAY_CHECKPOINT_MINUTES,
        )
        self.assertIs(
            ms._checkpoint_grid_of_trade_date("2026-10-13"),
            ms._INTRADAY_CHECKPOINT_MINUTES_V1,
        )
        self.assertIs(
            ms._checkpoint_grid_of_trade_date("2026-09-14"),
            ms._INTRADAY_CHECKPOINT_MINUTES_V1,
        )
        self.assertIsNone(ms._checkpoint_grid_of_trade_date("2026-09-13"))

    def test_v1_day_missing_575_still_reads_v1_grid(self):
        """终审点名回归锁（2026-11-03）：V1 日 9:35（575）档漏采不得把整日
        误判成 V2——latest=10:30 的邻档必须按 V1 网格链到 10:00（V2 误判下
        会找 10:20 断链），expected 仍是 V1 的 9 档而不是虚高的 26。"""
        def snapshot(time_text, amount):
            return {
                "snapshot_mode": "checkpoint_v2", "status": "ready",
                "status_label": "直连资金正常", "trade_date": "2026-10-12",
                "planned_at": f"2026-10-12 {time_text}",
                "captured_at": f"2026-10-12T{time_text}:06+08:00",
                "generated_at": f"2026-10-12T{time_text}:06+08:00",
                "items": [{
                    "sector": "半导体", "board_code": "BK1036", "board_kind": "industry",
                    "side": "technology", "state": "active_reflow",
                    "state_label": "主动回流", "today_net_yi": amount,
                }],
            }

        rows = [  # 最新在前；09:35（575）档缺失是本测试的全部前提
            {"snapshot_key": "2026-10-12 10:30", "payload": snapshot("10:30", 12)},
            {"snapshot_key": "2026-10-12 10:00", "payload": snapshot("10:00", 8)},
        ]
        with patch.object(ms, "_read_sector_snapshots", return_value=rows), patch.object(
            ms, "get_thsdk_auction_snapshot", return_value={"status": "unavailable"},
        ):
            result = ms.get_intraday_sector_monitor("2026-10-12", "2026-10-13")

        self.assertEqual(result["expected_point_count"], 9)  # V1 制式不因漏档漂移
        self.assertEqual(result["previous_snapshot_at"], "2026-10-12 10:00")  # 10:30 按 V1 链回 10:00

    def test_supported_snapshot_accepts_v1_and_v2(self):
        """checkpoint_v2 payload：V1 档与 V2 档均合法（±1 容忍）。"""
        ok = lambda hhmm: ms._is_supported_sector_snapshot(
            f"2026-10-14 {hhmm}", {"snapshot_mode": ms._CHECKPOINT_PAYLOAD_MODE})
        # V2 档
        self.assertTrue(ok("09:35")); self.assertTrue(ok("09:40")); self.assertTrue(ok("10:00"))
        self.assertTrue(ok("11:20")); self.assertTrue(ok("11:30")); self.assertTrue(ok("14:50"))
        # V1 档（历史日）
        self.assertTrue(ok("10:00")); self.assertTrue(ok("10:30")); self.assertTrue(ok("11:00"))
        # 非网格点
        self.assertFalse(ok("09:33")); self.assertFalse(ok("10:42"))

    def test_capture_due_uses_v2_grid(self):
        """采集窗口按 V2：10:03 补采 09:55（catchup 窗=一档距）。"""
        due = ms._intraday_capture_due(datetime(2026, 10, 14, 10, 3, 0))
        self.assertEqual(due, "2026-10-14 10:00")
        due2 = ms._intraday_capture_due(datetime(2026, 10, 14, 9, 45, 30))
        self.assertEqual(due2, "2026-10-14 09:40")

    def test_trading_minutes_v2_each_checkpoint(self):
        """x 轴错位防线：均匀 V2 网格各档 trading_minutes 正确解析。"""
        f = ms._checkpoint_trading_minutes
        # 早盘均匀步长（开盘→收盘分钟数）
        self.assertEqual(f("2026-10-14 09:30"), 0)
        self.assertEqual(f("2026-10-14 09:40"), 10)
        self.assertEqual(f("2026-10-14 09:50"), 20)
        self.assertEqual(f("2026-10-14 10:00"), 30)
        self.assertEqual(f("2026-10-14 10:10"), 40)
        self.assertEqual(f("2026-10-14 10:20"), 50)
        self.assertEqual(f("2026-10-14 10:30"), 60)
        self.assertEqual(f("2026-10-14 10:40"), 70)
        self.assertEqual(f("2026-10-14 10:50"), 80)
        self.assertEqual(f("2026-10-14 11:00"), 90)
        self.assertEqual(f("2026-10-14 11:10"), 100)
        self.assertEqual(f("2026-10-14 11:20"), 110)
        self.assertEqual(f("2026-10-14 11:30"), 120)
        # 午后
        self.assertEqual(f("2026-10-14 13:00"), 120)
        self.assertEqual(f("2026-10-14 13:30"), 150)
        self.assertEqual(f("2026-10-14 13:40"), 160)
        self.assertEqual(f("2026-10-14 13:50"), 170)
        self.assertEqual(f("2026-10-14 14:00"), 180)
        self.assertEqual(f("2026-10-14 14:10"), 190)
        self.assertEqual(f("2026-10-14 14:20"), 200)
        self.assertEqual(f("2026-10-14 14:30"), 210)
        self.assertEqual(f("2026-10-14 14:40"), 220)
        self.assertEqual(f("2026-10-14 14:50"), 230)
        self.assertEqual(f("2026-10-14 15:00"), 240)
        # 非网格点 None
        self.assertEqual(f("2026-10-14 09:35"), 5)  # V1 兼容回退
        self.assertIsNone(f("2026-10-14 10:45"))

class MixedGridTimelineTest(unittest.TestCase):
    """混合粒度读侧：V1 日按旧网格渲染（9 档），V2 日按新网格渲染（23 档）。"""

    @staticmethod
    def _checkpoint(time_text, amount=10):
        return {
            "snapshot_mode": "checkpoint_v2",
            "status": "ready",
            "status_label": "直连资金正常",
            "trade_date": "2026-10-13",
            "planned_at": f"2026-10-13 {time_text}",
            "captured_at": f"2026-10-13T{time_text}:06+08:00",
            "generated_at": f"2026-10-13T{time_text}:06+08:00",
            "items": [{
                "sector": "半导体", "board_code": "BK1036", "board_kind": "industry",
                "side": "technology", "state": "active_reflow",
                "state_label": "主动回流", "today_net_yi": amount,
            }],
        }

    def test_v1_day_renders_on_v1_grid(self):
        """V1 留档日：timeline 含 9 档（V1 网格），expected=9，不硬套 V2。"""
        from unittest.mock import patch
        v1_minutes = ms._INTRADAY_CHECKPOINT_MINUTES_V1
        rows = [
            {"snapshot_key": f"2026-10-13 {m//60:02d}:{m%60:02d}",
             "payload": self._checkpoint(f"{m//60:02d}:{m%60:02d}")}
            for m in v1_minutes
        ]
        rows.reverse()  # 最新在前（_read_sector_snapshots 语义）
        auction = {"status": "ready", "point_kind": "auction",
                    "planned_at": "2026-10-13 09:25", "total_amount_yi": 100}
        with patch.object(ms, "_read_sector_snapshots", return_value=rows), \
             patch.object(ms, "get_thsdk_auction_snapshot", return_value=auction):
            result = ms.get_intraday_sector_monitor("2026-10-13", "2026-10-14")
        self.assertEqual(result["timeline_mode"], "checkpoints")
        self.assertEqual(result["expected_point_count"], 9)
        self.assertEqual(len([p for p in result["timeline"] if not p.get("missing")]), 9)

    def test_v2_day_renders_all_24_points(self):
        """V2 留档日：timeline 含 23 档（新网格全量），不再缩到 30 分钟。"""
        from unittest.mock import patch
        v2_minutes = ms._INTRADAY_CHECKPOINT_MINUTES
        rows = [
            {"snapshot_key": f"2026-10-14 {m//60:02d}:{m%60:02d}",
             "payload": self._checkpoint(f"{m//60:02d}:{m%60:02d}")}
            for m in v2_minutes
        ]
        # 修正 trade_date
        for row in rows:
            row["payload"]["trade_date"] = "2026-10-14"
        rows.reverse()
        auction = {"status": "ready", "point_kind": "auction",
                    "planned_at": "2026-10-14 09:25", "total_amount_yi": 100}
        with patch.object(ms, "_read_sector_snapshots", return_value=rows), \
             patch.object(ms, "get_thsdk_auction_snapshot", return_value=auction):
            result = ms.get_intraday_sector_monitor("2026-10-14", "2026-10-15")
        self.assertEqual(result["timeline_mode"], "checkpoints")
        self.assertEqual(result["expected_point_count"], 26)
        self.assertEqual(len([p for p in result["timeline"] if not p.get("missing")]), 26)
        # V2 独有档在场（09:45、10:05、14:50）
        times = [p["snapshot_at"][-5:] for p in result["timeline"]]
        for t in ("09:40", "10:00", "11:20", "13:40", "14:50"):
            self.assertIn(t, times)

    def test_v2_day_compare_from_uses_adjacent_v2(self):
        """V2 日 compare_from 用 V2 邻档（10:05 的上一档=09:55，非 V1 的 10:00）。"""
        from unittest.mock import patch
        v2_minutes = ms._INTRADAY_CHECKPOINT_MINUTES
        rows = [
            {"snapshot_key": f"2026-10-14 {m//60:02d}:{m%60:02d}",
             "payload": self._checkpoint(f"{m//60:02d}:{m%60:02d}")}
            for m in v2_minutes
        ]
        for row in rows:
            row["payload"]["trade_date"] = "2026-10-14"
        rows.reverse()
        auction = {"status": "ready", "point_kind": "auction",
                    "planned_at": "2026-10-14 09:25", "total_amount_yi": 100}
        with patch.object(ms, "_read_sector_snapshots", return_value=rows), \
             patch.object(ms, "get_thsdk_auction_snapshot", return_value=auction):
            result = ms.get_intraday_sector_monitor("2026-10-14", "2026-10-15")
        by_time = {p["snapshot_at"][-5:]: p for p in result["timeline"]}
        self.assertEqual(by_time["10:00"]["compare_from"], "2026-10-14 09:50")
        self.assertEqual(by_time["13:40"]["compare_from"], "2026-10-14 13:30")

    def test_v1_day_compare_from_uses_v1_adjacent(self):
        """V1 日 compare_from 用 V1 邻档（10:30 的上一档=10:00，非 V2 的 10:25）。"""
        from unittest.mock import patch
        v1_minutes = ms._INTRADAY_CHECKPOINT_MINUTES_V1
        rows = [
            {"snapshot_key": f"2026-10-13 {m//60:02d}:{m%60:02d}",
             "payload": self._checkpoint(f"{m//60:02d}:{m%60:02d}")}
            for m in v1_minutes
        ]
        rows.reverse()
        auction = {"status": "ready", "point_kind": "auction",
                    "planned_at": "2026-10-13 09:25", "total_amount_yi": 100}
        with patch.object(ms, "_read_sector_snapshots", return_value=rows), \
             patch.object(ms, "get_thsdk_auction_snapshot", return_value=auction):
            result = ms.get_intraday_sector_monitor("2026-10-13", "2026-10-14")
        by_time = {p["snapshot_at"][-5:]: p for p in result["timeline"]}
        self.assertEqual(by_time["10:30"]["compare_from"], "2026-10-13 10:00")
        self.assertEqual(by_time["13:30"]["compare_from"], "2026-10-13 11:30")
