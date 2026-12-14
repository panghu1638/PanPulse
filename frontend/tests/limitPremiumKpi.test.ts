/** 连板溢价 KPI（10-17 下杀蒸馏 #1 增量）展示契约。 */
import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

const read = (path: string) => readFileSync(new URL(path, import.meta.url), "utf8");

describe("连板溢价 KPI", () => {
  it("01 战术 HUD 底数带保留连板溢价格：主值=昨涨停今溢价，明细含连板细分+近5日趋势", () => {
    const dashboard = read("../components/MarketHeatDashboard.tsx");
    const hudModel = read("../components/market-heat/today/tacticalHudModel.ts");
    expect(hudModel).toContain('label: "连板溢价"');
    expect(hudModel).toContain("relay.next_day_premium_pct");
    // 连板股细分（观浪生口径第二数）
    expect(hudModel).toContain("lianban_premium_pct");
    expect(hudModel).toContain("连板股细分待积累"); // 数据缺失时的兜底文案
    // 近5日趋势来自 pulse 历史（当日之前，不与主值重复）
    expect(dashboard).toContain("premiumTrend5d");
    expect(dashboard).toContain("d.trade_date < data.trade_date");
  });

  it("tone 规则：<-2 深绿(down) / <0 警示(warn=打板冰点) / ≥0 红(up)", () => {
    const hudModel = read("../components/market-heat/today/tacticalHudModel.ts");
    const idx = hudModel.indexOf('label: "连板溢价"');
    const segment = hudModel.slice(idx, idx + 1200);
    expect(segment).toContain("< -2");
    expect(segment).toContain('"down"');
    expect(segment).toContain("< 0");
    expect(segment).toContain('"warn"');
    expect(segment).toContain('"up"');
    expect(segment).toContain("打板生态冰点");
  });

  it("类型链路：relay 与 pulse 日子均带连板细分字段", () => {
    const types = read("../types/index.ts");
    expect(types.match(/lianban_premium_pct\?: number \| null;/g)?.length).toBeGreaterThanOrEqual(2);
    expect(types.match(/lianban_sample_count\?: number;/g)?.length).toBeGreaterThanOrEqual(2);
  });
});
