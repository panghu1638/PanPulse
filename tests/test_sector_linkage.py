"""板块联动·传导榜测试：口径先于实现（2026-09-30 拍板，阶段一）。

口径备忘（与补涨卡位选股器的方法论对齐，见山1999 补涨框架）：
- 传导对是**板块级**（不是家族级——光模块→液冷这种信号聚到家族级会被抹掉）；
- 领涨板定义：当日 pct_chg >= +1.5%（有力度，过滤噪声微涨）；
- 补涨定义：滞后板在随后 1~3 个交易日（自身日历）内出现 pct_chg >= +1.5%；
- 补涨概率：条件概率 P(滞后板 T+1~T+3 出现 >=+1.5% | 领涨板当日 >=+1.5%)，
  不含当日——当日同涨是共振不是传导；
- 样本闸：领涨事件 n >= 8 才展示概率，不足只列关系（hot_money 胜率口径
  的思路，不拿薄样本出虚数）；互相关要求共同样本 >= 8；
- 滞后检出：滞后 0~3 日的互相关（共同日按位置对齐），取 |corr| 最大者，
  平局取更小滞后；lag 0 是共振，不进传导对；
- 方向不对称是常态（A 带动 B 不代表 B 带动 A），双向都算、按强度排序。

合成数据注意（写过一版自噬的教训）：领涨日 follower 必须有值（缺值会把
位置对齐的信号反转）；领涨日间隔必须不均匀（等间隔周期数据会让
B→A 方向出现等强度镜像相关，方向检测被周期性伪影污染）。

数据事实约束（2026-09-30 落库核查）：sector_radar_history 仅 36 个交易日
样本，窗口用 min(60, 可用样本数)。
"""
from __future__ import annotations

import math
import unittest


class LinkageCoreTests(unittest.TestCase):
    """纯计算层：滞后互相关 / 条件概率 / 样本闸。"""

    def setUp(self):
        import sector_linkage as sl

        self.sl = sl
        # 20 个交易日；领涨日间隔必须 > 滞后窗口上界 3（间隔 2 时相邻领涨日
        # 会落进彼此的 T+1~T+3 窗口，共振对照会被误计为真实命中——首版测试
        # 数据自噬的教训）。取间隔 5：{1,6,11,16}，4 个领涨事件。
        # A 领涨日 +3%，次日回落 0.2%，其余 -0.3%；
        # B 全天 0.1%，仅在 A 领涨次日 +2%（确定性传导）；
        # C 平滑正弦（对照）；R 与 A 当日共振但无后续（共振排除对照）。
        self.dates = [f"2026-09-{i:02d}" for i in range(1, 21)]
        lead_days = {1, 6, 11, 16}
        a: dict[str, float] = {}
        b: dict[str, float] = {}
        c: dict[str, float] = {}
        r: dict[str, float] = {}
        follow_days = {d + 1 for d in lead_days}
        for d in self.dates:
            day = int(d[-2:])
            if day in lead_days:
                a[d] = 3.0
            elif day in follow_days:
                a[d] = 0.2
            else:
                a[d] = -0.3
            b[d] = 2.0 if day in follow_days else 0.1
            c[d] = math.sin(day) * 0.5
            r[d] = 3.0 if day in lead_days else -0.3
        self.a, self.b, self.c, self.r = a, b, c, r

    def test_lag_detection_finds_b_after_a(self):
        """A 领涨后 B 次日补涨 → 滞后应为 1，相关显著为正。"""
        result = self.sl.cross_correlation(self.a, self.b, max_lag=3)
        self.assertIsNotNone(result)
        lag, corr, _ = result
        self.assertEqual(lag, 1, "确定性次日传导应检出滞后 1")
        self.assertGreater(corr, 0.5, "合成数据相关性应显著为正")

    def test_direction_asymmetry(self):
        """方向不对称：A→B 的最强相关应强于 B→A（B 不领先 A）。"""
        _, corr_ab, _ = self.sl.cross_correlation(self.a, self.b, max_lag=3)
        _, corr_ba, _ = self.sl.cross_correlation(self.b, self.a, max_lag=3)
        self.assertGreaterEqual(
            corr_ab, corr_ba, "A→B 方向应不弱于 B→A（方向不对称）"
        )

    def test_control_series_no_linkage(self):
        """C 序列与 A 无传导结构 → 相关应弱。"""
        _, corr, _ = self.sl.cross_correlation(self.a, self.c, max_lag=3)
        self.assertLess(abs(corr), 0.5, "对照序列不应检出强相关")

    def test_sample_gate_on_correlation(self):
        """共同样本 < 8 时互相关拒绝计算（返回 None）。"""
        short_a = dict(list(self.a.items())[:5])
        self.assertIsNone(
            self.sl.cross_correlation(short_a, self.b, max_lag=3),
            "共同样本不足应返回 None",
        )

    def test_window_shorter_than_lag(self):
        """样本比最大滞后还短时直接 None（防越界）。"""
        tiny = {f"d{i}": 1.0 for i in range(3)}
        self.assertIsNone(self.sl.cross_correlation(tiny, tiny, max_lag=3))

    def test_conditional_probability_excludes_same_day(self):
        """补涨概率不含当日：R 与 A 当日共振但无后续 → 概率应为 0。"""
        follow = self.sl.followup_rate(
            self.a, self.r, threshold=1.5, window=(1, 3), min_samples=4
        )
        self.assertIsNotNone(follow)
        n, prob = follow
        self.assertEqual(n, 4)
        self.assertAlmostEqual(prob, 0.0, places=6, msg="共振日不应计为传导")

    def test_conditional_probability_full_follow(self):
        """B 在 A 每个领涨日次日都补涨 → 概率 1.0。"""
        follow = self.sl.followup_rate(
            self.a, self.b, threshold=1.5, window=(1, 3), min_samples=4
        )
        self.assertIsNotNone(follow)
        n, prob = follow
        self.assertEqual(n, 4)
        self.assertAlmostEqual(prob, 1.0, places=6)

    def test_conditional_probability_sample_gate(self):
        """领涨样本 < min_samples：只给关系不给概率（None）。"""
        a2 = dict(list(self.a.items())[:6])  # 只有 2 个领涨日
        self.assertIsNone(
            self.sl.followup_rate(a2, self.b, threshold=1.5, window=(1, 3), min_samples=8)
        )

    def test_missing_days_pairwise_alignment(self):
        """缺日对齐：B 缺失两个补涨日后，概率按可观察样本正确下降。"""
        b_gapped = {
            d: v for d, v in self.b.items() if int(d[-2:]) not in (7, 17)
        }
        # 领涨日 6、16 的次日（7、17）被挖掉 → 可观察命中 2/4
        follow = self.sl.followup_rate(
            self.a, b_gapped, threshold=1.5, window=(1, 3), min_samples=4
        )
        n, prob = follow
        self.assertEqual(n, 4)
        self.assertAlmostEqual(prob, 0.5, places=6)

    def test_lag0_resonance_does_not_mask_true_lag1(self):
        """P0-1：共振+传导并存时，lag0 不得掩盖真实 T+1 传导。

        R 与 A 当日共振（同日 +3%）且 B 次日确定性补涨——首版实现从
        lag=0 取最优，lag0 共振通常更强，会把 best_lag 定在 0 → 调用方
        剔除该对，真传导被共振吞掉。正确行为：lag 搜索只走 1~3，
        lag0 仅作对照值返回（resonance_corr），A→B 应检出 lag=1。
        """
        lead_days = {1, 6, 11, 16}
        follow_days = {d + 1 for d in lead_days}
        r_linked: dict[str, float] = {}
        for d in self.dates:
            day = int(d[-2:])
            if day in lead_days:
                r_linked[d] = 3.0        # 与 A 当日共振
            elif day in follow_days:
                r_linked[d] = 2.0        # 且次日补涨（共振+传导并存）
            else:
                r_linked[d] = -0.3
        result = self.sl.cross_correlation(self.a, r_linked, max_lag=3)
        self.assertIsNotNone(result)
        lag, corr, _ = result
        self.assertGreaterEqual(lag, 1, "lag0 共振不得掩盖真实传导滞后")
        # 合成数据里 lag1 相关约 0.45（共振列同时抬高了方差分母），
        # 断言用 0.3：足以证明滞后结构被检出且显著为正，又不苛求合成强度
        self.assertGreater(corr, 0.3)

    def test_cross_correlation_returns_resonance_reference(self):
        """P0-1 附加：返回的第三位是 lag0 对照相关（可为负/弱），供展示层用。"""
        result = self.sl.cross_correlation(self.a, self.b, max_lag=3)
        self.assertIsNotNone(result)
        lag, corr, resonance = result
        self.assertEqual(lag, 1)
        # B 与 A 无同日结构 → lag0 对照应弱于真实滞后相关
        self.assertLess(resonance, corr)


class LinkageBuildTests(unittest.TestCase):
    """组装层：传导对构建（多板块序列 → 传导榜）。"""

    def _series(self):
        # 42 个交易日（跨月字符串排序仍保序），8 个领涨日，间隔 5
        # （> 滞后窗口上界 3，防相邻领涨日落进彼此 T+1~T+3 窗口的自污染）。
        dates = [f"2026-09-{i:02d}" for i in range(1, 31)] + [
            f"2026-10-{i:02d}" for i in range(1, 13)
        ]
        lead_days = {
            "2026-09-01", "2026-09-06", "2026-09-11", "2026-09-16",
            "2026-09-21", "2026-09-26", "2026-10-01", "2026-10-06",
        }
        follow_days = set()
        date_list = list(dates)
        for d in lead_days:
            idx = date_list.index(d)
            if idx + 1 < len(date_list):
                follow_days.add(date_list[idx + 1])
        a = {
            d: (3.0 if d in lead_days else 0.2 if d in follow_days else -0.3)
            for d in dates
        }
        b = {d: (2.0 if d in follow_days else 0.1) for d in dates}
        # N：交替噪声（与 A 无结构关系，等权对角阵最难造，交替序列够用）
        n_ = {d: (0.5 if i % 2 == 0 else -0.4) for i, d in enumerate(dates)}
        return {"A": a, "B": b, "N": n_}

    def test_build_pairs_filters_and_sorts(self):
        import sector_linkage as sl

        series = self._series()
        # B 的无条件基准：42 日里 8 个补涨日（任意 3 日窗命中率 < 0.5），
        # A 领涨后 B 命中率 1.0 → lift 显著为正，必然过 lift 闸。
        pairs = sl.build_conduction_pairs(series, threshold=1.5, max_lag=3, min_samples=8)
        self.assertTrue(pairs, "应至少检出 A→B")
        top = pairs[0]
        self.assertEqual(top["leader"], "A")
        self.assertEqual(top["follower"], "B")
        self.assertEqual(top["best_lag"], 1)
        self.assertIsNotNone(top["follow_prob"], "8 个领涨事件应给出概率")
        self.assertGreaterEqual(top["follow_prob"], 0.8)
        self.assertIn("baseline_prob", top, "条目须带基准概率供对照")
        self.assertGreaterEqual(
            top["follow_prob"] - top["baseline_prob"], 0.1,
            "lift 闸：条件概率须高出基准",
        )
        for p in pairs:
            # 互相关样本闸：能进榜的Pair共同样本必 >= 8
            self.assertGreaterEqual(p["n_samples"], 8)
            self.assertGreaterEqual(p["corr"], 0.5, "相关闸：弱关系不进榜")
            self.assertGreaterEqual(p["best_lag"], 1, "lag0 共振不进传导对")
            if p["follow_prob"] is not None:
                self.assertGreaterEqual(
                    p["follow_prob"] - p["baseline_prob"], 0.1,
                    "lift 闸：无传导增量的关系不进榜",
                )

    def test_observation_pairs_sorted_by_corr(self):
        """强相关观察区（follow_prob=None）按 corr 降序（2026-10-11 审查 P1）。

        旧排序键对所有候选统一取 -((prob or 0)-baseline)，无概率条目第一键
        退化为 +baseline（基率降序）——基率对观察区无质量含义，与列头
        「相关」语义相反：基率 0.805 的 BLOW（corr 0.773）会排在基率
        0.488 的 HIC（corr 1.0）前面。
        修法口径：无概率组内按 corr 降序（两观察对 corr 平局时按
        n_samples 多者优先，样本多的估计更可信）。
        """
        import sector_linkage as sl

        # 42 日、7 个领涨日（< MIN_LEAD_EVENTS=8 → follow_prob=None），
        # 间隔不均匀防等间隔周期伪影（同 _series 教训）。
        dates = [f"2026-09-{i:02d}" for i in range(1, 31)] + [
            f"2026-10-{i:02d}" for i in range(1, 13)
        ]
        lead_days = {
            "2026-09-02", "2026-09-07", "2026-09-13", "2026-09-19",
            "2026-09-26", "2026-10-03", "2026-10-10",
        }
        date_list = list(dates)
        follow_days = set()
        for d in lead_days:
            idx = date_list.index(d)
            if idx + 1 < len(date_list):
                follow_days.add(date_list[idx + 1])
        a = {d: (3.0 if d in lead_days else -0.2) for d in dates}
        others = [d for d in dates if d not in follow_days and d not in lead_days]

        def follower(step=None, partial=None):
            keep = set(list(follow_days)[:partial]) if partial else follow_days
            return {
                d: (2.6 if d in keep else 1.8
                    if (step and d in set(others[::step])) else 0.0)
                for d in dates
            }

        # STRONG：全跟 + 每 4 日额外脉冲 → corr 0.809、基率 0.756
        # WEAK：只跟前 4 个领涨次日（其余不跟）→ corr 0.725、基率 0.293
        # ——旧键第一序在 None 时退化为基率**升序**：WEAK 基率低被排前，
        # 把相关更强的 STRONG 压在后面，与观察区列头「相关」语义错位。
        strong = follower(step=4)
        weak = follower(partial=4)
        pairs = sl.build_conduction_pairs(
            {"A": a, "STRONG": strong, "WEAK": weak},
            threshold=1.5, max_lag=3, min_samples=8,
        )
        obs = [p for p in pairs if p["follow_prob"] is None]
        self.assertGreaterEqual(
            len(obs), 2, "应至少出现两条无概率观察对（A→STRONG / A→WEAK）",
        )
        # 核心断言：观察区内 corr 单调不增
        corrs = [p["corr"] for p in obs]
        self.assertEqual(corrs, sorted(corrs, reverse=True),
                         f"观察区须按 corr 降序，实际 {corrs}")
        # 定点：corr 更强的 STRONG 排前——旧键按基率升序会把 WEAK 排前
        pos = {p["follower"]: i for i, p in enumerate(obs)}
        self.assertIn("STRONG", pos)
        self.assertIn("WEAK", pos)
        self.assertLess(
            pos["STRONG"], pos["WEAK"],
            "corr 0.809 的 STRONG 应排在 corr 0.725 的 WEAK 前（不是按基率）",
        )
        # 有概率组不受影响：全数据（8 领涨日）时仍按 lift 排——复跑既有
        # test_build_pairs_filters_and_sorts 即覆盖，此处不重复。

    def test_lift_gate_blocks_market_beta(self):
        """lift 闸：普涨市共性不进榜——follower 任意日 3 日内必涨（基率 1.0），
        条件概率再高也只是行情，不是传导。"""
        import sector_linkage as sl

        dates = [f"2026-09-{i:02d}" for i in range(1, 31)] + [
            f"2026-10-{i:02d}" for i in range(1, 13)
        ]
        lead_days = {
            "2026-09-01", "2026-09-06", "2026-09-11", "2026-09-16",
            "2026-09-21", "2026-09-26", "2026-10-01", "2026-10-06",
        }
        a = {d: (3.0 if d in lead_days else 0.0) for d in dates}
        # X：每天都 +2%（基率 1.0，条件概率也是 1.0，lift=0）
        x = {d: 2.0 for d in dates}
        pairs = sl.build_conduction_pairs(
            {"A": a, "X": x}, threshold=1.5, max_lag=3, min_samples=8
        )
        for p in pairs:
            self.assertFalse(
                p["follower"] == "X",
                f"基率 1.0 的普涨板不应进传导榜：{p}",
            )

    def test_pair_corr_gate_blocks_noise(self):
        """相关闸：交替噪声与事件序列无结构关系，不得进榜。"""
        import sector_linkage as sl

        series = self._series()
        pairs = sl.build_conduction_pairs(series, threshold=1.5, max_lag=3, min_samples=8)
        for p in pairs:
            self.assertFalse(
                {p["leader"], p["follower"]} == {"A", "N"},
                f"噪声关系不应进榜：{p}",
            )

    def test_corr_gate_scales_with_sample_size(self):
        """P0-2：薄样本时相关闸更严——35 日下 corr=0.55 的对不得进榜，
        样本充足（60+）时 0.55 应放行。闸函数分段：n<40 → 0.6，
        n>=60 → 0.5，40~59 线性过渡。"""
        import sector_linkage as sl

        self.assertEqual(sl.corr_gate_for_n(35), 0.6)
        self.assertEqual(sl.corr_gate_for_n(20), 0.6)
        self.assertEqual(sl.corr_gate_for_n(60), 0.5)
        self.assertEqual(sl.corr_gate_for_n(100), 0.5)
        mid = sl.corr_gate_for_n(50)
        self.assertGreater(mid, 0.5)
        self.assertLess(mid, 0.6)


class LinkageGraphLayerTests(unittest.TestCase):
    """阶段二/三图谱层（P0-2/P0-3/P0-4 补测，2026-09-30 审查落地）。"""

    def test_family_edges_expose_common_samples_and_scaled_gate(self):
        """P1 可信度披露：家族边必须带共同样本数与当前样本联动闸。"""
        import sector_linkage as sl

        dates = [f"2026-08-{i:02d}" for i in range(1, 32)] + [
            f"2026-09-{i:02d}" for i in range(1, 5)
        ]
        values = [1.0 if i % 3 == 0 else -0.5 for i in range(len(dates))]
        series = {
            name: dict(zip(dates, values))
            for name in ("银行", "保险", "煤炭", "钢铁", "医药", "医疗", "军工", "航空")
        }
        result = sl.family_correlation_matrix(series)
        self.assertEqual(len(result["edges"]), 6)
        for edge in result["edges"]:
            self.assertEqual(edge["n_common"], len(dates))
            self.assertEqual(edge["gate"], sl.corr_gate_for_n(len(dates)))

    def test_t1_context_explains_empty_watch(self):
        """P1 信号时间线：T+1 空窗必须区分低涨幅与今日无数据。"""
        import sector_linkage as sl

        pairs = [
            {"leader": "L1", "follower": "F1", "follow_prob": 0.7},
            {"leader": "L2", "follower": "F2", "follow_prob": 0.7},
        ]
        context = sl.build_t1_context(pairs, {"L1": 0.8, "L2": None})
        self.assertEqual(context["status"], "empty")
        self.assertEqual(
            [leader["state"] for leader in context["leaders"]],
            ["below_threshold", "missing"],
        )
        self.assertIn("L1 +0.80%", context["reason"])
        self.assertIn("L2 今日无数据", context["reason"])

    def test_family_matrix_counts_boards_and_selects_qualified_families(self):
        """矩阵节点口径：成员板数≠覆盖天数；默认矩阵只收多板且样本达标的家族。"""
        from unittest.mock import patch

        import sector_family
        import sector_linkage as sl
        dates = [f"2026-09-{i:02d}" for i in range(1, 11)]
        series = {
            "煤炭": {d: 1.0 for d in dates[:8]},
            "钢铁": {d: 0.8 for d in dates[:8]},
            "黄金": {d: 0.6 for d in dates[:8]},
            "光模块": {d: -0.2 for d in dates},
            "服务器": {d: -0.1 for d in dates},
            "芯片": {d: 0.3 for d in dates[:9]},
            "PCB": {d: 0.2 for d in dates[:9]},
            "医疗": {d: 0.4 for d in dates[:8]},
            "创新药": {d: 0.5 for d in dates[:8]},
            "白酒": {d: 0.7 for d in dates[:7]},
            "食品": {d: 0.6 for d in dates[:7]},
            "军工": {d: 0.9 for d in dates[:8]},
        }
        with patch.object(sector_family, "family_of", side_effect=lambda name: {
            "煤炭": "资源周期", "钢铁": "资源周期", "黄金": "资源周期",
            "光模块": "通信算力", "服务器": "通信算力",
            "芯片": "半导体电子", "PCB": "半导体电子",
            "医疗": "医药医疗", "创新药": "医药医疗",
            "白酒": "消费白酒", "食品": "消费白酒",
            "军工": "军工航天",
        }[name]):
            result = sl.family_correlation_matrix(series)

        self.assertEqual(
            [(f["name"], f["n_boards"], f["coverage_days"]) for f in result["families"]],
            [
                ("资源周期", 3, 8),
                ("通信算力", 2, 10),
                ("半导体电子", 2, 9),
                ("医药医疗", 2, 8),
            ],
        )
        self.assertEqual(
            result["selection"],
            {
                "total": 6,
                "selected": 4,
                "omitted": 2,
                "eligibility": "成员板块≥2且覆盖日期≥8",
            },
        )

    def test_family_matrix_does_not_drop_qualified_families_at_sixteen(self):
        """去掉16个家族硬截断：所有多板、足样本家族都进入矩阵并按口径排序。"""
        from unittest.mock import patch

        import sector_family
        import sector_linkage as sl
        dates = [f"2026-09-{i:02d}" for i in range(1, 9)]
        mapping = {}
        series = {}
        for index in range(17):
            family = f"F{index:02d}"
            for board_index in range(2):
                board = f"{family}-B{board_index}"
                mapping[board] = family
                series[board] = {d: index + board_index * 0.1 for d in dates}
        with patch.object(sector_family, "family_of", side_effect=mapping.__getitem__):
            result = sl.family_correlation_matrix(series)

        self.assertEqual(len(result["families"]), 17)
        self.assertEqual(result["selection"]["selected"], 17)
        self.assertEqual([f["name"] for f in result["families"]], sorted(set(mapping.values())))

    def test_corr_shifts_sample_gate(self):
        """P0-3：窗口不足 45 日时 corr_shifts 必须为空且 notes 标注样本不足——
        近1/3窗口≈11点的皮尔逊噪声量级超过 ±0.10 列示线，输出全是随机波动。"""
        import sector_linkage as sl

        dates = [f"2026-09-{i:02d}" for i in range(1, 31)]
        series = {
            "S1": {d: 1.0 if i % 3 == 0 else -0.5 for i, d in enumerate(dates)},
            "S2": {d: 1.0 if i % 3 == 0 else -0.5 for i, d in enumerate(dates)},
            "S3": {d: -1.0 if i % 4 == 0 else 0.4 for i, d in enumerate(dates)},
            "S4": {d: 0.3 for d in dates},
        }
        result = sl.family_correlation_matrix(series)
        self.assertEqual(result["corr_shifts"], [], "薄样本下不得输出相关变化")
        self.assertTrue(
            any("样本不足" in n for n in result["notes"]),
            f"notes 应标注样本不足：{result['notes']}",
        )

    def test_linkage_graph_api_accepts_seat_days(self):
        """席位网络窗口是 API 契约，不只做前端本地截断。"""
        import inspect
        import stocks_api

        signature = inspect.signature(stocks_api.market_sector_linkage_graph)
        self.assertIn("seat_days", signature.parameters)
        default = signature.parameters["seat_days"].default
        self.assertEqual(getattr(default, "default", default), 10)

    def test_fund_flow_linkage_api_contract(self):
        """资金桑基 API 参数与业务入口一一对应。"""
        import inspect
        import stocks_api

        signature = inspect.signature(stocks_api.market_fund_flow_sector_linkage)
        self.assertEqual(signature.parameters["top_n"].default.default, 15)
        self.assertEqual(signature.parameters["mode"].default.default, "today")
        self.assertEqual(signature.parameters["max_lag"].default.default, 3)
        self.assertEqual(signature.parameters["mode"].annotation, "Literal['today', '5d']")

    def test_fund_flow_linkage_route_validates_and_passes_arguments(self):
        """路由层拒绝越界参数，合法请求完整透传业务函数。"""
        from unittest import mock

        from fastapi.testclient import TestClient

        import main
        import stocks_api

        client = TestClient(main.app, client=("127.0.0.1", 50000))
        for query in ("top_n=0", "top_n=31", "mode=week", "max_lag=0", "max_lag=6"):
            response = client.get(f"/api/stocks/market/fund-flow-sector-linkage?{query}")
            self.assertEqual(response.status_code, 422, query)

        expected = {"ready": True}
        with mock.patch.object(
            stocks_api.sector_linkage, "get_linkage_fund_flow", return_value=expected,
        ) as get_flow:
            response = client.get(
                "/api/stocks/market/fund-flow-sector-linkage"
                "?date=2026-10-23&top_n=20&mode=5d&max_lag=2"
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), expected)
        get_flow.assert_called_once_with(
            "2026-10-23", mode="5d", top_n=20, max_lag=2
        )

    def test_chain_nodes_expose_backend_family_mapping(self):
        """P1 数据驱动映射：链节点 families 必须来自 sector_family，不由前端硬编码。"""
        import sector_family
        import sector_linkage as sl

        dates = [f"2026-09-{i:02d}" for i in range(1, 15)]
        series = {
            "光通信模块": {d: 1.0 if i % 3 else -0.8 for i, d in enumerate(dates)},
            "CPO": {d: 1.0 if i % 3 else -0.8 for i, d in enumerate(dates)},
            "乘用车": {d: 0.2 for d in dates},
        }
        chains = sl.industry_chains(series)
        by_name = {
            node["name"]: node
            for chain in chains["chains"]
            for node in chain["nodes"]
        }
        self.assertEqual(by_name["光通信模块"]["families"], [sector_family.family_of("光通信模块")])
        self.assertEqual(by_name["乘用车"]["families"], [sector_family.family_of("乘用车")])
        self.assertEqual(by_name["乘用车"]["families"], ["汽车"])

    def test_asof_replay_excludes_future_snapshots(self):
        """P0-4：as_of 重放只用 as_of 之前的快照，未来数据不得泄漏。"""
        import sector_linkage as sl

        dates = [f"2026-09-{i:02d}" for i in range(1, 25)]
        series = {
            "S1": {d: 1.0 if i % 5 == 0 else -0.4 for i, d in enumerate(dates)},
            "S2": {d: 1.0 if i % 5 == 1 else -0.4 for i, d in enumerate(dates)},
            "S3": {d: 0.2 for d in dates},
            "S4": {d: -0.2 if i % 2 else 0.2 for i, d in enumerate(dates)},
        }
        # as_of=2026-09-15：15 日及之后的序列应被截断
        cut = "2026-09-15"
        replayed = sl._truncate_series_asof(series, cut)
        for name, s in replayed.items():
            future = [d for d in s if d >= cut]
            self.assertEqual(future, [], f"{name} 有未来数据泄漏：{future}")
        # 截断后仍保有 9/14 个样本
        self.assertEqual(len(replayed["S1"]), 14)

    def test_asof_graph_reads_all_layers_before_cutoff(self):
        """as_of 总入口必须把历史日传给数据读取层，席位层不得继续拿最新窗口。"""
        import sector_linkage as sl
        from unittest import mock

        dates = [f"2026-09-{i:02d}" for i in range(1, 15)]
        values = [1.0 if i % 3 else -0.8 for i in range(len(dates))]
        series = {
            "银行": dict(zip(dates, values)),
            "煤炭": dict(zip(dates, values)),
            "医药": dict(zip(dates, values)),
            "军工": dict(zip(dates, values)),
        }
        empty_seats = {"dates": [], "n_days": 10, "seats": [], "stocks": [], "links": [], "notes": []}

        with mock.patch.object(sl, "load_sector_pct_series", return_value=(series, dates)) as load, \
             mock.patch.object(
                 sl, "_load_latest_sector_pct", return_value={}
             ) as today_pct, \
             mock.patch.object(sl, "seat_network", return_value=empty_seats) as seats:
            graph = sl.get_linkage_graph("2026-09-15", seat_days=20)

        self.assertTrue(graph["as_of"])
        self.assertEqual(graph["as_of_date"], "2026-09-15")
        self.assertEqual(graph["trade_date"], "2026-09-14")
        self.assertEqual(graph["conduction"]["trade_date"], "2026-09-14")
        # 传导层 + 题材观察区层共用 loader（2026-10-09 起两次调用），
        # 断言升级：每次调用都必须带 before_date——任何层读未来数据都是泄漏
        self.assertEqual(load.call_count, 2)
        for call in load.call_args_list:
            self.assertEqual(call.kwargs.get("before_date"), "2026-09-15")
        today_pct.assert_called_once_with(before_date="2026-09-15")
        seats.assert_called_once_with(before_date="2026-09-15", days=20)

    def test_asof_graph_today_pct_uses_latest_ready_close_before_cutoff(self):
        """今日涨幅绕开10日覆盖闸；矩阵/边仍用覆盖闸后的历史序列。"""
        import json as jsonlib
        import sqlite3
        from unittest import mock

        import sector_linkage as sl

        history_dates = [f"2026-09-{day:02d}" for day in range(21, 31)]
        stable_series = {
            "农业种植": 0.4,
            "粮食概念": 0.3,
            "银行": 0.2,
            "保险": 0.2,
            "煤炭": -0.1,
            "钢铁": -0.1,
            "医药": 0.3,
            "医疗": 0.3,
        }
        rows: list[tuple[str, str, str]] = []
        for trade_date in history_dates:
            payload = jsonlib.dumps({
                "items": [
                    {"sector": name, "pct_chg": pct}
                    for name, pct in stable_series.items()
                ]
            }, ensure_ascii=False)
            rows.append((trade_date, "ready", payload))
        # 10/09 动态种植系首日出现；10/10 是未来数据，重放不得读取。
        rows.append((
            "2026-10-09", "ready",
            jsonlib.dumps({
                "items": [
                    {"sector": "种植业", "pct_chg": 5.84},
                    {"sector": "粮食概念", "pct_chg": 3.96},
                    {"sector": "银行", "pct_chg": 0.2},
                    {"sector": "煤炭", "pct_chg": -0.1},
                    {"sector": "医药", "pct_chg": 0.3},
                ]
            }, ensure_ascii=False),
        ))
        rows.append((
            "2026-10-10", "ready",
            jsonlib.dumps({"items": [{"sector": "种植业", "pct_chg": 9.99}]})
        ))
        rows.append((
            "2026-10-11", "partial",
            jsonlib.dumps({"items": [{"sector": "种植业", "pct_chg": 8.0}]})
        ))

        def make_conn():
            conn = sqlite3.connect(":memory:")
            conn.execute(
                """CREATE TABLE sector_radar_history (
                       trade_date TEXT, snapshot_key TEXT, status TEXT,
                       payload TEXT
                   )"""
            )
            conn.executemany(
                "INSERT INTO sector_radar_history VALUES (?,'close',?,?)", rows
            )
            return conn

        with mock.patch.object(sl, "_statistical_sectors", None), \
             mock.patch.object(sl, "get_conn", side_effect=make_conn), \
             mock.patch.object(sl, "seat_network", return_value={}) as seats, \
             mock.patch.object(sl, "_build_theme_payload", return_value={}):
            self.assertEqual(
                sl._load_latest_sector_pct(), {"种植业": 9.99}
            )
            series, _ = sl.load_sector_pct_series(before_date="2026-10-10")
            baseline = sl.family_correlation_matrix(series)
            graph = sl.get_linkage_graph("2026-10-10", seat_days=10)

        by_name = {item["name"]: item for item in graph["matrix"]["families"]}
        self.assertEqual(graph["trade_date"], "2026-10-09")
        self.assertEqual(by_name["种植业"]["pct_today"], 4.9)
        self.assertEqual(graph["matrix"]["diffusion_pct"], 75.0)
        self.assertEqual(graph["matrix"]["matrix"], baseline["matrix"])
        self.assertEqual(graph["matrix"]["edges"], baseline["edges"])
        seats.assert_called_once_with(before_date="2026-10-10", days=10)

    def test_latest_graph_computes_conduction_pairs_once(self):
        """最新图谱冷缓存路径只做一次传导计算，不重复扫 O(N²) 候选。"""
        import sector_linkage as sl
        from unittest import mock

        dates = [f"2026-09-{i:02d}" for i in range(1, 15)]
        series = {
            "银行": dict(zip(dates, [0.2] * len(dates))),
            "煤炭": dict(zip(dates, [0.1] * len(dates))),
        }
        sl._linkage_cache.clear()
        sl._graph_cache.clear()
        with mock.patch.object(sl, "load_sector_pct_series", return_value=(series, dates)) as load, \
             mock.patch.object(sl, "build_conduction_pairs", return_value=[]) as build_pairs, \
             mock.patch.object(sl, "seat_network", return_value={}), \
             mock.patch.object(
                 sl, "_load_latest_sector_pct", return_value={}
             ) as today_pct, \
             mock.patch.object(sl, "_load_theme_series", return_value=({}, [])), \
             mock.patch.object(sl, "persist_graph_cache", return_value=False):
            graph = sl.get_linkage_graph()

        self.assertEqual(graph["trade_date"], "2026-09-14")
        load.assert_called_once_with()
        today_pct.assert_called_once_with()
        build_pairs.assert_called_once_with(series)
        sl._linkage_cache.clear()
        sl._graph_cache.clear()

    def test_asof_loaders_query_before_requested_date(self):
        """SQL 层直接取 as_of 前窗口，不做「最新窗口再截断」的伪回放。"""
        import json as jsonlib
        import sqlite3
        from datetime import date, timedelta
        from unittest import mock

        import sector_linkage as sl

        all_dates = [(date(2026, 7, 22) + timedelta(days=i)).isoformat() for i in range(65)]
        cutoff = "2026-09-23"
        expected_dates = [d for d in all_dates if d < cutoff][-60:]
        payload = jsonlib.dumps({"items": [{"sector": "银行", "pct_chg": 1.2}]}, ensure_ascii=False)

        def make_sector_conn():
            conn = sqlite3.connect(":memory:")
            conn.execute(
                "CREATE TABLE sector_radar_history ("
                "trade_date TEXT, snapshot_key TEXT, status TEXT, payload TEXT)"
            )
            conn.executemany(
                "INSERT INTO sector_radar_history VALUES (?,?,?,?)",
                [(d, "close", "ready", payload) for d in all_dates],
            )
            return conn

        def make_seat_conn():
            conn = sqlite3.connect(":memory:")
            conn.execute(
                "CREATE TABLE dragon_tiger_records ("
                "trade_date TEXT, seat TEXT, ts_code TEXT, stock_name TEXT,"
                "industry TEXT, net_yi REAL, period TEXT)"
            )
            conn.executemany(
                "INSERT INTO dragon_tiger_records VALUES (?,?,?,?,?,?,?)",
                [
                    ("2026-09-20", "沪股通专用", "600000.SH", "浦发银行", "银行", 1.2, "当日榜"),
                    ("2026-09-25", "沪股通专用", "600000.SH", "浦发银行", "银行", 9.9, "当日榜"),
                ],
            )
            return conn

        with mock.patch.object(sl, "_statistical_sectors", None), \
             mock.patch.object(sl, "get_conn", side_effect=make_sector_conn):
            _, dates = sl.load_sector_pct_series(before_date=cutoff)
        self.assertEqual(dates, expected_dates)

        with mock.patch.object(sl, "get_conn", side_effect=make_seat_conn):
            seats = sl.seat_network(before_date=cutoff)
        self.assertEqual(seats["dates"], ["2026-09-20"])

    def test_persist_graph_cache_writes_payload_for_allowed_trade_date(self):
        """P0-4：最新可写交易日图谱缓存必须落库，供审计回溯。"""
        import json as jsonlib
        import sqlite3
        import tempfile
        from unittest import mock

        import sector_linkage as sl

        graph = {"trade_date": "2026-09-30", "as_of": False, "pairs": []}
        with tempfile.TemporaryDirectory() as directory:
            db_path = f"{directory}/linkage.db"

            def get_conn():
                return sqlite3.connect(db_path)

            with mock.patch.object(sl, "get_conn", side_effect=get_conn), \
                 mock.patch.object(sl.tc, "may_persist_trade_date", return_value=True):
                self.assertTrue(sl.persist_graph_cache("2026-09-30", graph))

            with sqlite3.connect(db_path) as conn:
                trade_date, payload = conn.execute(
                    "SELECT trade_date, payload FROM sector_linkage_graph_cache"
                ).fetchone()

        self.assertEqual(trade_date, "2026-09-30")
        self.assertEqual(jsonlib.loads(payload), graph)

    def test_persist_graph_cache_rejects_non_writable_trade_date(self):
        """历史/非最新档不得写图谱缓存，避免重写审计事实。"""
        import sqlite3
        import tempfile
        from unittest import mock

        import sector_linkage as sl

        with tempfile.TemporaryDirectory() as directory:
            db_path = f"{directory}/linkage.db"

            def get_conn():
                return sqlite3.connect(db_path)

            with mock.patch.object(sl, "get_conn", side_effect=get_conn), \
                 mock.patch.object(sl.tc, "may_persist_trade_date", return_value=False):
                self.assertFalse(sl.persist_graph_cache("2026-09-29", {"trade_date": "2026-09-29"}))

            with sqlite3.connect(db_path) as conn:
                tables = conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()

        self.assertNotIn("sector_linkage_graph_cache", [row[0] for row in tables])

    def test_family_and_chain_edges_use_sample_scaled_corr_gate(self):
        """35 日窗口下 corr≈0.53 不得建家族边/标产业链验证边。"""
        import sector_linkage as sl

        dates = [f"2026-08-{i:02d}" for i in range(1, 32)] + [
            f"2026-09-{i:02d}" for i in range(1, 5)
        ]
        # 基准 27 天同向 / 8 天反向；其余家族各翻转 8 个互不重叠的正向外，
        # 两两相关最高约 0.54，位于固定 0.45 假阳性区、低于薄样本 0.60 闸。
        base = [1.0 if i < 27 else -1.0 for i in range(len(dates))]
        def flipped(start: int) -> list[float]:
            values = list(base)
            for i in range(start, start + 8):
                values[i] = -values[i]
            return values

        series = {
            "银行": dict(zip(dates, base)),
            "煤炭": dict(zip(dates, flipped(0))),
            "医药": dict(zip(dates, flipped(8))),
            "军工": dict(zip(dates, flipped(16))),
        }

        matrix = sl.family_correlation_matrix(series)
        self.assertEqual(matrix["edges"], [], f"薄样本固定 0.45 闸建了假边：{matrix['edges']}")

        chains = sl.industry_chains({
            "光通信模块": dict(zip(dates, base)),
            "CPO": dict(zip(dates, flipped(0))),
        })
        edge = chains["chains"][0]["edges"][0]
        self.assertFalse(edge["verified"], f"薄样本固定 0.35 闸误标验证边：{edge}")


class MechanismLabelTests(unittest.TestCase):
    """机制三类标签（外部审查 P2 采纳，2026-09-30 拍板）。"""

    def test_same_chain_labels_industry(self):
        """同链种子的两个成员 → mechanism='industry'，带链名。"""
        import sector_linkage as sl

        m = sl.mechanism_of("光通信模块", "液冷服务器")
        self.assertEqual(m["type"], "industry")
        self.assertEqual(m["chain"], "算力链")

    def test_same_family_or_basket_labels_style(self):
        """同家族（sector_family 规则）或同风格篮子 → mechanism='style'。

        注意链优先：链内成员对（如 煤炭×石油 同在资源链）标 industry，
        本用例选**不在任何链种子内**的同家族/同篮子对。
        """
        import sector_linkage as sl

        # 同家族不同链：消费电子/PCB 都归半导体电子家族，均不在链种子
        m1 = sl.mechanism_of("消费电子", "PCB")
        self.assertEqual(m1["type"], "style")
        self.assertEqual(m1.get("family"), "半导体电子")
        # 同科技篮子（不同家族、不在链）：机器人/半导体
        m2 = sl.mechanism_of("机器人", "半导体")
        self.assertEqual(m2["type"], "style")
        self.assertEqual(m2.get("basket"), "technology")
        # 链优先回归：煤炭/石油同在资源链 → industry 不是 style
        m3 = sl.mechanism_of("煤炭", "石油")
        self.assertEqual(m3["type"], "industry")

    def test_unrelated_labels_other(self):
        """无链/家族/篮子关系 → mechanism='other'。"""
        import sector_linkage as sl

        m = sl.mechanism_of("光通信模块", "煤炭")
        self.assertEqual(m["type"], "other")

    def test_pairs_carry_mechanism(self):
        """build_conduction_pairs 每条目附带 mechanism 字段。"""
        import sector_linkage as sl

        dates = [f"2026-09-{i:02d}" for i in range(1, 31)] + [
            f"2026-10-{i:02d}" for i in range(1, 13)
        ]
        lead_days = {
            "2026-09-01", "2026-09-06", "2026-09-11", "2026-09-16",
            "2026-09-21", "2026-09-26", "2026-10-01", "2026-10-06",
        }
        follow_days = set()
        date_list = list(dates)
        for d in lead_days:
            idx = date_list.index(d)
            if idx + 1 < len(date_list):
                follow_days.add(date_list[idx + 1])
        a = {d: (3.0 if d in lead_days else 0.2 if d in follow_days else -0.3) for d in dates}
        b = {d: (2.0 if d in follow_days else 0.1) for d in dates}
        pairs = sl.build_conduction_pairs({"A": a, "B": b}, threshold=1.5, max_lag=3, min_samples=8)
        self.assertTrue(pairs)
        for p in pairs:
            self.assertIn("mechanism", p, "传导对须带机制标签")
            self.assertIn(p["mechanism"]["type"], ("industry", "style", "other"))


class PhaseContextTests(unittest.TestCase):
    """情绪 phase 分桶传导上下文（P1-1，market_pulse_history 数据闲置激活）。"""

    def test_phase_context_structure(self):
        """phase_context 含当前 phase、窗口内各 phase 天数与过闸对数。"""
        import sector_linkage as sl

        ctx = sl.build_phase_context(
            pairs=[],
            window_dates=["2026-09-28", "2026-09-29", "2026-09-30"],
            pulse_by_date={
                "2026-09-28": "退潮期",
                "2026-09-29": "修复期",
                "2026-09-30": "混沌期",
            },
        )
        self.assertEqual(ctx["current_phase"], "混沌期")
        self.assertEqual(ctx["days_in_window"], {"退潮期": 1, "修复期": 1, "混沌期": 1})
        # 无 pulse 记录的日期计 unknown
        ctx2 = sl.build_phase_context(
            pairs=[], window_dates=["2026-09-28", "2026-12-31"], pulse_by_date={}
        )
        self.assertEqual(ctx2["days_in_window"].get("unknown"), 2)
        self.assertIsNone(ctx2["current_phase"])

    def test_pairs_by_phase_counted(self):
        """过闸对按领涨事件日的 phase 归桶统计——传导对发生在哪个情绪段。"""
        import sector_linkage as sl

        # 构造一对领涨事件全落在修复期的传导对
        dates = [f"2026-09-{i:02d}" for i in range(1, 31)]
        lead_days = {"2026-09-01", "2026-09-06", "2026-09-11", "2026-09-16",
                     "2026-09-21", "2026-09-26"}
        follow_days = {d[:-2] + f"{int(d[-2:]) + 1:02d}" for d in lead_days}
        a = {d: (3.0 if d in lead_days else 0.2 if d in follow_days else -0.3) for d in dates}
        b = {d: (2.0 if d in follow_days else 0.1) for d in dates}
        pairs = sl.build_conduction_pairs({"A": a, "B": b}, threshold=1.5, max_lag=3, min_samples=8)
        self.assertTrue(pairs)
        # 领涨事件全在 2026-09-01~26 → 全计修复期
        pulse = {d: "修复期" for d in dates}
        ctx = sl.build_phase_context(pairs=pairs, window_dates=dates, pulse_by_date=pulse)
        self.assertGreaterEqual(ctx["pairs_by_phase"].get("修复期", 0), 1)


class T1WatchTests(unittest.TestCase):
    """T+1 传导候选名单（P1-2：今日领涨确立板 × 传导榜 → 明日盯板作战单）。"""

    def test_leader_triggered_today_lists_followers(self):
        """leader 今日超阈 → 其传导 follower 进 T+1 观察名单，带概率与滞后。"""
        import sector_linkage as sl

        pairs = [
            {"leader": "L1", "follower": "F1", "best_lag": 1, "corr": 0.7,
             "follow_prob": 0.7, "baseline_prob": 0.4, "n_lead_events": 10,
             "mechanism": {"type": "industry", "chain": "算力链"}},
            {"leader": "L2", "follower": "F2", "best_lag": 2, "corr": 0.6,
             "follow_prob": 0.6, "baseline_prob": 0.5, "n_lead_events": 8,
             "mechanism": {"type": "style", "basket": "defense"}},
        ]
        # L1 今日 +2.1%（超阈确立），L2 今日 +0.8%（未确立）
        watch = sl.build_t1_watch(pairs, today_pct={"L1": 2.1, "L2": 0.8})
        self.assertEqual(len(watch), 1)
        entry = watch[0]
        self.assertEqual(entry["leader"], "L1")
        self.assertEqual(entry["follower"], "F1")
        self.assertEqual(entry["lag"], 1)
        self.assertEqual(entry["mechanism"]["type"], "industry")

    def test_no_trigger_empty_watch(self):
        """无 leader 今日确立 → 空名单（空窗是信号，不是错误）。"""
        import sector_linkage as sl

        pairs = [{"leader": "L1", "follower": "F1", "best_lag": 1, "corr": 0.7,
                  "follow_prob": 0.7, "baseline_prob": 0.4, "n_lead_events": 10,
                  "mechanism": {"type": "other"}}]
        watch = sl.build_t1_watch(pairs, today_pct={"L1": -0.5})
        self.assertEqual(watch, [])

    def test_watch_sorted_by_prob(self):
        """多条候选按补涨概率降序。"""
        import sector_linkage as sl

        pairs = [
            {"leader": "L1", "follower": "F1", "best_lag": 1, "corr": 0.6,
             "follow_prob": 0.6, "baseline_prob": 0.5, "n_lead_events": 8,
             "mechanism": {"type": "other"}},
            {"leader": "L2", "follower": "F2", "best_lag": 1, "corr": 0.7,
             "follow_prob": 0.8, "baseline_prob": 0.4, "n_lead_events": 10,
             "mechanism": {"type": "other"}},
        ]
        watch = sl.build_t1_watch(pairs, today_pct={"L1": 2.0, "L2": 3.0})
        self.assertEqual([w["follower"] for w in watch], ["F2", "F1"])


class ThemeWatchTests(unittest.TestCase):
    """临时题材观察区（2026-10-09 拍板：厄尔尼诺/红果短剧式短线题材进图谱，
    永不进 60 日传导统计）。

    背景事实：雷达宇宙是动态热度榜——影视概念/种植业等题材代理板在题材
    爆发当日（2026-10-09）才进宇宙，序列只有 1 天，60 日统计口径完全
    不适用；板块退出宇宙本身是题材退潮的天然信号。观察区只做窗口内
    展示：累计涨幅/在场天数/今日状态，不做概率不给信号。
    """

    def _series(self):
        """两题材三代理：10-09 进宇宙，10-10~13 演化。"""
        import sector_linkage as sl

        dates = ["2026-09-30", "2026-10-08", "2026-10-09", "2026-10-10",
                 "2026-10-11", "2026-10-12", "2026-10-13"]
        series = {
            # 老板块（窗口前就在）：对照，题材窗口外的数据不计入
            "银行": {d: 0.2 for d in dates},
            # 影视概念：10-09 爆发 +5.37，后续两日冲高
            "影视概念": {"2026-10-09": 5.37, "2026-10-10": 2.1,
                        "2026-10-11": 1.0, "2026-10-12": -0.5, "2026-10-13": 0.3},
            # 谷子经济：10-09 启动后次日就退潮
            "谷子经济": {"2026-10-09": 3.7, "2026-10-10": 0.5,
                        "2026-10-11": -1.2, "2026-10-12": -2.0, "2026-10-13": -1.0},
            # 种植业：10-09 进宇宙后第三日退出（退潮信号）
            "种植业": {"2026-10-09": 5.84, "2026-10-10": 1.2, "2026-10-11": 0.4},
        }
        return series, dates

    def test_theme_window_metrics(self):
        """窗口累计涨幅只计 since 之后；在场天数=窗口内首见至今。"""
        import sector_linkage as sl

        series, dates = self._series()
        themes = sl.build_theme_watch(series, dates)
        by_name = {t["name"]: t for t in themes["themes"]}
        self.assertIn("红果短剧", by_name)
        hongguo = by_name["红果短剧"]
        proxy = {p["name"]: p for p in hongguo["proxies"]}
        # 影视概念窗口累计 = 5.37+2.1+1.0-0.5+0.3 = 8.27（09-30/10-08 不存在，天然不计）
        self.assertAlmostEqual(proxy["影视概念"]["cum_pct"], 8.27, places=6)
        # 在场天数：10-09 首见至 10-13，5 个快照日
        self.assertEqual(proxy["影视概念"]["days_in_window"], 5)
        self.assertEqual(proxy["影视概念"]["joined"], "2026-10-09")

    def test_proxy_exit_universe_flags_ended(self):
        """代理板退出宇宙（最新快照无数据）→ 退潮标注，不报错。"""
        import sector_linkage as sl

        series, dates = self._series()
        themes = sl.build_theme_watch(series, dates)
        by_name = {t["name"]: t for t in themes["themes"]}
        ernie = by_name["厄尔尼诺"]
        proxy = {p["name"]: p for p in ernie["proxies"]}
        self.assertFalse(proxy["种植业"]["in_universe"])
        # 仍在窗口内但已退出宇宙：退潮信号
        self.assertEqual(proxy["种植业"]["status"], "exited")

    def test_theme_status_active_when_proxy_surging(self):
        """代理板今日仍超 +1.5% → 题材 active。"""

        series, dates = self._series()
        import sector_linkage as sl

        themes = sl.build_theme_watch(series, dates)
        # 10-13（最后快照日）：影视 +0.3、谷子 -1.0 → 无超阈 → 非 active
        self.assertNotEqual(
            {t["name"]: t for t in themes["themes"]}["红果短剧"]["status"], "active"
        )
        # 改造数据让最后日影视 +2.0 → active
        series["影视概念"]["2026-10-13"] = 2.0
        themes2 = sl.build_theme_watch(series, dates)
        self.assertEqual(
            {t["name"]: t for t in themes2["themes"]}["红果短剧"]["status"], "active"
        )

    def test_themes_sorted_by_status_then_sessions(self):
        """正式题材按状态权重排（2026-10-11 审查 P2-2）。

        登记顺序原样输出时死题材会压住 active 新题材；排序口径与状态
        语义一致：active > cooling > pending > exited > expired
        （正在动 > 在场未动 > 前瞻未启动 > 代理全掉榜 > 超时），
        同状态按 sessions 降序（观察轨迹长者先看）。
        注意：win_dates 取全局快照日（since 之后），拉长 dates 会把所有
        早 since 题材一起拉满——expired 态难以与其他态共存于同一数据集，
        用 pending（since 晚于最后快照日）替代构造四态。
        """
        import sector_linkage as sl

        series, dates = self._series()
        series["影视概念"]["2026-10-13"] = 2.0   # 红果短剧 → active
        # 谷子经济 10-13 仍在场（-1.0 未超阈）→ 独立题材「谷子」cooling
        specs = [
            # 登记顺序故意反着放：死的/未动的在前、active 在后
            {"name": "厄尔尼诺", "since": "2026-10-08", "trigger": "t",
             "proxies": ["种植业"], "source": "manual"},       # → exited
            {"name": "前瞻题材", "since": "2026-10-20", "trigger": "t",
             "proxies": ["影视概念"], "source": "manual"},     # → pending
            {"name": "谷子", "since": "2026-10-08", "trigger": "t",
             "proxies": ["谷子经济"], "source": "manual"},     # → cooling
            {"name": "红果短剧", "since": "2026-10-08", "trigger": "t",
             "proxies": ["影视概念"], "source": "manual"},     # → active
        ]
        themes = sl.build_theme_watch(series, dates, specs)
        names = [t["name"] for t in themes["themes"]]
        by_status = {t["name"]: t["status"] for t in themes["themes"]}
        self.assertEqual(by_status["厄尔尼诺"], "exited")
        self.assertEqual(by_status["前瞻题材"], "pending")
        self.assertEqual(by_status["谷子"], "cooling")
        self.assertEqual(by_status["红果短剧"], "active")
        # 状态权重序：active 最前，exited 垫底；cooling > pending > exited
        self.assertEqual(names[0], "红果短剧")
        self.assertEqual(names[-1], "厄尔尼诺")
        self.assertEqual(
            names, ["红果短剧", "谷子", "前瞻题材", "厄尔尼诺"],
            f"须按 active>cooling>pending>exited 排，实际 {names}",
        )

    def test_theme_expired_after_max_sessions(self):
        """窗口超上限交易日仍不死 → expired（题材观察区有时限）。"""
        import sector_linkage as sl

        series, dates = self._series()
        # 拉长窗口到 16 日（超 _THEME_MAX_SESSIONS=15）
        long_dates = [f"2026-11-{i:02d}" for i in range(1, 17)]
        dates = dates + long_dates
        for name in ("影视概念", "谷子经济"):
            for d in long_dates:
                series[name][d] = 0.1
        themes = sl.build_theme_watch(series, dates)
        hongguo = {t["name"]: t for t in themes["themes"]}["红果短剧"]
        self.assertEqual(hongguo["status"], "expired")

    def test_theme_retired_at_entry_releases_candidates(self):
        """到期退役（2026-10-17 拍板）：窗口满 15 日在图谱入口自动退场且不挡候选。

        纯函数 build_theme_watch 仍输出 expired（上一条测试锁定）；
        退役只发生在 _drop_retired_specs → _build_theme_payload 入口层——
        退役题材的代理板不再透挡自动候选，二波异动由候选机制重新捕捉。
        """
        import sector_linkage as sl

        series, dates = self._series()
        # 全局窗口拉满：since 10-08 之后 ≥15 个快照日 → 内置两题材到期退役
        long_dates = [f"2026-11-{i:02d}" for i in range(1, 11)]
        dates = dates + long_dates
        # 二波异动：影视概念 11 月重新进宇宙 6 天，末日 +5%
        series["影视概念"] = {f"2026-11-{i:02d}": 0.5 for i in range(1, 6)}
        series["影视概念"]["2026-11-10"] = 5.0

        alive, retired = sl._drop_retired_specs(sl._THEME_WATCHES, dates)
        self.assertIn("红果短剧", retired)
        self.assertIn("厄尔尼诺", retired)
        self.assertEqual([s["name"] for s in alive], [])

        # since 缺失：窗口口径不明，保守不退役（终审提醒 2026-10-17）
        alive2, retired2 = sl._drop_retired_specs(
            [{"name": "无since题材", "since": "", "trigger": "t", "proxies": ["银行"]}],
            dates,
        )
        self.assertEqual(retired2, [])
        self.assertEqual([s["name"] for s in alive2], ["无since题材"])

        # 对照：未退役时（watched_proxies 含影视概念）候选被挡
        blocked = sl.build_theme_candidates(series, dates, sl._THEME_WATCHES)["candidates"]
        self.assertNotIn(
            "影视概念", [p for c in blocked for p in c["proxies"]],
        )
        # 退役后不挡候选：末日 +5% 异动 → 家族候选里可见（二波兜底）
        candidates = sl.build_theme_candidates(series, dates, alive)["candidates"]
        self.assertIn(
            "影视概念", [p for c in candidates for p in c["proxies"]],
        )

    def test_theme_payload_appends_retired_note(self):
        """图谱入口接线：到期题材不进 themes，notes 留退役痕迹。"""
        import sector_linkage as sl
        from unittest import mock

        series, dates = self._series()
        long_dates = [f"2026-11-{i:02d}" for i in range(1, 11)]
        all_dates = dates + long_dates
        with mock.patch.object(
            sl, "_load_theme_series", return_value=(series, all_dates),
        ), mock.patch.object(
            sl, "_merged_theme_watches", return_value=list(sl._THEME_WATCHES),
        ), mock.patch.object(
            sl, "_news_theme_candidates", return_value=[],
        ):
            payload = sl._build_theme_payload()
        self.assertEqual(payload["themes"], [])
        self.assertTrue(any("到期退役" in n for n in payload["notes"]))

    def test_theme_watch_never_reads_before_since(self):
        """since 之前代理板即使有数据也不计入窗口统计（对照板块防污染）。"""
        import sector_linkage as sl

        series, dates = self._series()
        # 题材代理板名换成老板块（窗口前就有数据）——窗口指标只计 since 后
        series2 = dict(series)
        series2["银行"] = {"2026-09-30": 9.9, "2026-10-08": 9.9,
                          "2026-10-09": 1.0, "2026-10-10": 1.0}
        themes = sl.build_theme_watch(series2, dates)
        ernie = {t["name"]: t for t in themes["themes"]}["厄尔尼诺"]
        proxy = {p["name"]: p for p in ernie["proxies"]}
        # 种植业数据不含 09-30/10-08 → joined 仍 10-09；
        # 银行不在厄尔尼诺代理表——只验证 joined 语义即可
        self.assertEqual(proxy["种植业"]["joined"], "2026-10-09")


class SeatNetworkIdTests(unittest.TestCase):
    """席位网络 id 归一（2026-09-30 席位网络整片空白修复）。

    首版 bug：links.seat 用原始营业部全名，席位节点 name 用 hot_money
    短名，前端拿 name 当节点 id → 边引用不存在的 id 全被 ECharts 丢弃；
    更致命的是「拉萨天团」等多营业部合并观察名重复 3 次 → ECharts
    节点 id 冲突渲染崩溃。修法：节点/边统一用归一 id（tracked 用
    config key，通道/散席用原始名），多营业部按 id 聚合净买额。
    """

    ROWS = [
        # 拉萨两个营业部 + 紫阳东路（tracked）+ 沪股通（通道）
        ("东方财富证券股份有限公司拉萨团结路第二证券营业部", "600001.SH", "甲股", "半导体", 0.8),
        ("东方财富证券股份有限公司拉萨东环路第二证券营业部", "600001.SH", "甲股", "半导体", 0.6),
        ("国泰海通证券股份有限公司武汉紫阳东路证券营业部", "002001.SZ", "乙股", "汽车", 1.2),
        ("沪股通专用", "600001.SH", "甲股", "半导体", 2.0),
        ("无名散席不入图", "600001.SH", "甲股", "半导体", 5.0),
    ]

    def test_ids_normalized_and_unique(self):
        import sector_linkage as sl

        net = sl.build_seat_network(self.ROWS, days=10, dates=["2026-09-16", "2026-09-30"])
        ids = [s["id"] for s in net["seats"]]
        # ① id 唯一（拉萨两营业部合并成一个节点）
        self.assertEqual(len(ids), len(set(ids)), f"席位 id 重复：{ids}")
        # ② 拉萨两营业部净买聚合到同一节点
        lasa = [s for s in net["seats"] if s["id"] == "lasa-tuan"]
        self.assertEqual(len(lasa), 1)
        self.assertAlmostEqual(lasa[0]["net_yi"], 1.4, places=6)
        # ③ 边引用的 id 全部存在（无悬空边）
        for l in net["links"]:
            self.assertIn(l["seat"], ids, f"悬空边：{l['seat']}")
            self.assertIn(l["ts_code"], [s["ts_code"] for s in net["stocks"]])
        # ④ 散席不进图
        self.assertNotIn("无名散席不入图", [s.get("name", "") for s in net["seats"]])
        # ⑤ name 仍给短名（展示用），id 是键
        lasa_node = lasa[0]
        self.assertEqual(lasa_node["name"], "拉萨天团")
        # ⑥ profile_seat 提供席位显微镜可查询的原始全名
        self.assertIn(lasa_node["profile_seat"], {
            "东方财富证券股份有限公司拉萨团结路第二证券营业部",
            "东方财富证券股份有限公司拉萨东环路第二证券营业部",
        })
        ziyang = next(s for s in net["seats"] if s["id"] == "ziyang-donglu")
        self.assertEqual(ziyang["profile_seat"], "国泰海通证券股份有限公司武汉紫阳东路证券营业部")
        channel = next(s for s in net["seats"] if s["id"] == "沪股通专用")
        self.assertEqual(channel["profile_seat"], "沪股通专用")

    def test_seat_network_excludes_st_stocks(self):
        import sector_linkage as sl

        rows = [
            *self.ROWS,
            ("国泰海通证券股份有限公司武汉紫阳东路证券营业部", "300044.SZ", "*ST赛为", "计算机", 3.0),
            ("沪股通专用", "603778.SH", "ST国晟", "建筑", 2.5),
        ]
        net = sl.build_seat_network(rows, days=10, dates=["2026-09-16", "2026-09-30"])
        stock_codes = [s["ts_code"] for s in net["stocks"]]
        self.assertNotIn("300044.SZ", stock_codes)
        self.assertNotIn("603778.SH", stock_codes)
        self.assertIn("600001.SH", stock_codes)


class LinkageFundFlowTests(unittest.TestCase):
    """资金-板块-个股桑基派生层（2026-10-23，Pi 拍板后测试先行）。"""

    def setUp(self):
        import sector_linkage as sl

        self.sl = sl
        self.snapshot = {
            "trade_date": "2026-10-23",
            "status": "ready",
            "status_label": "板块雷达正常",
            "source": "eastmoney_sector_fund_flow",
            "source_label": "东方财富板块主力资金",
            "source_errors": [],
            "items": [
                {
                    "sector": "算力",
                    "board_code": "BK1",
                    "today_net_yi": 12.0,
                    "five_day_net_yi": 50.0,
                    "pct_chg": 2.1,
                    "amount_yi": 100.0,
                    "flow_concentration_cr3": 0.7,
                    "top_contributors": [
                        {"code": "300308", "name": "中际旭创", "net_yi": 3.2},
                        {"code": "300502", "name": "新易盛", "net_yi": -1.5},
                    ],
                },
                {
                    "sector": "半导体",
                    "board_code": "BK2",
                    "today_net_yi": 5.0,
                    "five_day_net_yi": 20.0,
                    "pct_chg": 1.2,
                    "amount_yi": 80.0,
                    "flow_concentration_cr3": None,
                    "top_contributors": [],
                },
                {
                    # 降级或缺个股层时必须兜底为空，不允许悬空边。
                    "sector": "液冷",
                    "board_code": "BK3",
                    "today_net_yi": 3.0,
                    "five_day_net_yi": -2.0,
                    "pct_chg": -1.0,
                    "amount_yi": 30.0,
                },
                {
                    # 实盘存在同名行业/概念板块；无贡献时只留旁列，不进图。
                    "sector": "算力",
                    "board_code": "BK5",
                    "today_net_yi": 2.0,
                    "five_day_net_yi": 1.0,
                    "pct_chg": 0.5,
                    "amount_yi": 20.0,
                },
                {
                    "sector": "缺额板块",
                    "board_code": "BK4",
                    "today_net_yi": None,
                    "five_day_net_yi": None,
                    "pct_chg": None,
                    "amount_yi": None,
                },
            ],
        }
        self.pairs = [
            {
                "leader": "算力", "follower": "液冷", "best_lag": 1,
                "corr": 0.8, "n_samples": 40, "n_lead_events": 10,
                "follow_prob": 0.7, "baseline_prob": 0.4,
                "mechanism": {"type": "industry", "chain": "算力链"},
            },
            {
                "leader": "算力", "follower": "半导体", "best_lag": 2,
                "corr": 0.75, "n_samples": 38, "n_lead_events": 7,
                "follow_prob": None, "baseline_prob": 0.3,
                "mechanism": {"type": "style", "family": "科技"},
            },
        ]

    def test_builds_sankey_with_single_fund_flow_unit(self):
        result = self.sl.build_linkage_fund_flow_payload(
            self.snapshot, self.pairs, mode="today", top_n=15, max_lag=3,
        )
        self.assertEqual(result["trade_date"], "2026-10-23")
        self.assertEqual(result["mode"], "today")
        # 5 板块 1 个缺额 = 资金覆盖 80% < 85%，按资金口径定级为 partial。
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["flow_coverage_pct"], 80.0)
        self.assertEqual(
            [f'{sector["name"]}:{sector["board_code"]}' for sector in result["top_sectors"]],
            ["算力:BK1", "半导体:BK2", "液冷:BK3", "算力:BK5"],
        )
        node_ids = {node["id"] for node in result["sankey"]["nodes"]}
        self.assertEqual(node_ids, {"sector:BK1", "stock:300308", "stock:300502"})
        self.assertNotIn("sector:BK5", node_ids)
        self.assertEqual(len(result["sankey"]["links"]), 2)
        for link in result["sankey"]["links"]:
            self.assertEqual(link["type"], "sector_to_stock")
            self.assertEqual(link["value"], abs(link["net_yi"]))
            self.assertIn(link["source"], node_ids)
            self.assertIn(link["target"], node_ids)
        self.assertEqual(result["top_sectors"][0]["net_yi"], 12.0)
        self.assertEqual(result["top_sectors"][0]["top_stocks"][0]["top"], True)

    def test_mode_5d_changes_sector_ranking_and_net_value(self):
        result = self.sl.build_linkage_fund_flow_payload(
            self.snapshot, self.pairs, mode="5d", top_n=15, max_lag=3,
        )
        self.assertEqual(result["mode"], "5d")
        self.assertEqual(
            [f'{sector["name"]}:{sector["board_code"]}' for sector in result["top_sectors"]],
            ["算力:BK1", "半导体:BK2", "算力:BK5", "液冷:BK3"],
        )
        self.assertEqual(result["top_sectors"][0]["net_yi"], 50.0)
        self.assertEqual(result["sankey"]["nodes"][0]["net_yi"], 50.0)

    def test_conduction_targets_are_sidecar_not_sankey_edges(self):
        result = self.sl.build_linkage_fund_flow_payload(
            self.snapshot, self.pairs, mode="today", top_n=15, max_lag=3,
        )
        targets = result["top_sectors"][0]["conduction_targets"]
        self.assertEqual([target["name"] for target in targets], ["液冷", "半导体"])
        self.assertEqual(targets[0]["lag"], 1)
        self.assertEqual(targets[0]["lift"], 0.3)
        self.assertIsNone(targets[1]["follow_prob"])
        self.assertEqual(targets[1]["lift"], None)
        self.assertTrue(all(link["type"] == "sector_to_stock" for link in result["sankey"]["links"]))

    def test_empty_leader_pairs_are_explicit_empty_array(self):
        result = self.sl.build_linkage_fund_flow_payload(
            self.snapshot, [], mode="today", top_n=15, max_lag=3,
        )
        self.assertTrue(result["top_sectors"])
        for sector in result["top_sectors"]:
            self.assertEqual(sector["conduction_targets"], [])

    def test_unavailable_snapshot_returns_structurally_complete_payload(self):
        snapshot = {
            "trade_date": "2026-10-23", "status": "unavailable",
            "status_label": "板块雷达暂不可用",
            "source": "eastmoney_sector_fund_flow", "source_label": "东方财富板块主力资金",
            "detail": "断供", "source_errors": ["f62: remote closed"], "items": [],
        }
        result = self.sl.build_linkage_fund_flow_payload(
            snapshot, self.pairs, mode="today", top_n=15, max_lag=3,
        )
        self.assertEqual(result["status"], "unavailable")
        self.assertEqual(result["sankey"], {"nodes": [], "links": []})
        self.assertEqual(result["top_sectors"], [])
        self.assertIn("f62: remote closed", result["source_errors"])

    def test_quote_outage_does_not_downgrade_complete_fund_flow(self):
        snapshot = {
            **self.snapshot,
            "items": [item for item in self.snapshot["items"] if item.get("today_net_yi") is not None],
            "status": "partial",
            "status_label": "板块雷达部分可用",
            "captured_at": "2026-10-23T15:00:53+08:00",
            "source_errors": ["quote: 东方财富板块报价接口均失败"],
        }
        result = self.sl.build_linkage_fund_flow_payload(
            snapshot, self.pairs, mode="today", top_n=15, max_lag=3,
        )
        self.assertEqual(result["status"], "ready")
        self.assertEqual(result["status_label"], "资金完整")
        self.assertEqual(result["flow_coverage_pct"], 100.0)
        self.assertEqual(result["radar_status_label"], "板块雷达部分可用")
        self.assertEqual(result["captured_at"], "2026-10-23T15:00:53+08:00")

    def test_low_flow_coverage_is_partial(self):
        items = [dict(item) for item in self.snapshot["items"]]
        for item in items[1:]:
            item["today_net_yi"] = None
        result = self.sl.build_linkage_fund_flow_payload(
            {**self.snapshot, "items": items}, self.pairs, mode="today", top_n=15, max_lag=3,
        )
        self.assertEqual(result["status"], "partial")
        self.assertTrue(result["status_label"].startswith("资金覆盖"))
        self.assertLess(result["flow_coverage_pct"], 85.0)

    def test_top_n_and_lag_filters_are_bounded(self):
        result = self.sl.build_linkage_fund_flow_payload(
            self.snapshot, self.pairs, mode="today", top_n=1, max_lag=1,
        )
        self.assertEqual(result["top_n"], 1)
        self.assertEqual([sector["name"] for sector in result["top_sectors"]], ["算力"])
        # max_lag=1 只保留 T+1 传导目标，但不会影响资金边。
        self.assertEqual(
            [target["lag"] for target in result["top_sectors"][0]["conduction_targets"]],
            [1],
        )


if __name__ == "__main__":
    unittest.main()


class SeesawPairTests(unittest.TestCase):
    """先验对跷跷板（2026-10-11，观察层）。

    缘起：同一冲击有受害方也有受益方（E254 框架），联动不应只有正向
    传导边。纪律：只在科技×防守先验对上验证，不做全网反向搜索（薄样本
    下 1540 对翻方向假阳性翻倍）。口径与传导对同构但方向相反：领涨篮
    事件 → 滞后篮 T+1~T+3 任一日 <= -0.5% 承压，扣任意日无条件基率。
    """

    def _series(self):
        """20 日窗口：科技篮 4 个领涨日（间隔 5，避开滞后窗重叠），防守篮
        在领涨次日确定性承压 -1.0%，其余日小幅正收益压基率。"""
        dates = [f"2026-09-{d:02d}" for d in range(1, 21)]
        lead_idx = {1, 6, 11, 16}
        tech = {d: (2.0 if i in lead_idx else 0.1) for i, d in enumerate(dates)}
        defense = {
            d: (-1.0 if (i - 1) in lead_idx else 0.05)
            for i, d in enumerate(dates)
        }
        series = {"半导体": dict(tech), "人工智能": dict(tech),
                  "电力": dict(defense), "银行": dict(defense)}
        return series, dates

    def test_basket_daily_series_equal_weight(self):
        """篮子序列=成员等权日均（动态宇宙口径：各日按在场成员平均）。"""
        import sector_linkage as sl

        out = sl.basket_daily_series(
            {"甲": {"d1": 1.0, "d2": 0.2}, "乙": {"d1": 3.0}}, ["甲", "乙"]
        )
        self.assertAlmostEqual(out["d1"], 2.0)
        self.assertAlmostEqual(out["d2"], 0.2)  # 乙缺 d2 → 只按甲平均

    def test_seesaw_conditional_and_thin_sample(self):
        """确定性承压序列：条件率 1.0 高于基率；n=4<8 只列示不给 lift。"""
        import sector_linkage as sl

        series, _ = self._series()
        pairs = sl.build_seesaw_pairs(series)
        t2d = next(p for p in pairs if p["leader"] == "科技篮" and p["follower"] == "防守篮")
        self.assertEqual(t2d["n_lead_events"], 4)
        self.assertEqual(t2d["drop_prob"], 1.0)
        self.assertGreater(t2d["drop_prob"], t2d["baseline_prob"])
        self.assertTrue(0.0 < t2d["baseline_prob"] < 1.0)
        self.assertTrue(t2d["thin_sample"])
        self.assertIsNone(t2d["lift"])
        self.assertEqual(t2d["leader_members"], ["半导体", "人工智能"])
        self.assertEqual(t2d["follower_members"], ["电力", "银行"])

    def test_seesaw_direction_asymmetry_zero_events(self):
        """防守篮无领涨日 → 该向 n=0、条件率 0（方向不对称是常态）。"""
        import sector_linkage as sl

        series, _ = self._series()
        pairs = sl.build_seesaw_pairs(series)
        d2t = next(p for p in pairs if p["leader"] == "防守篮" and p["follower"] == "科技篮")
        self.assertEqual(d2t["n_lead_events"], 0)
        self.assertEqual(d2t["drop_prob"], 0.0)

    def test_seesaw_insufficient_members_skips_direction(self):
        """篮子在宇宙内命中成员 < 2 → 该篮不出（不拿单成员当篮子）。"""
        import sector_linkage as sl

        series, _ = self._series()
        del series["人工智能"]  # 科技篮只剩 1 成员
        pairs = sl.build_seesaw_pairs(series)
        self.assertEqual(pairs, [])

    def test_seesaw_payload_notes_never_signal(self):
        """观察区口径注常驻：永不进传导统计与信号账本。"""
        import sector_linkage as sl

        payload = sl.seesaw_payload({})
        self.assertIn("永不进传导统计与信号账本", "".join(payload["notes"]))
        self.assertEqual(payload["pairs"], [])


class PairConfoundsTests(unittest.TestCase):
    """传导对混杂标注（2026-10-11，E254 归因切割启发）。

    lift 扣过基率后仍可能混着两类竞争性解释：普涨日贡献（事件日全市场
    中位涨幅）与家族共振（事件日同家族其他板也领涨的存在比率）。
    """

    SERIES = {
        "甲": {"d1": 2.0, "d2": 0.1},
        "乙": {"d1": 2.5, "d2": 0.0},
        "丙": {"d1": -1.0, "d2": 0.2},
    }

    def test_market_median_by_date(self):
        import sector_linkage as sl

        med = sl._market_median_by_date(self.SERIES)
        self.assertAlmostEqual(med["d1"], 2.0)   # median(2.0, 2.5, -1.0)
        self.assertAlmostEqual(med["d2"], 0.1)   # median(0.1, 0.0, 0.2)

    def test_pair_confounds_positive_day(self):
        """普涨日 + 同家族共涨 → 两个混杂指标同时拉满。"""
        import sector_linkage as sl

        med = sl._market_median_by_date(self.SERIES)
        fam = {"甲": "F1", "乙": "F1", "丙": "F2"}
        c = sl._pair_confounds(self.SERIES, "甲", ["d1"], med, fam)
        self.assertEqual(c["market_med_pct_events"], 2.0)
        self.assertEqual(c["family_co_lead_rate"], 1.0)
        self.assertEqual(c["family"], "F1")

    def test_pair_confounds_quiet_day(self):
        """平静日：市场中位与家族共涨都归零/低值。"""
        import sector_linkage as sl

        med = sl._market_median_by_date(self.SERIES)
        fam = {"甲": "F1", "乙": "F1", "丙": "F2"}
        c = sl._pair_confounds(self.SERIES, "甲", ["d2"], med, fam)
        self.assertEqual(c["market_med_pct_events"], 0.1)
        self.assertEqual(c["family_co_lead_rate"], 0.0)

    def test_pair_confounds_no_events_null(self):
        """无事件日 → 两指标 None（不给假数）。"""
        import sector_linkage as sl

        c = sl._pair_confounds(self.SERIES, "甲", [], {}, {})
        self.assertIsNone(c["market_med_pct_events"])
        self.assertIsNone(c["family_co_lead_rate"])

    def test_conduction_pairs_carry_confounds(self):
        """集成：过闸传导对带 confounds 键（构造确定性 T+1 传导序列）。"""
        from unittest import mock

        import sector_linkage as sl

        dates = [f"2026-08-{d:02d}" for d in range(1, 32)] + [
            f"2026-09-{d:02d}" for d in range(1, 10)
        ]
        lead_idx = {i for i in range(1, 36, 5)}  # 7 个领涨日，间隔 5
        a = {d: (2.0 if i in lead_idx else 0.1) for i, d in enumerate(dates)}
        b = {d: (2.0 if (i - 1) in lead_idx else -0.4) for i, d in enumerate(dates)}
        series = {"甲传导": a, "乙滞后": b}
        with mock.patch(
            "sector_family.family_of", side_effect=lambda n: n
        ):
            ranked = sl.build_conduction_pairs(series)
        self.assertTrue(ranked)
        for p in ranked:
            self.assertIn("confounds", p)
            self.assertIn("market_med_pct_events", p["confounds"])
            self.assertIn("family_co_lead_rate", p["confounds"])


class ThemePendingTests(unittest.TestCase):
    """预期型题材登记（2026-10-11 拍板「做」）。

    叙事源（播客/研报）可在板块异动前登记——窗口未开始（since >= 最新
    快照日）不再隐藏条目，以 pending 列示；窗口为空天然不产生统计。
    """

    def test_expected_theme_pending_before_window_starts(self):
        """since 在未来 → status=pending、sessions=0、代理全 missing、horizon 透传。"""
        import sector_linkage as sl

        themes = sl.build_theme_watch(
            {"化肥": {"2026-10-09": 1.0}}, ["2026-10-09"],
            watches=[{
                "name": "氮肥预期", "trigger": "播客先行登记", "since": "2099-01-01",
                "proxies": ["化肥", "钾肥"], "horizon": "2027H1",
            }],
        )
        t = themes["themes"][0]
        self.assertEqual(t["status"], "pending")
        self.assertEqual(t["sessions"], 0)
        self.assertEqual(t["horizon"], "2027H1")
        self.assertTrue(all(p["status"] == "missing" for p in t["proxies"]))
        self.assertIn("pending=预期型登记", "".join(themes["notes"]))

    def test_horizon_passthrough_on_active_theme(self):
        """正常观察中的题材也带 horizon（叙事强度与传导远近分开标）。"""
        import sector_linkage as sl

        series = {"种植业": {"2026-10-09": 2.0, "2026-10-10": 2.0}}
        themes = sl.build_theme_watch(
            series, ["2026-10-09", "2026-10-10"],
            watches=[{
                "name": "厄尔尼诺", "trigger": "x", "since": "2026-10-08",
                "proxies": ["种植业"], "horizon": "实体传导2027H1",
            }],
        )
        t = themes["themes"][0]
        self.assertEqual(t["status"], "active")
        self.assertEqual(t["horizon"], "实体传导2027H1")

    def test_replay_before_registration_shows_pending(self):
        """回放到题材登记日之前：同一 pending 语义（窗口未开始不产生统计）。"""
        import sector_linkage as sl

        themes = sl.build_theme_watch(
            {"种植业": {"2026-09-01": 5.0}}, ["2026-09-01"],
            watches=[{
                "name": "厄尔尼诺", "trigger": "x", "since": "2026-10-08",
                "proxies": ["种植业"],
            }],
        )
        self.assertEqual(themes["themes"][0]["status"], "pending")
