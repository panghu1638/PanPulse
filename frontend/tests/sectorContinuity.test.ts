import { describe, expect, it } from "vitest";

import { buildContinuity } from "../components/intraday/SectorContinuityBar";
import type { MarketLimitStock } from "../types";

// 盘中节奏审查 2026-09-10 缺陷3 回归：回退态守卫原按「自然日减一」判定，
// 周一盘前（回退池=上周五≠周日）守卫失效，今日池与昨日池同源自比输出
// 100% 接力假判词——改为「池归属日≠请求日」语义后此处锁行为
function stock(board: string, symbol = "600000"): MarketLimitStock {
  return {
    symbol,
    ts_code: `${symbol}.SH`,
    name: `股${symbol}`,
    industry: board,
    board_display: board,
    price: 10,
    pct_chg: 10,
    amount_yi: 1,
    turnover_pct: 5,
    sealed_amount_yi: 1,
    streak: 1,
  } as MarketLimitStock;
}

describe("buildContinuity 回退态守卫（周一/节假日盘前）", () => {
  it("周一盘前：池回退上周五，同源数据也不输出判词", () => {
    const result = buildContinuity([stock("PCB")], [stock("PCB")], {
      date: "2026-09-07",
      poolTradeDate: "2026-09-04",
    });
    expect(result).toBeNull();
  });

  it("节假日后首日盘前：池回退节前最后交易日，同样不输出判词", () => {
    const result = buildContinuity([stock("算力")], [stock("算力")], {
      date: "2026-10-09",
      poolTradeDate: "2026-09-30",
    });
    expect(result).toBeNull();
  });

  it("盘中正常态：池归属=请求日，输出 carry/fresh/gone", () => {
    const result = buildContinuity(
      [stock("PCB", "600001"), stock("机器人", "600002")],
      [stock("PCB", "600001"), stock("证券", "600003")],
      { date: "2026-09-07", poolTradeDate: "2026-09-07" },
    );
    expect(result).not.toBeNull();
    expect(result!.carry).toEqual(["PCB"]);
    expect(result!.fresh).toEqual(["机器人"]);
    expect(result!.gone).toEqual(["证券"]);
    expect(result!.todayCount).toBe(2);
  });

  it("昨日池未加载（null）不输出", () => {
    expect(buildContinuity([stock("PCB")], null, { date: "2026-09-07" })).toBeNull();
  });

  it("poolTradeDate 缺省（旧调用方未传）不拦截比对", () => {
    expect(buildContinuity([stock("PCB")], [stock("PCB")], { date: "2026-09-07" })).not.toBeNull();
  });
});
