import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

// 2026-08-23 质询驱动：主力净流入(f62)此前只富化/渲染 direction=up 的
// 涨停池——闸门是从「开盘涨幅只对涨停票有意义」时代继承的副作用。
// 炸板/跌停组问「谁在卖」比连板组问「谁在锁仓」更有决策价值，三栏都要有，
// 且提示文案按组改写（跌停组的语义与涨停组相反方向解读）
describe("ladder main-capital flow chips across all three directions", () => {
  const column = readFileSync(new URL("../components/market-heat/LimitStockColumn.tsx", import.meta.url), "utf8");
  const ladder = readFileSync(new URL("../components/market-heat/MarketCoreLadder.tsx", import.meta.url), "utf8");

  it("renders the shared main-flow chip in up, broken, and down branches", () => {
    expect(column).toContain("const mainFlow = stock.main_net_yi == null ? null : (");
    // 三个 direction 分支都必须挂同一个徽章，而不是只写在 up 分支
    const uses = column.split("{mainFlow}").length - 1;
    expect(uses).toBeGreaterThanOrEqual(3);
  });

  it("writes direction-specific tooltips instead of reusing the limit-up wording", () => {
    // 涨停：正=锁仓助攻 / 负=拉高出货（既有文案）
    expect(column).toContain("正=主力锁仓助攻");
    // 炸板：负=出货实锤、回封概率低；正=洗盘/回封候选
    expect(column).toContain("回封概率低");
    // 跌停：负=封跌停出货、风险传导确认；正=逆势承接（地天板观察点）
    expect(column).toContain("封跌停出货");
    expect(column).toContain("地天板");
  });

  it("keeps all four ladder columns on the shared column component", () => {
    expect(ladder).toContain('title="连板与空间核心"');
    expect(ladder).toContain('title="炸板与亏钱效应"');
    expect(ladder).toContain('title="跌停与风险传导"');
    expect(ladder.match(/<LimitStockColumn /g)?.length).toBeGreaterThanOrEqual(4);
  });
});
