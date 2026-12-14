import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

// 2026-08-25 盘中节奏 1 分钟轮询提速的接线锁（用户拍板：当初 5 分钟只是怕
// 频繁请求惹毛数据源，实测负载无虞）。2026-08-30 轮询守卫收口到
// useIntradayMinutePolling 单 hook（历史日/法定节假日/非交易窗口三闸合一），
// 三池轮询在 useLiveLimitPools、封单轮询在 BreakWarningPanel 各自接线。
describe("intraday minute polling wiring", () => {
  const hook = readFileSync(new URL("../components/useIntradayMinutePolling.ts", import.meta.url), "utf8");
  const live = readFileSync(new URL("../components/intraday/LiveCoreLadder.tsx", import.meta.url), "utf8");
  const warning = readFileSync(new URL("../components/intraday/BreakWarningPanel.tsx", import.meta.url), "utf8");
  const page = readFileSync(new URL("../components/IntradayRhythmPage.tsx", import.meta.url), "utf8");
  const backend = readFileSync(new URL("../../backend/tushare_client.py", import.meta.url), "utf8");

  it("shared hook keeps the 60s cadence behind all three gates", () => {
    expect(hook).toContain("60 * 1000");
    expect(hook).toContain("todayIsTradingDay === false");
    expect(hook).toContain("isIntradayRefreshWindow()");
    // 换桶闸已撤：每分钟 tick 直接拉，不再比对 lastBucket
    expect(hook).not.toContain("lastBucketRef");
  });

  it("pool polling is single-sourced at page level via useLiveLimitPools", () => {
    expect(page).toContain("useLiveLimitPools(date, todayIsTradingDay)");
    expect(live).toContain("useIntradayMinutePolling");
    // 池单源化：页面把同一份池传给情绪面板/梯队，情绪面板不再自拉当日池
    // 2026-12-09 瘦身主包：情绪面板右栏「题材聚集·接力对照」下线，页面不再传 sharedPrevPool
    expect(page).toContain("<IntradaySentimentPanel date={date} pools={pools} />");
  });

  it("seal decay polls every minute inside the break-warning panel", () => {
    expect(warning).toContain("getMarketSealDecay");
    expect(warning).toContain("useIntradayMinutePolling");
    expect(warning).not.toContain("lastBucketRef");
  });

  it("backend live pool TTL stays intraday-fresh and becomes 1h after 15:15", () => {
    expect(backend).toContain("def _live_pool_cache_ttl(trade_date: str, now: datetime | None = None)");
    expect(backend).toContain('current.strftime("%H%M") >= "1515"');
    expect(backend).toContain("return 3600.0 if current.strftime(\"%H%M\") >= \"1515\" else 50.0");
  });

  it("bulk quote enrichment keeps its own 4-minute TTL, decoupled from pool polling", () => {
    // 千票涨停潮=25 个分块行情请求，不能跟着 1 分钟池轮询跑
    expect(backend).toContain("ttl=240.0 if trade_date ==");
    // _live_pool_cache_ttl 调用点只剩池数据一处（def 声明不算）
    expect(backend.match(/_live_pool_cache_ttl\(trade_date\)/g)).toHaveLength(1);
  });
});
