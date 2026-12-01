# -*- coding: utf-8 -*-
"""#22 埋伏·资金吸筹：震荡档纯度门（净额带）测试（2026-10-02 因子钻取驱动）。

两道门（PRD 10-02-s22-osc-purity）：
- 全局上限 MAX_NET5_YI=2.0：5日净额 ≥2亿 恒拒（任何档；基准缺失档位未知
  也拒——上限与档位无关）；
- 震荡下限 OSC_MIN_NET5_YI=1.0：仅 tag=震荡 时 5日净额 <1亿 拒（钱太少的
  温和吸筹在震荡市没有后续）；基准缺失=不猜档 → 下限不生效（不借邻日，
  screener-scan-integrity spec）。
档位单源 regime_stats.regime_of_date（沪深300 信号日涨跌幅四档，与 #17/
证据层同切法）；funnel 新增 net5_cap_removed / osc_floor_removed 两计数，
信息层（logger）保留被移除规模。

造数口径：bench 直灌 regime_stats._bench_cache（单源打桩，TTL 置新防真拉；
「基准缺失」用邻日在档、当日无档的字典——不借邻日即档位未知）；市场侧
（日历/资金流/日线面板/市值名称）全 mock。角色票构造为过全部既有判据
（入围线/两连进/连续性/散户交筹/机构占比/强度归一/位置门/市值带），
使带门用例的红因唯一指向净额带门语义未实现。
"""
import contextlib
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import fund_accumulation_screener as fa  # noqa: E402
import regime_stats  # noqa: E402

TD_ISO = "2026-09-28"
TD = "20260928"
# 11 个交易日（≥FLOW_WINDOW+1 即可，扫描取 head(LOOKBACK) 后用最后 6 根）
CAL = ["20260911", "20260914", "20260915", "20260916", "20260917",
       "20260921", "20260922", "20260923", "20260924", "20260925", TD]
FLOW_DATES = CAL[-5:]                     # 资金流窗（近5日）
PANEL_DATES = CAL[-6:]                    # K线窗（近5日+基期）
CLOSES = [10.0, 10.05, 10.1, 10.15, 10.2, 10.25]  # 当日+0.49%、5日+2.5%（位置门内）
ROLE = "600100"
ROLE_TS = f"{ROLE}.SH"
FILLERS = 4100  # 资金流填充票（主力净额 1 万 << 2000万入围线，不进候选；只过 4000 行闸）
MV = {ROLE_TS: {"name": "测试股份", "circ_mv": 100.0, "industry": "测试"}}


def _mains(net5_wan: float) -> list[float]:
    """5日主力净额序列（万元，旧→新）：和=net5_wan，today=60%/昨=30% 均>0，
    流入 4/5 日，全部过既有判据（市值 100亿→小票档 2000万入围线）。"""
    today = net5_wan * 0.60
    d4 = net5_wan * 0.30
    d3 = net5_wan * 0.15
    d2 = net5_wan * 0.10
    return [net5_wan - (today + d4 + d3 + d2), d2, d3, d4, today]


def _run_scan(net5_wan: float, bench: dict, *, break_yesterday: bool = False) -> dict:
    """单角色票全链扫描：市场侧全 mock，bench 直灌 _bench_cache。

    break_yesterday=True 时把昨日主力净额置 0（两连进失败）——锁「带门在
    既有判据之后」的次序：既有判据拒的票不进任何带门计数。
    """
    mains = _mains(net5_wan)
    if break_yesterday:
        mains[3] = 0.0
    flows = {
        d: {**{f"{j:06d}": {"main": 1.0} for j in range(FILLERS)},
            ROLE: {"main": mains[i], "sm": -1000.0, "elg": mains[i] * 0.6}}
        for i, d in enumerate(FLOW_DATES)
    }
    panel = pd.DataFrame({
        "ts_code": [ROLE_TS] * len(PANEL_DATES),
        "date": PANEL_DATES,
        "close": CLOSES,
        "amount": [200000.0] * len(PANEL_DATES),  # 千元：ratio=1000*today/200000 ≥12%
    })
    with contextlib.ExitStack() as stack:
        cal = pd.DataFrame({"cal_date": CAL, "is_open": [1] * len(CAL)})
        stack.enter_context(mock.patch.object(fa.tc.pro, "trade_cal",
                                              mock.Mock(return_value=cal)))
        stack.enter_context(mock.patch.object(fa.tc, "get_moneyflow_by_date",
                                              side_effect=lambda d: flows[str(d)]))
        stack.enter_context(mock.patch.object(fa, "_base_bulk_daily_panel",
                                              mock.Mock(return_value=panel)))
        stack.enter_context(mock.patch.object(fa, "bulk_mv_and_names",
                                              mock.Mock(return_value=MV)))
        # bench 单源直灌（TTL 置新 → _load_bench 不真拉 tushare）；
        # 基准缺失 = 字典非空但无当日档（邻日在档也不借 → 档位未知）
        stack.enter_context(mock.patch.object(regime_stats, "_bench_cache", dict(bench)))
        stack.enter_context(mock.patch.object(regime_stats, "_bench_cache_at", time.monotonic()))
        return fa.scan_fund_accumulation(TD)


# ---------- ① 扫描层：design.md 测试表 8 组用例 ----------

class OscPurityScanTest(unittest.TestCase):
    """震荡档纯度门在候选循环内的行为（既有判据之后、排序之前）。"""

    def test_osc_floor_removes_small_net5(self):
        """震荡档（bench=+0.5）net5=0.9亿：拒，osc_floor_removed=1。"""
        out = _run_scan(9000, {TD_ISO: 0.5})
        self.assertEqual(out["results"], [])
        self.assertEqual(out["funnel"]["candidates"], 1)
        self.assertEqual(out["funnel"]["matched"], 0)
        self.assertEqual(out["funnel"]["osc_floor_removed"], 1)
        self.assertEqual(out["funnel"]["net5_cap_removed"], 0)

    def test_osc_band_inside_kept(self):
        """震荡档 net5=1.5亿（带内 [1,2) 唯一正口袋）：入选。"""
        out = _run_scan(15000, {TD_ISO: 0.5})
        self.assertEqual([r["code"] for r in out["results"]], [ROLE])
        self.assertEqual(out["funnel"]["matched"], 1)
        self.assertEqual(out["funnel"]["osc_floor_removed"], 0)
        self.assertEqual(out["funnel"]["net5_cap_removed"], 0)

    def test_osc_cap_priority_over_floor_counting(self):
        """震荡档 net5=2.5亿：拒，计 net5_cap_removed（上限优先，不计下限）。"""
        out = _run_scan(25000, {TD_ISO: 0.5})
        self.assertEqual(out["results"], [])
        self.assertEqual(out["funnel"]["net5_cap_removed"], 1)
        self.assertEqual(out["funnel"]["osc_floor_removed"], 0)
        self.assertEqual(out["funnel"]["matched"], 0)

    def test_weak_regime_has_no_floor(self):
        """弱势档（bench=-0.5）net5=0.4亿：入选（正档无下限）。"""
        out = _run_scan(4000, {TD_ISO: -0.5})
        self.assertEqual([r["code"] for r in out["results"]], [ROLE])
        self.assertEqual(out["funnel"]["osc_floor_removed"], 0)

    def test_rally_regime_cap_still_applies(self):
        """普涨档（bench=+1.2）net5=2.5亿：拒（全局上限）。"""
        out = _run_scan(25000, {TD_ISO: 1.2})
        self.assertEqual(out["results"], [])
        self.assertEqual(out["funnel"]["net5_cap_removed"], 1)

    def test_bench_missing_floor_inactive(self):
        """基准缺失 net5=0.4亿：入选（下限不猜档）；不借邻日（邻日在档也不顶）。"""
        out = _run_scan(4000, {"2026-09-25": 0.3})  # 当日档缺失
        self.assertEqual([r["code"] for r in out["results"]], [ROLE])
        self.assertEqual(out["funnel"]["osc_floor_removed"], 0)

    def test_bench_missing_cap_active(self):
        """基准缺失 net5=2.5亿：拒（上限恒生效，与档位无关）。"""
        out = _run_scan(25000, {"2026-09-25": 0.3})
        self.assertEqual(out["results"], [])
        self.assertEqual(out["funnel"]["net5_cap_removed"], 1)

    def test_existing_criteria_reject_before_band_gate(self):
        """既有判据回归：两连进失败的票（net5=2.5亿在带外）照样拒，
        且不进任何带门计数——带门在既有判据之后。"""
        out = _run_scan(25000, {TD_ISO: 0.5}, break_yesterday=True)
        self.assertEqual(out["results"], [])
        self.assertEqual(out["funnel"]["matched"], 0)
        self.assertEqual(out["funnel"]["net5_cap_removed"], 0)
        self.assertEqual(out["funnel"]["osc_floor_removed"], 0)


# ---------- ② 纯规则：净额带门边界 ----------

class Net5BandGatePureTest(unittest.TestCase):
    def test_cap_boundary_inclusive(self):
        self.assertEqual(fa.net5_band_gate(2.0, "震荡"), "net5_cap")   # ≥ 含端点
        self.assertEqual(fa.net5_band_gate(2.0, None), "net5_cap")
        self.assertIsNone(fa.net5_band_gate(1.99, "震荡"))

    def test_floor_boundary_and_regime_coverage(self):
        self.assertIsNone(fa.net5_band_gate(1.0, "震荡"))              # 下限严格 <
        self.assertEqual(fa.net5_band_gate(0.99, "震荡"), "osc_floor")
        for tag in ("大跌", "弱势", "普涨"):                            # 正档无下限
            self.assertIsNone(fa.net5_band_gate(0.4, tag))
            self.assertEqual(fa.net5_band_gate(2.5, tag), "net5_cap")   # 上限恒效
        self.assertIsNone(fa.net5_band_gate(0.4, None))                # 缺档不猜
        self.assertEqual(fa.net5_band_gate(2.5, None), "net5_cap")

    def test_constants_pinned(self):
        self.assertEqual(fa.MAX_NET5_YI, 2.0)
        self.assertEqual(fa.OSC_MIN_NET5_YI, 1.0)


class PreregisteredExitClausesTest(unittest.TestCase):
    def test_exit_clauses_pinned_in_docstring(self):
        """预注册退出条款必须写死在门函数 docstring（PRD R2），不许口头放宽。"""
        doc = fa.net5_band_gate.__doc__ or ""
        self.assertIn("n≥30", doc)
        self.assertIn("回滚震荡下限", doc)   # ① 震荡带内票失效 → 回滚下限
        self.assertIn("复议上限", doc)       # ② 被上限移除的票转正 → 复议上限
        self.assertIn("仅记录", doc)         # ③ net_today 反向现象只记录不动判据


if __name__ == "__main__":
    unittest.main()
