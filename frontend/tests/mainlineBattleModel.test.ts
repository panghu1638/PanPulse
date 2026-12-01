import { describe, expect, it } from "vitest";
import {
  buildMainlineBattleCards,
  type MainlineBattleCardsInput,
} from "../components/market-heat/mainlineBattleModel";
import type { DecisionItem } from "../components/market-heat/shared";
import type {
  BattlePlanItem,
  DecisionWorkbenchItem,
  MarketLimitStock,
} from "../types";

function item(overrides: Partial<DecisionItem>): DecisionItem {
  return {
    sector: "半导体",
    sectorDisplay: "半导体",
    boardCode: "BK1036",
    boardKind: "industry",
    isDynamic: false,
    ts_code: "512480.SH",
    name: "半导体ETF",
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
    decisionState: "mainline",
    decisionLabel: "共振确认",
    currentSectorPct: 3.8,
    currentBreadth: 78,
    largeOrderNetYi: null,
    largeOrderNetRatio: null,
    directTodayNetYi: 18.6,
    directFiveDayNetYi: 42.8,
    directTenDayNetYi: null,
    directFlowRatePct: null,
    actualStateLabel: "",
    actualScore: null,
    recentEtfFlowYi: null,
    etfFlowWindow: "3日",
    repairItem: null,
    rotationItem: null,
    directFundItem: null,
    evidence: "资金、价格与广度共振",
    family: "半导体",
    familyMemberCount: 3,
    isHaven: false,
    quotaDemoted: false,
    ...overrides,
  } as DecisionItem;
}

function workbench(overrides: Partial<DecisionWorkbenchItem>): DecisionWorkbenchItem {
  return {
    sector: "半导体",
    sector_display: "半导体",
    ts_code: "512480.SH",
    name: "半导体ETF",
    camp: "technology",
    camp_label: "科技",
    decision_state: "mainline",
    decision_label: "共振确认",
    evidence: "资金、价格与广度共振",
    board_code: "BK1036",
    board_kind: "industry",
    is_dynamic: false,
    relative_strength_5d: null,
    current_sector_pct: 3.8,
    current_breadth: 78,
    large_order_net_yi: null,
    large_order_net_ratio: null,
    direct_today_net_yi: 18.6,
    direct_five_day_net_yi: 42.8,
    recent_etf_flow_yi: null,
    etf_flow_window: "3日",
    amount_yi: null,
    flow_trend_label: "",
    lifecycle: null,
    divergence_check: null,
    retreat_warning: null,
    previous_state: "reflow",
    previous_label: "主动回流",
    family: "半导体",
    family_state: "mainline",
    family_state_label: "共振确认",
    family_previous_state: "reflow",
    family_member_count: 3,
    ...overrides,
  } as DecisionWorkbenchItem;
}

function stock(overrides: Partial<MarketLimitStock>): MarketLimitStock {
  return {
    symbol: "000000",
    ts_code: "000000.SZ",
    name: "测试股",
    industry: "半导体",
    price: 10,
    pct_chg: 10,
    amount_yi: 8,
    turnover_pct: 10,
    sealed_amount_yi: 2,
    streak: 2,
    limit_days: 1,
    limit_count: 1,
    first_limit_time: "10:15:00",
    last_limit_time: "10:15:00",
    open_count: 0,
    ...overrides,
  } as MarketLimitStock;
}

const battle: Record<string, BattlePlanItem> = {
  半导体: {
    sector: "半导体",
    board_code: "BK1036",
    board_kind: "industry",
    is_dynamic: false,
    search_code: null,
    decision_state: "mainline",
    decision_label: "共振确认",
    sector_pct: 3.8,
    lifecycle_label: "主升",
    sector_tier: 1,
    exec_tier: 3,
    exec_tier_label: "正常参与",
    capped: true,
    cap_note: "单板块上限20%",
    contrarian: false,
    retreat_warning: false,
  },
};

const baseInput: MainlineBattleCardsInput = {
  items: [
    item({
      sector: "PCB",
      sectorDisplay: "PCB",
      boardCode: "BK1",
      directFundItem: { score: 88 } as DecisionItem["directFundItem"],
      directTodayNetYi: 12.4,
      currentSectorPct: 3.1,
      family: "半导体",
    }),
    item({
      sector: "半导体",
      directFundItem: { score: 92 } as DecisionItem["directFundItem"],
      directTodayNetYi: 18.6,
      currentSectorPct: 3.8,
      family: "半导体",
    }),
    item({
      sector: "光模块",
      sectorDisplay: "光模块",
      boardCode: "BK2",
      directFundItem: { score: 75 } as DecisionItem["directFundItem"],
      directTodayNetYi: 6.1,
      currentSectorPct: 2.2,
      family: "半导体",
    }),
  ],
  workbench: {
    PCB: workbench({ sector: "PCB", board_code: "BK1" }),
    半导体: workbench({}),
    光模块: workbench({ sector: "光模块", board_code: "BK2" }),
  },
  battle,
  limitUpStocks: [
    stock({ symbol: "100001", ts_code: "100001.SZ", name: "微电", board_display: "PCB", streak: 3 }),
    stock({ symbol: "100002", ts_code: "100002.SZ", name: "无关股", board_display: "地产", streak: 4 }),
  ],
  brokenStocks: [
    stock({ symbol: "100003", ts_code: "100003.SZ", name: "科技", industry: "半导体", streak: 1, first_limit_time: "10:40:00" }),
  ],
};

describe("buildMainlineBattleCards", () => {
  it("groups a family to one strongest representative card", () => {
    const cards = buildMainlineBattleCards(baseInput);

    expect(cards).toHaveLength(1);
    expect(cards[0]).toMatchObject({
      family: "半导体",
      representativeSector: "半导体",
      stateLabel: "共振确认",
      previousStateLabel: "主动回流",
      previousKnown: true,
      stage: "accelerating",
      members: ["PCB", "半导体", "光模块"],
      directTodayNetYi: 18.6,
      directFiveDayNetYi: 42.8,
      sectorPct: 3.8,
      breadth: 78,
      score: 92,
      execTierLabel: "正常参与",
      capNote: "单板块上限20%",
    });
    expect(cards[0].leaders.map((leader) => leader.name)).toEqual(["微电"]);
    expect(cards[0].riskLeaders.map((leader) => leader.name)).toEqual(["科技"]);
  });

  it("R1/F1：workbench 无该家族条目 → previousKnown=false（昨日状态未知，不得当新进）", () => {
    // 判词工作台缺条目（如接口失败/未覆盖）：extra=undefined，昨日状态是
    // 缺档不是空——previousKnown=false，消费方（DayDeltaStrip）不计数不谎报
    const cards = buildMainlineBattleCards({ ...baseInput, workbench: {} });
    expect(cards).toHaveLength(1);
    expect(cards[0].previousKnown).toBe(false);
    expect(cards[0].previousStateLabel).toBeNull();
  });

  it("maps existing decision states to the five battle stages", () => {
    const stateCases = [
      ["watch", "brewing"],
      ["reflow", "confirming"],
      ["repair", "confirming"],
      ["absorption", "confirming"],
      ["mainline", "accelerating"],
      ["distribution", "divergence"],
      ["retreat", "retreat"],
    ] as const;

    const cards = buildMainlineBattleCards({
      ...baseInput,
      items: stateCases.map(([state], index) => item({
        sector: `方向${index}`,
        sectorDisplay: `方向${index}`,
        family: `家族${index}`,
        decisionState: state,
        decisionLabel: state,
        directFundItem: null,
      })),
      workbench: Object.fromEntries(stateCases.map(([state], index) => [
        `方向${index}`,
        workbench({
          sector: `方向${index}`,
          family: `家族${index}`,
          family_state: state,
          family_state_label: state,
          family_previous_state: null,
          previous_state: null,
          previous_label: null,
        }),
      ])),
      battle: {},
      limitUpStocks: [],
      brokenStocks: [],
    });

    const stageByFamily = new Map(cards.map((card) => [card.family, card.stage]));
    expect(stateCases.map((entry, index) => stageByFamily.get(`家族${index}`))).toEqual(stateCases.map(([, stage]) => stage));
  });

  it("lets explicit risk signals override an offensive state", () => {
    const cards = buildMainlineBattleCards({
      ...baseInput,
      workbench: {
        PCB: workbench({ sector: "PCB", board_code: "BK1" }),
        半导体: workbench({
          retreat_warning: {
            signal_count: 2,
            reasons: ["空间板断板", "净流入转负"],
          } as DecisionWorkbenchItem["retreat_warning"],
        }),
        光模块: workbench({ sector: "光模块", board_code: "BK2" }),
      },
    });

    expect(cards[0].stage).toBe("retreat");
    expect(cards[0].invalidationReasons).toEqual(["空间板断板", "净流入转负"]);
  });

  it("uses direct-fund price and breadth as fallback evidence fields", () => {
    const cards = buildMainlineBattleCards({
      ...baseInput,
      items: [item({
        currentSectorPct: null,
        currentBreadth: null,
        directFundItem: { score: 92, pct_chg: 3.8, up_ratio: 78 } as DecisionItem["directFundItem"],
      })],
      workbench: { 半导体: workbench({ current_sector_pct: null, current_breadth: null }) },
      battle: {},
      limitUpStocks: [],
      brokenStocks: [],
    });

    expect(cards[0].sectorPct).toBe(3.8);
    expect(cards[0].breadth).toBe(78);
  });

  it("never attaches stocks by fuzzy sector matching", () => {
    const cards = buildMainlineBattleCards({
      ...baseInput,
      workbench: {
        PCB: workbench({ sector: "PCB", board_code: "BK1", board_leaders: undefined, leaders: undefined }),
        半导体: workbench({ board_leaders: undefined, leaders: undefined }),
        光模块: workbench({ sector: "光模块", board_code: "BK2", board_leaders: undefined, leaders: undefined }),
      },
      limitUpStocks: [
        stock({ name: "半导体设备", board_display: "半导体设备", industry: "机械设备", streak: 5 }),
      ],
      brokenStocks: [],
    });

    expect(cards[0].leaders).toHaveLength(0);
    expect(cards[0].degraded).toBe(true);
  });
});

// 2026-10-17 联审：传导证据链下线，buildMainlineTransmissionChains 已随区块移除
// （卡片/盘中数据链保留，详见 tests/mainlineBattleMap.test.ts 负向锁定）
