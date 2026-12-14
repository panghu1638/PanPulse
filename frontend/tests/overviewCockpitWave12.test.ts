/**
 * 盘面总览 Wave 1 + Wave 2 一屏终端驾驶舱回归测试（2026-12-09）：
 * - Wave 1A：01 紧凑战术 HUD（fail-closed 红线优先级、MA20 缺档/破位不放行、7 格紧凑底数带、导出展开依据抽屉）；
 * - Wave 1B：市场核心梯队「板层×首封时间×成交面积」图谱 + 板块三池攻防（涨/炸/跌）联动过滤条（默认四栏保护盘中页）；
 * - Wave 2：统一「左主画布（4 Tab ARIA tablist）+ 右常驻联动检查器」终端工作区、跨页深链单源自动切 Tab、导出防截断、窄屏自适应。
 */
import { readFileSync } from "node:fs";
import { createElement, type ComponentType, type ReactNode } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import MarketTacticalHud from "@/components/market-heat/today/MarketTacticalHud";
import { buildTacticalHudModel } from "@/components/market-heat/today/tacticalHudModel";
import MarketCoreLadder from "@/components/market-heat/MarketCoreLadder";
import {
  assignTimeSlot,
  buildLadderMapModel,
  buildSectorPoolStats,
  DEFAULT_FIRST_BOARD_CAP,
  LADDER_TIME_SLOTS,
  minutesToXPct,
  parseTradingMinutes,
} from "@/components/market-heat/ladder/ladderMapModel";
import {
  COCKPIT_TABS,
  nextTabIndexByKey,
  resolveCockpitTabFromHash,
} from "@/components/market-heat/cockpit/cockpitTabs";
import OverviewCockpitWorkspace from "@/components/market-heat/cockpit/OverviewCockpitWorkspace";
import { PoolAdderProvider } from "@/components/market-heat/usePoolAdder";
import type { EntryGateResponse } from "@/lib/api";
import type {
  HoldingSectorAlert,
  MarketLimitStock,
  MarketOverview,
  MarketVerdictResponse,
} from "@/types";
import type { MainlineBattleCard } from "@/components/market-heat/mainlineBattleModel";

const baseOverview = {
  trade_date: "2026-12-08",
  generated_at: "2026-12-08T15:10:00+08:00",
  breadth_state: "strong",
  breadth_state_label: "偏强",
  breadth_source_label: "腾讯行情",
  limit_source_label: "Tushare涨停池",
  up: 4200,
  down: 900,
  down_ratio: 17.6,
  limit_up: 108,
  limit_down: 4,
  amount_yi: 15686,
  amount_trend: "放量",
  amount_percentile: 45,
  amount_reference_days: 20,
  amount_change_pct: 6.2,
  style_indexes: [
    { ts_code: "000001.SH", name: "上证指数", close: 3420, pct_chg: 1.1, ma20: 3380, above_ma20: true, pct_vs_ma20: 1.18, pct_chg_5d: 2.1, relative_5d: 0 },
    { ts_code: "399006.SZ", name: "创业板指", close: 2210, pct_chg: 1.8, ma20: 2180, above_ma20: true, pct_vs_ma20: 1.38, pct_chg_5d: 3.4, relative_5d: 1.3 },
  ],
  short_term_relay: {
    status: "ready",
    previous_limit_up_count: 88,
    previous_limit_down_count: 14,
    promoted_count: 22,
    promotion_rate: 25.5,
    next_day_premium_pct: 3.51,
    premium_sample_count: 85,
    lianban_premium_pct: 5.2,
    lianban_sample_count: 18,
    promotion_matrix: [
      { from_board: 1, base_count: 70, promoted_count: 18, rate: 25.7 },
      { from_board: 2, base_count: 10, promoted_count: 4, rate: 40.0 },
    ],
    ladder: [
      { board: 4, count: 1 },
      { board: 3, count: 2 },
      { board: 2, count: 8 },
    ],
  },
  margin_leverage_risk: {
    available: true,
    level: "neutral",
    level_label: "平稳",
    net_5d_yi: 76.2,
    margin_balance_yi: 18200,
    trade_date: "2026-12-07",
  },
} as unknown as MarketOverview;

const baseVerdict = {
  trade_date: "2026-12-08",
  phase: "ferment",
  phase_label: "发酵",
  streak: 2,
  title: "发酵窗口",
  display_title: "修复发酵 · 择强试错",
  action: "围绕强势主线择强试仓",
  display_action: "围绕强势回流方向择强小仓试错",
  avoid: "不追缩量脉冲与尾盘偷袭板",
  effective_permission: "trial",
  permission_gates: [
    { label: "上证MA20", current: "3420", target: "≥3380", achieved: true },
    { label: "跌停收敛", current: "4家", target: "≤10家", achieved: true },
  ],
  unlock_conditions: [],
  transition_stats: [],
  posture_stats: [],
  up_ratio: 82,
  down_ratio: 18,
  summary: "摘要",
  scope: "全市场",
  posture: "trial",
  regime: { phase: "修复期", transition: "阶段延续" },
  stats_note: "",
} as unknown as MarketVerdictResponse;

const healthyGate: EntryGateResponse = {
  permission: "trial",
  base_cap_pct: 40,
  cap_pct: 20,
  reasons: ["炸板率偏高，情绪系数减半"],
  sentiment: {
    available: true,
    trade_date: "2026-12-08",
    pool: 108,
    top_streak: 4,
    broken_rate: 18.8,
    streak_delta: 1,
    factor: 0.5,
    factor_reasons: ["炸板率偏高，情绪系数减半"],
  },
};

const baseReadout = {
  verdict: "偏强",
  scope: "全市场",
  repairFailed: false,
  previousLimitUp: 88,
  previousLimitDown: 14,
  limitUpChangePct: 22.7,
  damageConverging: true,
  sectorNames: ["半导体"],
  leaderNames: ["电科网安"],
  riskNames: ["东华软件", "联创电子"],
  verification: "电科网安正反馈 · 黄金承接 · 东华止跌",
};

const sampleUpStocks: MarketLimitStock[] = [
  {
    ts_code: "002268.SZ",
    symbol: "002268",
    name: "电科网安",
    industry: "计算机设备",
    board_display: "计算机设备",
    price: 20.46,
    pct_chg: 10.0,
    amount_yi: 31.27,
    turnover_pct: 19.3,
    sealed_amount_yi: 1.22,
    float_mv_yi: 172.9,
    streak: 4,
    limit_days: 7,
    limit_count: 5,
    first_limit_time: "14:20",
    last_limit_time: "14:20",
    open_count: 0,
    board_type: "盘中",
  },
  {
    ts_code: "002855.SZ",
    symbol: "002855",
    name: "捷荣技术",
    industry: "消费电子",
    board_display: "消费电子",
    price: 14.42,
    pct_chg: 9.99,
    amount_yi: 4.97,
    turnover_pct: 14.5,
    sealed_amount_yi: 0.23,
    float_mv_yi: 35.5,
    streak: 3,
    limit_days: 8,
    limit_count: 4,
    first_limit_time: "09:30",
    last_limit_time: "09:58",
    open_count: 5,
    board_type: "秒板",
  },
  {
    ts_code: "600001.SH",
    symbol: "600001",
    name: "芯片先锋",
    industry: "半导体",
    board_display: "半导体",
    price: 30.0,
    pct_chg: 10.0,
    amount_yi: 18.5,
    turnover_pct: 8.2,
    sealed_amount_yi: 3.1,
    float_mv_yi: 120,
    streak: 1,
    limit_days: 1,
    limit_count: 1,
    first_limit_time: "09:25",
    last_limit_time: "09:25",
    open_count: 0,
    board_type: "一字",
  },
];

const sampleBrokenStocks: MarketLimitStock[] = [
  {
    ts_code: "605111.SH",
    symbol: "605111",
    name: "新洁能",
    industry: "半导体",
    board_display: "半导体",
    price: 36.6,
    pct_chg: 8.15,
    amount_yi: 10.56,
    turnover_pct: 7.1,
    sealed_amount_yi: null,
    float_mv_yi: 152,
    streak: 1,
    limit_days: 1,
    limit_count: 1,
    first_limit_time: "13:05",
    last_limit_time: null,
    open_count: 1,
  },
];

const sampleDownStocks: MarketLimitStock[] = [
  {
    ts_code: "002065.SZ",
    symbol: "002065",
    name: "东华软件",
    industry: "计算机设备",
    board_display: "计算机设备",
    price: 8.1,
    pct_chg: -10.0,
    amount_yi: 12.4,
    turnover_pct: 9.2,
    sealed_amount_yi: null,
    float_mv_yi: 210,
    streak: 2,
    limit_days: 2,
    limit_count: 2,
    first_limit_time: null,
    last_limit_time: null,
    open_count: 0,
  },
];

describe("Wave 1A · 01 紧凑战术 HUD 模型与 fail-closed 红线优先级", () => {
  it("正常日输出 7 格紧凑底数（含指数 MA20 内联），无红线警报条", () => {
    const vm = buildTacticalHudModel({
      data: baseOverview,
      verdict: baseVerdict,
      readout: baseReadout,
      gps: null,
      entryGate: healthyGate,
      entryGateLoading: false,
      entryGateError: "",
      mainlineBattleCards: [],
      upStocks: sampleUpStocks,
      premiumTrend5d: [1.2, 2.1],
    });
    expect(vm.redLineLevel).toBe("normal");
    expect(vm.redLineAlerts).toEqual([]);
    expect(vm.kpis).toHaveLength(7);
    expect(vm.kpis.map((k) => k.key)).toEqual([
      "breadth", "limit_up", "limit_down", "premium", "amount", "leverage", "ma20",
    ]);
    expect(vm.ma20Status).toBe("above");
    expect(vm.highRiskStocks.length).toBe(2);
  });

  it("fail-closed：服务端开仓闸失败/unavailable 具有最高优先级，绝不退化成普通限仓", () => {
    const vm = buildTacticalHudModel({
      data: baseOverview,
      verdict: baseVerdict,
      readout: baseReadout,
      gps: null,
      entryGate: null,
      entryGateLoading: false,
      entryGateError: "网关超时",
      mainlineBattleCards: [],
      upStocks: sampleUpStocks,
      premiumTrend5d: [],
    });
    expect(vm.redLineLevel).toBe("unavailable");
    expect(vm.redLineAlerts[0]).toContain("fail-closed");
    expect(vm.entryGateVm.badgeText).toBe("闸状态不可用");
    expect(vm.entryGateVm.badgeText).not.toContain("限仓");

    const html = renderToStaticMarkup(createElement(MarketTacticalHud, {
      date: "2026-12-08",
      data: baseOverview,
      verdict: baseVerdict,
      readout: baseReadout,
      gps: null,
      battlePlan: null,
      entryGate: null,
      entryGateLoading: false,
      entryGateError: "网关超时",
      mainlineBattleCards: [],
      upStocks: sampleUpStocks,
      premiumTrend5d: [],
      pulseDays: [],
      pulseLoading: false,
      pulseError: "",
      onSelectDate: () => {},
      onSelectSector: () => {},
    }));
    expect(html).toContain('data-testid="hud-redline-banner"');
    expect(html).toContain("FAIL-CLOSED");
    expect(html).toContain('data-testid="entry-gate-fallback"');
  });

  it("上证 MA20 缺档或破位、持仓处于退潮阶段均触发显式预警，绝不静默按安全放行", () => {
    const missingMa20Overview = {
      ...baseOverview,
      style_indexes: [
        { ts_code: "000001.SH", name: "上证指数", close: 3300, pct_chg: -0.6, ma20: null, above_ma20: null, pct_vs_ma20: null, pct_chg_5d: -1.2, relative_5d: 0 },
      ],
    } as unknown as MarketOverview;
    const alerts: HoldingSectorAlert[] = [{
      symbol: "002065",
      name: "东华软件",
      sector: "计算机",
      signal_label: "流出",
      flow_trend_label: "走弱",
      etf_net_inflow_yi: -2.1,
    } as HoldingSectorAlert];
    const cards: MainlineBattleCard[] = [{
      family: "计算机",
      stage: "retreat",
      stateLabel: "退潮",
      previousStateLabel: "分歧",
      previousKnown: true,
      representativeSector: "计算机",
      members: ["计算机"],
      directTodayNetYi: -10,
      directFiveDayNetYi: -20,
      sectorPct: -2.3,
      breadth: 20,
      score: 25,
      leaders: [],
      riskLeaders: [],
      execTierLabel: null,
      capNote: null,
      invalidationReasons: [],
      degraded: false,
      evidence: "退潮",
    }];
    const vm = buildTacticalHudModel({
      data: missingMa20Overview,
      verdict: baseVerdict,
      readout: baseReadout,
      gps: null,
      entryGate: healthyGate,
      entryGateLoading: false,
      entryGateError: "",
      holdingAlerts: alerts,
      mainlineBattleCards: cards,
      upStocks: sampleUpStocks,
      premiumTrend5d: [],
    });
    expect(vm.ma20Status).toBe("missing");
    expect(vm.riskyHoldingCount).toBe(1);
    expect(vm.redLineLevel).toBe("warning");
    expect(vm.redLineAlerts.some((m) => m.includes("MA20 口径缺档"))).toBe(true);
    expect(vm.redLineAlerts.some((m) => m.includes("持仓风险预警"))).toBe(true);
  });

  it("导出模式（exporting=true）自动展开判词依据与20日脉搏，日常默认收起保紧凑", () => {
    const commonProps = {
      date: "2026-12-08",
      data: baseOverview,
      verdict: baseVerdict,
      readout: baseReadout,
      gps: null,
      battlePlan: null,
      entryGate: healthyGate,
      entryGateLoading: false,
      entryGateError: "",
      mainlineBattleCards: [],
      upStocks: sampleUpStocks,
      premiumTrend5d: [],
      pulseDays: [],
      pulseLoading: false,
      pulseError: "",
      onSelectDate: () => {},
      onSelectSector: () => {},
    };
    const normalHtml = renderToStaticMarkup(createElement(MarketTacticalHud, commonProps));
    expect(normalHtml).not.toContain("tactical-hud-drawer");
    const exportHtml = renderToStaticMarkup(createElement(MarketTacticalHud, { ...commonProps, exporting: true }));
    expect(exportHtml).toContain("tactical-hud-drawer");
    expect(exportHtml).toContain("近20日脉搏与判词验收");
  });
});

describe("Wave 1B · 梯队全名零重叠矩阵（板层×黄金5时段×成交热力条）与板块三池攻防", () => {
  it("parseTradingMinutes 与 assignTimeSlot 精确映射 A 股黄金 5 时段，时间缺档不伪造", () => {
    expect(LADDER_TIME_SLOTS.map((s) => s.id)).toEqual(["auction", "early", "morning", "afternoon", "late"]);
    expect(parseTradingMinutes("09:25")).toBe(0);
    expect(parseTradingMinutes("09:30:00")).toBe(5);
    expect(parseTradingMinutes("11:30")).toBe(125);
    expect(parseTradingMinutes("12:15")).toBe(125); // 午休折叠
    expect(parseTradingMinutes("13:00")).toBe(125);
    expect(parseTradingMinutes("15:00")).toBe(245);
    expect(parseTradingMinutes(null)).toBeNull();
    expect(parseTradingMinutes("bad")).toBeNull();
    expect(minutesToXPct(null)).toBe(96);

    expect(assignTimeSlot(parseTradingMinutes("09:25"))).toBe("auction");
    expect(assignTimeSlot(parseTradingMinutes("09:35"))).toBe("auction");
    expect(assignTimeSlot(parseTradingMinutes("09:36"))).toBe("early");
    expect(assignTimeSlot(parseTradingMinutes("10:00"))).toBe("early");
    expect(assignTimeSlot(parseTradingMinutes("10:01"))).toBe("morning");
    expect(assignTimeSlot(parseTradingMinutes("11:30"), "11:30")).toBe("morning");
    expect(assignTimeSlot(parseTradingMinutes("13:00"), "13:00")).toBe("afternoon");
    expect(assignTimeSlot(parseTradingMinutes("13:01"), "13:01")).toBe("afternoon");
    expect(assignTimeSlot(parseTradingMinutes("14:30"))).toBe("afternoon");
    expect(assignTimeSlot(parseTradingMinutes("14:31"))).toBe("late");
    expect(assignTimeSlot(null)).toBe("late");
  });

  it("零静默截断：首板95只如实标注totalCount=95与hiddenCount，expandAll/板块过滤时100%全量展开", () => {
    const manyFirstBoards: MarketLimitStock[] = Array.from({ length: 95 }, (_, idx) => ({
      ts_code: `60${String(idx).padStart(4, "0")}.SH`,
      symbol: `60${String(idx).padStart(4, "0")}`,
      name: `首板股${idx + 1}`,
      industry: idx < 15 ? "机器人概念" : "半导体",
      board_display: idx < 15 ? "机器人概念" : "半导体",
      price: 12,
      pct_chg: 10,
      amount_yi: 2 + (idx % 10),
      turnover_pct: 6,
      sealed_amount_yi: 0.5,
      float_mv_yi: 50,
      streak: 1,
      limit_days: 1,
      limit_count: 1,
      first_limit_time: idx % 2 === 0 ? "09:31" : "10:15",
      last_limit_time: "09:31",
      open_count: 0,
    }));
    const upAll = [...sampleUpStocks.filter((s) => s.streak >= 2), ...manyFirstBoards];

    const defaultModel = buildLadderMapModel({
      upStocks: upAll,
      brokenStocks: sampleBrokenStocks,
      downStocks: sampleDownStocks,
      relay: baseOverview.short_term_relay,
    });
    const firstTier = defaultModel.tiers.find((t) => t.streak === 1)!;
    expect(firstTier.totalCount).toBe(95);
    expect(firstTier.nodes.length).toBe(DEFAULT_FIRST_BOARD_CAP);
    expect(firstTier.hiddenCount).toBe(95 - DEFAULT_FIRST_BOARD_CAP);

    const expandedModel = buildLadderMapModel({
      upStocks: upAll,
      brokenStocks: sampleBrokenStocks,
      downStocks: sampleDownStocks,
      expandAll: true,
    });
    const expandedFirst = expandedModel.tiers.find((t) => t.streak === 1)!;
    expect(expandedFirst.totalCount).toBe(95);
    expect(expandedFirst.nodes.length).toBe(95);
    expect(expandedFirst.hiddenCount).toBe(0);

    const sectorFiltered = buildLadderMapModel({
      upStocks: upAll,
      brokenStocks: sampleBrokenStocks,
      downStocks: sampleDownStocks,
      sectorFilter: "半导体",
    });
    const semiFirst = sectorFiltered.tiers.find((t) => t.streak === 1)!;
    expect(semiFirst.totalCount).toBe(80);
    expect(semiFirst.nodes.length).toBe(80);
    expect(semiFirst.hiddenCount).toBe(0);
  });

  it("buildSectorPoolStats 聚合三池涨/炸/跌并计算封板胜率，buildLadderMapModel 支持板块联动过滤", () => {
    const stats = buildSectorPoolStats(sampleUpStocks, sampleBrokenStocks, sampleDownStocks);
    const semi = stats.find((s) => s.sector === "半导体");
    expect(semi).toBeDefined();
    expect(semi!.upCount).toBe(1);
    expect(semi!.brokenCount).toBe(1);
    expect(semi!.downCount).toBe(0);
    expect(semi!.sealSuccessRate).toBe(50);

    const full = buildLadderMapModel({
      upStocks: sampleUpStocks,
      brokenStocks: sampleBrokenStocks,
      downStocks: sampleDownStocks,
      relay: baseOverview.short_term_relay,
    });
    expect(full.tiers.map((t) => t.streak)).toEqual([4, 3, 1]);
    expect(full.tiers[1].promoLabel).toContain("2进3 40%");
    expect(full.downNodes[0].timeMissing).toBe(true);
    expect(full.downNodes[0].slotId).toBe("late");
    expect(full.highRiskCount).toBe(2);

    const filtered = buildLadderMapModel({
      upStocks: sampleUpStocks,
      brokenStocks: sampleBrokenStocks,
      downStocks: sampleDownStocks,
      sectorFilter: "半导体",
    });
    expect(filtered.filteredCounts).toEqual({ up: 1, multi: 0, broken: 1, down: 0 });
  });

  it("MarketCoreLadder 默认保持四栏（保护盘中页 LiveCoreLadder），图谱模式输出完整4字股名矩阵并支持紧凑头", () => {
    const defaultHtml = renderToStaticMarkup(createElement(MarketCoreLadder, {
      upStocks: sampleUpStocks,
      downStocks: sampleDownStocks,
      brokenStocks: sampleBrokenStocks,
      upTotal: 3,
      downTotal: 1,
      brokenTotal: 1,
      loading: false,
      error: "",
    }));
    expect(defaultHtml).toContain("market-core-grid");
    expect(defaultHtml).not.toContain("ladder-battle-wrap");

    const mapHtml = renderToStaticMarkup(createElement(MarketCoreLadder, {
      upStocks: sampleUpStocks,
      downStocks: sampleDownStocks,
      brokenStocks: sampleBrokenStocks,
      upTotal: 3,
      downTotal: 1,
      brokenTotal: 1,
      loading: false,
      error: "",
      relay: baseOverview.short_term_relay,
      defaultView: "map",
      compactInCockpit: true,
    }));
    expect(mapHtml).toContain("ladder-matrix");
    expect(mapHtml).toContain("板块三池攻防过滤条");
    expect(mapHtml).toContain("板层乘首封时间乘成交面积图谱");
    expect(mapHtml).toContain("竞价/秒板");
    expect(mapHtml).toContain("电科网安");
    expect(mapHtml).toContain("捷荣技术");
    expect(mapHtml).toContain("芯片先锋");
    expect(mapHtml).toContain("东华软件");
    expect(mapHtml).not.toContain("昨日涨停今日溢价");
    expect(mapHtml).not.toContain("market-core-grid");
  });
});

describe("Wave 2 · 一屏终端工作区 Tab 路由、跨页深链自动切 Tab 与窄屏自适应", () => {
  it("resolveCockpitTabFromHash 单源映射全部深链锚点，nextTabIndexByKey 遵循 ARIA 键盘循环", () => {
    expect(COCKPIT_TABS.map((t) => t.id)).toEqual(["balance", "ladder", "gps", "sandtable"]);
    expect(resolveCockpitTabFromHash("#market-leaders")).toBe("ladder");
    expect(resolveCockpitTabFromHash("market-gps")).toBe("gps");
    expect(resolveCockpitTabFromHash("#sector-mainline-radar")).toBe("sandtable");
    expect(resolveCockpitTabFromHash("#decision-workbench")).toBe("balance");
    expect(resolveCockpitTabFromHash("#decision-sector-detail")).toBe("balance");
    expect(resolveCockpitTabFromHash("#evidence")).toBeNull();

    expect(nextTabIndexByKey(0, "ArrowRight", 4)).toBe(1);
    expect(nextTabIndexByKey(0, "ArrowLeft", 4)).toBe(3);
    expect(nextTabIndexByKey(2, "Home", 4)).toBe(0);
    expect(nextTabIndexByKey(1, "End", 4)).toBe(3);
    expect(nextTabIndexByKey(1, "Enter", 4)).toBeNull();
  });

  it("OverviewCockpitWorkspace 渲染四 Tab 与右侧常驻检查器，导出态同屏展开全部画布防截断", () => {
    const baseProps = {
      activeTab: "ladder" as const,
      onTabChange: () => {},
      loading: false,
      workbench: {},
      decisionItems: [],
      visibleItems: [],
      selectedItem: null,
      group: "all" as const,
      stocks: [],
      stockTotal: 0,
      stockLoading: false,
      stockError: "",
      reviewDate: "2026-12-08",
      onGroupChange: () => {},
      onSelectSector: () => {},
      upStocks: sampleUpStocks,
      downStocks: sampleDownStocks,
      brokenStocks: sampleBrokenStocks,
      upTotal: 3,
      downTotal: 1,
      brokenTotal: 1,
      limitPoolLoading: false,
      limitPoolError: "",
      relay: baseOverview.short_term_relay,
      gpsData: null,
      gpsLoading: false,
      gpsError: "",
      mainlineBattleCards: [],
      mainlineBattleLoading: false,
      mainlineBattleError: "",
      turningPointData: null,
      turningPointLoading: false,
      turningPointError: "",
    };
    const Provider = PoolAdderProvider as ComponentType<{ reviewDate?: string; children?: ReactNode }>;
    const ladderHtml = renderToStaticMarkup(
      createElement(Provider, { reviewDate: "2026-12-08" }, createElement(OverviewCockpitWorkspace, baseProps)),
    );
    expect(ladderHtml).toContain('role="tablist"');
    expect(ladderHtml).toContain('id="market-leaders"');
    expect(ladderHtml).toContain('id="decision-sector-detail"');
    expect(ladderHtml).not.toContain('id="market-gps"');

    const exportHtml = renderToStaticMarkup(
      createElement(
        Provider,
        { reviewDate: "2026-12-08" },
        createElement(OverviewCockpitWorkspace, { ...baseProps, exporting: true }),
      ),
    );
    expect(exportHtml).toContain('id="ov-terminal-panel-balance"');
    expect(exportHtml).toContain('id="ov-terminal-panel-ladder"');
    expect(exportHtml).toContain('id="ov-terminal-panel-gps"');
    expect(exportHtml).toContain('id="ov-terminal-panel-sandtable"');
  });

  it("MarketHeatDashboard 单源接入深链自动切 Tab，globals.css 具备完整宽窄屏自适应断点", () => {
    const dashboard = readFileSync(new URL("../components/MarketHeatDashboard.tsx", import.meta.url), "utf8");
    const anchorKeys = readFileSync(new URL("../components/useAnchorNumberKeys.ts", import.meta.url), "utf8");
    const css = readFileSync(new URL("../app/globals.css", import.meta.url), "utf8");

    const selectedSectorSrc = readFileSync(new URL("../components/market-heat/SelectedSector.tsx", import.meta.url), "utf8");
    expect(dashboard).toContain("resolveCockpitTabFromHash");
    expect(dashboard).toContain('"market-gps",');
    expect(anchorKeys).toContain('new HashChangeEvent("hashchange")');
    expect(selectedSectorSrc).toContain("selection-stocks-scroll");
    expect(css).toContain(".selection-stocks-scroll");
    expect(css).toContain(".ov-terminal-inspector .detailed-stock-table");
    expect(css).toContain(".ov-terminal-split");
    expect(css).toContain("@media (max-width: 1180px)");
    expect(css).toContain("@media (max-width: 760px)");
  });
});
