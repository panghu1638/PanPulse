import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

import { poolsRetainedOnError, type LiveLimitPools } from "../components/intraday/LiveCoreLadder";

// 2026-09-16 盘中监控审查修复的行为锁：
// P1-1 前端半=三池失败保留旧数据只亮错（对齐 BreakWarningPanel 保旧模式）；
// P1-2=时钟与日期挂载后落定，渲染期不读钟/不读 URL（静态预渲染页水合错配 #418×2）；
// P3=昨日池（页面单源）失败跟分钟轮询重试（成功才锚定）。
describe("limit pools resilience (2026-09-16 审查)", () => {
  const prev: LiveLimitPools = {
    upStocks: [],
    downStocks: [],
    brokenStocks: [],
    upTotal: 42,
    downTotal: 3,
    brokenTotal: 7,
    snapshots: null,
    poolTradeDate: "2026-09-16",
    prevTradeDate: "2026-09-15",
    fetchedAt: "14:55",
    loading: true,
    error: "",
    isLiveToday: true,
    currentBucket: null,
  };

  it("P1-1: 失败只置 error/loading，旧池/归属日/时间戳全保留", () => {
    const next = poolsRetainedOnError(prev, "东财抖动");
    expect(next.upTotal).toBe(42);
    expect(next.brokenTotal).toBe(7);
    expect(next.poolTradeDate).toBe("2026-09-16");
    expect(next.prevTradeDate).toBe("2026-09-15");
    expect(next.fetchedAt).toBe("14:55");
    expect(next.error).toBe("东财抖动");
    expect(next.loading).toBe(false);
  });

  it("P1-1: 失败路径不再清池（换日清残影仍只发生在日期效应里）", () => {
    const live = readFileSync(new URL("../components/intraday/LiveCoreLadder.tsx", import.meta.url), "utf8");
    expect(live).toContain("poolsRetainedOnError(prev");
    expect(live).not.toContain("setPools({ ...EMPTY_POOLS, loading: false");
  });

  it("P1-2: 时钟挂载后读钟，渲染期不出现 dayjs() 派生（静态预渲染水合对齐）", () => {
    const clock = readFileSync(new URL("../components/useIntradayClock.ts", import.meta.url), "utf8");
    expect(clock).not.toContain("useState(() => dayjs()");
    // 30s 走动语义仍在：分钟值由 interval 驱动刷新
    expect(clock).toContain("setInterval(tick, 30_000");
  });

  it("P1-2: 页面日期挂载 effect 落定，不再在 useState 初始化里读 URL", () => {
    const page = readFileSync(new URL("../components/IntradayRhythmPage.tsx", import.meta.url), "utf8");
    expect(page).not.toContain("initialDateFromUrl");
    expect(page).toContain('useState("")');
  });

  it("P3: 昨日池失败不锚定，效应依赖 fetchedAt 跟轮询重试", () => {
    const page = readFileSync(new URL("../components/IntradayRhythmPage.tsx", import.meta.url), "utf-8");
    const effect = page.slice(
      page.indexOf("prevUpAnchoredRef.current = prevDate"),
      page.indexOf("[date, pools.prevTradeDate, pools.fetchedAt]"),
    );
    // 2026-09-23 审查 P3#5：昨日池收口页面单源（原竞价窗专属 effect 改全天
    // 生效），失败跟分钟轮询重试、成功才锚定的语义原样保留；
    // 锚定只发生在成功路径（try 内），失败 catch 里不得出现重置锚定的旧式写法
    expect(page).toContain("[date, pools.prevTradeDate, pools.fetchedAt]");
    expect(page.indexOf("prevUpAnchoredRef.current = \"\"")).toBe(-1);
    expect(effect).toContain("prevUpAnchoredRef.current = prevDate");
  });
});

describe("跨日自动翻页接线（2026-09-17 实报）", () => {
  it("页面挂轮询翻页 ticker，显式历史意图不夺页", () => {
    const page = readFileSync(new URL("../components/IntradayRhythmPage.tsx", import.meta.url), "utf8");
    expect(page).toContain("shouldRollToToday({");
    expect(page).toContain("explicitHistoryRef");
    // 显式意图三个来源：URL ?date=、日期输入手选
    expect(page).toContain("explicitHistoryRef.current = fromQuery!");
    expect(page).toContain("explicitHistoryRef.current = e.target.value !==");
  });
  it("请求今天时回退日不回写页面日期（防 URL 被钉成 ?date=昨日）", () => {
    const page = readFileSync(new URL("../components/IntradayRhythmPage.tsx", import.meta.url), "utf8");
    expect(page).toContain('requestedDate !== dayjs().format("YYYY-MM-DD")) {');
    expect(page).not.toContain("if (result.trade_date !== requestedDate) setDate(result.trade_date);");
  });
});

describe("watch 页时段标签水合对齐（9/17 12:14 实报 #418）", () => {
  it("渲染期不读钟：时段标签挂载后落定，首帧输出占位", () => {
    const watch = readFileSync(new URL("../components/watch/WatchlistMonitorPage.tsx", import.meta.url), "utf8");
    expect(watch).toContain("clockReady");
    expect(watch.indexOf("setClockReady(true)")).toBeGreaterThan(-1);
    // 2026-10-01 复审：渲染期读钟函数整体退场；主状态条吃挂载后的 clockTick
    //（minute/weekday）。2026-10-22 推送区块下线：推送 meta 分支随区块移除。
    expect(watch).not.toContain("function preOpen()");
    expect(watch).not.toContain("function lunchBreak()");
    expect(watch).not.toContain("preOpen()");
    expect(watch).not.toContain("lunchBreak()");
    expect(watch).toContain("minuteOfDay: clockTick?.minute ?? null");
  });
});
