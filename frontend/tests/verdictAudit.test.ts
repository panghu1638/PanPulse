import { describe, expect, it } from "vitest";
import type { MarketPulseDay } from "@/types";
import { buildVerdictAudit, evaluatePlanOutcome } from "@/components/market-heat/verdictAudit";

function day(overrides: Partial<MarketPulseDay>): MarketPulseDay {
  return {
    trade_date: "2026-07-01",
    up: 2500,
    flat: 100,
    down: 2500,
    amount_yi: 20000,
    amount_percentile: 50,
    limit_up: 60,
    limit_down: 10,
    highest_board: 4,
    multi_board_count: 12,
    previous_limit_up_count: 55,
    promoted_count: 12,
    promotion_rate: 21.8,
    next_day_premium_pct: 1.2,
    premium_sample_count: 55,
    operation_score: 55,
    phase: "混沌期",
    phase_source: "recorded",
    plan_permission: "trial",
    plan_label: "允许小仓试错",
    plan_max_position_pct: 10,
    plan_source: "overview",
    data_source: "overview",
    ...overrides,
  };
}

describe("evaluatePlanOutcome", () => {
  it("marks defensive plans as hits when next-day premium stays poor", () => {
    const plan = day({ plan_permission: "forbidden", plan_label: "禁止新开仓" });
    const result = day({ next_day_premium_pct: -1.8 });
    expect(evaluatePlanOutcome(plan, result).outcome).toBe("hit");
  });

  it("marks defensive plans as misses when the market paid well", () => {
    const plan = day({ plan_permission: "observe" });
    const result = day({ next_day_premium_pct: 4.7 });
    expect(evaluatePlanOutcome(plan, result).outcome).toBe("miss");
  });

  it("marks trial plans as hits on positive premium", () => {
    const plan = day({ plan_permission: "trial" });
    const result = day({ next_day_premium_pct: 1.5 });
    expect(evaluatePlanOutcome(plan, result).outcome).toBe("hit");
  });

  it("marks trial plans as misses when premium turns clearly negative", () => {
    const plan = day({ plan_permission: "trial" });
    const result = day({ next_day_premium_pct: -2.4 });
    expect(evaluatePlanOutcome(plan, result).outcome).toBe("miss");
  });

  it("marks normal plans as misses when limit-downs explode", () => {
    const plan = day({ plan_permission: "normal" });
    const result = day({ next_day_premium_pct: 1.6, limit_down: 35 });
    expect(evaluatePlanOutcome(plan, result).outcome).toBe("miss");
  });

  it("falls back to the operation score when premium is missing", () => {
    const plan = day({ plan_permission: "forbidden" });
    const result = day({ next_day_premium_pct: null, operation_score: 30 });
    expect(evaluatePlanOutcome(plan, result).outcome).toBe("hit");
  });

  it("returns no_data without a stored plan or without any feedback", () => {
    expect(evaluatePlanOutcome(day({ plan_permission: "" }), day({})).outcome).toBe("no_data");
    expect(
      evaluatePlanOutcome(day({}), day({ next_day_premium_pct: null, operation_score: null })).outcome,
    ).toBe("no_data");
  });
});

describe("buildVerdictAudit", () => {
  it("builds sequential records and a hit rate excluding neutral days", () => {
    const days = [
      day({ trade_date: "2026-07-01", plan_permission: "forbidden", phase: "退潮期" }),
      day({ trade_date: "2026-07-02", next_day_premium_pct: -1.0, plan_permission: "trial", phase: "混沌期" }),
      day({ trade_date: "2026-07-03", next_day_premium_pct: 2.2, plan_permission: "observe", phase: "修复期" }),
      day({ trade_date: "2026-07-04", next_day_premium_pct: 1.2 }),
    ];
    const audit = buildVerdictAudit(days);
    expect(audit.records).toHaveLength(3);
    // forbidden + (-1.0) => hit; trial + 2.2 => hit; observe + 1.2 => neutral
    expect(audit.hits).toBe(2);
    expect(audit.misses).toBe(0);
    expect(audit.neutrals).toBe(1);
    expect(audit.hitRatePct).toBe(100);
    expect(audit.latest?.planDate).toBe("2026-07-03");
    expect(audit.byPhase.map((entry) => entry.phase)).toEqual(
      expect.arrayContaining(["退潮期", "混沌期"]),
    );
  });

  it("handles out-of-order input and empty lists", () => {
    expect(buildVerdictAudit([]).latest).toBeNull();
    const audit = buildVerdictAudit([
      day({ trade_date: "2026-07-02", next_day_premium_pct: -2.0 }),
      day({ trade_date: "2026-07-01", plan_permission: "forbidden" }),
    ]);
    expect(audit.records[0].planDate).toBe("2026-07-01");
    expect(audit.records[0].outcome).toBe("hit");
  });
});
