import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

// UI 文案中文化（9/6 用户报告「为什么又显示英文了」全局审查）：
// 用户可见文案禁夹生英文（术语除外：MA20/T+1/ETF/beta 行话与 tushare 数据源名保留）
describe("copy hygiene: no raw English in user-visible text", () => {
  const strip = readFileSync(new URL("../components/market-heat/StyleIndexesStrip.tsx", import.meta.url), "utf8");
  const battle = readFileSync(new URL("../components/market-heat/BattlePlanStrip.tsx", import.meta.url), "utf8");

  it("index strip header stays Chinese (regime removed)", () => {
    expect(strip).toContain('"指数环境 · MA20 位置"');
    expect(strip).not.toContain("MA20 regime\"");
    expect(strip).toContain("5日相对上证悬停可见");
    expect(strip).not.toContain("在悬停");
  });

  it("battle plan keeps Chinese wording for risk-off", () => {
    expect(battle).toContain("资金避险信号，只观察不进攻");
    expect(battle).not.toContain("risk-off 证据");
  });
});
