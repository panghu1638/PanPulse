import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

// 9/4 创新五连接线锁（用户拍板 A>C>B>D>F，均新增式落地不动旧形态）
describe("intraday innovations wiring (A/C/B/D/F)", () => {
  const page = readFileSync(new URL("../components/IntradayRhythmPage.tsx", import.meta.url), "utf8");
  const timeline = readFileSync(new URL("../components/intraday/MoodTimeline.tsx", import.meta.url), "utf8");
  const auction = readFileSync(new URL("../components/intraday/AuctionPreviewPanel.tsx", import.meta.url), "utf8");
  const continuity = readFileSync(new URL("../components/intraday/SectorContinuityBar.tsx", import.meta.url), "utf8");

  it("A: auction preview window auto-mounts in 09:15-09:30 and self-dismisses", () => {
    expect(page).toContain("<AuctionPreviewPanel");
    expect(page).toContain("isAuctionWindow");
    // 2026-09-10 方案5：分钟窗收口 useIntradayClock（09:15~09:30 常量化），
    // 行为边界在 intradayClock.test.ts 单测，此处锁页面接线
    expect(page).toContain("useIntradayClock(isToday)");
    // 盘中节奏审查缺陷1（2026-09-10 修复）：昨日高危必须来自 auctionYesterday
    // （9:25 前主池=昨日档案 / 9:25 后锚定 prevTradeDate 拉的档案），
    // 直接传 pools.upStocks 会在切日后拿今日名单冒充
    expect(page).toContain("yesterdayPools={auctionYesterday}");
    expect(auction).toContain("buildLiveHighRisk(yesterdayPools)");
    expect(auction).toContain("boards!.grab");
    expect(auction).toContain("boards!.gap_up");
    expect(auction).toContain("boards!.gap_down");
  });

  it("C: sector continuity bar sits above the digest with carry/fresh/gone", () => {
    expect(page).toContain("<SectorContinuityBar");
    expect(continuity).toContain("carry");
    expect(continuity).toContain("fresh");
    expect(continuity).toContain("gone");
    // 接力率判词三档：≥60 接力日 / ≥35 半切换 / 其余切换退潮
    expect(continuity).toContain("carryRate >= 60");
    expect(continuity).toContain("carryRate >= 35");
    // 2026-09-10 方案2：昨日池锚定后端交易日历的 prevTradeDate
    // （原自然日 subtract(1,"day") 靠回退解析碰巧对）；回退态守卫改池归属日语义
    expect(continuity).toContain("prevTradeDate");
    expect(continuity).toContain("buildContinuity");
    expect(continuity).not.toContain('subtract(1, "day")');
  });

  it("B: timeline buckets drill into per-bucket new-up list", () => {
    expect(page).toContain("upStocks={pools.upStocks}");
    expect(timeline).toContain("drillBucket");
    expect(timeline).toContain("new_up_symbols");
    expect(timeline).toContain("nameBoardMap");
  });

  it("D: review-pool intraday cross badge on top heartbeat bar", () => {
    expect(page).toContain("listReviewPool(date)");
    expect(page).toContain("poolHits");
    // 交叉口径：复盘池 symbol 与今日涨停/炸板池取交集
    expect(page).toContain("pools.upStocks.filter((s) => symbols.has(s.symbol))");
    expect(page).toContain("pools.brokenStocks.filter((s) => symbols.has(s.symbol))");
  });

  it("F: number keys 1-5 switch stage modules with input guard", () => {
    // 2026-09-27 主舞台模型：数字键直切舞台模块（键位=STAGE_TABS 顺序，
    // stageMode 单源），主舞台恒在渲染——旧版「先拉回两栏」补丁逻辑退场
    // 2026-10-17 换用共享 useAnchorNumberKeys（键位=STAGE_TABS 序推导，
    // STAGE_KEYS 表退场；守卫逻辑收敛进 hook）
    // 2026-12-09 瘦身主包：锚点序提为模块级常量 + onNavigate 接管（复用 scrollToStage）
    expect(page).toContain("useAnchorNumberKeys(STAGE_SECTION_IDS, handleAnchorKey)");
    expect(page).not.toContain("STAGE_KEYS");
    expect(page).not.toContain("RIGHT_VIEW_KEYS");
    expect(page).not.toContain('setLayoutMode("dual-column")');
    // 输入框聚焦不抢键（守卫在共享 hook 内单测锁）
    const hook = readFileSync(new URL("../components/useAnchorNumberKeys.ts", import.meta.url), "utf8");
    expect(hook).toContain('tag === "input"');
  });
});
