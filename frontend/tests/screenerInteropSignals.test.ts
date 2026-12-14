/**
 * 跨选股器能力互通 · 下一阶段目标契约测试（10-02 任务，TDD 预期红）。
 *
 * 与既有 screenerInteropContract.test.ts 的关系：那个文件是 d8d283b 已落地
 * 实现的回归（亦中/证据分层/sortOverviewSmart/样本闸），锁定现状；本文件
 * 测的是契约设计（v1，2026-10-12 定稿）中**尚未实现**的目标：
 *   契约1 annotateOverviewSameFire —— overview 行级跨器同火富化（signals 块）
 *   契约2 marketRegimeOfBenchPct / rankOverviewByRegime —— 盘面感知排序
 *          （regime_stats 四档口径：器×当前档战绩，胜率降序，n<30 样本门）
 *   契约3 bindChainStates / bindAttributionToStrategies —— 链路状态按名对齐、
 *          归因/兑现率按器 id 绑定进 strategies[]
 *   契约4 源码接线锁 —— 四个新函数接进 ScreenerTracker；#23 同火硬门拆除
 *   契约5 渲染行为 —— 带 signals/兑现率字段的 overview 行渲染「同火」徽标
 *          与兑现率 title
 *
 * 红是预期状态：红 = 契约未实现（函数不存在/源码未接线/渲染无徽标），
 * 不允许出现语法/装配错误（tsc 必须干净——故所有对不存在成员的访问都走
 * 显式断言的契约取用器，而非裸 import）。
 */
import { readFileSync } from "node:fs";
import React from "react";
import { act, create, type ReactTestInstance, type ReactTestRenderer } from "react-test-renderer";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import * as trackerModel from "@/components/screenerTrackerModel";
import ScreenerTracker from "@/components/ScreenerTracker";
import * as api from "@/lib/api";
import type { TodayOverviewItem, TodayOverviewStrategy } from "@/lib/api";

vi.mock("next/dynamic", () => ({ default: () => () => null }));
vi.mock("@/lib/echartsCore", () => ({ default: {} }));
vi.mock("@/components/useReviewStockNavigation", () => ({
  useNavigateToReviewStock: () => () => undefined,
}));
import { getRegimeRoute } from "@/lib/api";
vi.mock("@/lib/api", () => ({
  listScreeners: vi.fn(), listScreenerPicks: vi.fn(), getScreenerStats: vi.fn(),
  refreshScreenerStats: vi.fn(), addScreenerPicks: vi.fn(), deleteScreenerPick: vi.fn(),
  addReviewPoolItem: vi.fn(), getScreenersAttribution: vi.fn(),
  getScreenerAttributionDetail: vi.fn(), getScreenerScanStatus: vi.fn(),
  getTodayOverview: vi.fn(), getShapePatterns: vi.fn(), getShapeScan: vi.fn(),
  getScreenerRegimeFit: vi.fn(),
  getRegimeRoute: vi.fn().mockResolvedValue({ status: "unavailable", recommend: [], rest: [], neutral: [], collecting: [] }),
  getScreenerCourt: vi.fn().mockRejectedValue(new Error("stub")),
  getScreenerCourtDetail: vi.fn().mockRejectedValue(new Error("stub")),
  createScreenerCourtSnapshot: vi.fn().mockRejectedValue(new Error("stub")),
  listScreenerCourtSnapshots: vi.fn().mockResolvedValue({ items: [] }),
}));

const trackerCode = readFileSync(
  new URL("../components/ScreenerTracker.tsx", import.meta.url),
  "utf8",
);

/* ============ 契约取用器：显式断言存在性，红归因于「契约未实现」 ============ */

const MODEL = trackerModel as unknown as Record<string, unknown>;

function contractFn<F>(name: string): F {
  const fn = MODEL[name];
  if (typeof fn !== "function") {
    throw new Error(`契约未实现：screenerTrackerModel.${name} 尚不存在（预期红，实现阶段补齐）`);
  }
  return fn as F;
}

function contractConst(name: string): unknown {
  if (!(name in MODEL)) {
    throw new Error(`契约未实现：screenerTrackerModel.${name} 常量尚不存在（预期红）`);
  }
  return MODEL[name];
}

/** 目标字段尚不在生产类型里：断言取用一律经 unknown 中转，保证 tsc 干净 */
function asRecord<T>(value: T): Record<string, unknown> {
  return value as unknown as Record<string, unknown>;
}

/* ============ fixtures（多余字段经 as 收窄，保证 tsc 干净） ============ */

function strategy(over: Record<string, unknown> = {}): TodayOverviewStrategy {
  return { screener_id: 1, screener_name: "器一", note: "", risk: "", ...over } as TodayOverviewStrategy;
}

function item(over: Record<string, unknown> = {}): TodayOverviewItem {
  return {
    symbol: "000001", name: "样例股", sector: "银行",
    latest_cum: null, best_sort: 1, strategies: [strategy()],
    ...over,
  } as TodayOverviewItem;
}

interface RegimeWinRecord { n: number; win: number; avg: number; med: number }
type MarketRegime = "deep_drop" | "weak" | "range" | "rally";
type ScreenerRegimeStatsMap = Record<number, Partial<Record<MarketRegime, RegimeWinRecord>>>;

function text(node: ReactTestInstance | string): string {
  return typeof node === "string" ? node : node.children.map(text).join("");
}

/* ============ 契约 1：annotateOverviewSameFire（跨器同火富化） ============ */

describe("契约1 · annotateOverviewSameFire：overview 行级跨器同火 signals 富化", () => {
  const annotate = () => contractFn<(items: TodayOverviewItem[]) => TodayOverviewItem[]>(
    "annotateOverviewSameFire",
  );

  it("同 sector 当日命中 ≥2 → 两行均标 signals.same_fire 且计数=命中只数（跨器：不限于单一器）", () => {
    const items = [
      item({ symbol: "000001", strategies: [strategy({ screener_id: 1, screener_name: "器一" })] }),
      item({ symbol: "000002", strategies: [strategy({ screener_id: 2, screener_name: "器二" })] }),
      item({ symbol: "000003", sector: "白酒" }),
    ];
    const out = annotate()(items);
    expect(asRecord(out[0]).signals).toMatchObject({ same_fire: true, same_fire_count: 2 });
    expect(asRecord(out[1]).signals).toMatchObject({ same_fire: true, same_fire_count: 2 });
    expect(asRecord(out[2]).signals).toMatchObject({ same_fire: false, same_fire_count: 1 });
  });

  it("空 sector 不参与同火统计（两个空行业行不得互认同火）", () => {
    const items = [item({ symbol: "000001", sector: "" }), item({ symbol: "000002", sector: "" })];
    const out = annotate()(items);
    expect(asRecord(out[0]).signals).toMatchObject({ same_fire: false, same_fire_count: 0 });
    expect(asRecord(out[1]).signals).toMatchObject({ same_fire: false, same_fire_count: 0 });
  });

  it("保序且不 mutate 原数组/原对象（纯函数）", () => {
    const a = item({ symbol: "000001" });
    const b = item({ symbol: "000002" });
    const items = [a, b];
    const out = annotate()(items);
    expect(out.map((x) => x.symbol)).toEqual(["000001", "000002"]);
    expect(items.map((x) => x.symbol)).toEqual(["000001", "000002"]); // 原数组不动
    expect(asRecord(a).signals).toBeUndefined();   // 原对象不被塞字段
  });
});

/* ============ 契约 2：盘面感知排序（regime_stats 四档口径） ============ */

describe("契约2 · marketRegimeOfBenchPct：四档边界镜像后端 regime_of_pct", () => {
  const regimeOf = () => contractFn<(pct: number) => MarketRegime>("marketRegimeOfBenchPct");

  it("大跌≤-1 / 弱势(-1,0] / 震荡(0,+1] / 普涨>1（边界值逐一锁定）", () => {
    const f = regimeOf();
    expect(f(-3)).toBe("deep_drop");
    expect(f(-1)).toBe("deep_drop");
    expect(f(-0.99)).toBe("weak");
    expect(f(0)).toBe("weak");
    expect(f(0.01)).toBe("range");
    expect(f(1)).toBe("range");
    expect(f(1.01)).toBe("rally");
  });
});

describe("契约2 · rankOverviewByRegime：当前档位历史胜率高者排前", () => {
  const rank = () => contractFn<
    (items: TodayOverviewItem[], regime: MarketRegime, stats: ScreenerRegimeStatsMap) => TodayOverviewItem[]
  >("rankOverviewByRegime");

  const STATS: ScreenerRegimeStatsMap = {
    1: { rally: { n: 50, win: 60, avg: 2.0, med: 1.5 } },
    2: { rally: { n: 40, win: 70, avg: 1.0, med: 0.8 } },
    3: { rally: { n: 10, win: 90, avg: 9.0, med: 9.0 } },  // n<30：样本门挡掉
    4: {},                                                    // 该档无记录
  };

  it("按当前档胜率降序；n<REGIME_SAMPLE_FLOOR 的战绩不参与；无战绩票殿后保原序", () => {
    const noStats = item({ symbol: "000004", strategies: [strategy({ screener_id: 4 })] });
    const best = item({ symbol: "000002", strategies: [strategy({ screener_id: 2 })] });
    const mid = item({ symbol: "000001", strategies: [strategy({ screener_id: 1 })] });
    const gated = item({ symbol: "000003", strategies: [strategy({ screener_id: 3 })] });
    const out = rank()([noStats, best, mid, gated], "rally", STATS);
    // 器2 win70 > 器1 win60；器3 win90 但 n=10 被样本门挡掉 → 殿后组
    expect(out.map((x) => x.symbol)).toEqual(["000002", "000001", "000004", "000003"]);
  });

  it("多器命中取最优：同一票命中的各器中取当前档最优战绩", () => {
    const multi = item({
      symbol: "000009",
      strategies: [strategy({ screener_id: 1 }), strategy({ screener_id: 2 })],
    });
    const single = item({ symbol: "000010", strategies: [strategy({ screener_id: 1 })] });
    const out = rank()([single, multi], "rally", STATS);
    expect(out.map((x) => x.symbol)).toEqual(["000009", "000010"]); // 70 > 60
  });

  it("胜率并列按 avg 降序，再并列按 symbol 升序（确定性）", () => {
    const tieAvgHigh = item({ symbol: "000002", strategies: [strategy({ screener_id: 6 })] });
    const tieAvgLow = item({ symbol: "000001", strategies: [strategy({ screener_id: 5 })] });
    const tieSymB = item({ symbol: "000008", strategies: [strategy({ screener_id: 8 })] });
    const tieSymA = item({ symbol: "000007", strategies: [strategy({ screener_id: 7 })] });
    const stats: ScreenerRegimeStatsMap = {
      5: { rally: { n: 40, win: 65, avg: 1.0, med: 1.0 } },
      6: { rally: { n: 40, win: 65, avg: 3.0, med: 2.0 } },
      7: { rally: { n: 40, win: 66, avg: 2.0, med: 2.0 } },
      8: { rally: { n: 40, win: 66, avg: 2.0, med: 1.0 } },
    };
    const out = rank()([tieAvgLow, tieAvgHigh, tieSymB, tieSymA], "rally", stats);
    expect(out.map((x) => x.symbol)).toEqual(["000007", "000008", "000002", "000001"]);
  });

  it("不 mutate 输入（原数组顺序与原对象不变）", () => {
    const a = item({ symbol: "000004", strategies: [strategy({ screener_id: 4 })] });
    const b = item({ symbol: "000002", strategies: [strategy({ screener_id: 2 })] });
    const items = [a, b];
    rank()(items, "rally", STATS);
    expect(items.map((x) => x.symbol)).toEqual(["000004", "000002"]);
  });

  it("样本门常量镜像后端 SAMPLE_FLOOR=30", () => {
    expect(contractConst("REGIME_SAMPLE_FLOOR")).toBe(30);
  });
});

/* ============ 契约 3：链路状态与归因/兑现率绑定 ============ */

describe("契约3 · bindChainStates：scan-status 器状态按名对齐进 strategies[]", () => {
  const bindChain = () => contractFn<
    (items: TodayOverviewItem[], scanStatus: { screeners: Array<{ id: number; name: string; state: string }> }) => TodayOverviewItem[]
  >("bindChainStates");

  it("按 screener 名对齐 chain_state；未匹配的策略留空", () => {
    const items = [item({
      symbol: "000001",
      strategies: [strategy({ screener_id: 2, screener_name: "器二" }), strategy({ screener_id: 1, screener_name: "器一" })],
    })];
    const out = bindChain()(items, { screeners: [{ id: 2, name: "器二", state: "scanning" }] });
    const strategies = asRecord(out[0]).strategies as Array<Record<string, unknown>>;
    expect(strategies[0].chain_state).toBe("scanning");
    expect(strategies[1].chain_state).toBeUndefined();
  });
});

describe("契约3 · bindAttributionToStrategies：器级兑现率按 screener_id 绑定", () => {
  const bindAttr = () => contractFn<
    (
      items: TodayOverviewItem[],
      attribution: Array<{ id: number; name?: string; win_end_excess?: number | null; avg_end_excess?: number | null }>,
    ) => TodayOverviewItem[]
  >("bindAttributionToStrategies");

  it("兑现率/超额均值按器 id 对齐；未匹配留空；与器来源一致（id 而非名对齐）", () => {
    const items = [item({
      symbol: "000001",
      strategies: [strategy({ screener_id: 2, screener_name: "X" }), strategy({ screener_id: 9, screener_name: "器二" })],
    })];
    const out = bindAttr()(items, [{ id: 2, name: "器二", win_end_excess: 61.5, avg_end_excess: 1.2 }]);
    const strategies = asRecord(out[0]).strategies as Array<Record<string, unknown>>;
    // id=2 命中（即便 attr.name 与策略名不同——id 是唯一对齐键）
    expect(strategies[0].win_end_excess).toBe(61.5);
    expect(strategies[0].avg_end_excess).toBe(1.2);
    expect(strategies[1].win_end_excess).toBeUndefined();
  });

  it("不 mutate 原对象（原 strategies 数组元素不被塞字段）", () => {
    const s = strategy({ screener_id: 2 });
    const items = [item({ symbol: "000001", strategies: [s] })];
    bindAttr()(items, [{ id: 2, win_end_excess: 50, avg_end_excess: 0.5 }]);
    expect(asRecord(s).win_end_excess).toBeUndefined();
  });
});

/* ============ 契约 4：源码接线锁（ScreenerTracker.tsx） ============ */

describe("契约4 · ScreenerTracker 接线锁", () => {
  it("四个契约函数接进 overview 数据流", () => {
    expect(trackerCode).toContain("annotateOverviewSameFire(");
    expect(trackerCode).toContain("rankOverviewByRegime(");
    expect(trackerCode).toContain("bindAttributionToStrategies(");
    expect(trackerCode).toContain("bindChainStates(");
  });

  it("#23 同火硬门拆除：picks 组内同火置顶对所有器生效", () => {
    expect(trackerCode).not.toContain("selected.id === 23");
  });
});

/* ============ 契约 5：渲染行为（带新字段的 overview 行） ============ */

describe("契约5 · overview 渲染：同火徽标与策略兑现率", () => {
  let renderer: ReactTestRenderer | null = null;

  async function mount() {
    await act(async () => {
      renderer = create(React.createElement(ScreenerTracker, {}));
    });
  }

  /** 总览默认折叠（块4）：展开后再断言行级渲染（沿 interopContract 回归先例） */
  async function mountExpanded() {
    await mount();
    const header = renderer!.root.findAllByType("button")
      .find((node) => text(node).includes("今日候选总览"));
    if (header) await act(async () => { header.props.onClick(); });
  }

  beforeEach(() => {
    vi.resetAllMocks();
    vi.mocked(getRegimeRoute).mockResolvedValue({ status: "unavailable", recommend: [], rest: [], neutral: [], collecting: [] });
    vi.stubGlobal("window", {
      setInterval, clearInterval, setTimeout, clearTimeout,
      document: { visibilityState: "hidden", addEventListener: vi.fn(), removeEventListener: vi.fn() },
    });
    vi.mocked(api.listScreeners).mockResolvedValue([]);
    vi.mocked(api.listScreenerPicks).mockResolvedValue([]);
    vi.mocked(api.getScreenerStats).mockResolvedValue({
      screener_id: 1, name: "", hold_days: 2, target_pct: 10, benchmark: "000300.SH",
      benchmark_name: "沪深300", window: "all", total_picks: 0, settled_picks: 0,
      curve: [], curve_excess: [], avg_end_excess: null, avg_max_return: null,
      avg_end_return: null, avg_next_day_return: null, win_end: null, win_max: null,
      win_next: null, hit_end: null, hit_max: null, hit_next: null, avg_max_excess: null,
      avg_next_excess: null, win_end_excess: null, win_max_excess: null, win_next_excess: null,
      hit_end_excess: null, hit_max_excess: null, hit_next_excess: null,
      median_end_return: null, median_end_excess: null, best_exit_day: null,
    });
    vi.mocked(api.getScreenersAttribution).mockResolvedValue([]);
    vi.mocked(api.getScreenerAttributionDetail).mockResolvedValue({ sector: [], risk: [] });
    vi.mocked(api.getScreenerScanStatus).mockRejectedValue(new Error("unavailable"));
    vi.mocked(api.getTodayOverview).mockResolvedValue({
      date: "2026-10-09",
      count: 2,
      // 两票同行业（银行）：经组件内 annotateOverviewSameFire 富化后均得
      // signals.same_fire=true——测的是完整接线链（后端不预置 signals）
      items: [
        {
          symbol: "000001", name: "同火股甲", sector: "银行", latest_cum: 2.5, best_sort: 1,
          strategies: [{ screener_id: 2, screener_name: "器二", note: "", risk: "" }],
        },
        {
          symbol: "000002", name: "同火股乙", sector: "银行", latest_cum: null, best_sort: 2,
          strategies: [{ screener_id: 2, screener_name: "器二", note: "", risk: "", win_end_excess: 61.5 }],
        },
      ] as unknown as Awaited<ReturnType<typeof api.getTodayOverview>>["items"],
    });
    vi.mocked(api.getShapePatterns).mockResolvedValue({
      patterns: [], t_options: [1, 3, 5], t_default: 3, t_min: 1, t_max: 10,
      min_samples: 20, source: "stock_daily_archive", source_note: "", universe_note: "",
    });
    vi.mocked(api.getScreenerRegimeFit).mockResolvedValue({ date: null, regime_tag: null, bench_pct: null, items: [], count: 0 });
  });

  afterEach(async () => {
    if (renderer) await act(async () => renderer!.unmount());
    renderer = null;
    vi.unstubAllGlobals();
  });

  it("带 signals.same_fire 的候选行渲染「同火」徽标（跨器可见）", async () => {
    await mountExpanded();
    expect(text(renderer!.root)).toContain("同火");
  });

  it("带 win_end_excess 的策略行有兑现率 title（悬停可见，与器来源一致）", async () => {
    await mountExpanded();
    const titled = renderer!.root.findAll((node: ReactTestInstance) =>
      typeof node.props?.title === "string" && node.props.title.includes("兑现率"));
    expect(titled.length).toBeGreaterThan(0);
    expect(titled.some((node: ReactTestInstance) => String(node.props.title).includes("61.5"))).toBe(true);
  });
});
