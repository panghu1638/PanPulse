import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

// 2026-10-17 去重拍板方案A：盘中节奏页的「盘中市场核心梯队」炸板率5分钟带与
// 页顶「全天情绪心跳」三色堆叠柱重复（同源 market_limit_snapshots，amber 段
// 占比+悬停读数已表达同一每桶炸板率与三池读数）——核心梯队组件加
// showBrokenRateTrend 开关，盘中页关、总览页（无情绪心跳陪伴）保默认开。
// 新封板带是增量视角（每桶新封/退出/净额），情绪心跳不覆盖，两页都保留。
describe("core ladder broken-rate trend dedup (plan A, 2026-10-17)", () => {
  const ladder = readFileSync(
    new URL("../components/market-heat/MarketCoreLadder.tsx", import.meta.url),
    "utf8",
  );
  const live = readFileSync(
    new URL("../components/intraday/LiveCoreLadder.tsx", import.meta.url),
    "utf8",
  );
  const heat = readFileSync(
    new URL("../components/MarketHeatDashboard.tsx", import.meta.url),
    "utf8",
  );

  it("prop exists with default true (总览页零接线不变)", () => {
    expect(ladder).toContain("showBrokenRateTrend = true");
    expect(ladder).toContain("showBrokenRateTrend?: boolean");
  });

  it("炸板率带受开关门控，新封板带不受影响", () => {
    expect(ladder).toContain(
      '{showBrokenRateTrend && trendBuckets.length >= 2 && (\n        <div className="core-bucket-trend" aria-label="盘中炸板率5分钟序列">',
    );
    // 新封板带（增量视角）保持无开关裸渲染
    expect(ladder).toContain(
      '{trendBuckets.length >= 2 && (\n        <div className="core-bucket-trend" aria-label="盘中封板节奏5分钟序列">',
    );
  });

  it("盘中节奏页（LiveCoreLadder）关炸板率带", () => {
    expect(live).toContain("showBrokenRateTrend={false}");
  });

  it("2026-11-12 去重：lean 摘要只保留首板，跌停当前值归顶栏胶囊", () => {
    expect(ladder).toContain('{summaryMode === "full" && (\n            <span className={downTotal >= 30 ? "risk" : ""}>跌停 <b>{downTotal}</b></span>\n          )}');
    expect(live).toContain('summaryMode="lean"');
  });

  it("总览热度页（Wave 2 终端工作区）不传开关，默认保留炸板率带（无情绪心跳陪伴）", () => {
    const cockpit = readFileSync(
      new URL("../components/market-heat/cockpit/OverviewCockpitWorkspace.tsx", import.meta.url),
      "utf8",
    );
    expect(cockpit).toContain("<MarketCoreLadder");
    expect(cockpit).not.toContain("showBrokenRateTrend");
    expect(heat).not.toContain("showBrokenRateTrend");
  });
});
