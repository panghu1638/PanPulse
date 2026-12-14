/** 多空制衡 · 盘中特别版（IntradayBalanceRadar，2026-12-10）：
 *  时效条/天平 TOP3 纯函数、缓存键隔离行为、SSR 首帧水合安全、独立常驻接线与源码接线锁。
 *  2026-12-10 用户拍板：盘中特别版从深钻区「板块轮动热力」的视图切换里独立出来，紧跟资金
 *  分层常驻（副屏精简与完整全览均默认可见，零点击零展开）；热力面板回归纯热力矩阵。 */
import { readFileSync } from "node:fs";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import TestRenderer, { act } from "react-test-renderer";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { IntradayBalanceDeltaResponse, IntradayBalanceShadowMetrics, SectorBalanceTimelineItem } from "@/types";
import { renderBalanceCanvas } from "@/components/market-heat/balance/balanceCanvas";
import type { BubbleSimNode } from "@/components/market-heat/balance/balanceForce";
import {
  DELTA_TRAIL_MIN_PX,
  buildBalanceBubbles,
  buildBalanceScaleSummary,
  computeDeltaTrailOrigin,
  computeLayoutTarget,
  type BalanceBubbleDatum,
} from "@/components/market-heat/balance/balanceModel";
import IntradaySectorHeatmap from "@/components/intraday/IntradaySectorHeatmap";
import { SECTION_ID_OF, STAGE_KEYS, STAGE_TABS } from "@/components/intraday/stageMode";
import IntradayRhythmPage from "@/components/IntradayRhythmPage";
import IntradayBalanceRadar, {
  INTRADAY_RADAR_VIEW_OPTIONS,
  buildIntradayScaleSummary,
  buildSnapshotFreshness,
  describeSyncFade,
  describeWeightTear,
  parseSnapshotInstant,
  resolveDeltaViewLabel,
} from "@/components/intraday/IntradayBalanceRadar";

// 客户端导航桩：与 linkageDrillPanelComponent / overviewEvidenceSlim 同款
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn() }) }));
// 盘中特别版数据源桩：组件内调用走 deltaMock；api 层真实缓存行为另由 vi.importActual 验证
const deltaMock = vi.hoisted(() => vi.fn());
// 页面级挂载桩（2026-12-10）：真实挂载 IntradayRhythmPage 验证「制衡」精简/全览均常驻。
// 页面自身的三个数据入口 + 三池 hook 走桩；重型子模块一律替换为带 data-stub 标记的空壳
// （只留挂载痕迹，不触达 DOM/网络/定时器）；IntradayBalanceRadar / IntradaySectorHeatmap 保持真实。
const pageStubs = vi.hoisted(() => ({
  stateMock: vi.fn(),
  poolMock: vi.fn(),
  reviewPoolMock: vi.fn(),
  pools: {
    upStocks: [], downStocks: [], brokenStocks: [], upTotal: 0, downTotal: 0, brokenTotal: 0,
    snapshots: null, poolTradeDate: "", prevTradeDate: "", fetchedAt: "", fetchSeq: 0,
    loading: false, error: "", isLiveToday: false, currentBucket: null,
  },
  clock: {
    minuteStamp: "", nowMinutes: 0, isAuctionWindow: false, minutesToOpen: 0,
    tradingPhase: { phase: "收盘复盘", sub: "多空终局与数据沉淀", tone: "rest" as const },
  },
  /** 空壳模块工厂：default 导出渲染 <page-stub data-stub=tag>（工厂内动态取 React，绕开提升期 TDZ） */
  marker: async (tag: string): Promise<Record<string, unknown>> => {
    const React = await import("react");
    return { default: () => React.createElement("page-stub", { "data-stub": tag }) };
  },
}));
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  getIntradayBalanceDelta: deltaMock,
  getIntradayState: pageStubs.stateMock,
  getMarketLimitPool: pageStubs.poolMock,
  listReviewPool: pageStubs.reviewPoolMock,
}));
vi.mock("@/components/AppNav", async () => pageStubs.marker("app-nav"));
vi.mock("@/components/useReviewStockNavigation", () => ({ useNavigateToReviewStock: () => () => {} }));
vi.mock("@/components/useIntradayMinutePolling", () => ({ useIntradayMinutePolling: () => {} }));
vi.mock("@/components/useIntradayClock", () => ({ useIntradayClock: () => pageStubs.clock }));
vi.mock("@/components/intraday/useTabTitleAlerter", () => ({ useTabTitleAlerter: () => {} }));
vi.mock("@/components/intraday/LiveCoreLadder", async () => ({
  ...(await pageStubs.marker("ladder")),
  useLiveLimitPools: () => pageStubs.pools,
}));
vi.mock("@/components/intraday/ConsoleHeaderStrip", async () => pageStubs.marker("console-header"));
vi.mock("@/components/intraday/OpeningAlertBand", async () => pageStubs.marker("alert-band"));
vi.mock("@/components/intraday/AlertRail", async () => pageStubs.marker("alert-rail"));
vi.mock("@/components/intraday/BreakWarningPanel", async () => pageStubs.marker("break-warning"));
vi.mock("@/components/intraday/IntradayLiveTickerBar", async () => pageStubs.marker("ticker-bar"));
vi.mock("@/components/intraday/IntradayTierCurve", async () => pageStubs.marker("tier-curve"));
vi.mock("@/components/intraday/SectorLimitDigest", async () => pageStubs.marker("sector-digest"));
vi.mock("@/components/intraday/LinkagePlanCheckBar", async () => pageStubs.marker("plan-check-bar"));
vi.mock("@/components/intraday/SectorContinuityBar", async () => pageStubs.marker("continuity-bar"));
vi.mock("@/components/intraday/SkyeyeFeedPanel", async () => pageStubs.marker("skyeye"));
vi.mock("@/components/intraday/IntradayStateBand", async () => pageStubs.marker("state-band"));
vi.mock("@/components/intraday/IntradaySentimentPanel", async () => pageStubs.marker("sentiment"));
vi.mock("@/components/intraday/IndexTrendsStrip", async () => pageStubs.marker("index-trends"));
vi.mock("@/components/intraday/MoodTimeline", async () => pageStubs.marker("mood-timeline"));
vi.mock("@/components/intraday/AuctionPreviewPanel", async () => pageStubs.marker("auction-preview"));
vi.mock("@/components/intraday/IntradayDisciplineCard", async () => ({
  ...(await pageStubs.marker("discipline-card")),
  disciplineTone: () => ({ weak: false }),
}));
// 力场仿真桩：update 立即回传空节点（d3 定时器不参与组件行为测试），stop 留痕可断言
const engineStop = vi.hoisted(() => vi.fn());
vi.mock("@/components/market-heat/balance/balanceForce", () => ({
  BalanceForceEngine: class {
    update(params: { onTick: (nodes: unknown[]) => void }) {
      params.onTick([]);
      return [];
    }
    stop() {
      engineStop();
    }
  },
}));
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const radarSrc = readFileSync(new URL("../components/intraday/IntradayBalanceRadar.tsx", import.meta.url), "utf8");
const heatmapSrc = readFileSync(new URL("../components/intraday/IntradaySectorHeatmap.tsx", import.meta.url), "utf8");
const pageSrc = readFileSync(new URL("../components/IntradayRhythmPage.tsx", import.meta.url), "utf8");
const typesSrc = readFileSync(new URL("../types/index.ts", import.meta.url), "utf8");
const cssSrc = readFileSync(new URL("../app/globals.css", import.meta.url), "utf8");

function deltaItem(
  overrides: Partial<SectorBalanceTimelineItem> & { sector: string },
): SectorBalanceTimelineItem {
  return {
    board_code: "BK0000",
    board_kind: "industry",
    side: "technology",
    taxonomy_level: "standalone",
    parent_sector: null,
    is_dynamic: false,
    is_broad_concept: false,
    pct_chg: 1.0,
    today_net_yi: 5.0,
    flow_rate_pct: 2.0,
    amount_yi: 250.0,
    up_ratio: 70.0,
    peak_pct: 1.2,
    peak_time: "13:00",
    pullback_pct: 0.2,
    peak_net_yi: 6.0,
    flow_giveback_yi: 1.0,
    ...overrides,
  };
}

function marginalBubbles(items: SectorBalanceTimelineItem[]): BalanceBubbleDatum[] {
  return buildBalanceBubbles({
    frameItems: items,
    decisionItems: [],
    visibleItems: [],
    group: "all",
    scope: "pure_industry",
    sizeMode: "amount",
    colorMode: "pct_chg",
  }).bubbles;
}

const SYNC_TRIGGERED: IntradayBalanceShadowMetrics = {
  market_sync_fade_20m: { triggered: true, avg_delta_pct: -1.1, delta_market_net_yi: -115.0, sample_sectors: 10 },
  weight_growth_tear: { weight_avg_pct: -0.66, weight_net_yi: -68.07, growth_avg_pct: -0.97, tear_pct: 0.31 },
};

describe("10 分钟快照时效条（纯函数，SSR 水合安全）", () => {
  it("截至/对比窗/实采补采文案；首帧 nowMs=null 显 -- 而不读时钟", () => {
    expect(buildSnapshotFreshness({
      tradeDate: "2026-12-09", asOf: null, compareWindowMinutes: 0, backfilled: false, isLive: true, nowMs: Date.now(),
    })).toEqual({ headline: "暂无有效板块快照", elapsedText: "--", elapsedMin: null, stale: false });

    const firstPaint = buildSnapshotFreshness({
      tradeDate: "2026-12-09", asOf: "10:20", compareWindowMinutes: 20, backfilled: false, isLive: true, nowMs: null,
    });
    expect(firstPaint.headline).toBe("截至 10:20 · 对比前20m · 实采");
    expect(firstPaint.elapsedText).toBe("--");
    expect(firstPaint.stale).toBe(false);

    expect(buildSnapshotFreshness({
      tradeDate: "2026-12-09", asOf: "13:00", compareWindowMinutes: 10, backfilled: true, isLive: true, nowMs: null,
    }).headline).toBe("截至 13:00 · 对比前10m · 补采");
    expect(buildSnapshotFreshness({
      tradeDate: "2026-12-09", asOf: "10:20", compareWindowMinutes: 0, backfilled: false, isLive: true, nowMs: null,
    }).headline).toBe("截至 10:20 · 无对比帧 · 实采");
  });

  it("距今 X 分：按 +08:00 墙钟解析快照时刻（与浏览器时区无关），超 20 分钟标滞后", () => {
    const snap = parseSnapshotInstant("2026-12-09", "10:20");
    expect(snap).toBe(Date.UTC(2026, 11, 9, 2, 20)); // 10:20 +08:00 = 02:20Z
    expect(parseSnapshotInstant(null, "10:20")).toBeNull();
    expect(parseSnapshotInstant("2026-12-09", "25:99")).toBeNull();

    const base = { tradeDate: "2026-12-09", asOf: "10:20", compareWindowMinutes: 20, backfilled: false, isLive: true };
    const fresh = buildSnapshotFreshness({ ...base, nowMs: snap! + 7 * 60_000 });
    expect(fresh).toMatchObject({ elapsedText: "距今 7 分", elapsedMin: 7, stale: false });
    const borderline = buildSnapshotFreshness({ ...base, nowMs: snap! + 20 * 60_000 });
    expect(borderline.stale).toBe(false);
    const stale = buildSnapshotFreshness({ ...base, nowMs: snap! + 21 * 60_000 });
    expect(stale).toMatchObject({ elapsedText: "距今 21 分", elapsedMin: 21, stale: true });
    expect(buildSnapshotFreshness({ ...base, nowMs: snap! + 125 * 60_000 }).elapsedText).toBe("距今 2 小时 5 分");
    // 时钟回拨/快照来自未来：不出现负分钟
    expect(buildSnapshotFreshness({ ...base, nowMs: snap! - 5 * 60_000 }).elapsedMin).toBe(0);
  });

  it("非盘中（收盘归档）不显示距今分钟；非法快照时刻显 --", () => {
    const archived = buildSnapshotFreshness({
      tradeDate: "2026-12-08", asOf: "15:00", compareWindowMinutes: 20, backfilled: false, isLive: false, nowMs: Date.now(),
    });
    expect(archived).toEqual({ headline: "截至 15:00 · 对比前20m · 实采", elapsedText: "收盘归档", elapsedMin: null, stale: false });
    expect(buildSnapshotFreshness({
      tradeDate: "2026-12-09", asOf: "25:99", compareWindowMinutes: 20, backfilled: false, isLive: true, nowMs: Date.now(),
    }).elapsedText).toBe("--");
  });
});

describe("顶部天平 TOP3（纯函数）", () => {
  const bubbles = marginalBubbles([
    deltaItem({ sector: "急撤甲", delta_pct_chg: -1.4, delta_net_yi: -12, pct_chg: -1.0, today_net_yi: -30 }),
    deltaItem({ sector: "急撤乙", delta_pct_chg: -0.8, delta_net_yi: -9, pct_chg: -0.5, today_net_yi: -8 }),
    deltaItem({ sector: "急撤丙", delta_pct_chg: -0.3, delta_net_yi: -5, pct_chg: -0.2, today_net_yi: -3 }),
    deltaItem({ sector: "脉冲甲", delta_pct_chg: 1.2, delta_net_yi: 10, pct_chg: 2.0, today_net_yi: 20 }),
    deltaItem({ sector: "脉冲乙", delta_pct_chg: 0.6, delta_net_yi: 4, pct_chg: 1.0, today_net_yi: 9 }),
    deltaItem({ sector: "无边际板", delta_pct_chg: null, delta_net_yi: null, pct_chg: 3.0, today_net_yi: 40 }),
  ]);

  it("边际拉锯视图：左=最急撤、右=最脉冲，按近 20 分钟边际得分排序；无边际数据不进榜", () => {
    const scale = buildIntradayScaleSummary(bubbles, "intraday_delta");
    expect(scale.marginal).toBe(true);
    expect(scale.suppressTop3.map((b) => b.sector)).toEqual(["急撤甲", "急撤乙", "急撤丙"]);
    expect(scale.pullTop3.map((b) => b.sector)).toEqual(["脉冲甲", "脉冲乙"]);
    expect(scale.suppressTop3).not.toContain(expect.objectContaining({ sector: "无边际板" }));
    expect(scale.suppressNetYi).toBe(-26); // Δ主力 -12 -9 -5
    expect(scale.pullNetYi).toBe(14); // Δ主力 +10 +4
  });

  it("峰值回落(防守)视图：沿用当日累计口径（与主页 buildBalanceScaleSummary 一致）", () => {
    const scale = buildIntradayScaleSummary(bubbles, "pullback");
    const full = buildBalanceScaleSummary({ bubbles });
    expect(scale.marginal).toBe(false);
    expect(scale.suppressTop3.map((b) => b.sector)).toEqual(full.suppressTop3.map((b) => b.sector));
    expect(scale.pullTop3.map((b) => b.sector)).toEqual(full.pullTop3.map((b) => b.sector));
    expect(scale.suppressTop3[0].sector).toBe("急撤甲"); // 累计 -1.0% / -30亿 / 回吐最大
    // 累计口径下，无边际数据但累计净流入最大的板块同样进拉动榜（与边际视图互不串口径）
    expect(scale.pullTop3[0].sector).toBe("无边际板");
  });
});

describe("Shadow 观测条文案（只读，仅攒样本）", () => {
  it("同步普吐与撕裂度如实给出数值；缺项诚实标样本不足/缺档，不伪造 0", () => {
    expect(describeSyncFade(SYNC_TRIGGERED.market_sync_fade_20m))
      .toBe("触发（均Δ -1.10% · 主力Δ -115.0亿 · 样本 10 板）");
    expect(describeSyncFade({ triggered: false, avg_delta_pct: -0.26, delta_market_net_yi: 9.1, sample_sectors: 42 }))
      .toContain("未触发");
    expect(describeSyncFade({ triggered: false, avg_delta_pct: null, delta_market_net_yi: null, sample_sectors: null }))
      .toBe("样本不足（需 20m 对比窗且两帧公共纯行业板块 ≥10）");

    expect(describeWeightTear(SYNC_TRIGGERED.weight_growth_tear))
      .toBe("+0.31%（权重 -0.66% / 成长 -0.97% · 权重主力 -68.1亿）");
    expect(describeWeightTear({ weight_avg_pct: null, weight_net_yi: null, growth_avg_pct: null, tear_pct: null }))
      .toBe("缺档（行情降级 / 权重组或成长组为空）");
  });
});

describe("缓存键隔离：盘中特别版不与主页原版 sector-balance-timeline:* 混用", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("按快照版本分代缓存、同版本 30s 内合并请求；原版接口走独立缓存与无 mode 参数的 URL", async () => {
    type FetchLike = (url: string) => Promise<{ ok: boolean; status: number; json: () => Promise<unknown> }>;
    const fetchMock = vi.fn<FetchLike>(async () => ({ ok: true, status: 200, json: async () => ({ mode: "intraday_delta" }) }));
    vi.stubGlobal("window", globalThis);
    vi.stubGlobal("fetch", fetchMock);
    // 本文件对 @/lib/api 做了部分 mock（组件用桩），此处取真实实现验证缓存键行为
    const actualApi = await vi.importActual<typeof import("@/lib/api")>("@/lib/api");

    const first = await actualApi.getIntradayBalanceDelta("2026-11-20", "2026-11-20T10:20:10+08:00");
    expect(first).toEqual({ mode: "intraday_delta" });
    const url = String(fetchMock.mock.calls[0][0]);
    expect(url).toContain("/api/stocks/market/sector-balance-timeline?");
    expect(url).toContain("date=2026-11-20");
    expect(url).toContain("mode=intraday_delta");

    await actualApi.getIntradayBalanceDelta("2026-11-20", "2026-11-20T10:20:10+08:00");
    expect(fetchMock).toHaveBeenCalledTimes(1); // 同日期同快照版本：缓存命中，不重复请求

    await actualApi.getIntradayBalanceDelta("2026-11-20", "2026-11-20T10:30:08+08:00"); // 新快照落库 → 换键重拉
    expect(fetchMock).toHaveBeenCalledTimes(2);

    // 30 秒内不带 force 再取：仍命中缓存（这正是手动刷新必须走 force=true 的原因）
    await actualApi.getIntradayBalanceDelta("2026-11-20", "2026-11-20T10:30:08+08:00");
    expect(fetchMock).toHaveBeenCalledTimes(2);

    await actualApi.getIntradayBalanceDelta("2026-11-20", "2026-11-20T10:30:08+08:00", true); // 手动刷新绕过 TTL
    expect(fetchMock).toHaveBeenCalledTimes(3);

    // 主页原版：独立缓存键，不被盘中特别版的缓存顶替；URL 不带 mode 参数
    fetchMock.mockImplementation(async () => ({ ok: true, status: 200, json: async () => ({ trade_date: "2026-11-20", frames: [] }) }));
    const timeline = await actualApi.getSectorBalanceTimeline("2026-11-20") as { trade_date: string };
    expect(timeline.trade_date).toBe("2026-11-20");
    expect(fetchMock).toHaveBeenCalledTimes(4);
    expect(String(fetchMock.mock.calls[3][0])).not.toContain("mode=");
  });
});

describe("SSR 首帧与热力面板纯矩阵", () => {
  it("盘中特别版首帧不触达 window/document（effect 内才读时钟），空态文案诚实无 NaN", () => {
    const html = renderToStaticMarkup(createElement(IntradayBalanceRadar, {}));
    expect(html).toContain("暂无有效板块快照");
    expect(html).toContain("Shadow观测 · 仅攒样本");
    expect(html).toContain("禁盲追");
    expect(html).toContain("边际拉锯(近20m)");
    expect(html).toContain("峰值回落(防守)");
    expect(html).not.toContain("NaN");
    expect(html).not.toContain("回放观测"); // 不渲染总令/归类徽章
    expect(INTRADAY_RADAR_VIEW_OPTIONS.map((o) => o.label)).toEqual(["边际拉锯(近20m)", "峰值回落(防守)"]);
  });

  it("热力面板回归纯热力矩阵：不再带「热力矩阵 | 制衡雷达(盘中版)」切换，也不渲染雷达（单源零重复）", () => {
    const html = renderToStaticMarkup(createElement(IntradaySectorHeatmap, { data: null, loading: true }));
    expect(html).toContain("正在读取...");
    expect(html).toContain('aria-label="板块轮动热力"');
    expect(html).not.toContain("热力矩阵</button>");
    expect(html).not.toContain("制衡雷达(盘中版)");
    expect(html).not.toContain('aria-label="板块面板视图"');
    expect(html).not.toContain('aria-label="盘中多空制衡雷达"');
  });
});

/** 记录型假 2D 上下文：任何方法调用/属性赋值都按序留痕，供断言实际绘制了什么。 */
function fakeCtx(): { ctx: Record<string, unknown>; calls: Array<[string, unknown[]]> } {
  const calls: Array<[string, unknown[]]> = [];
  const ctx = new Proxy<Record<string, unknown>>({}, {
    get(_target, prop: string) {
      if (prop === "measureText") return (text: string) => ({ width: text.length * 6 });
      return (...args: unknown[]) => {
        calls.push([prop, args]);
      };
    },
    set(_target, prop: string, value: unknown) {
      calls.push([`set:${prop}`, [value]]);
      return true;
    },
  });
  return { ctx, calls };
}

function simNodes(bubbles: BalanceBubbleDatum[], width: number, height: number): BubbleSimNode[] {
  return bubbles.map((datum, idx) => {
    const target = computeLayoutTarget(datum, idx, bubbles, "intraday_delta", width, height);
    const origin = computeDeltaTrailOrigin(datum, width, height);
    const dx = origin ? target.x - origin.x : 0;
    return {
      sector: datum.sector, datum,
      // 渲染位置 = 目标位置（无碰撞形变），尾迹起点应落在 node.x − dx
      x: target.x, y: target.y, vx: 0, vy: 0,
      targetX: target.x, targetY: target.y,
      collideRadius: datum.radius + 3,
      __dx: dx,
    } as unknown as BubbleSimNode;
  });
}

describe("画布渲染行为（记录型 2D 上下文）", () => {
  const W = 900;
  const H = 400;
  const nodes = simNodes(marginalBubbles([
    // 价跌钱进 → isAbsorbing；带正向边际（尾迹向右）
    deltaItem({ sector: "承接板", pct_chg: -0.8, today_net_yi: 6, peak_pct: -0.2, peak_net_yi: 6, flow_giveback_yi: 0, delta_pct_chg: 1.2, delta_net_yi: 12 }),
    // 急撤板：负向边际（尾迹向左），气泡小 → 尾迹露出气泡外
    deltaItem({ sector: "急撤板", amount_yi: 40, pct_chg: -1.0, today_net_yi: -5, delta_pct_chg: -1.4, delta_net_yi: -16 }),
    // 无边际数据：不画尾迹
    deltaItem({ sector: "无边际板", amount_yi: 40, delta_pct_chg: null, delta_net_yi: null }),
    // 微幅边际：位移 < 10px 不画尾迹
    deltaItem({ sector: "微动板", amount_yi: 40, delta_pct_chg: 0.01, delta_net_yi: 0.01 }),
  ]), W, H);
  const bySector = new Map(nodes.map((n) => [n.sector, n]));
  const draw = (extra: Partial<Parameters<typeof renderBalanceCanvas>[0]> = {}) => {
    const { ctx, calls } = fakeCtx();
    renderBalanceCanvas({
      ctx: ctx as unknown as CanvasRenderingContext2D,
      width: W, height: H, dpr: 2, nodes, mode: "intraday_delta", colorMode: "pct_chg",
      campClusters: [], selectedSector: "", hoveredSector: "", hasGroupFilter: false,
      ...extra,
    });
    const texts = calls.filter((c) => c[0] === "fillText").map((c) => String(c[1][0]));
    const strokes = calls.filter((c) => c[0] === "set:strokeStyle").map((c) => c[1][0]);
    const moves = calls.filter((c) => c[0] === "moveTo").map((c) => c[1] as number[]);
    return { calls, texts, strokes, moves };
  };

  it("默认参数（主页）：承角标与蓝色边框照常绘制——overviewPlanB 源码锁的行为兜底", () => {
    const { texts, strokes } = draw();
    expect(bySector.get("承接板")!.datum.isAbsorbing).toBe(true);
    expect(texts).toContain("承");
    expect(strokes).toContain("#0369a1");
    // Δ 副字由布局模式驱动（intraday_delta），与 hideAbsorbingBadge 无关：承角标隐藏前后副字一致
    const hidden = draw({ hideAbsorbingBadge: true });
    expect(hidden.texts.filter((t) => t.startsWith("Δ"))).toEqual(texts.filter((t) => t.startsWith("Δ")));
  });

  it("hideAbsorbingBadge：跳过承的边框/双环/角标，背的路径与峰值虚线环保留", () => {
    const plain = draw();
    const hidden = draw({ hideAbsorbingBadge: true });
    expect(hidden.texts).not.toContain("承");
    expect(hidden.strokes).not.toContain("#0369a1");
    expect(hidden.strokes).not.toContain("rgba(3, 105, 161, 0.72)");
    // 承角标所在的 7.5px 小圆也随之消失
    const badgeArcs = (r: typeof plain) => r.calls.filter((c) => c[0] === "arc" && c[1][2] === 7.5).length;
    expect(badgeArcs(plain)).toBe(1);
    expect(badgeArcs(hidden)).toBe(0);
    // 除承相关绘制外，其余绘制路径完全一致（气泡主体/峰值环/文字）
    expect(hidden.texts.filter((t) => t !== "承")).toEqual(plain.texts.filter((t) => t !== "承"));
    expect(hidden.texts).toContain("急撤板");
  });

  it("intraday_delta：中轴与防守/中性标语、Δ副字；尾迹仅对位移 ≥10px 且露出气泡外的板块绘制", () => {
    const noTrails = draw({ hideAbsorbingBadge: true, intradayCopy: true, showTrails: false });
    for (const slogan of ["◀ 压盘 · 急撤兑现", "边际零轴（近20m）", "脉冲回流 · 禁盲追 ▶"]) {
      expect(noTrails.texts).toContain(slogan);
    }
    expect(noTrails.texts).toContain("Δ+1.2%"); // 承接板 Δ涨跌 +1.2
    expect(noTrails.texts).toContain("Δ-1.4%"); // 急撤板 Δ涨跌 -1.4
    // Δ副字只来自真实边际值：无占位/伪造文案；微幅 0.01% 四舍五入显「Δ 0.0%」而非「Δ-0.0%」
    expect(noTrails.texts).not.toContain("Δ--");
    expect(noTrails.texts).toContain("Δ 0.0%");
    expect(noTrails.texts).not.toContain("Δ-0.0%");
    const baselineMoves = noTrails.moves.length; // 底图网格 + 中轴 + 文字路径，不含尾迹

    // 中轴文案按真实对比窗：默认 20 → 显式 10 → 无对比窗
    expect(noTrails.texts).toContain("边际零轴（近20m）");
    expect(draw({ compareWindowMinutes: 10 }).texts).toContain("边际零轴（近10m）");
    expect(draw({ compareWindowMinutes: 30 }).texts).toContain("边际零轴（近30m）");
    expect(draw({ compareWindowMinutes: 0 }).texts).toContain("边际零轴（无对比窗）");
    expect(draw({ compareWindowMinutes: 0 }).texts).not.toContain("边际零轴（近20m）");

    const withTrails = draw({ hideAbsorbingBadge: true, intradayCopy: true, showTrails: true });
    // 每条尾迹 = 1 次尾迹线 moveTo + 1 次方向箭头 moveTo；承接板（右）/急撤板（左）共 2 条 → 恰 +4
    expect(withTrails.moves.length).toBe(baselineMoves + 4);
    // 尾迹颜色：右=脉冲回流暖红 / 左=急撤压盘冷青（各出现一次）
    expect(withTrails.strokes.filter((v) => v === "rgba(200, 61, 61, 0.6)")).toHaveLength(1);
    expect(withTrails.strokes.filter((v) => v === "rgba(22, 140, 124, 0.6)")).toHaveLength(1);
    expect(withTrails.calls.filter((c) => c[0] === "setLineDash" && (c[1][0] as number[]).join() === "4,3").length)
      .toBeGreaterThanOrEqual(2); // 尾迹虚线（中轴另有 5,4）

    // 回填的起点 = 气泡渲染位置 − 尾迹向量（整体平移，碰撞形变不改长度/方向）
    const rush = bySector.get("急撤板")!;
    const rushDx = (rush as unknown as { __dx: number }).__dx;
    expect(rushDx).toBeLessThan(-DELTA_TRAIL_MIN_PX);
    expect(rush.datum.trailOriginX).toBeCloseTo(rush.x - rushDx, 6);
    expect(rush.datum.trailOriginY).toBe(rush.y);
    // 尾迹 moveTo 的 x 恰为起点 x（y=气泡行位）
    expect(withTrails.moves.some(([x, y]) => Math.abs((x as number) - rush.datum.trailOriginX!) < 1e-6 && y === rush.y)).toBe(true);

    // 无边际数据 / 位移不足 10px：不回填起点、不画尾迹
    expect(bySector.get("无边际板")!.datum.trailOriginX).toBeNull();
    expect(Math.abs((bySector.get("微动板") as unknown as { __dx: number }).__dx)).toBeLessThan(DELTA_TRAIL_MIN_PX);
    expect(bySector.get("微动板")!.datum.trailOriginX).not.toBeNull(); // 起点仍可解析，只是不绘
    expect(withTrails.moves.some(([x, y]) => x === bySector.get("微动板")!.datum.trailOriginX && y === bySector.get("微动板")!.y)).toBe(false);
  });

  it("showTrails 只在 intraday_delta 布局生效；pullback + intradayCopy 改用盘中暂定文案", () => {
    const pullback = draw({ hideAbsorbingBadge: true, intradayCopy: true, showTrails: true, mode: "pullback" });
    expect(pullback.texts).toContain("峰值回落分层（盘中暂定 · 收盘前可能重绘）");
    expect(pullback.texts).toContain("冲高兑现警示带（盘中暂定 · 峰值为截至当前的前缀极值）");
    expect(pullback.texts).not.toContain("边际零轴（近20m）");
    expect(pullback.strokes).not.toContain("rgba(200, 61, 61, 0.6)"); // 非边际布局不画尾迹
    expect(pullback.texts).not.toContain("Δ+1.2%"); // 副字回到填色口径徽标

    const homepage = draw({ mode: "pullback" });
    expect(homepage.texts).toContain("稳健留存带（回落小 · 资金未吐）");
    expect(homepage.texts).toContain("冲高兑现警示带（峰谷回落 / 主力回吐重灾区）");
  });
});

describe("组件行为（react-test-renderer 真实挂载，effect 实跑）", () => {
  const SNAPSHOT_AT = "2026-12-09T10:20:10+08:00";
  const payload: IntradayBalanceDeltaResponse = {
    mode: "intraday_delta",
    trade_date: "2026-12-09",
    as_of: "10:20",
    captured_at: SNAPSHOT_AT,
    backfilled: false,
    status: "ready",
    degraded: false,
    available_frames: 6,
    elapsed_frames: 6,
    quote_degraded_frames: 0,
    total_frames: 26,
    missing_times: [],
    broad_concept_count: 1,
    compare_time: "10:10",
    compare_window_minutes: 10,
    latest_frame: {
      time: "10:20", missing: false, future: false, quote_degraded: false, captured_at: SNAPSHOT_AT, backfilled: false,
      market_main_net_yi: -120.0, broken_count: 18,
      items: [
        { ...deltaItem({ sector: "急撤板", delta_pct_chg: -1.4, delta_net_yi: -12, is_broad_concept: false }) },
        { ...deltaItem({ sector: "脉冲板", delta_pct_chg: 1.2, delta_net_yi: 10 }) },
        { ...deltaItem({ sector: "回购计划", is_dynamic: true, is_broad_concept: true, amount_yi: 9000 }) },
      ],
    },
    events: [
      { time: "09:40", kind: "main_cross_zero", label: "主力穿零翻负", detail: "x", backfilled: false },
      { time: "10:10", kind: "broken_surge", label: "炸板飙升(18)", detail: "y", backfilled: true },
    ],
    shadow_metrics: SYNC_TRIGGERED,
  };

  function stubBrowser(storage?: { getItem: (k: string) => string | null; setItem: (k: string, v: string) => void }) {
    vi.stubGlobal("window", {
      setInterval: vi.fn(() => 1),
      clearInterval: vi.fn(),
      requestAnimationFrame: vi.fn(() => 1),
      cancelAnimationFrame: vi.fn(),
      devicePixelRatio: 1,
      localStorage: storage,
    });
    vi.stubGlobal("document", { hidden: false, addEventListener: vi.fn(), removeEventListener: vi.fn() });
  }

  async function mount(element: Parameters<typeof TestRenderer.create>[0]) {
    let renderer!: TestRenderer.ReactTestRenderer;
    await act(async () => {
      renderer = TestRenderer.create(element);
    });
    return renderer;
  }

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    deltaMock.mockReset();
    engineStop.mockClear();
  });

  it("点击「刷新」以 forceRefresh=true 重拉（绕过 api 层 30s 内存缓存）；挂载首拉为 force=false", async () => {
    stubBrowser();
    deltaMock.mockResolvedValue(payload);
    const renderer = await mount(createElement(IntradayBalanceRadar, { tradeDate: "2026-12-09", latestSnapshotAt: SNAPSHOT_AT, isLive: true }));
    try {
      expect(deltaMock).toHaveBeenCalledTimes(1);
      expect(deltaMock).toHaveBeenLastCalledWith("2026-12-09", SNAPSHOT_AT, false);

      const refreshBtn = renderer.root.findAll((n) => n.type === "button" && n.props.title === "手动刷新盘中制衡增量")[0];
      await act(async () => {
        refreshBtn.props.onClick();
      });
      expect(deltaMock).toHaveBeenCalledTimes(2);
      expect(deltaMock).toHaveBeenLastCalledWith("2026-12-09", SNAPSHOT_AT, true);
    } finally {
      await act(async () => {
        renderer.unmount();
      });
    }
    // 卸载立即停仿真
    expect(engineStop).toHaveBeenCalled();
  });

  it("视图 tab 标签与时效条反映真实对比窗；补采事件诚实标注；宽概念被滤", async () => {
    stubBrowser();
    deltaMock.mockResolvedValue(payload);
    const renderer = await mount(createElement(IntradayBalanceRadar, { tradeDate: "2026-12-09", latestSnapshotAt: SNAPSHOT_AT, isLive: true }));
    try {
      const text = (): string => renderer.toJSON()
        ? JSON.stringify(renderer.toJSON())
        : "";
      const html = text();
      expect(html).toContain("边际拉锯(近10m)"); // 实际对比窗 10m，而非写死的 20m
      expect(html).not.toContain("边际拉锯(近20m)");
      expect(html).toContain("急撤/压制 TOP3（近10m）");
      expect(html).toContain("截至 10:20 · 对比前10m · 实采");
      expect(html).toContain("补采"); // 10:10 炸板飙升来自补采快照，事件条诚实标注
      // 天平 TOP3：急撤板进压制榜、脉冲板进拉动榜；宽概念「回购计划」被纯行业口径滤掉并在图例计数
      expect(html).toContain("急撤板");
      expect(html).toContain("脉冲板");
      expect(html).toContain("已滤 1 宽概念");
      // Shadow 观测条如实渲染（只攒样本），不出现归类徽章
      // （相邻文本节点在渲染树里是两个字符串，分别断言）
      expect(html).toContain("20m全市场同步变动 ");
      expect(html).toContain("触发（均Δ -1.10% · 主力Δ -115.0亿 · 样本 10 板）");
      expect(html).toContain("禁盲追");
      expect(html).not.toContain("回放观测");
    } finally {
      await act(async () => {
        renderer.unmount();
      });
    }
  });

  it("标签纯函数：未加载用默认 20m；有对比窗反映实际窗口；无对比帧诚实标注", () => {
    expect(resolveDeltaViewLabel(null)).toBe("边际拉锯(近20m)");
    expect(resolveDeltaViewLabel(20)).toBe("边际拉锯(近20m)");
    expect(resolveDeltaViewLabel(10)).toBe("边际拉锯(近10m)");
    expect(resolveDeltaViewLabel(30)).toBe("边际拉锯(近30m)");
    expect(resolveDeltaViewLabel(0)).toBe("边际拉锯(无对比窗)");
  });

  it("热力面板：旧的视图偏好彻底退场——本地残留 radar 也只渲染热力矩阵，且零读写本地存储、零雷达请求", async () => {
    const KEY = "gpgzt-intraday-sector-view";
    const store = new Map<string, string>([[KEY, "radar"]]);
    const getItem = vi.fn((k: string) => store.get(k) ?? null);
    const setItem = vi.fn((k: string, v: string) => {
      store.set(k, v);
    });
    stubBrowser({ getItem, setItem });
    deltaMock.mockResolvedValue(payload);
    const renderer = await mount(createElement(IntradaySectorHeatmap, { data: null, loading: true }));
    try {
      const radarSections = () => renderer.root.findAll((n) => n.props["aria-label"] === "盘中多空制衡雷达").length;
      const heatSections = () => renderer.root.findAll((n) => n.props["aria-label"] === "板块轮动热力").length;
      // 残留的 radar 偏好不再被读取：首帧即热力矩阵，挂载前后均无读写
      expect(getItem).not.toHaveBeenCalled();
      expect(setItem).not.toHaveBeenCalled();
      expect(store.get(KEY)).toBe("radar"); // 残留键原封不动（不清理、不依赖）
      expect(heatSections()).toBe(1);
      expect(radarSections()).toBe(0);
      // 制衡雷达的数据管道不再由热力面板触发（改由页面独立「制衡」卡承载）
      expect(deltaMock).not.toHaveBeenCalled();
      expect(renderer.root.findAll((n) => n.type === "button" && n.props.role === "tab")).toHaveLength(0);
    } finally {
      await act(async () => {
        renderer.unmount();
      });
    }
  });
});

/** 2026-12-10 用户拍板：多空制衡盘中特别版从深钻区「板块轮动热力」里独立出来，紧跟资金分层常驻——
 *  副屏精简与完整全览均默认直接可见（零点击零展开）；热力面板回归纯热力矩阵，同页不再两份雷达。 */
describe("盘中特别版独立常驻（2026-12-10 用户拍板：单源零重复）", () => {
  it("① 页面：紧跟资金分层（curve）卡片之后、副屏精简折叠提示钮之前常驻渲染，仅一次且不在 !compactCockpit 条件内", () => {
    expect(pageSrc).toContain('import IntradayBalanceRadar from "./intraday/IntradayBalanceRadar";');
    expect(pageSrc.split("<IntradayBalanceRadar").length - 1).toBe(1);
    // 紧跟 curve：资金分层卡片闭合 → 注释 → 制衡卡片（直接挂在 main 下，二者之间没有任何条件分支）
    expect(pageSrc).toMatch(
      /<div id=\{SECTION_ID_OF\.curve\} className="ird-card w-full scroll-mt-40">[\s\S]*?<IntradayTierCurve[\s\S]*?<\/div>\s*\{\/\*[\s\S]*?\*\/\}\s*<div id=\{SECTION_ID_OF\.balance\} className="ird-card w-full scroll-mt-40">/,
    );
    // 折叠提示钮之前：curve < balance < hint < ladder（天梯是首个深钻区）
    const curveAt = pageSrc.indexOf("id={SECTION_ID_OF.curve}");
    const balanceAt = pageSrc.indexOf("id={SECTION_ID_OF.balance}");
    const hintAt = pageSrc.indexOf("副屏精简模式 · 已折叠盘后深钻区");
    const ladderAt = pageSrc.indexOf("id={SECTION_ID_OF.ladder}");
    expect([curveAt, balanceAt, hintAt, ladderAt].every((at) => at > -1)).toBe(true);
    expect(curveAt).toBeLessThan(balanceAt);
    expect(balanceAt).toBeLessThan(hintAt);
    expect(hintAt).toBeLessThan(ladderAt);
    // 制衡卡片闭合后紧跟折叠提示钮的条件分支（卡片自身不在该分支内）
    expect(pageSrc).toMatch(
      /<div id=\{SECTION_ID_OF\.balance\} className="ird-card w-full scroll-mt-40">[\s\S]*?<IntradayBalanceRadar[\s\S]*?\/>\s*<\/div>\s*\{\/\*[\s\S]*?\*\/\}\s*\{compactCockpit && \(/,
    );
    // 不在条件分支内：往前最近的 compactCockpit 分支在制衡卡片之前已闭合 `)}`
    const prevCondAt = Math.max(
      pageSrc.lastIndexOf("{!compactCockpit && (", balanceAt),
      pageSrc.lastIndexOf("{compactCockpit && (", balanceAt),
    );
    expect(prevCondAt).toBeGreaterThan(-1);
    expect(pageSrc.slice(prevCondAt, balanceAt)).toContain(")}");
    // props 与页面数据同源（沿用此前热力面板内嵌时的接线，不新增请求源）
    expect(pageSrc).toContain(
      "<IntradayBalanceRadar\n            tradeDate={data?.trade_date}\n            latestSnapshotAt={data?.latest_snapshot_at}\n            isLive={Boolean(data?.is_intraday_session)}\n          />",
    );
    // 独立卡头：标题 + 只读防守透镜提示（不构成买点）
    expect(pageSrc).toContain("多空制衡 · 盘中特别版");
    expect(pageSrc).toContain("只读防守透镜 · 近 20m 边际拉锯 / 峰值回落（不构成买点）");
  });

  it("② stageMode：第 4 项为 balance（「制衡」），键位 1-8（2026-12-11 方案 A 节奏带下线），且 balance 不属深钻区（精简模式直滚不展开）", () => {
    expect(STAGE_TABS[3]).toEqual({ value: "balance", label: "制衡" });
    expect(STAGE_TABS.map(({ value }) => value)).toEqual([
      "alerts", "digest", "curve", "balance", "ladder", "skyeye", "heatmap", "sentiment",
    ]);
    expect(STAGE_KEYS["4"]).toBe("balance");
    expect(Object.keys(STAGE_KEYS)).toHaveLength(8);
    expect(STAGE_KEYS["7"]).toBe("heatmap");
    expect(STAGE_KEYS["8"]).toBe("sentiment");
    expect(SECTION_ID_OF.balance).toBe("intraday-sec-balance");
    // 深钻区集合不含 balance：scrollToStage 对「制衡」走直滚分支，不触发 setCompactCockpit(false)
    // 2026-12-11 方案 A：节奏带（band）下线，不再列入深钻区
    expect(pageSrc).toMatch(
      /const DEEP_DIVE_SECTIONS: ReadonlySet<StageModule> = new Set<StageModule>\(\[\s*"ladder",\s*"skyeye",\s*"heatmap",\s*"sentiment",\s*\]\);/,
    );
  });

  it("③ 热力面板：不再引用 IntradayBalanceRadar，同页制衡雷达只剩独立「制衡」卡一处", () => {
    expect(heatmapSrc).not.toContain("IntradayBalanceRadar");
    expect(heatmapSrc).not.toContain("SECTOR_VIEW_STORAGE_KEY");
    expect(heatmapSrc).not.toContain("gpgzt-intraday-sector-view");
    // 旧的切换 tab 文案与雷达容器 aria-label 绝迹（注释可提及历史，代码不得残留）
    expect(heatmapSrc).not.toContain("制衡雷达(盘中版)");
    expect(heatmapSrc).not.toContain("板块多空制衡雷达");
    expect(heatmapSrc).not.toContain("热力矩阵</button>");
    expect(heatmapSrc).not.toContain("localStorage");
    // 页面：热力卡只挂热力矩阵一次（深钻区，天眼 → 热力 → 情绪；2026-12-11 方案 A 节奏带下线）
    expect(pageSrc.split("<IntradaySectorHeatmap").length - 1).toBe(1);
    expect(pageSrc).toContain("<IntradaySectorHeatmap data={data} loading={loading} onSelect={onSelectHeatmapSector} />");
  });
});

/** 页面真实挂载（react-test-renderer，effect 实跑）：上面的源码锁证明 JSX 结构，这里用真实渲染证明行为——
 *  「制衡」卡在副屏精简（页面默认）与完整全览两种模式下都常驻，且紧跟资金分层；热力卡仍只在全览
 *  挂载（同页制衡雷达恒为一份）。重型子模块已替换为 data-stub 空壳，页面自身的状态机与键盘/锚点导航全真。 */
describe("页面真实挂载：多空制衡盘中特别版精简/全览均常驻", () => {
  const SNAPSHOT_AT = "2026-12-09T14:50:10+08:00";
  const COMPACT_SECTIONS = ["intraday-sec-digest", "intraday-sec-curve", "intraday-sec-balance", "intraday-sec-skyeye"];
  const FULL_SECTIONS = STAGE_TABS
    .map(({ value }) => SECTION_ID_OF[value])
    .filter((id) => id !== SECTION_ID_OF.alerts); // 预警带在 OpeningAlertBand 空壳内，不计入

  function flatText(node: unknown): string {
    if (typeof node === "string" || typeof node === "number") return String(node);
    if (Array.isArray(node)) return node.map(flatText).join("");
    if (node && typeof node === "object" && "children" in (node as { children?: unknown })) {
      return flatText((node as { children: unknown }).children);
    }
    return "";
  }

  let renderer!: TestRenderer.ReactTestRenderer;
  let store: Map<string, string>;
  let getElementById: ReturnType<typeof vi.fn>;
  let scrollIntoView: ReturnType<typeof vi.fn>;
  let windowTarget: EventTarget;

  const flush = async () => {
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
  };
  const isSectionNode = (n: TestRenderer.ReactTestInstance) =>
    typeof n.props?.id === "string" && String(n.props.id).startsWith("intraday-sec-");
  const sectionIds = () => renderer.root.findAll(isSectionNode).map((n) => String(n.props.id));
  /** 沿父链向上找最近的区块锚点 id（宿主节点与组合组件实例交替，逐级上溯） */
  const ancestorSectionId = (node: TestRenderer.ReactTestInstance): string | undefined => {
    let cur: TestRenderer.ReactTestInstance | null = node;
    while (cur) {
      if (isSectionNode(cur)) return String(cur.props.id);
      cur = cur.parent;
    }
    return undefined;
  };
  const stubCount = (tag: string) => renderer.root.findAll((n) => n.props?.["data-stub"] === tag).length;
  const radarRoots = () => renderer.root.findAll((n) => n.props?.["aria-label"] === "盘中多空制衡雷达");
  const heatRoots = () => renderer.root.findAll((n) => n.props?.["aria-label"] === "板块轮动热力");
  const hintCount = () => renderer.root.findAll(
    (n) => n.type === "button" && flatText(n).includes("已折叠盘后深钻区"),
  ).length;
  const chip = (n: number) => renderer.root.find(
    (node) => node.type === "button" && node.props.title === `快捷键 ${n}`,
  );
  const modeToggle = () => renderer.root.find(
    (node) => node.type === "button" && node.props.title === "切换双机副屏精简模式（盘中免滚只看核心）与完整盘后全览",
  );
  const viewTab = (label: string) => renderer.root.find(
    (node) => node.type === "button" && node.props.role === "tab" && node.children.includes(label),
  );
  const press = (key: string) => {
    const ev = new Event("keydown", { cancelable: true });
    Object.assign(ev, { key, altKey: false, ctrlKey: false, metaKey: false, shiftKey: false });
    act(() => {
      windowTarget.dispatchEvent(ev);
    });
  };

  beforeEach(async () => {
    store = new Map();
    scrollIntoView = vi.fn();
    // 精简模式 DOM 语义：常驻锚点在文档里、深钻区未挂载——这里统一返回节点，展开与否靠 data-stub 计数判定
    getElementById = vi.fn((id: string) => ({ id, scrollIntoView }));
    windowTarget = new EventTarget();
    vi.stubGlobal("window", Object.assign(windowTarget, {
      location: { search: "", pathname: "/intraday" },
      history: { replaceState: vi.fn() },
      localStorage: {
        getItem: (k: string) => store.get(k) ?? null,
        setItem: (k: string, v: string) => {
          store.set(k, v);
        },
        removeItem: (k: string) => {
          store.delete(k);
        },
      },
      setInterval: vi.fn(() => 1),
      clearInterval: vi.fn(),
      requestAnimationFrame: vi.fn(() => 1), // 制衡雷达画布的 rAF 永不回调（无真实画布）
      cancelAnimationFrame: vi.fn(),
      devicePixelRatio: 1,
    }));
    vi.stubGlobal("document", {
      hidden: false, title: "", visibilityState: "visible", activeElement: null,
      body: { classList: { remove: vi.fn() } },
      addEventListener: vi.fn(), removeEventListener: vi.fn(), getElementById,
    });
    // 页面锚点滚动用的全局 rAF（区别于 window.requestAnimationFrame）：同步执行，getElementById 直接留痕
    vi.stubGlobal("requestAnimationFrame", (cb: (time: number) => void) => {
      cb(0);
      return 1;
    });
    // 页面数据：请求哪天就回哪天的收盘归档（不触发「今日未就绪」分支，与真实时钟解耦）
    pageStubs.stateMock.mockImplementation(async (requestedDate: string) => ({
      status: "closed", status_label: "已收盘", trade_date: requestedDate, today_is_trading_day: false,
      recorded_point_count: 0, snapshot_count: 0, expected_point_count: 0, missing_count: 0,
      latest_snapshot_at: `${requestedDate} 14:50:00`,
      timeline: [], band_timeline: [], camp_flows: [], current_snapshot: { status_label: "正常", items: [] },
      source_routing: [], is_intraday_session: false, refresh_interval_minutes: 1,
    }));
    pageStubs.reviewPoolMock.mockResolvedValue([]);
    deltaMock.mockResolvedValue({
      mode: "intraday_delta", trade_date: "2026-12-09", as_of: "14:50", captured_at: SNAPSHOT_AT, backfilled: false,
      status: "ready", degraded: false, available_frames: 1, elapsed_frames: 1, quote_degraded_frames: 0, total_frames: 1,
      missing_times: [], broad_concept_count: 0, compare_window_minutes: 20, compare_time: "14:30",
      latest_frame: {
        time: "14:50", missing: false, future: false, quote_degraded: false, captured_at: SNAPSHOT_AT, backfilled: false,
        market_main_net_yi: -120.0, broken_count: 18,
        items: [
          deltaItem({ sector: "急撤板", delta_pct_chg: -1.4, delta_net_yi: -12 }),
          deltaItem({ sector: "脉冲板", delta_pct_chg: 1.2, delta_net_yi: 10 }),
        ],
      },
      events: [],
      shadow_metrics: SYNC_TRIGGERED,
    } satisfies IntradayBalanceDeltaResponse);
    await act(async () => {
      renderer = TestRenderer.create(createElement(IntradayRhythmPage));
    });
    await flush(); // 等页面数据与制衡雷达数据落定
  });

  afterEach(async () => {
    await act(async () => {
      renderer?.unmount();
    });
    vi.unstubAllGlobals();
    deltaMock.mockReset();
    engineStop.mockClear();
    pageStubs.stateMock.mockReset();
    pageStubs.reviewPoolMock.mockReset();
  });

  it("副屏精简（页面默认）：制衡卡紧跟资金分层常驻、深钻区未挂载；切全览再切回，制衡雷达始终是同一实例（视图状态不丢、不重拉）", async () => {
    // 页面数据入口：挂载落定后请求「今天」（无 ?date=），本用例的制衡雷达请求应与之同日
    const today = pageStubs.stateMock.mock.calls[0][0] as string;
    expect(today).toMatch(/^\d{4}-\d{2}-\d{2}$/);
    // ---- 副屏精简（本地无 full 偏好即 compact）：常驻 = 定格 → 资金 → 制衡（+ 保活隐藏的天眼）----
    expect(sectionIds()).toEqual(COMPACT_SECTIONS);
    expect(hintCount()).toBe(1);
    expect(stubCount("tier-curve")).toBe(1);
    const radar = radarRoots();
    expect(radar).toHaveLength(1);
    expect(ancestorSectionId(radar[0])).toBe("intraday-sec-balance"); // 雷达挂在独立「制衡」卡内
    const cardText = flatText(renderer.root.find((n) => n.props?.id === "intraday-sec-balance"));
    expect(cardText).toContain("多空制衡 · 盘中特别版");
    expect(cardText).toContain("只读防守透镜 · 近 20m 边际拉锯 / 峰值回落（不构成买点）");
    expect(cardText).toContain("急撤板"); // 真实数据已装载（TOP3 急撤/压制）
    // 深钻区（热力 / 天梯 / 情绪 / 纪律卡）在精简模式未挂载
    expect(heatRoots()).toHaveLength(0);
    for (const tag of ["ladder", "sentiment", "discipline-card"]) {
      expect(stubCount(tag), tag).toBe(0);
    }
    // 2026-12-11 方案 A：节奏带已从页面下线——精简/全览都不挂载（桩留作反断言指纹）
    expect(stubCount("state-band")).toBe(0);
    // 数据管道：页面数据落定后按页面交易日 + 快照版本拉取
    expect(deltaMock).toHaveBeenLastCalledWith(today, `${today} 14:50:00`, false);

    // 吸顶 chips：八项（2026-12-11 方案 A 节奏带下线），第 4 项「制衡」，热力/情绪为 7/8
    expect([1, 2, 3, 4, 5, 6, 7, 8].map((n) => flatText(chip(n)))).toEqual([
      "预警", "定格", "资金", "制衡", "天梯", "天眼", "热力", "情绪",
    ]);
    expect(renderer.root.findAll((node) => node.type === "button" && /^快捷键 9$/.test(String(node.props.title ?? "")))).toHaveLength(0);

    // 在精简模式下把雷达切到「峰值回落(防守)」视图（组件内部状态）——作为「未被重挂」的指纹
    await act(async () => {
      viewTab("峰值回落(防守)").props.onClick();
    });
    expect(viewTab("峰值回落(防守)").props["aria-selected"]).toBe(true);
    const radarCalls = deltaMock.mock.calls.length;

    // ---- 切到完整全览：制衡卡原位不动，深钻区全部挂载 ----
    await act(async () => {
      modeToggle().props.onClick();
    });
    expect(store.get("gpgzt-intraday-cockpit")).toBe("full");
    expect(sectionIds()).toEqual(FULL_SECTIONS);
    expect(hintCount()).toBe(0);
    expect(heatRoots()).toHaveLength(1);
    for (const tag of ["ladder", "sentiment", "discipline-card"]) {
      expect(stubCount(tag), tag).toBe(1);
    }
    expect(stubCount("state-band")).toBe(0); // 节奏带全览态同样不挂载
    expect(radarRoots()).toHaveLength(1);
    expect(ancestorSectionId(radarRoots()[0])).toBe("intraday-sec-balance");
    expect(viewTab("峰值回落(防守)").props["aria-selected"]).toBe(true); // 同一实例（重挂会回到默认视图）
    expect(deltaMock.mock.calls.length).toBe(radarCalls); // 切模式不重拉

    // ---- 切回副屏精简：深钻区再次卸载，制衡卡仍是同一实例 ----
    await act(async () => {
      modeToggle().props.onClick();
    });
    expect(store.get("gpgzt-intraday-cockpit")).toBe("compact");
    expect(sectionIds()).toEqual(COMPACT_SECTIONS);
    expect(hintCount()).toBe(1);
    expect(heatRoots()).toHaveLength(0);
    expect(radarRoots()).toHaveLength(1);
    expect(viewTab("峰值回落(防守)").props["aria-selected"]).toBe(true);
    expect(deltaMock.mock.calls.length).toBe(radarCalls);
  });

  it("精简模式下 chip「制衡」/数字键 4 直滚到位、不触发展开；数字键 5（天梯）先展开深钻区再补滚，制衡卡不受影响", async () => {
    expect(hintCount()).toBe(1); // 初始即副屏精简

    // 点 chip「制衡」：直接滚到 intraday-sec-balance，精简模式保持
    await act(async () => {
      chip(4).props.onClick();
    });
    expect(getElementById).toHaveBeenCalledTimes(1);
    expect(getElementById).toHaveBeenCalledWith("intraday-sec-balance");
    expect(scrollIntoView).toHaveBeenCalledWith({ behavior: "smooth", block: "start" });
    expect(hintCount()).toBe(1);

    // 数字键 4：与点 chip 同径
    getElementById.mockClear();
    press("4");
    expect(getElementById).toHaveBeenCalledTimes(1);
    expect(getElementById).toHaveBeenCalledWith("intraday-sec-balance");
    expect(hintCount()).toBe(1);
    expect(stubCount("ladder")).toBe(0);

    // 数字键 5（天梯，深钻区）：先展开（compact → full），commit 后补滚到位；键盘展开不写本地偏好
    getElementById.mockClear();
    scrollIntoView.mockClear();
    press("5");
    expect(hintCount()).toBe(0);
    expect(stubCount("ladder")).toBe(1);
    expect(sectionIds()).toEqual(FULL_SECTIONS);
    expect(getElementById).toHaveBeenCalledTimes(1);
    expect(getElementById).toHaveBeenCalledWith("intraday-sec-ladder");
    expect(scrollIntoView).toHaveBeenCalledWith({ behavior: "smooth", block: "start" });
    expect(store.has("gpgzt-intraday-cockpit")).toBe(false);
    // 展开深钻区后同页仍只有一份制衡雷达（热力卡里不再内嵌）
    expect(radarRoots()).toHaveLength(1);
    expect(heatRoots()).toHaveLength(1);
  });
});

describe("源码接线锁", () => {
  it("盘中特别版：只读防守透镜、反诱多与防打架、停仿真、下钻与 tooltip 分列", () => {
    // 不渲染归类徽章（服从页首唯一总令）：既不 import 也不调用 classifyBalanceRegime
    expect(radarSrc).not.toMatch(/classifyBalanceRegime\s*\(/);
    expect(radarSrc).not.toMatch(/import[\s\S]*?classifyBalanceRegime[\s\S]*?from/);
    expect(radarSrc).not.toContain("balance-diagnosis-badge");
    // 仅随 tradeDate / latestSnapshotAt（经 load 依赖）重拉；手动刷新直接 load(true) 强刷，不再经 refreshSeq
    expect(radarSrc).toContain("getIntradayBalanceDelta(tradeDate || undefined, latestSnapshotAt || null, force)");
    expect(radarSrc).toContain("}, [load, tradeDate]);");
    expect(radarSrc).toContain("onClick={() => load(true)}");
    expect(radarSrc).not.toContain("setRefreshSeq");
    expect(radarSrc).not.toContain("[load, refreshSeq, tradeDate]");
    // 画布中轴按真实对比窗标注；视图 tab 标签同步
    expect(radarSrc).toContain("compareWindowMinutes: dataLoaded ? compareWindow : 20");
    expect(radarSrc).toContain('{opt.value === "intraday_delta" ? deltaViewLabel : opt.label}');
    // 画布参数与 400px 画布
    expect(radarSrc).toContain("const CANVAS_HEIGHT = 400;");
    expect(radarSrc).toContain("hideAbsorbingBadge: true");
    expect(radarSrc).toContain("intradayCopy: true");
    expect(radarSrc).toContain("showTrails: view === \"intraday_delta\"");
    // 隐藏/卸载立即停仿真与 rAF
    expect(radarSrc).toContain("engineRef.current?.stop()");
    expect(radarSrc).toContain("window.cancelAnimationFrame(rafRef.current)");
    expect(radarSrc).toContain('document.addEventListener("visibilitychange", handleVisibility)');
    // 下钻入口：深链形态 /?sector=…#decision-workbench，走 router.push 客户端导航（全站禁整页刷新锁）
    expect(radarSrc).toContain('import { useRouter } from "next/navigation";');
    expect(radarSrc).toContain("const params = new URLSearchParams({ sector });");
    expect(radarSrc).toContain("router.push(`/?${params.toString()}#decision-workbench`)");
    expect(radarSrc).not.toMatch(/window\.location\.(assign|replace)\s*\(/);
    expect(radarSrc).not.toMatch(/location\.href\s*=[^=]/);
    // 反诱多标注
    expect(radarSrc).toContain("禁盲追");
    expect(radarSrc).toContain("急撤/压制 TOP3");
    expect(radarSrc).toContain("脉冲/拉动 TOP3");
    // 时效条在 effect 里计时（不破水合）
    expect(radarSrc).toContain("const [nowMs, setNowMs] = useState<number | null>(null)");
    // 全文件唯一一次读时钟位于计时 effect 内
    expect(radarSrc.split("Date.now()")).toHaveLength(2);
    expect(radarSrc).toContain("const tick = () => setNowMs(Date.now());");
    // tooltip 分列：近 N 分钟边际 / 当日累计
    expect(radarSrc).toContain("{marginalWindowLabel}边际（Δ涨跌 / Δ主力）");
    expect(radarSrc).toContain("当日累计（涨跌 / 峰值回落 / 累计主力）");
    // Shadow 观测条与因果事件（不含 tech_peak）
    expect(radarSrc).toContain("Shadow观测 · 仅攒样本");
    expect(radarSrc).toContain("20m全市场同步变动");
    expect(radarSrc).toContain("权重-成长撕裂度");
    // 事件条只消费后端 events（主力穿零 / 炸板飙升），代码里不存在 tech_peak 分支
    expect(radarSrc).not.toMatch(/["']tech_peak["']/);
    expect(radarSrc).toContain("{(data?.events.length ?? 0) > 0 ? data?.events.map((ev: IntradayBalanceEvent) => (");
    // 图例无「承」
    expect(radarSrc).not.toContain("balance-legend-abs");
    expect(radarSrc).not.toContain("跌中承接");
    expect(radarSrc).toContain("尾迹=近20m净位移(左撤/右流)");
  });

  it("热力面板源码锁：全文件不出现 fetch / canvas / <svg / getIntradayState / IntradayBalanceRadar / localStorage / panelView / viewToggle 八禁词，也不再有雷达切换与本地存储偏好", () => {
    for (const forbidden of ["fetch", "canvas", "<svg", "getIntradayState", "IntradayBalanceRadar", "localStorage", "panelView", "viewToggle"]) {
      expect(heatmapSrc).not.toContain(forbidden);
    }
    // 既有导出原样保留（纯热力矩阵：buildHeatMatrix / heatColor）；
    // 2026-12-11 方案 A：签名新增可选 onSelect（行名下钻判词工作台，自节奏带迁入）
    expect(heatmapSrc).toContain("export function buildHeatMatrix(");
    expect(heatmapSrc).toContain("export function heatColor(");
    expect(heatmapSrc).toContain("function IntradaySectorHeatmap({\n  data,\n  loading,\n  onSelect,\n}: {");
    expect(heatmapSrc).toMatch(/function IntradaySectorHeatmap\(\{\s*data,\s*loading,\s*onSelect,\s*\}: \{\s*data: IntradayStateMonitor \| null;\s*loading: boolean;\s*(?:\/\*\*[\s\S]*?\*\/\s*)?onSelect\?: \(sector: string, family\?: string\) => void;\s*\}\)/);
    expect(heatmapSrc).toContain("export default memo(IntradaySectorHeatmap);");
    expect(heatmapSrc).toContain("点击进入判词工作台");
    // 页面接线不变：热力卡仍只在深钻区挂载一次；制衡雷达改由独立「制衡」卡承载
    expect(pageSrc).toContain("<IntradaySectorHeatmap data={data} loading={loading} onSelect={onSelectHeatmapSector} />");
    expect(pageSrc.split("<IntradaySectorHeatmap").length - 1).toBe(1);
  });

  it("类型与样式：边际字段/可选标记/精简载荷类型齐备，暂定峰与盘中特别版样式含暗色适配", () => {
    expect(typesSrc).toContain("prev_pct_chg?: number | null;");
    expect(typesSrc).toContain("delta_pct_chg?: number | null;");
    expect(typesSrc).toContain("delta_net_yi?: number | null;");
    expect(typesSrc).toContain("delta_flow_rate_pct?: number | null;");
    expect(typesSrc).toContain("captured_at?: string | null;");
    expect(typesSrc).toContain("backfilled?: boolean;");
    expect(typesSrc).toContain("provisional?: boolean;");
    expect(typesSrc).toContain("export interface IntradayBalanceShadowMetrics");
    expect(typesSrc).toContain("export interface IntradayBalanceDeltaResponse");

    expect(cssSrc).toContain(".balance-inflection-pill.is-provisional {");
    expect(cssSrc).toContain(".dark .balance-inflection-pill.is-provisional");
    expect(cssSrc).toContain(".ibr-scale-bar {");
    expect(cssSrc).toContain(".ibr-freshness-head span.is-stale");
    expect(cssSrc).toContain(".ibr-shadow-bar {");
    expect(cssSrc).toContain(".ibr-stage { min-height: 400px; }");
    expect(cssSrc).toContain(".dark .ibr-wrap");
    expect(cssSrc).toContain(".dark .ibr-wrap .balance-chip.is-up");
  });
});
