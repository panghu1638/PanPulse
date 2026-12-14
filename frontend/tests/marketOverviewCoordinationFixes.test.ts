import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import type { RotationFlowDay, StyleScoreDay } from "@/types";
import { styleScoreTooltip } from "@/components/market-heat/shared";

const dashboard = readFileSync(new URL("../components/MarketHeatDashboard.tsx", import.meta.url), "utf8");
const api = readFileSync(new URL("../lib/api.ts", import.meta.url), "utf8");
const header = readFileSync(new URL("../components/market-heat/MarketHeatHeader.tsx", import.meta.url), "utf8");
const poolAdder = readFileSync(new URL("../components/market-heat/usePoolAdder.ts", import.meta.url), "utf8");
const technologyFlow = readFileSync(new URL("../components/market-heat/TechnologyFlowPanel.tsx", import.meta.url), "utf8");
const globalStyles = readFileSync(new URL("../app/globals.css", import.meta.url), "utf8");

describe("market overview component coordination fixes", () => {
  it("keys deferred evidence work by trade date", () => {
    expect(dashboard).toContain("useRef<{ tradeDate: string; promise: Promise<void> } | null>(null)");
    expect(dashboard).toContain("evidenceLoadPromiseRef.current?.tradeDate === tradeDate");
    expect(dashboard).not.toContain("if (!force && evidenceLoadPromiseRef.current) return evidenceLoadPromiseRef.current;");
    expect(dashboard).toContain("evidenceLoadPromiseRef.current?.promise === promise");
  });

  it("clears every date-bound auxiliary state and waits for the primary batch", () => {
    for (const reset of [
      "setLimitUpStocks([])",
      "setLimitDownStocks([])",
      "setLimitBrokenStocks([])",
      "pulse.setData(null)",
      "workbench.setData(null)",
      "verdictRes.setData(null)",
      "setHotMoneyData(null)",
    ]) expect(dashboard).toContain(reset);
    // 盘中态随 2026-11-03 总览全收盘口径整体退出，不再有 intraday 状态需清
    expect(dashboard).toContain("await Promise.all([");
    expect(dashboard).toContain("data.trade_date !== date");
  });

  it("shares pool feedback inside the overview and isolates date changes", () => {
    expect(poolAdder).toContain("export function PoolAdderProvider");
    expect(poolAdder).toContain("reviewDateRef.current === requestDate");
    expect(poolAdder).toContain("useContext(PoolAdderContext)");
    expect(dashboard).toContain("<PoolAdderProvider reviewDate={data.trade_date}>");
  });

  it("invalidates cached market modules before an explicit refresh", () => {
    expect(api).toContain("export function invalidateMarketHeatCache");
    expect(dashboard).toContain("invalidateMarketHeatCache(date)");
    // 龙虎榜 2026-12-09 方案 B 改为折叠抽屉按需拉取：换日清数据，刷新时若抽屉已展开则重拉
    expect(dashboard).toContain("evidenceLoadedDateRef.current = \"\"");
    expect(dashboard).toContain("void loadBoards(true)");
    expect(dashboard).toContain("if (evidenceActivated && hotMoneyOpen) void loadHotMoney(date)");
  });

  it("uses the complete page batch as the export and refresh gate", () => {
    expect(dashboard).toContain("const pageLoading =");
    expect(dashboard).toContain("loading={pageLoading}");
    expect(dashboard).toContain("if (!target || exporting || pageLoading) return;");
  });

  it("blocks future dates on both market overview date inputs", () => {
    expect(header.match(/max=\{maxDate \|\| undefined\}/g)).toHaveLength(2);
  });

  it("去壳留核（2026-12-10）：20日风格强度曲线连同其 tooltip 调用一并卸载，七日证据轨不再有落点", () => {
    expect(technologyFlow).not.toContain('className="rotation-trail"');
    expect(technologyFlow).not.toContain("const rotationTrail =");
    expect(globalStyles).not.toContain(".rotation-trail");
    // 曲线卸载后 TechnologyFlowPanel 不再是 styleScoreTooltip 的消费方；
    // 纯函数本体仍在 shared.ts（下方 describe 直接单测，不受影响）
    expect(technologyFlow).not.toContain("20日风格强度曲线");
    expect(technologyFlow).not.toContain("styleScoreTooltip");
    expect(technologyFlow).not.toContain("rotation-score-panel");
  });
});

describe("styleScoreTooltip", () => {
  const day: StyleScoreDay = {
    trade_date: "2026-08-21",
    technology_score: 42.5,
    defense_score: 17.2,
    spread: 25.3,
    confidence: 81,
    state: "technology_rotation",
    state_label: "科技接管",
    technology_relative_1d: 1.2,
    defense_relative_1d: -0.4,
    technology_breadth: 68,
    defense_breadth: 39,
    technology_large_order_ratio: 1.8,
    defense_large_order_ratio: -0.6,
    technology_etf_flow_yi: 3.4,
    defense_etf_flow_yi: -1.2,
  };
  const raw: RotationFlowDay = {
    trade_date: "2026-08-21",
    technology_pct: 2.1,
    defense_pct: -0.7,
    defense_advantage_pct: -2.8,
    technology_up_ratio: 72,
    defense_up_ratio: 35,
    technology_large_order_net_yi: 12,
    defense_large_order_net_yi: -4,
    technology_large_order_net_ratio: 1.6,
    defense_large_order_net_ratio: -0.5,
    technology_etf_flow_yi: 3.4,
    defense_etf_flow_yi: -1.2,
  };

  it("keeps older points concise", () => {
    const text = styleScoreTooltip(day, raw, false);
    expect(text).toContain("科技接管");
    expect(text).toContain("科技强度 +42.5");
    expect(text).not.toContain("价格+2.1%");
  });

  it("adds the former trail evidence for recent points", () => {
    const text = styleScoreTooltip(day, raw, true);
    expect(text).toContain("可信 81%");
    expect(text).toContain("科技主动资金占优");
    expect(text).toContain("价格+2.1%");
    expect(text).toContain("大单率+1.6%");
    expect(text).toContain("ETF+3.4亿");
  });
});
