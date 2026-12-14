import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import type { SectorBalanceTimelineItem, SectorBalanceTimelineResponse, StyleIndexComparison } from "@/types";
import type { DecisionItem } from "../components/market-heat/shared";
import {
  BALANCE_LAYOUT_OPTIONS,
  DELTA_AXIS_MARGIN_X,
  DELTA_SCORE_PX_RATIO,
  DELTA_TRAIL_MIN_PX,
  buildBalanceBubbles,
  buildBalanceScaleSummary,
  buildCampClusters,
  buildStaticFallbackFrame,
  classifyBalanceRegime,
  computeDeltaAxisScore,
  computeDeltaTrailOrigin,
  computeGhostRing,
  computeLayoutTarget,
  filterItemsByScope,
  isPriceFlowDivergence,
  resolveDefaultFrameIndex,
} from "../components/market-heat/balance/balanceModel";

function makeTimelineItem(
  overrides: Partial<SectorBalanceTimelineItem> & { sector: string },
): SectorBalanceTimelineItem {
  return {
    board_code: "BK0000",
    board_kind: "industry",
    side: "technology",
    taxonomy_level: "standalone",
    parent_sector: null,
    is_dynamic: false,
    is_broad_concept: false,
    pct_chg: 1.0,
    today_net_yi: 5.0,
    flow_rate_pct: 2.0,
    amount_yi: 250.0,
    up_ratio: 70.0,
    peak_pct: 1.2,
    peak_time: "13:00",
    pullback_pct: 0.2,
    peak_net_yi: 6.0,
    flow_giveback_yi: 1.0,
    ...overrides,
  };
}

function makeDecisionItem(overrides: Partial<DecisionItem> & { sector: string }): DecisionItem {
  return {
    sectorDisplay: overrides.sector,
    boardCode: "BK0000",
    boardKind: "industry",
    isDynamic: false,
    ts_code: "",
    name: overrides.sector,
    etfCode: "",
    etfName: "",
    etfMatch: "",
    manager: "",
    sector_etf_count: null,
    sector_stocks: null,
    relative_strength_5d: null,
    flow_trend_label: "",
    camp: "technology",
    campLabel: "科技",
    decisionState: "reflow",
    decisionLabel: "主动回流",
    currentSectorPct: 2.0,
    currentBreadth: 80,
    largeOrderNetYi: null,
    largeOrderNetRatio: null,
    directTodayNetYi: 10,
    directFiveDayNetYi: 15,
    directTenDayNetYi: 20,
    directFlowRatePct: 2.0,
    actualStateLabel: "",
    actualScore: 72,
    recentEtfFlowYi: null,
    etfFlowWindow: "3日",
    repairItem: null,
    rotationItem: null,
    directFundItem: null,
    evidence: "测试证据",
    family: overrides.sector,
    familyMemberCount: 1,
    isHaven: false,
    quotaDemoted: false,
    ...overrides,
  };
}

const SAMPLE_2026_12_08_ITEMS: SectorBalanceTimelineItem[] = [
  makeTimelineItem({
    sector: "银行",
    side: "defense",
    pct_chg: -0.15,
    today_net_yi: -17.99,
    flow_rate_pct: -5.0,
    amount_yi: 359.94,
    peak_pct: 0.93,
    peak_time: "09:40",
    pullback_pct: 1.08,
    peak_net_yi: 2.69,
    flow_giveback_yi: 20.68,
  }),
  makeTimelineItem({
    sector: "白酒",
    side: "defense",
    pct_chg: -0.64,
    today_net_yi: -8.51,
    flow_rate_pct: -4.47,
    amount_yi: 190.45,
    peak_pct: -0.05,
    peak_time: "09:30",
    pullback_pct: 0.59,
    peak_net_yi: 0.0,
    flow_giveback_yi: 8.51,
  }),
  makeTimelineItem({
    sector: "红利",
    board_kind: "theme",
    side: "defense",
    pct_chg: 0.99,
    today_net_yi: -16.15,
    flow_rate_pct: -3.45,
    amount_yi: 468.13,
    peak_pct: 0.99,
    peak_time: "15:00",
    pullback_pct: 0.0,
    peak_net_yi: 2.54,
    flow_giveback_yi: 18.69,
  }),
  makeTimelineItem({
    sector: "消费",
    board_kind: "theme",
    side: "defense",
    pct_chg: 1.34,
    today_net_yi: -16.05,
    flow_rate_pct: -2.47,
    amount_yi: 649.89,
    peak_pct: 1.34,
    peak_time: "15:00",
    pullback_pct: 0.0,
    peak_net_yi: 0.0,
    flow_giveback_yi: 16.05,
  }),
  makeTimelineItem({
    sector: "半导体",
    side: "technology",
    pct_chg: 4.79,
    today_net_yi: 101.61,
    flow_rate_pct: 4.66,
    amount_yi: 2181.77,
    peak_pct: 5.39,
    peak_time: "13:00",
    pullback_pct: 0.6,
    peak_net_yi: 101.61,
    flow_giveback_yi: 0.0,
  }),
  makeTimelineItem({
    sector: "集成电路封测",
    side: "technology",
    pct_chg: 3.47,
    today_net_yi: 7.69,
    flow_rate_pct: 5.21,
    amount_yi: 147.71,
    peak_pct: 5.04,
    peak_time: "13:00",
    pullback_pct: 1.57,
    peak_net_yi: 7.69,
    flow_giveback_yi: 0.0,
  }),
  makeTimelineItem({
    sector: "黄金",
    side: "defense",
    pct_chg: 6.6,
    today_net_yi: 15.1,
    flow_rate_pct: 8.62,
    amount_yi: 175.2,
    peak_pct: 6.86,
    peak_time: "10:40",
    pullback_pct: 0.26,
    peak_net_yi: 15.1,
    flow_giveback_yi: 0.0,
  }),
  makeTimelineItem({
    sector: "互联网金融",
    board_kind: "theme",
    side: "finance",
    is_dynamic: true,
    is_broad_concept: false,
    pct_chg: 1.55,
    today_net_yi: -17.06,
    flow_rate_pct: -1.73,
    amount_yi: 983.49,
    peak_pct: 1.55,
    peak_time: "15:00",
    pullback_pct: 0.0,
    peak_net_yi: -17.06,
    flow_giveback_yi: 0.0,
  }),
  makeTimelineItem({
    sector: "回购计划",
    board_kind: "theme",
    side: "emerging",
    is_dynamic: true,
    is_broad_concept: true,
    pct_chg: 3.48,
    today_net_yi: 153.8,
    flow_rate_pct: 3.27,
    amount_yi: 4699.11,
  }),
];

const SAMPLE_STYLE_INDEXES: StyleIndexComparison[] = [
  { ts_code: "000016.SH", name: "上证50", pct_chg: -0.06 } as StyleIndexComparison,
  { ts_code: "000300.SH", name: "沪深300", pct_chg: 0.49 } as StyleIndexComparison,
  { ts_code: "000852.SH", name: "中证1000", pct_chg: 3.26 } as StyleIndexComparison,
];

describe("Balance Bubbles 纯函数与力场模型", () => {
  it("纯行业去重 vs 含核心概念口径切换：两种口径均剔除宽概念", () => {
    const pure = filterItemsByScope(SAMPLE_2026_12_08_ITEMS, "pure_industry");
    const pureNames = pure.kept.map((x) => x.sector);
    expect(pure.filteredBroadCount).toBe(1);
    expect(pure.filteredDynamicCount).toBe(1);
    expect(pureNames).not.toContain("回购计划");
    expect(pureNames).not.toContain("互联网金融");
    expect(pureNames).toContain("银行");
    expect(pureNames).toContain("半导体");

    const withConcepts = filterItemsByScope(SAMPLE_2026_12_08_ITEMS, "with_concepts");
    const withNames = withConcepts.kept.map((x) => x.sector);
    expect(withConcepts.filteredBroadCount).toBe(1);
    expect(withNames).not.toContain("回购计划");
    expect(withNames).toContain("互联网金融");
  });

  it("价涨钱出背离警示与盘中峰值虚线外环（红环套绿芯）判定准确", () => {
    expect(isPriceFlowDivergence(1.55, -17.06, -1.73)).toBe(true); // 互联网金融
    expect(isPriceFlowDivergence(0.99, -16.15, -3.45)).toBe(true); // 红利
    expect(isPriceFlowDivergence(4.79, 101.61, 4.66)).toBe(false); // 半导体
    expect(isPriceFlowDivergence(-0.15, -17.99, -5.0)).toBe(false); // 银行价跌钱出非背离

    // 银行盘中 +0.93% -> 收 -0.15%：外环为红(#c83d3d)套绿芯
    const bankRing = computeGhostRing(24, 0.93, -0.15, 1.08);
    expect(bankRing.ghostRadius).toBeGreaterThan(24);
    expect(bankRing.ghostColor).toBe("#c83d3d");

    // 几乎无回落时不画虚环
    const cleanRing = computeGhostRing(24, 2.0, 1.9, 0.1);
    expect(cleanRing.ghostRadius).toBeNull();
  });

  it("四种力场目标坐标计算：拉锯天平、冲高回落分层、九大阵营星团、量能虹吸星轨", () => {
    const decisionItems = [
      makeDecisionItem({ sector: "银行", camp: "defense", isHaven: true, decisionState: "retreat" }),
      makeDecisionItem({ sector: "半导体", camp: "technology", decisionState: "mainline" }),
      makeDecisionItem({ sector: "互联网金融", camp: "other", decisionState: "distribution" }),
    ];
    const { bubbles } = buildBalanceBubbles({
      frameItems: SAMPLE_2026_12_08_ITEMS,
      decisionItems,
      visibleItems: decisionItems,
      group: "all",
      scope: "with_concepts",
      sizeMode: "amount",
      colorMode: "pct_chg",
    });

    const W = 800;
    const H = 460;
    const byName = new Map(bubbles.map((b, i) => [b.sector, { b, i }]));

    // 1. 多空拉锯天平：银行与价涨钱出的互联网金融在左半区，半导体在右半区
    const bankTug = computeLayoutTarget(byName.get("银行")!.b, byName.get("银行")!.i, bubbles, "tug", W, H);
    const finTechTug = computeLayoutTarget(byName.get("互联网金融")!.b, byName.get("互联网金融")!.i, bubbles, "tug", W, H);
    const semiTug = computeLayoutTarget(byName.get("半导体")!.b, byName.get("半导体")!.i, bubbles, "tug", W, H);
    expect(bankTug.x).toBeLessThan(W * 0.5);
    expect(finTechTug.x).toBeLessThan(W * 0.5);
    expect(semiTug.x).toBeGreaterThan(W * 0.5);

    // 2. 冲高回落分层：高回落(集成电路封测 1.57% / 银行 1.08%+20.7亿回吐)显著沉于低回落(黄金 0.26%)下方
    const packPb = computeLayoutTarget(byName.get("集成电路封测")!.b, byName.get("集成电路封测")!.i, bubbles, "pullback", W, H);
    const goldPb = computeLayoutTarget(byName.get("黄金")!.b, byName.get("黄金")!.i, bubbles, "pullback", W, H);
    expect(packPb.y).toBeGreaterThan(goldPb.y + 80);

    // 3. 九大阵营星团：科技与防守分别聚集在各自阵营中心附近，且阵营汇总净额/占比正确
    const clusters = buildCampClusters(bubbles, W, H);
    const techCluster = clusters.find((c) => c.side === "technology")!;
    const defenseCluster = clusters.find((c) => c.side === "defense")!;
    expect(techCluster.netYi).toBeCloseTo(109.3, 1);
    expect(techCluster.amountSharePct).toBeGreaterThan(35);
    const semiCamp = computeLayoutTarget(byName.get("半导体")!.b, byName.get("半导体")!.i, bubbles, "camps", W, H, clusters);
    const bankCamp = computeLayoutTarget(byName.get("银行")!.b, byName.get("银行")!.i, bubbles, "camps", W, H, clusters);
    expect(Math.hypot(semiCamp.x - techCluster.cx, semiCamp.y - techCluster.cy)).toBeLessThan(20);
    expect(Math.hypot(bankCamp.x - defenseCluster.cx, bankCamp.y - defenseCluster.cy)).toBeLessThan(20);

    // 4. 量能虹吸星轨：成交额最大的半导体在 core 圈（距圆心更近），小成交的集成电路封测在外轨
    expect(byName.get("半导体")!.b.siphonTier).toBe("core");
    expect(byName.get("集成电路封测")!.b.siphonTier).toBe("outer");
    const semiSiphon = computeLayoutTarget(byName.get("半导体")!.b, byName.get("半导体")!.i, bubbles, "siphon", W, H);
    const packSiphon = computeLayoutTarget(byName.get("集成电路封测")!.b, byName.get("集成电路封测")!.i, bubbles, "siphon", W, H);
    const distSemi = Math.hypot(semiSiphon.x - W * 0.5, semiSiphon.y - H * 0.5);
    const distPack = Math.hypot(packSiphon.x - W * 0.5, packSiphon.y - H * 0.5);
    expect(distSemi).toBeLessThan(distPack);
  });

  it("2026-12-08 基准用例：天平 TOP3 与右上角诊断准确归类为「权重压盘·题材活跃」且不受 group 过滤扭曲", () => {
    const decisionItems = [
      makeDecisionItem({ sector: "银行", camp: "defense", isHaven: true, decisionState: "retreat" }),
      makeDecisionItem({ sector: "半导体", camp: "technology", decisionState: "mainline" }),
    ];
    // 即使只选「共振确认」分组，全量 bubbles 的天平与诊断结论不变
    const { bubbles: allBubbles } = buildBalanceBubbles({
      frameItems: SAMPLE_2026_12_08_ITEMS,
      decisionItems,
      visibleItems: [decisionItems[1]],
      group: "confirmed",
      scope: "pure_industry",
      sizeMode: "amount",
      colorMode: "pct_chg",
    });

    expect(allBubbles.find((b) => b.sector === "半导体")?.matchesGroup).toBe(true);
    expect(allBubbles.find((b) => b.sector === "银行")?.matchesGroup).toBe(false);

    const scale = buildBalanceScaleSummary({
      bubbles: allBubbles,
      marketAmountYi: 15686.06,
      marketAmountChangePct: -1.0,
      styleIndexes: SAMPLE_STYLE_INDEXES,
    });
    expect(scale.suppressTop3[0].sector).toBe("银行");
    expect(scale.pullTop3[0].sector).toBe("半导体");
    expect(scale.scissorDiffPct).toBeCloseTo(3.32, 2);

    const regime = classifyBalanceRegime({
      bubbles: allBubbles,
      marketAmountChangePct: -1.0,
      styleIndexes: SAMPLE_STYLE_INDEXES,
      brokenCount: 25,
    });
    expect(regime.code).toBe("weight_drag_theme_active");
    expect(regime.label).toBe("权重压盘·题材活跃");

    // 回归锁：即使全场高上涨率(>=80%)且黄金等拉高防守均涨，但只要缩量(-1%)且权重主力大幅流出，绝不得误判「增量共振」
    const shrinkingWeightDumpItems = [
      ...SAMPLE_2026_12_08_ITEMS,
      makeTimelineItem({ sector: "电力", side: "defense", pct_chg: 2.0, today_net_yi: -3.99, pullback_pct: 0.0 }),
      makeTimelineItem({ sector: "煤炭", side: "defense", pct_chg: 2.6, today_net_yi: 0.57, pullback_pct: 0.1 }),
      makeTimelineItem({ sector: "证券", side: "finance", pct_chg: 1.52, today_net_yi: 3.58, pullback_pct: 0.06 }),
      makeTimelineItem({ sector: "电池", side: "newenergy", pct_chg: 3.29, today_net_yi: 1.23, pullback_pct: 0.2 }),
      makeTimelineItem({ sector: "军工电子", side: "military", pct_chg: 5.52, today_net_yi: 8.49, pullback_pct: 0.1 }),
      makeTimelineItem({ sector: "有色", side: "cyclical", pct_chg: 3.72, today_net_yi: 18.42, pullback_pct: 0.2 }),
    ];
    const { bubbles: full1208Bubbles } = buildBalanceBubbles({
      frameItems: shrinkingWeightDumpItems,
      decisionItems,
      visibleItems: decisionItems,
      group: "all",
      scope: "pure_industry",
      sizeMode: "amount",
      colorMode: "pct_chg",
    });
    const full1208Regime = classifyBalanceRegime({
      bubbles: full1208Bubbles,
      marketAmountChangePct: -1.0,
      styleIndexes: SAMPLE_STYLE_INDEXES,
      brokenCount: 25,
    });
    expect(full1208Regime.code).toBe("weight_drag_theme_active");
    expect(full1208Regime.label).toBe("权重压盘·题材活跃");
  });

  it("时间轴默认游标自动跳过末尾缺档帧，无分时数据时降级静态收盘口径", () => {
    const partialTimeline: SectorBalanceTimelineResponse = {
      trade_date: "2026-12-08",
      as_of: "14:50",
      status: "partial",
      degraded: true,
      available_frames: 2,
      total_frames: 3,
      missing_times: ["15:00"],
      broad_concept_count: 0,
      inflections: [],
      frames: [
        { time: "14:40", missing: false, market_main_net_yi: 500, broken_count: 27, items: [] },
        { time: "14:50", missing: false, market_main_net_yi: 600, broken_count: 27, items: [] },
        { time: "15:00", missing: true, market_main_net_yi: null, broken_count: null, items: [] },
      ],
      summary: {},
    };
    expect(resolveDefaultFrameIndex(partialTimeline)).toBe(1);

    const fallback = buildStaticFallbackFrame([
      makeDecisionItem({ sector: "银行", currentSectorPct: -0.15, directTodayNetYi: -18 }),
    ]);
    expect(fallback.missing).toBe(false);
    expect(fallback.items[0].pullback_pct).toBe(0);
    expect(fallback.items[0].peak_time).toBeNull();
  });

  it("结构约束：DecisionWorkbench 收口为单核「多空制衡」（下线冗余散点与阶段分组 Tab），d3-force 仅具名最小子集导入", () => {
    const wb = readFileSync(
      new URL("../components/market-heat/DecisionWorkbench.tsx", import.meta.url),
      "utf8",
    );
    expect(wb).toContain("多空制衡");
    expect(wb).toContain("<BalanceBubbles");
    expect(wb).not.toContain("<QuadrantChart");
    expect(wb).not.toContain("<DecisionMap");

    const mapSrc = readFileSync(
      new URL("../components/market-heat/DecisionMap.tsx", import.meta.url),
      "utf8",
    );
    expect(mapSrc).toContain("expandedLanes");
    expect(mapSrc).toContain("展开其余");

    const selSrc = readFileSync(
      new URL("../components/market-heat/SelectedSector.tsx", import.meta.url),
      "utf8",
    );
    expect(selSrc).toContain("主力净占比");
    expect(selSrc).toContain("fallbackBubble");

    const bubblesSrc = readFileSync(
      new URL("../components/market-heat/balance/BalanceBubbles.tsx", import.meta.url),
      "utf8",
    );
    expect(bubblesSrc).toContain("setTimeline(null)");

    const forceSrc = readFileSync(
      new URL("../components/market-heat/balance/balanceForce.ts", import.meta.url),
      "utf8",
    );
    expect(forceSrc).not.toContain("import * as d3");
    expect(forceSrc).toContain("forceSimulation");
    expect(forceSrc).toContain("forceCollide");
    expect(forceSrc).toContain("forceX");
    expect(forceSrc).toContain("forceY");
  });

  it("Wave 1+2 回归：行情降级空帧不抹零伪造、重叠板折叠、未来档跳过、温和日归震荡轮动", () => {
    // 1) 行情降级帧：pct_chg=null 不应被 ??0 误标为「存量撞墙·冲高普吐」
    const degradedItems = [
      makeTimelineItem({ sector: "银行", pct_chg: null, amount_yi: null, today_net_yi: -15, peak_pct: null, pullback_pct: null }),
      makeTimelineItem({ sector: "半导体", pct_chg: null, amount_yi: null, today_net_yi: 40, peak_pct: null, pullback_pct: null }),
    ];
    const { bubbles: degBubbles } = buildBalanceBubbles({
      frameItems: degradedItems,
      decisionItems: [],
      visibleItems: [],
      group: "all",
      scope: "pure_industry",
      sizeMode: "amount",
      colorMode: "pct_chg",
      quoteDegraded: true,
    });
    expect(degBubbles.every((b) => !b.hasQuote && b.ghostRadius === null)).toBe(true);
    const degRegime = classifyBalanceRegime({ bubbles: degBubbles, quoteDegraded: true });
    expect(degRegime.code).toBe("data_degraded");
    expect(degRegime.label).toContain("行情缺档");

    // 2) 重叠克隆板折叠（含核心概念口径下过滤 is_overlap_clone）
    const withClone = [
      ...SAMPLE_2026_12_08_ITEMS,
      makeTimelineItem({ sector: "芯片概念", is_dynamic: true, is_overlap_clone: true, today_net_yi: 118.1 }),
    ];
    const scoped = filterItemsByScope(withClone, "with_concepts");
    expect(scoped.filteredOverlapCount).toBe(1);
    expect(scoped.kept.map((x) => x.sector)).not.toContain("芯片概念");

    // 3) 温和震荡日归入「震荡轮动」，不误落「存量撞墙·冲高普吐」
    const calmItems = [
      makeTimelineItem({ sector: "银行", side: "defense", pct_chg: 0.1, today_net_yi: 1.0, pullback_pct: 0.2 }),
      makeTimelineItem({ sector: "半导体", side: "technology", pct_chg: 0.3, today_net_yi: 2.0, pullback_pct: 0.3 }),
      makeTimelineItem({ sector: "化工", side: "cyclical", pct_chg: -0.2, today_net_yi: -1.0, pullback_pct: 0.25 }),
    ];
    const { bubbles: calmBubbles } = buildBalanceBubbles({
      frameItems: calmItems,
      decisionItems: [],
      visibleItems: [],
      group: "all",
      scope: "pure_industry",
      sizeMode: "amount",
      colorMode: "pct_chg",
    });
    expect(classifyBalanceRegime({ bubbles: calmBubbles, marketAmountChangePct: -2.0 }).code).toBe("chop_rotation");

    // 4) resolveDefaultFrameIndex 跳过 future 档与 quote_degraded 档
    const intradayTimeline: SectorBalanceTimelineResponse = {
      trade_date: "2026-12-09",
      as_of: "10:10",
      status: "partial",
      degraded: true,
      available_frames: 2,
      elapsed_frames: 2,
      quote_degraded_frames: 1,
      total_frames: 3,
      missing_times: [],
      broad_concept_count: 0,
      inflections: [],
      frames: [
        { time: "10:00", missing: false, future: false, quote_degraded: false, market_main_net_yi: 10, broken_count: 5, items: [] },
        { time: "10:10", missing: false, future: false, quote_degraded: true, market_main_net_yi: 20, broken_count: 6, items: [] },
        { time: "10:20", missing: false, future: true, quote_degraded: false, market_main_net_yi: null, broken_count: null, items: [] },
      ],
      summary: {},
    };
    expect(resolveDefaultFrameIndex(intradayTimeline)).toBe(0);
  });
});

/** 盘中特别版：带近 20 分钟边际的帧条目（其余字段沿用 makeTimelineItem 默认值）。 */
function marginalItem(
  overrides: Partial<SectorBalanceTimelineItem> & { sector: string },
): SectorBalanceTimelineItem {
  return makeTimelineItem({
    delta_pct_chg: null,
    delta_net_yi: null,
    delta_flow_rate_pct: null,
    prev_pct_chg: null,
    prev_today_net_yi: null,
    prev_flow_rate_pct: null,
    ...overrides,
  });
}

function buildMarginal(items: SectorBalanceTimelineItem[]) {
  return buildBalanceBubbles({
    frameItems: items,
    decisionItems: [],
    visibleItems: [],
    group: "all",
    scope: "pure_industry",
    sizeMode: "amount",
    colorMode: "pct_chg",
  }).bubbles;
}

describe("盘中特别版（IntradayBalanceRadar）模型：边际拉锯轴 / 位移尾迹 / 回放帧归类", () => {
  it("主页原版 4 个力场下拉不变，computeLayoutTarget 保持 7 个位置参数签名", () => {
    expect(BALANCE_LAYOUT_OPTIONS.map((o) => o.value)).toEqual(["tug", "pullback", "camps", "siphon"]);
    expect(BALANCE_LAYOUT_OPTIONS.some((o) => (o.value as string) === "intraday_delta")).toBe(false);
    expect(computeLayoutTarget.length).toBe(7);
  });

  it("buildBalanceBubbles 透传边际字段：有值照搬、缺省为 null（绝不抹零）", () => {
    const bubbles = buildMarginal([
      marginalItem({
        sector: "半导体",
        delta_pct_chg: -0.33,
        delta_net_yi: 1.33,
        delta_flow_rate_pct: 0.06,
        prev_pct_chg: 0.61,
        prev_today_net_yi: 16.99,
        prev_flow_rate_pct: 4.54,
      }),
      marginalItem({ sector: "银行" }),
    ]);
    const semi = bubbles.find((b) => b.sector === "半导体")!;
    expect(semi.deltaPctChg).toBe(-0.33);
    expect(semi.deltaNetYi).toBe(1.33);
    expect(semi.deltaFlowRatePct).toBe(0.06);
    expect(semi.prevPctChg).toBe(0.61);
    expect(semi.prevTodayNetYi).toBe(16.99);
    expect(semi.prevFlowRatePct).toBe(4.54);
    const bank = bubbles.find((b) => b.sector === "银行")!;
    expect(bank.deltaPctChg).toBeNull();
    expect(bank.deltaNetYi).toBeNull();
    expect(bank.prevPctChg).toBeNull();
    expect(bank.trailOriginX).toBeNull();
  });

  it("边际拉锯轴：Δ涨跌+Δ主力 合成得分驱动横轴，价涨钱出背离向左，缺数据居中保守", () => {
    const W = 900;
    const H = 400;
    const bubbles = buildMarginal([
      marginalItem({ sector: "脉冲板", delta_pct_chg: 1.2, delta_net_yi: 10 }),
      marginalItem({ sector: "急撤板", delta_pct_chg: -1.4, delta_net_yi: -12 }),
      marginalItem({ sector: "背离板", delta_pct_chg: 0.8, delta_net_yi: -4 }),
      marginalItem({ sector: "无数据板" }),
      marginalItem({ sector: "仅资金板", pct_chg: null, delta_pct_chg: null, delta_net_yi: 9 }),
    ]);
    const byName = new Map(bubbles.map((b, i) => [b.sector, { b, i }]));
    const target = (name: string) => computeLayoutTarget(byName.get(name)!.b, byName.get(name)!.i, bubbles, "intraday_delta", W, H);
    const center = W * 0.5;

    // 合成得分 = clamp((Δ涨跌/2.2)×0.55 + (Δ主力/18)×0.45, -1, 1)
    expect(computeDeltaAxisScore(byName.get("脉冲板")!.b)).toBeCloseTo((1.2 / 2.2) * 0.55 + (10 / 18) * 0.45, 10);
    expect(computeDeltaAxisScore(byName.get("急撤板")!.b)).toBeCloseTo((-1.4 / 2.2) * 0.55 + (-12 / 18) * 0.45, 10);
    expect(target("脉冲板").x).toBeGreaterThan(center);
    expect(target("急撤板").x).toBeLessThan(center);

    // 价涨钱出：原始合成 +0.10 为正，显式向左偏移 0.22 → -0.12 落到中轴左侧
    expect((0.8 / 2.2) * 0.55 + (-4 / 18) * 0.45).toBeCloseTo(0.1, 10);
    expect(computeDeltaAxisScore(byName.get("背离板")!.b)).toBeCloseTo(-0.12, 10);
    expect(computeDeltaAxisScore(byName.get("背离板")!.b)).toBeLessThan(0);
    expect(target("背离板").x).toBeLessThan(center);

    // 行情降级（hasQuote=false）只认资金边际 clamp(Δ主力/18, -1, 1)
    expect(byName.get("仅资金板")!.b.hasQuote).toBe(false);
    expect(computeDeltaAxisScore(byName.get("仅资金板")!.b)).toBeCloseTo(9 / 18, 10);
    expect(target("仅资金板").x).toBeGreaterThan(center);

    // 无任何边际数据：得分 null，居中保守定位（距中轴 < 2.5% 半幅）
    expect(computeDeltaAxisScore(byName.get("无数据板")!.b)).toBeNull();
    const idle = target("无数据板");
    const usableW = W - 2 * Math.max(46, byName.get("无数据板")!.b.radius + 14);
    expect(Math.abs(idle.x - center)).toBeLessThan(usableW * 0.025);

    // 固定物理尺度：位移与得分严格成正比（Δ主力=18 → 满幅 ±usableW×0.46），不随半径/成交额归一漂移
    const half = buildMarginal([marginalItem({ sector: "半幅板", pct_chg: null, delta_pct_chg: null, delta_net_yi: 9 })]);
    const full = buildMarginal([
      marginalItem({ sector: "半幅板", pct_chg: null, delta_pct_chg: null, delta_net_yi: 9 }),
      marginalItem({ sector: "满幅板", pct_chg: null, delta_pct_chg: null, delta_net_yi: 18, amount_yi: 90000 }),
    ]);
    const halfDx = computeLayoutTarget(half[0], 0, half, "intraday_delta", W, H).x - center;
    const fullHalfDx = computeLayoutTarget(full[0], 0, full, "intraday_delta", W, H).x - center;
    const fullDx = computeLayoutTarget(full[1], 1, full, "intraday_delta", W, H).x - center;
    expect(fullHalfDx).toBeCloseTo(halfDx, 6); // 加入大成交额板块（maxMetric/半径归一变化）不产生伪位移
    expect(fullDx).toBeCloseTo(halfDx * 2, 6);
    // 尺度只由常量边距决定：与气泡半径（maxMetric 归一产物）完全无关
    expect(full[0].radius).not.toBe(full[1].radius);
    expect(fullDx).toBeCloseTo((W - DELTA_AXIS_MARGIN_X * 2) * DELTA_SCORE_PX_RATIO, 6);
  });

  it("位移尾迹起点：20 分钟前基准点=边际零轴（中轴），向量=得分×固定尺度；缺对比数据返回 null", () => {
    const W = 900;
    const H = 400;
    const bubbles = buildMarginal([
      marginalItem({ sector: "脉冲板", delta_pct_chg: 1.2, delta_net_yi: 10 }),
      marginalItem({ sector: "急撤板", delta_pct_chg: -1.4, delta_net_yi: -12 }),
      marginalItem({ sector: "无数据板" }),
      marginalItem({ sector: "仅行情降级板", pct_chg: null, delta_pct_chg: null, delta_net_yi: null }),
    ]);
    const byName = new Map(bubbles.map((b, i) => [b.sector, { b, i }]));

    // 缺对比数据 / 行情降级且无资金边际：null（不画尾迹，fail-closed）
    expect(computeDeltaTrailOrigin(byName.get("无数据板")!.b, W, H)).toBeNull();
    expect(computeDeltaTrailOrigin(byName.get("仅行情降级板")!.b, W, H)).toBeNull();

    for (const name of ["脉冲板", "急撤板"]) {
      const { b, i } = byName.get(name)!;
      const origin = computeDeltaTrailOrigin(b, W, H)!;
      const target = computeLayoutTarget(b, i, bubbles, "intraday_delta", W, H);
      // 起点 = 中轴（边际变化为 0 的历史基准位置），且与当前帧同一行位、同一固定尺度
      expect(origin.x).toBe(W * 0.5);
      expect(origin.y).toBe(target.y);
      // 尾迹向量 = 目标位置 − 起点 = 得分 × usableW × 0.46：右=脉冲回流，左=急撤压盘
      expect(target.x - origin.x).toBeCloseTo(computeDeltaAxisScore(b)! * (W - DELTA_AXIS_MARGIN_X * 2) * DELTA_SCORE_PX_RATIO, 6);
      expect(Math.sign(target.x - origin.x)).toBe(name === "脉冲板" ? 1 : -1);
    }

    // 固定尺度不依赖画布高度：同一气泡换高度只改行位，不改起点 x 与向量长度
    const b = byName.get("急撤板")!.b;
    const wide = computeDeltaTrailOrigin(b, W, H)!;
    const tall = computeDeltaTrailOrigin(b, W, H + 200)!;
    expect(tall.x).toBe(wide.x);
    expect(tall.y).not.toBe(wide.y);

    // 噪点门槛常量：位移小于 10px 不画尾迹
    expect(DELTA_TRAIL_MIN_PX).toBe(10);
  });

  it("classifyBalanceRegime：回放时点帧严格归 replay_frame，杜绝传 null 误命中增量共振", () => {
    // 全场上红、权重与题材同涨、零回落：量能传 null 会命中「量能缺档时强共振」的增量共振分支
    const nullTrapItems = [
      makeTimelineItem({ sector: "银行", side: "defense", pct_chg: 1.0, today_net_yi: 5, pullback_pct: 0 }),
      makeTimelineItem({ sector: "半导体", side: "technology", pct_chg: 2.0, today_net_yi: 20, pullback_pct: 0 }),
      makeTimelineItem({ sector: "电力", side: "defense", pct_chg: 1.2, today_net_yi: 3, pullback_pct: 0 }),
      makeTimelineItem({ sector: "煤炭", side: "defense", pct_chg: 1.1, today_net_yi: 1, pullback_pct: 0 }),
      makeTimelineItem({ sector: "证券", side: "finance", pct_chg: 1.5, today_net_yi: 2, pullback_pct: 0 }),
      makeTimelineItem({ sector: "电池", side: "newenergy", pct_chg: 2.2, today_net_yi: 1, pullback_pct: 0 }),
      makeTimelineItem({ sector: "军工电子", side: "military", pct_chg: 2.5, today_net_yi: 3, pullback_pct: 0 }),
      makeTimelineItem({ sector: "有色", side: "cyclical", pct_chg: 2.0, today_net_yi: 5, pullback_pct: 0 }),
    ];
    const { bubbles } = buildBalanceBubbles({
      frameItems: nullTrapItems,
      decisionItems: [],
      visibleItems: [],
      group: "all",
      scope: "pure_industry",
      sizeMode: "amount",
      colorMode: "pct_chg",
    });
    const replay = classifyBalanceRegime({ bubbles, marketAmountChangePct: null, isReplayFrame: true });
    expect(replay).toEqual({
      code: "replay_frame",
      label: "回放观测 · 见收盘定性",
      tone: "neutral",
      reason: "回放时点无对应分时量能与指数剪刀差，遵循 fail-closed 仅作结构观察，不混用全日收盘指标归类。",
    });

    // 对照：同一帧不加 isReplayFrame 时，传 null 确实会误判增量共振（即被修复的跨时点错配）
    const trapped = classifyBalanceRegime({ bubbles, marketAmountChangePct: null });
    expect(trapped.code).toBe("volume_resonance");

    // 只有严格 === true 才短路：null / undefined 不生效，仍按常规归类
    expect(classifyBalanceRegime({ bubbles, marketAmountChangePct: -1.0, isReplayFrame: undefined }).code).not.toBe("replay_frame");
    expect(classifyBalanceRegime({ bubbles, marketAmountChangePct: -1.0, isReplayFrame: null as unknown as boolean }).code).not.toBe("replay_frame");
    expect(classifyBalanceRegime({ bubbles: [], isReplayFrame: false }).code).toBe("data_degraded");
    // 回放帧优先于空帧：回放到缺档时点同样只给「回放观测」，不与收盘态归类混用
    expect(classifyBalanceRegime({ bubbles: [], isReplayFrame: true }).code).toBe("replay_frame");
  });

  it("源码锁：画布保留承/背渲染路径并支持隐藏承角标；主页回放帧与暂定峰标注接线完整", () => {
    const canvas = readFileSync(new URL("../components/market-heat/balance/balanceCanvas.ts", import.meta.url), "utf8");
    expect(canvas).toContain("d.isAbsorbing");
    expect(canvas).toContain('isDiv ? "背" : "承"');
    expect(canvas).toContain("hideAbsorbingBadge?: boolean");
    expect(canvas).toContain("intradayCopy?: boolean");
    expect(canvas).toContain("showTrails?: boolean");
    expect(canvas).toContain("const showAbsorbing = d.isAbsorbing && !hideAbsorbingBadge;");
    expect(canvas).toContain("if (d.isDivergent || showAbsorbing) {");
    expect(canvas).toContain("} else if (showAbsorbing) {");
    expect(canvas).toContain("◀ 压盘 · 急撤兑现");
    // 中轴文案按真实对比窗动态标注（默认 20；0=无对比窗）
    expect(canvas).toContain("compareWindowMinutes?: number");
    expect(canvas).toContain("compareWindowMinutes = 20");
    expect(canvas).toContain('compareWindowMinutes > 0 ? `边际零轴（近${compareWindowMinutes}m）` : "边际零轴（无对比窗）"');
    expect(canvas).toContain("脉冲回流 · 禁盲追 ▶");
    expect(canvas).toContain("if (showTrails && mode === \"intraday_delta\") {");
    expect(canvas).toContain("if (Math.abs(dx) < DELTA_TRAIL_MIN_PX) continue;");
    expect(canvas).toContain("computeDeltaTrailOrigin(node.datum, width, height)");
    expect(canvas).toContain("`Δ${v > 0 ? \"+\" : \"-\"}${Math.abs(v).toFixed(1)}%`");
    // 默认值均 false：主页 BalanceBubbles 不传参即 100% 兼容
    expect(canvas).toContain("hideAbsorbingBadge = false");
    expect(canvas).toContain("intradayCopy = false");
    expect(canvas).toContain("showTrails = false");

    const ui = readFileSync(new URL("../components/market-heat/balance/BalanceBubbles.tsx", import.meta.url), "utf8");
    expect(ui).toContain("isReplayFrame: isReplayMode");
    expect(ui).toContain('isReplayMode ? "全日量能" : "量能"');
    expect(ui).toContain('isReplayMode ? " (全日)" : ""');
    expect(ui).toContain('inf.provisional ? "is-provisional" : ""');
    expect(ui).toContain("盘中暂定峰");

    const api = readFileSync(new URL("../lib/api.ts", import.meta.url), "utf8");
    // 主页原版缓存键不变；盘中特别版用隔离键 + mode=intraday_delta
    expect(api).toContain("cached(`sector-balance-timeline:${date || \"latest\"}`, CACHE_TTL_MS");
    expect(api).toContain("`sector-balance-delta:${date || \"latest\"}:${snapshotVersion || \"init\"}`");
    expect(api).toContain("query.set(\"mode\", \"intraday_delta\")");
  });
});
