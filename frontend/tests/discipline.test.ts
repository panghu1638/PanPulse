import { describe, expect, it } from "vitest";

import {
  buildDisciplineAssessment,
  calculatePortfolioCapital,
  calculateResultR,
  countHoldingTradingDays,
} from "@/lib/discipline";
import type { PortfolioRiskSummary } from "@/lib/portfolioRisk";
import type { KlineItem, Quote, Review } from "@/types";
import DisciplineCard from "@/components/DisciplineCard";
import { createElement } from "react";
import { act, create, type ReactTestInstance, type ReactTestRenderer } from "react-test-renderer";
import type { MarketOverview } from "@/types";

function review(patch: Partial<Review>): Review {
  return {
    symbol: "000001",
    review_date: "2026-07-24",
    ...patch,
  };
}

function kline(date: string): KlineItem {
  return { date, open: 10, high: 11, low: 9, close: 10, vol: 100, amount: 1000 };
}

const portfolioRisk: PortfolioRiskSummary = {
  holdingCount: 1,
  holdings: [],
  investedCapitalYuan: 20000,
  exposurePct: null,
  exposureLimitPct: 100,
  breachedStopCount: 0,
  missingStopCount: 0,
  unconfirmedStopOrderCount: 0,
  blockNewPositions: false,
  blockers: [],
  warnings: [],
};

function assess(patch: {
  review: Review;
  quote?: Quote | null;
  sessionStopPrice?: number | null;
  market?: MarketOverview | null;
}) {
  return buildDisciplineAssessment({
    review: patch.review,
    quote: patch.quote ?? null,
    kline: [],
    market: patch.market ?? null,
    totalCapitalYuan: portfolioRisk.investedCapitalYuan,
    portfolioRisk,
    sessionStopPrice: patch.sessionStopPrice,
  });
}

describe("discipline helpers", () => {
  it("calculates portfolio capital from the latest holding per symbol", () => {
    const history = [
      review({ id: 1, symbol: "000001", review_date: "2026-07-22", position_status: "holding", current_position: 20 }),
      review({ id: 2, symbol: "000001", review_date: "2026-07-23", position_status: "exited", current_position: 0 }),
      review({ id: 3, symbol: "000002", review_date: "2026-07-23", position_status: "holding", current_position: 30, position_unit_amount: 200000 }),
    ];

    expect(calculatePortfolioCapital(history, review({ symbol: "", position_status: "watch" }))).toBe(60000);
  });

  it("counts unique trading days within the holding window", () => {
    const rows = [
      kline("2026-07-20"),
      kline("2026-07-21"),
      kline("2026-07-21"),
      kline("2026-07-22"),
      kline("2026-07-23"),
    ];

    expect(countHoldingTradingDays(rows, "2026-07-21", "2026-07-22")).toBe(2);
    expect(countHoldingTradingDays(rows)).toBeNull();
  });

  it("calculates R multiples from entry, initial stop, and exit", () => {
    expect(calculateResultR(review({ holding_cost: 100, initial_stop_price: 95, exit_price: 110 }))).toBe(2);
    expect(calculateResultR(review({ holding_cost: 100, initial_stop_price: 100, exit_price: 110 }))).toBeNull();
    expect(calculateResultR(review({ holding_cost: 100, initial_stop_price: 95 }))).toBeNull();
  });

  it("sizes positions on unit capital, not invested capital (2026-09-18 P1)", () => {
    // 持仓20%、成本100、止损90（10%距离）：0.5% 风险预算 → 5%。
    // 旧版基数=已投入本金(2万)：0.5%×2万/10%/10万 = 1%（越持有建议越小）
    const assessment = assess({
      review: review({
        position_status: "holding",
        holding_cost: 100,
        stop_price: 90,
        current_position: 20,
        position_unit_amount: 100000,
        risk_budget_pct: 0.5,
      }),
    });
    expect(assessment.recommendedPositionPct).toBe(5);
  });

  it("judges today's session by the stop that was in force, not a just-raised one", () => {
    const raised = review({
      position_status: "holding",
      holding_cost: 100,
      stop_price: 10.5,
      current_position: 20,
    });
    const lowBetweenStops: Quote = {
      symbol: "000001", name: "", trade_date: "2026-09-18",
      open: 10.8, high: 11, low: 10.3, close: 10.9,
    } as unknown as Quote;
    // 当日 low 10.3 高于当时生效防守价 10.2：不算触发
    const withSession = assess({ review: raised, quote: lowBetweenStops, sessionStopPrice: 10.2 });
    expect(withSession.issues.map((issue) => issue.code)).not.toContain("intraday_stop_touched");
    expect(withSession.issues.map((issue) => issue.code)).not.toContain("stop_breached");
    // 无历史防守价时回落当前防守价（行为与旧版一致）
    const withoutSession = assess({ review: raised, quote: lowBetweenStops });
    expect(withoutSession.issues.map((issue) => issue.code)).toContain("intraday_stop_touched");
  });

  it("blocks buy plans lacking entry trigger or stop (2026-09-23 P1-E)", () => {
    // 观察票选「买入」但没填触发价/确认条件/止损：issues 有 block 级
    // missing_entry_trigger + entry_without_stop，旧版 blockedActions 为空
    // 可畅通保存——修复后 buy/add 必须被锁
    const assessment = assess({
      review: review({
        position_status: "watch",
        next_action: "buy",
        trigger_price: 0,
        trigger_condition: "",
        stop_price: null,
        planned_position: 10,
      }),
    });
    expect(assessment.issues.map((issue) => issue.code)).toContain("missing_entry_trigger");
    expect(assessment.issues.map((issue) => issue.code)).toContain("entry_without_stop");
    expect(assessment.blockedActions).toContain("buy");
    expect(assessment.blockedActions).toContain("add");
  });

  it("does not block buy when the entry plan is complete (P1-E 回归)", () => {
    // 触发价/条件/止损/仓位齐全的买入计划不应被新映射误伤
    const assessment = assess({
      review: review({
        position_status: "watch",
        next_action: "buy",
        trigger_price: 10.5,
        trigger_condition: "放量突破平台",
        stop_price: 10.0,
        initial_stop_price: 10.0,
        planned_position: 10,
        risk_budget_pct: 0.5,
      }),
    });
    expect(assessment.blockedActions).not.toContain("buy");
    expect(assessment.blockedActions).not.toContain("add");
  });

  it("shows the effective permission reason when the position cap is zero", async () => {
    const market = {
      suggested_emotion: "修复期",
      tomorrow_plan: {
        permission: "forbidden",
        label: "禁止新开仓",
        primary_action: "只减不加",
        max_position_pct: 0,
        reasons: [],
        permission_reasons: ["上证3716.28 收在MA20下方（MA20 3847.74）"],
      },
    } as unknown as MarketOverview;
    const assessment = assess({
      review: review({
        position_status: "watch",
        next_action: "buy",
        holding_cost: 100,
        stop_price: 90,
        initial_stop_price: 90,
        risk_budget_pct: 0.5,
      }),
      market,
    });
    expect(assessment.recommendedPositionPct).toBe(0);
    expect(assessment.positionCapReason).toBe("上证3716.28 收在MA20下方（MA20 3847.74）");

    let renderer!: ReactTestRenderer;
    await act(async () => {
      renderer = create(createElement(DisciplineCard, { assessment }));
    });
    const reason = renderer.root.findByProps({ className: "discipline-position-cap-reason" });
    expect((reason as ReactTestInstance).children[0]).toBe("上证3716.28 收在MA20下方（MA20 3847.74）");
  });

  it("syncs server entryGate sentiment multiplier and blocks when server cap is 0 (Wave 2)", () => {
    const market = {
      suggested_emotion: "修复期",
      tomorrow_plan: { permission: "normal", label: "可操作", primary_action: "精选主线", max_position_pct: 60, reasons: [] },
    } as unknown as MarketOverview;
    // 1) 服务端情绪子闸折半：60% × 0.5 = 30%
    const halved = buildDisciplineAssessment({
      review: review({
        position_status: "watch",
        next_action: "buy",
        trigger_price: 10.0,
        trigger_condition: "放量突破",
        stop_price: 9.9,
        initial_stop_price: 9.9,
        planned_position: 40,
        risk_budget_pct: 0.5,
      }),
      quote: null,
      kline: [],
      market,
      totalCapitalYuan: 0,
      portfolioRisk,
      entryGate: {
        permission: "normal",
        base_cap_pct: 60,
        cap_pct: 30,
        reasons: ["炸板率偏高×0.5"],
        sentiment: { available: true, factor: 0.5 },
      },
    });
    expect(halved.singlePositionLimitPct).toBe(30);
    expect(halved.recommendedPositionPct).toBe(30);
    expect(halved.positionCapReason).toContain("30%");
    expect(halved.issues.map((i) => i.code)).toContain("position_over_risk_budget");

    // 2) 服务端情绪子闸封死（cap_pct=0）→ 锁定 buy/add
    const blocked = buildDisciplineAssessment({
      review: review({
        position_status: "watch",
        next_action: "buy",
        trigger_price: 10.0,
        trigger_condition: "放量突破",
        stop_price: 9.7,
        initial_stop_price: 9.7,
        planned_position: 10,
      }),
      quote: null,
      kline: [],
      market,
      totalCapitalYuan: 0,
      portfolioRisk,
      entryGate: {
        permission: "blocked",
        base_cap_pct: 60,
        cap_pct: 0,
        reasons: ["情绪周期冰点禁止开仓"],
        sentiment: { available: true, factor: 0 },
      },
    });
    expect(blocked.blockedActions).toContain("buy");
    expect(blocked.blockedActions).toContain("add");
    expect(blocked.issues.map((i) => i.code)).toContain("server_entry_gate_closed");
  });

  it("recommends observe (not sell) when a watch stock has invalid logic (Wave 2)", () => {
    const assessment = assess({
      review: review({
        position_status: "watch",
        next_action: "observe",
        logic_status: "invalid",
      }),
    });
    expect(assessment.issues.map((i) => i.code)).not.toContain("invalid_logic_not_exiting");
    expect(assessment.recommendation.action).toBe("observe");
    expect(assessment.recommendation.label).toBe("回避观察");
  });
});
