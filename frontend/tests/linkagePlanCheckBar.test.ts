import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { buildSectorChainGate } from "@/components/intraday/sectorChainGateModel";
import {
  sortPlanCheckItems,
  summarizePlanCheck,
  type LinkagePlanCheckItem,
} from "@/components/intraday/linkagePlanCheckModel";
import type { MarketLimitStock } from "@/types";

function item(overrides: Partial<LinkagePlanCheckItem> = {}): LinkagePlanCheckItem {
  return {
    sector: "兑现板块",
    plan_state: "加速",
    state_reason: "净流入占比>6%且涨幅>2.5%（涨停≥3家确认）",
    plan_score: 80,
    live_pct: 1.2,
    verdict: "fulfilled",
    ...overrides,
  };
}

describe("intraday linkage plan-check model", () => {
  it("summarizes every verdict, including unmatched live sectors", () => {
    const summary = summarizePlanCheck([
      item(),
      item({ sector: "走弱板块", live_pct: -0.6, verdict: "weakening" }),
      item({ sector: "等待板块", plan_state: "启动", live_pct: 0.2, verdict: "pending" }),
      item({ sector: "缺实时", live_pct: null, verdict: "missing" }),
    ]);

    expect(summary).toEqual({
      total: 4,
      fulfilled: 1,
      weakening: 1,
      pending: 1,
      missing: 1,
    });
  });

  it("puts weakening first, keeps plan order for the rest, and sinks missing", () => {
    const sorted = sortPlanCheckItems([
      item({ sector: "缺实时", live_pct: null, verdict: "missing" }),
      item({ sector: "兑现板块" }),
      item({ sector: "等待板块", plan_state: "启动", live_pct: 0.2, verdict: "pending" }),
      item({ sector: "走弱板块", plan_state: "扩散", live_pct: -0.6, verdict: "weakening" }),
      item({ sector: "兑现乙", plan_state: "扩散", live_pct: 1.8 }),
    ]);

    expect(sorted.map((entry) => entry.sector)).toEqual([
      "走弱板块",
      "兑现板块",
      "等待板块",
      "兑现乙",
      "缺实时",
    ]);
  });
});

describe("sector chain gate model", () => {
  const stock = (industry: string): MarketLimitStock => ({
    symbol: industry,
    ts_code: industry,
    name: industry,
    industry,
    price: 10,
    pct_chg: 10,
    amount_yi: 5,
    turnover_pct: 10,
    sealed_amount_yi: 1,
    streak: 1,
    limit_days: 1,
    limit_count: 1,
    first_limit_time: "09:31",
    last_limit_time: "09:31",
    open_count: 0,
  } as MarketLimitStock);
  const upStocks = ["电子", "电子", "电子"].map(stock);
  const planItem = (sector: string) => ({
    sector,
    plan_state: "加速",
    state_reason: "测试",
    plan_score: 80,
    live_pct: 2.1,
    verdict: "fulfilled" as const,
  });
  const planItems = [planItem("电子")];
  const base = {
    date: "2026-11-05",
    poolTradeDate: "2026-11-05",
    poolError: "",
    upStocks,
    prevUpStocks: [stock("电子"), stock("电子"), stock("银行")],
    prevFailed: false,
    planItems,
    planLiveAvailable: true,
    planLiveDate: "2026-11-05",
    planError: "",
    fundTradeDate: "2026-11-05",
    boardFundMap: new Map([["电子", { window: 1.2, today: 3.4 }]]),
  };

  it("allows a sector only when live pool, previous pool, live plan, and fund all match exactly", () => {
    expect(buildSectorChainGate(base)).toEqual({
      status: "ready",
      blockers: [],
      candidates: [{
        sector: "电子",
        planState: "加速",
        livePct: 2.1,
        limitCount: 3,
        prevLimitCount: 2,
        fundWindowYi: 1.2,
        fundTodayYi: 3.4,
      }],
    });
  });

  it("marks a sector absent from yesterday's pool as fresh (prevLimitCount 0) without filtering it", () => {
    const result = buildSectorChainGate({ ...base, prevUpStocks: [stock("银行")] });

    expect(result.status).toBe("ready");
    expect(result.candidates.map((c) => [c.sector, c.prevLimitCount])).toEqual([["电子", 0]]);
  });

  it("fails closed when any source is missing", () => {
    const result = buildSectorChainGate({
      ...base,
      poolTradeDate: "2026-11-04",
      poolError: "pool unavailable",
      prevUpStocks: null,
      prevFailed: true,
      planItems: null,
      planLiveAvailable: false,
      planLiveDate: "",
      planError: "source unavailable",
      fundTradeDate: null,
      boardFundMap: new Map(),
    });

    expect(result.status).toBe("blocked");
    expect(result.candidates).toEqual([]);
    expect(result.blockers).toEqual(["live_pool", "prev_pool", "plan", "fund"]);
  });

  it("treats an empty previous pool as a caliber anomaly and blocks", () => {
    expect(buildSectorChainGate({ ...base, prevUpStocks: [] }))
      .toEqual({ status: "blocked", blockers: ["prev_pool"], candidates: [] });
  });

  it("blocks the plan source when its live date differs from the page date (no cross-day mix)", () => {
    const result = buildSectorChainGate({
      ...base,
      date: "2026-10-30",
      poolTradeDate: "2026-10-30",
      fundTradeDate: "2026-10-30",
    });

    expect(result).toEqual({ status: "blocked", blockers: ["plan"], candidates: [] });
  });

  it("blocks the fund source when its trade date differs from the page date", () => {
    expect(buildSectorChainGate({ ...base, fundTradeDate: "2026-11-04" }))
      .toEqual({ status: "blocked", blockers: ["fund"], candidates: [] });
  });

  it("requires both today and window net inflow for a candidate", () => {
    const outflow = buildSectorChainGate({
      ...base,
      planItems: [planItem("电子"), planItem("银行"), planItem("煤炭")],
      upStocks: [...upStocks, ...["银行", "银行", "银行", "煤炭", "煤炭", "煤炭"].map(stock)],
      boardFundMap: new Map([
        ["电子", { window: -0.5, today: 3.4 }],
        ["银行", { window: 1.2, today: -2 }],
        ["煤炭", { window: 0, today: 1 }],
      ]),
    });

    expect(outflow).toEqual({ status: "blocked", blockers: ["intersection"], candidates: [] });
  });

  it("does not fuzzy-match a differently named fund or plan sector", () => {
    const result = buildSectorChainGate({
      ...base,
      boardFundMap: new Map([["半导体", { window: 1, today: 2 }]]),
    });

    expect(result).toEqual({ status: "blocked", blockers: ["intersection"], candidates: [] });
  });
});

describe("intraday linkage plan-check wiring", () => {
  it("mounts the plan-check bar beside the continuity bar without another timer", () => {
    const page = readFileSync(
      new URL("../components/IntradayRhythmPage.tsx", import.meta.url),
      "utf8",
    );
    const bar = readFileSync(
      new URL("../components/intraday/LinkagePlanCheckBar.tsx", import.meta.url),
      "utf8",
    );

    expect(page).toContain("<SectorContinuityBar");
    expect(page).toContain("<LinkagePlanCheckBar");
    expect(page).toContain("chain={sectorChainInput}");
    expect(page).toContain("fundTradeDate: data?.trade_date");
    expect(page).toContain("setPlanCheckTick((tick) => tick + 1)");
    expect(page).toContain("refreshTick={planCheckTick}");
    expect(bar).not.toContain("setInterval");
    expect(bar).toContain("refreshTick");
    expect(bar).toContain("buildSectorChainGate");
  });

  it("puts the after-close plan check first in the digest card (plan → continuity → digest)", () => {
    const page = readFileSync(
      new URL("../components/IntradayRhythmPage.tsx", import.meta.url),
      "utf8",
    );
    const planAt = page.indexOf("<LinkagePlanCheckBar");
    const continuityAt = page.indexOf("<SectorContinuityBar");
    const digestAt = page.indexOf("<SectorLimitDigest");
    expect(planAt).toBeGreaterThan(-1);
    expect(continuityAt).toBeGreaterThan(planAt);
    expect(digestAt).toBeGreaterThan(continuityAt);
  });

  it("renders the radar six-state plan and the empty-plan reason, without transmission roles", () => {
    const bar = readFileSync(
      new URL("../components/intraday/LinkagePlanCheckBar.tsx", import.meta.url),
      "utf8",
    );

    expect(bar).toContain("item.plan_state");
    expect(bar).toContain("item.state_reason");
    expect(bar).toContain("plan_reason");
    expect(bar).not.toContain("leader_fired_follower_waiting");
    expect(bar).not.toContain("PLAN_CHECK_ROLE_LABEL");
  });
});
