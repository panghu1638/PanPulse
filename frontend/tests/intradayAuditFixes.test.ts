import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

// 2026-08-23 盘中节奏审查五发现修复的接线锁（审查报告见会话记录）：
// 1.桶刷新不整块闪加载条 2.导出失败可见反馈 3.删 IntradayStateBand 死 error 参数
// 4.日期输入封未来日 5.法定节假日停轮询（today_is_trading_day 日历口径）
describe("intraday rhythm audit fixes", () => {
  const ladder = readFileSync(new URL("../components/market-heat/MarketCoreLadder.tsx", import.meta.url), "utf8");
  const live = readFileSync(new URL("../components/intraday/LiveCoreLadder.tsx", import.meta.url), "utf8");
  const pollingHook = readFileSync(new URL("../components/useIntradayMinutePolling.ts", import.meta.url), "utf8");
  const band = readFileSync(new URL("../components/intraday/IntradayStateBand.tsx", import.meta.url), "utf8");
  const page = readFileSync(new URL("../components/IntradayRhythmPage.tsx", import.meta.url), "utf8");
  const workspace = readFileSync(new URL("../app/page.tsx", import.meta.url), "utf8");
  const marketHeader = readFileSync(new URL("../components/market-heat/MarketHeatHeader.tsx", import.meta.url), "utf8");
  const dashboard = readFileSync(new URL("../components/MarketHeatDashboard.tsx", import.meta.url), "utf8");

  it("keeps the four columns mounted during minute-level refreshes", () => {
    // 整块加载条只允许出现在「无任何池数据」时；有数据时改为头部细条刷新提示
    expect(ladder).toContain("loading && upStocks.length + downStocks.length + brokenStocks.length === 0");
    expect(ladder).toContain("market-core-refreshing");
  });

  it("clears previous pools on date switch so stale pools cannot linger", () => {
    // 配合上一条：换日必须同步清空旧池，否则加载期间继续渲染上一日四栏
    // （2026-08-30 池单源化后清池逻辑在 useLiveLimitPools 里）
    expect(live).toContain("setPools(EMPTY_POOLS)");
    expect(live.indexOf("setPools(EMPTY_POOLS)")).toBeLessThan(live.indexOf("void load(date)"));
  });

  it("stops polling on calendar holidays via today_is_trading_day", () => {
    expect(page).toContain("setTodayIsTradingDay");
    // 节假日闸统一收口 useIntradayMinutePolling：页面把日历口径接进 hook，
    // 炸板预警面板与 useLiveLimitPools 都走同一道闸
    expect(pollingHook).toContain("todayIsTradingDay === false");
    expect(live).toContain("useIntradayMinutePolling");
    expect(page).toContain("todayIsTradingDay,");
    // 总览原有盘中状态轮询（8/23 补过节假日闸）随 2026-11-03 总览全收盘口径
    // 整体删除：复盘页不轮询，节假日闸只剩盘中页这一处
    expect(dashboard).not.toContain("loadIntradayState");
    expect(dashboard).not.toContain("isIntradayRefreshWindow");
  });

  it("reports PNG export failures instead of failing silently", () => {
    expect(band).toContain("导出失败，请重试");
  });

  it("drops the dead error prop from IntradayStateBand", () => {
    expect(band).not.toContain("error: string;");
    expect(page).not.toContain('error=""');
  });

  it("blocks future dates in both date inputs (mounted, not build-time)", () => {
    // 2026-09-18 二轮：渲染期读钟会把 max 烧进静态预渲染（旧 .next 产物
    // max=2026-09-04 实证），改挂载后落定——上限跟着真实日历走
    expect(page).toContain("max={mountedMaxDate || undefined}");
    expect(workspace).toContain('aria-label="复盘日期"');
    expect(workspace).toContain("max={mountedMaxDate || undefined}");
    expect(marketHeader.match(/max=\{maxDate \|\| undefined\}/g)).toHaveLength(2);
  });
});
