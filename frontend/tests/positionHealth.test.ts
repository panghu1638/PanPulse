import { describe, expect, it } from "vitest";

import { buildPositionHealth } from "@/lib/positionHealth";
import type { KlineItem, MoneyflowItem, Quote, Review } from "@/types";

const quote: Quote = {
  symbol: "000001",
  name: "测试股票",
  asset_type: "stock",
  trade_date: "2026-07-24",
  open: 101,
  high: 106,
  low: 99,
  close: 105,
  pre_close: 100,
  change: 5,
  pct_chg: 5,
  amount_yuan: 100000000,
  vol_lots: 100000,
  turnover_rate: 2,
  pe: 20,
  pb: 2,
  total_mv: 1000000,
  circ_mv: 800000,
};

function kline(date: string, close: number, high = close + 1): KlineItem {
  return { date, open: close - 1, high, low: close - 2, close, vol: 100, amount: 1000 };
}

function flow(date: string, net: number): MoneyflowItem {
  return {
    date,
    net_mf_amount: net,
    buy_lg_amount: 0,
    sell_lg_amount: 0,
    buy_elg_amount: 0,
    sell_elg_amount: 0,
  };
}

describe("buildPositionHealth", () => {
  it("calculates profit, peak drawdown, stop distance, and five-day flow", () => {
    const review: Review = {
      symbol: "000001",
      review_date: "2026-07-24",
      position_status: "holding",
      holding_cost: 100,
      holding_shares: 1000,
      stop_price: 98,
      entry_date: "2026-07-21",
      logic_status: "valid",
      current_position: 20,
    };
    const health = buildPositionHealth(
      quote,
      [kline("2026-07-21", 100), kline("2026-07-22", 108, 110), kline("2026-07-23", 106), kline("2026-07-24", 105)],
      [flow("2026-07-18", 100), flow("2026-07-21", 200), flow("2026-07-22", -50), flow("2026-07-23", 300), flow("2026-07-24", 450)],
      review,
    );

    expect(health.unrealizedPct).toBe(5);
    expect(health.unrealizedAmount).toBe(5000);
    expect(health.holdingDays).toBe(4);
    expect(health.peakReturnPct).toBe(10);
    expect(health.drawdownFromPeakPct).toBeCloseTo(-4.545, 3);
    // 距防守价以现价为分母：(105-98)/105=6.667%（旧口径以防守价 98 为分母得 7.143%）
    expect(health.stopDistancePct).toBeCloseTo(6.667, 3);
    expect(health.mainFlow5Wan).toBe(1000);
  });

  it("raises risk to the maximum when logic and stop are both invalid", () => {
    const health = buildPositionHealth(
      { ...quote, close: 90 },
      [kline("2026-07-24", 90, 120)],
      [flow("2026-07-24", -1000)],
      {
        symbol: "000001",
        review_date: "2026-07-24",
        holding_cost: 110,
        stop_price: 95,
        logic_status: "invalid",
        current_position: 60,
        entry_date: "2026-07-24",
      },
    );

    expect(health.riskScore).toBe(100);
    expect(health.summary).toContain("持仓逻辑失效");
  });
});
