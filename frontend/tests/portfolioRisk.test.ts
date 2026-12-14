import { describe, expect, it } from "vitest";
import { calculatePortfolioRisk } from "@/lib/portfolioRisk";
import type { MarketOverview, Quote, Review, ReviewPoolItem, RiskSettings } from "@/types";

function review(overrides: Partial<Review> & { symbol: string }): Review {
  return {
    id: 1,
    review_date: "2026-08-20",
    name: "样本股",
    position_status: "holding",
    current_position: 30,
    stop_price: null,
    sector_name: "半导体",
    ...overrides,
  } as Review;
}

function poolItem(overrides: Partial<ReviewPoolItem> & { symbol: string }): ReviewPoolItem {
  return {
    review_date: "2026-08-20",
    name: "样本股",
    latest_position_status: "holding",
    active_stop_price: 9.0,
    stop_order_confirmed: true,
    latest_close: 10.0,
    ...overrides,
  } as ReviewPoolItem;
}

const market = { suggested_emotion: "修复期" } as MarketOverview;
const settings = {} as RiskSettings;

function run(overrides: Partial<Parameters<typeof calculatePortfolioRisk>[0]>) {
  return calculatePortfolioRisk({
    reviews: [],
    current: review({ symbol: "600000" }),
    pool: [],
    settings,
    market,
    date: "2026-08-20",
    quote: null,
    ...overrides,
  });
}

describe("calculatePortfolioRisk", () => {
  it("空仓时 exposure 为 null、闸门不关", () => {
    const result = run({ current: review({ symbol: "600000", position_status: "watch" }) });
    expect(result.holdingCount).toBe(0);
    expect(result.exposurePct).toBeNull();
    expect(result.blockNewPositions).toBe(false);
    expect(result.exposureLimitPct).toBe(60); // 修复期
  });

  it("按情绪周期取总仓位上限，未知环境回落 40%", () => {
    expect(run({ market: { suggested_emotion: "退潮期" } as MarketOverview }).exposureLimitPct).toBe(20);
    expect(run({ market: { suggested_emotion: "主升期" } as MarketOverview }).exposureLimitPct).toBe(80);
    expect(run({ market: null }).exposureLimitPct).toBe(40);
  });

  it("仓位汇总与投入本金按 unit_amount 口径折算", () => {
    const result = run({
      reviews: [
        review({ symbol: "600001", current_position: 30, position_unit_amount: 100000 }),
        review({ symbol: "600002", current_position: 50, position_unit_amount: 200000 }),
      ],
      current: review({ symbol: "600000", position_status: "watch" }),
    });
    expect(result.holdingCount).toBe(2);
    expect(result.exposurePct).toBe(80);
    // 10万×30% + 20万×50% = 13万
    expect(result.investedCapitalYuan).toBe(130000);
  });

  it("超上限关闸并在 blockers 标明环境与上限", () => {
    const result = run({
      reviews: [review({ symbol: "600001", current_position: 70 })],
      current: review({ symbol: "600000", position_status: "watch" }),
    });
    expect(result.exposurePct).toBe(70);
    expect(result.blockNewPositions).toBe(true);
    expect(result.blockers.some((b) => b.includes("修复期60%上限"))).toBe(true);
  });

  it("现价兜底链：当前票行情 → 池行收盘 → 智能复盘价，破位计数走最近一层", () => {
    const base = {
      reviews: [review({ symbol: "600001", stop_price: 9.5 })],
      current: review({ symbol: "600000", position_status: "watch" }),
    };
    // 行情只对当前复盘票生效：600001 的行情价 9.0 <= 9.5 → 破位
    expect(run({
      ...base,
      current: review({ symbol: "600001", stop_price: 9.5 }),
      quote: { close: 9.0 } as Quote,
    }).breachedStopCount).toBe(1);
    // 非当前票行情不参与：600001 走池行收盘 9.2 < 9.5 → 破位
    expect(run({
      ...base,
      quote: { close: 10 } as Quote,
      pool: [poolItem({ symbol: "600001", latest_close: 9.2 })],
    }).breachedStopCount).toBe(1);
    // 池行无收盘时回落 auto_current_price=9.4 → 破位
    expect(run({
      ...base,
      pool: [poolItem({ symbol: "600001", latest_close: null as unknown as number, auto_current_price: 9.4 })],
    }).breachedStopCount).toBe(1);
    // 各层都在止损上方 → 不计
    expect(run({
      ...base,
      quote: { close: 10 } as Quote,
      pool: [poolItem({ symbol: "600001", latest_close: 10.2 })],
    }).breachedStopCount).toBe(0);
  });

  it("止损价缺失时用初始止损兜底", () => {
    const result = run({
      reviews: [review({ symbol: "600001", stop_price: null, initial_stop_price: 9.8 })],
      pool: [poolItem({ symbol: "600001", latest_close: 9.0 })],
    });
    expect(result.breachedStopCount).toBe(1);
  });

  it("持仓池缺防守价/未确认条件单分别计数并关闸", () => {
    const result = run({
      pool: [
        poolItem({ symbol: "600001", active_stop_price: 0 }),
        poolItem({ symbol: "600002", stop_order_confirmed: false }),
      ],
      current: review({ symbol: "600000", position_status: "watch" }),
    });
    expect(result.missingStopCount).toBe(1);
    expect(result.unconfirmedStopOrderCount).toBe(1);
    expect(result.blockNewPositions).toBe(true);
  });

  it("复盘历史日期时不统计 cutoff 之后的记录", () => {
    const result = run({
      reviews: [
        review({ symbol: "600001", review_date: "2026-08-21", current_position: 50 }),
        review({ symbol: "600002", review_date: "2026-08-19", current_position: 20 }),
      ],
      date: "2026-08-20",
      current: review({ symbol: "600000", position_status: "watch", review_date: "2026-08-20" }),
    });
    expect(result.holdingCount).toBe(1);
    expect(result.exposurePct).toBe(20);
  });

  it("同票多条记录按日期+id取最新", () => {
    const result = run({
      reviews: [
        review({ id: 3, symbol: "600001", review_date: "2026-08-19", current_position: 50 }),
        review({ id: 2, symbol: "600001", review_date: "2026-08-19", current_position: 10 }),
      ],
      current: review({ symbol: "600000", position_status: "watch" }),
    });
    expect(result.holdingCount).toBe(1);
    expect(result.exposurePct).toBe(50);
  });

  it("RiskSettings 三条账户级熔断生效（止损风险/当日亏损/周回撤，Wave 2）", () => {
    // 1) 账户止损风险超上限：投入 10万，成本 10，防守价 9.5 → 止损风险 5000；总资产 10万 → 5% > 2%
    const r1 = run({
      reviews: [review({ symbol: "600001", current_position: 100, position_unit_amount: 100000, holding_cost: 10, stop_price: 9.5 })],
      current: review({ symbol: "600000", position_status: "watch" }),
      market: { suggested_emotion: "主升期" } as MarketOverview,
      settings: { account_equity_yuan: 100000, max_portfolio_stop_loss_pct: 2 } as RiskSettings,
    });
    expect(r1.blockNewPositions).toBe(true);
    expect(r1.blockers.some((b) => b.includes("账户止损风险超上限"))).toBe(true);

    // 2) 当日亏损触发熔断
    const r2 = run({
      current: review({ symbol: "600000", position_status: "watch" }),
      settings: {
        account_equity_yuan: 100000,
        status_date: "2026-08-20",
        daily_pnl_yuan: -2500,
        daily_loss_limit_pct: 2,
      } as RiskSettings,
    });
    expect(r2.blockNewPositions).toBe(true);
    expect(r2.blockers.some((b) => b.includes("当日亏损触发"))).toBe(true);

    // 3) 周回撤触发熔断
    const r3 = run({
      current: review({ symbol: "600000", position_status: "watch" }),
      settings: {
        weekly_drawdown_pct: 5.5,
        weekly_drawdown_limit_pct: 5,
      } as RiskSettings,
    });
    expect(r3.blockNewPositions).toBe(true);
    expect(r3.blockers.some((b) => b.includes("周回撤"))).toBe(true);
  });
});
