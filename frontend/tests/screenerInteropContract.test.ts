/**
 * 回归测试：选股跟踪 · 跨选股器能力互通（针对 d8d283b 真实实现）
 *
 * 实现结构（与源码对齐）：
 * - 后端 screener_intelligence.py：器证据卡（准入分级×现行代T+1超额×信号日四档切片）、
 *   候选证据分层（强/正/弱，红线降层）、cross_hits（亦中）、/regime-fit 适配榜
 * - 前端 screenerTrackerModel.ts：sortOverviewSmart（分层→器分级→多器命中→代码序）
 * - 前端 ScreenerTracker.tsx：总览分层徽标/红线⚠/策略证据 title/证据排序开关/
 *   亦中 chip/盘面适配榜/条件状态（thesis 全器通用）
 *
 * 与 screenerTracker.test.ts（Pi 的接线锁组）互补：本文件为行为级回归（真实挂载断言
 * 渲染文本与交互），覆盖四条契约概念：跨器信号可见（亦中/条件状态）、归因与战绩
 * 字段绑定、盘面感知排序、样本闸 n<30 明示。
 */
import React from "react";
import { act, create, type ReactTestInstance, type ReactTestRenderer } from "react-test-renderer";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { EVIDENCE_TIER_META, sortOverviewSmart } from "@/components/screenerTrackerModel";
import ScreenerTracker from "@/components/ScreenerTracker";
import * as api from "@/lib/api";
import { getRegimeRoute } from "@/lib/api";
import type { Screener, ScreenerPick, ScreenerStats } from "@/types";

vi.mock("next/dynamic", () => ({ default: () => () => null }));
vi.mock("@/lib/echartsCore", () => ({ default: {} }));
vi.mock("@/components/useReviewStockNavigation", () => ({
  useNavigateToReviewStock: () => () => undefined,
}));
vi.mock("@/lib/api", () => ({
  listScreeners: vi.fn(), listScreenerPicks: vi.fn(), getScreenerStats: vi.fn(),
  refreshScreenerStats: vi.fn(), addScreenerPicks: vi.fn(), deleteScreenerPick: vi.fn(),
  addReviewPoolItem: vi.fn(), getScreenersAttribution: vi.fn(),
  getScreenerAttributionDetail: vi.fn(), getScreenerScanStatus: vi.fn(),
  getTodayOverview: vi.fn(), getShapePatterns: vi.fn(), getShapeScan: vi.fn(),
  getScreenerRegimeFit: vi.fn(),
  // 盘面路由条（10-17）：静默降级=不渲染，不影响本套断言
  getRegimeRoute: vi.fn().mockResolvedValue({ status: "unavailable", recommend: [], rest: [], neutral: [], collecting: [] }),
  // 单源实证法庭（12-09）：静默降级=空态，不影响本套断言
  getScreenerCourt: vi.fn().mockRejectedValue(new Error("stub")),
  getScreenerCourtDetail: vi.fn().mockRejectedValue(new Error("stub")),
  createScreenerCourtSnapshot: vi.fn().mockRejectedValue(new Error("stub")),
  listScreenerCourtSnapshots: vi.fn().mockResolvedValue({ items: [] }),
}));

/* ============ 模型层 fixtures ============ */

interface ModelStrategy { tier?: string }
interface ModelItem {
  symbol: string;
  evidence_tier?: string;
  strategies: ModelStrategy[];
}

/* ============ 渲染层 fixtures（对齐后端 annotate_overview_items 输出） ============ */

function evidence(
  strength: "strong" | "positive" | "weak",
  chip: string,
  nAll: number,
  winAll: number | null,
): NonNullable<import("@/lib/api").TodayOverviewStrategy["evidence"]> {
  return {
    strength,
    strength_label: { strong: "强证据", positive: "正证据", weak: "弱证据" }[strength],
    chip,
    regime_tag: "普涨",
    n_regime: 0, win_regime: null, med_regime: null,
    n_all: nAll, win_all: winAll, med_all: null,
  };
}

interface OvStrategy {
  screener_id: number;
  screener_name: string;
  note: string;
  risk: string;
  tier?: string;
  tier_label?: string;
  redline?: boolean;
  evidence?: ReturnType<typeof evidence> | null;
  thesis?: { status: string; detail?: string } | null;
}
interface OvItem {
  symbol: string; name: string; sector: string;
  latest_cum: number | null; best_sort: number;
  strategies: OvStrategy[];
  evidence_tier?: string;
  evidence_note?: string;
  redline?: boolean;
}

function ovStrategy(id: number, name: string, over: Partial<OvStrategy> = {}): OvStrategy {
  return { screener_id: id, screener_name: name, note: "", risk: "", ...over };
}

function strongItem(): OvItem {
  return {
    symbol: "000002", name: "强票", sector: "电池", latest_cum: null, best_sort: 2,
    evidence_tier: "strong", evidence_note: "强证据 · 现役·全样本 n=35 胜60% 中位+1.2",
    strategies: [ovStrategy(2, "Alpha", {
      tier: "A", tier_label: "现役",
      evidence: evidence("strong", "现役·全样本 n=35 胜60% 中位+1.2", 35, 60),
    })],
  };
}
function weakItem(): OvItem {
  return {
    symbol: "000001", name: "弱票", sector: "白酒", latest_cum: null, best_sort: 1,
    evidence_tier: "weak", evidence_note: "弱证据 · 观察·全样本 n=5 胜40% 中位-0.5（样本不足）",
    strategies: [ovStrategy(1, "Beta", {
      tier: "B", tier_label: "观察",
      evidence: evidence("weak", "观察·全样本 n=5 胜40% 中位-0.5（样本不足）", 5, 40),
    })],
  };
}
function redlineItem(): OvItem {
  return {
    symbol: "000003", name: "红线票", sector: "电池", latest_cum: null, best_sort: 3,
    evidence_tier: "weak",
    evidence_note: "弱证据 · 现役·全样本 n=35 胜60% 中位+1.2 · 红线风险降层",
    redline: true,
    strategies: [ovStrategy(2, "Alpha", {
      tier: "A", tier_label: "现役", note: "红线距离≤15%",
      evidence: evidence("strong", "现役·全样本 n=35 胜60% 中位+1.2", 35, 60),
      redline: true,
    })],
  };
}
function thesisItem(): OvItem {
  return {
    symbol: "000004", name: "条件票", sector: "白酒", latest_cum: null, best_sort: 4,
    evidence_tier: "positive", evidence_note: "正证据 · 观察·全样本 n=40 胜55% 中位+0.8",
    strategies: [ovStrategy(1, "Beta", {
      tier: "B", tier_label: "观察",
      evidence: evidence("positive", "观察·全样本 n=40 胜55% 中位+0.8", 40, 55),
      thesis: { status: "符合预期", detail: "站上5日线且缩量企稳" },
    })],
  };
}

function screener(id: number): Screener {
  return { id, name: id === 1 ? "Beta" : "Alpha", description: "", hold_days: 2,
    target_pct: 10, benchmark: "000300.SH", color: "", sort_order: id,
    archived: false, pick_count: 1, created_at: "", updated_at: "" };
}
function pick(id: number, over: Partial<ScreenerPick> = {}): ScreenerPick {
  return { id, screener_id: 1, pick_date: "2026-10-02", symbol: `00000${id + 8}`,
    name: `Stock${id}`, entry_close: 10, entry_trade_date: "2026-10-02", note: "",
    sector: "test", risk_level: "", day_returns: [], day_excess: [], settled: false,
    max_return_pct: null, end_return_pct: null, next_day_return_pct: null,
    max_excess_pct: null, end_excess_pct: null, next_day_excess_pct: null,
    available_days: 0, evaluated_at: "", created_at: "", ...over } as ScreenerPick;
}
function stats(id: number): ScreenerStats {
  return { screener_id: id, name: screener(id).name, hold_days: 2,
    target_pct: 10, benchmark: "000300.SH", benchmark_name: "CSI300", window: "all",
    total_picks: 1, settled_picks: 0, curve: [], curve_excess: [], avg_end_excess: id,
    avg_max_return: null, avg_end_return: null, avg_next_day_return: null,
    win_end: null, win_max: null, hit_end: null, hit_max: null, hit_next_day_return: null,
    avg_max_excess: null, avg_next_day_excess: null,
    win_end_excess: null, win_max_excess: null, win_next_day_excess: null,
    hit_end_excess: null, hit_max_excess: null, hit_next_day_excess: null,
    median_end_return: null, median_end_excess: null, best_exit_day: null } as unknown as ScreenerStats;
}

function text(node: ReactTestInstance | string): string {
  return typeof node === "string" ? node : node.children.map(text).join("");
}

let renderer: ReactTestRenderer;
function button(label: string) {
  return renderer.root.findAllByType("button").find((node) => text(node).includes(label))!;
}
async function mountWith(overviewItems: OvItem[], regimeFit?: object) {
  vi.mocked(api.getTodayOverview).mockResolvedValue({
    date: "2026-10-02", count: overviewItems.length, items: overviewItems as never,
  } as never);
  vi.mocked(api.getScreenerRegimeFit).mockResolvedValue((regimeFit ?? {
    date: "2026-10-02", regime_tag: "普涨", bench_pct: 1.2, count: 2,
    items: [
      { screener_id: 2, name: "Alpha", tier: "A", tier_label: "现役", strength: "strong",
        strength_label: "强证据", chip: "现役·全样本 n=35 胜60% 中位+1.2", sort_order: 2 },
      { screener_id: 1, name: "Beta", tier: "B", tier_label: "观察", strength: "weak",
        strength_label: "弱证据", chip: "观察·全样本 n=5 胜40% 中位-0.5（样本不足）", sort_order: 1 },
    ],
  }) as never);
  await act(async () => { renderer = create(React.createElement(ScreenerTracker, {})); });
}
async function click(node: { props: { onClick?: () => void } } | ReactTestInstance) {
  await act(async () => { node.props.onClick!(); });
}
function screenText() { return text(renderer.root); }
function overviewSymbols(): string[] {
  return renderer.root
    .findAll((n) => n.props?.className === "stk-mono")
    .map((n) => text(n))
    .filter((s) => /^\d{6}$/.test(s));
}

beforeEach(() => {
  vi.resetAllMocks();
  // 盘面路由条（10-17）：reset 清实现后补回静默降级（status≠ok→组件不渲染）
  vi.mocked(getRegimeRoute).mockResolvedValue({
    status: "unavailable", recommend: [], rest: [], neutral: [], collecting: [],
  });
  vi.stubGlobal("window", {
    setInterval, clearInterval, setTimeout, clearTimeout,
    document: { visibilityState: "hidden", addEventListener: vi.fn(), removeEventListener: vi.fn() },
  });
  vi.mocked(api.listScreeners).mockResolvedValue([screener(1), screener(2)]);
  vi.mocked(api.listScreenerPicks).mockImplementation(async () => [pick(1)]);
  vi.mocked(api.getScreenerStats).mockImplementation(async (id) => stats(id));
  vi.mocked(api.getScreenersAttribution).mockResolvedValue([]);
  vi.mocked(api.getScreenerAttributionDetail).mockResolvedValue({ sector: [], risk: [] });
  vi.mocked(api.getScreenerScanStatus).mockRejectedValue(new Error("unavailable"));
  vi.mocked(api.getShapePatterns).mockResolvedValue({
    patterns: [{
      id: "box_breakout", name: "平台突破（测试）", description: "近似口径：日档无量。",
      params: [{ key: "box_days", label: "箱体根数", type: "int", default: 20, min: 5, max: 60 }],
    }],
    t_options: [1, 3, 5], t_default: 3, t_min: 1, t_max: 10, min_samples: 20,
    source: "stock_daily_archive", source_note: "", universe_note: "",
  } as never);
});

afterEach(async () => {
  if (renderer) await act(async () => { renderer.unmount(); });
  vi.unstubAllGlobals();
});

/* ============ 一、盘面感知排序（模型层） ============ */

describe("回归·sortOverviewSmart 盘面感知排序", () => {
  it("主键=证据分层：strong → positive → weak（器分级与命中数不得越层）", () => {
    const items: ModelItem[] = [
      { symbol: "000001", evidence_tier: "weak", strategies: [{ tier: "A" }, { tier: "A" }, { tier: "A" }] },
      { symbol: "000002", evidence_tier: "strong", strategies: [{ tier: "C" }] },
      { symbol: "000003", evidence_tier: "positive", strategies: [{ tier: "B" }] },
    ];
    expect(sortOverviewSmart(items).map((x) => x.symbol)).toEqual(["000002", "000003", "000001"]);
  });

  it("层内次键=最优器分级：A 先于 B；缺失 tier 按 B 兜底不炸", () => {
    const items: ModelItem[] = [
      { symbol: "000002", evidence_tier: "positive", strategies: [{ tier: "B" }] },
      { symbol: "000003", evidence_tier: "positive", strategies: [{ tier: undefined }] },
      { symbol: "000001", evidence_tier: "positive", strategies: [{ tier: "A" }] },
    ];
    // 器1(A) → 器3(缺失=B) 与 器2(B) 同级 → 多器命中数并列 → 代码序：000002 在 000003 前
    expect(sortOverviewSmart(items).map((x) => x.symbol)).toEqual(["000001", "000002", "000003"]);
  });

  it("分级并列时多器命中（线索）多者排前；全并列按代码升序（确定性）", () => {
    const items: ModelItem[] = [
      { symbol: "000003", evidence_tier: "weak", strategies: [{ tier: "B" }] },
      { symbol: "000001", evidence_tier: "weak", strategies: [{ tier: "B" }, { tier: "C" }] },
      { symbol: "000002", evidence_tier: "weak", strategies: [{ tier: "B" }] },
    ];
    expect(sortOverviewSmart(items).map((x) => x.symbol)).toEqual(["000001", "000002", "000003"]);
  });

  it("纯函数：不 mutate 输入（排序结果为新数组）", () => {
    const items: ModelItem[] = [
      { symbol: "000002", evidence_tier: "strong", strategies: [{ tier: "A" }] },
      { symbol: "000001", evidence_tier: "weak", strategies: [{ tier: "B" }] },
    ];
    const snapshot = JSON.stringify(items);
    const out = sortOverviewSmart(items);
    expect(JSON.stringify(items)).toBe(snapshot);
    expect(out).not.toBe(items);
    expect(out.map((x) => x.symbol)).toEqual(["000002", "000001"]);
  });
});

describe("回归·证据层可见文案 EVIDENCE_TIER_META", () => {
  it("三档分层文案：强证据/正证据/弱证据（可见文本契约）", () => {
    expect(EVIDENCE_TIER_META.strong.label).toBe("强证据");
    expect(EVIDENCE_TIER_META.positive.label).toBe("正证据");
    expect(EVIDENCE_TIER_META.weak.label).toBe("弱证据");
  });
});

/* ============ 二、总览证据层渲染（跨器信号可见 + 归因绑定 + 样本闸） ============ */

describe("回归·总览候选行证据层", () => {
  it("分层徽标在候选行可见（强证据/弱证据），展开前即可扫读", async () => {
    await mountWith([strongItem(), weakItem()]);
    await click(button("今日候选总览"));
    const t = screenText();
    expect(t).toContain("强证据");
    expect(t).toContain("弱证据");
  });

  it("红线票：红线⚠ 徽标可见，分层降为弱证据（强策略也被降层）", async () => {
    await mountWith([redlineItem()]);
    await click(button("今日候选总览"));
    const t = screenText();
    expect(t).toContain("红线⚠");
    expect(t).toContain("弱证据");          // 降层后的行级分层
    const titled = renderer.root.findAll((n) => typeof n.props?.title === "string");
    expect(titled.some((n) => (n.props.title as string).includes("红线风险降层"))).toBe(true);
  });

  it("归因与战绩字段绑定：策略 tag 显示「A·器名」，title 绑定证据 chip 战绩数字", async () => {
    await mountWith([strongItem()]);
    await click(button("今日候选总览"));
    expect(screenText()).toContain("A·Alpha");
    const titled = renderer.root.findAll((n) => typeof n.props?.title === "string");
    expect(
      titled.some((n) => (n.props.title as string).includes("强证据") && (n.props.title as string).includes("胜60%")),
      "策略 title 应绑定「强证据·现役·全样本 n=35 胜60%」",
    ).toBe(true);
  });

  it("展开证据行透出完整战绩 chip；样本闸 n<30 以「（样本不足）」明示（不拦截只标注）", async () => {
    // 双策略行才有「证据 ×N」展开钮
    const twoStrat: OvItem = {
      ...weakItem(),
      strategies: [
        ...weakItem().strategies,
        ovStrategy(3, "器三", {
          tier: "C", tier_label: "退役",
          evidence: evidence("weak", "退役·全样本 n=8 胜38% 中位-1.0（样本不足）", 8, 38),
        }),
      ],
    };
    await mountWith([twoStrat]);
    await click(button("今日候选总览"));
    await click(button("证据 ×2"));
    const t = screenText();
    expect(t).toContain("弱证据 · 观察·全样本 n=5 胜40% 中位-0.5（样本不足）");
    expect(t).toContain("弱证据 · 退役·全样本 n=8 胜38% 中位-1.0（样本不足）");
    expect(t).toContain("n<30 明示样本不足");     // 区块脚注口径说明
  });

  it("分级标注对每个策略可见：B 级器带「B·」前缀（非只 A 级标注）", async () => {
    await mountWith([weakItem()]);
    await click(button("今日候选总览"));
    expect(screenText()).toContain("B·Beta");
  });

  it("条件状态（thesis 全器通用）在候选行可见，title 透出入选条件跟踪详情", async () => {
    await mountWith([thesisItem()]);
    await click(button("今日候选总览"));
    expect(screenText()).toContain("符合预期");
    const titled = renderer.root.findAll((n) => typeof n.props?.title === "string");
    expect(titled.some((n) => (n.props.title as string).includes("入选条件跟踪"))).toBe(true);
  });

  it("证据排序开关：默认开（强票提前），点击回后端注册序", async () => {
    // 后端注册序：000001(弱) 在 000002(强) 前；智能排序应反转
    await mountWith([weakItem(), strongItem()]);
    await click(button("今日候选总览"));
    expect(overviewSymbols()).toEqual(["000002", "000001"]);       // 智能排序生效
    await click(button("证据排序 开"));                              // 切换为关
    expect(screenText()).toContain("证据排序 关");
    expect(overviewSymbols()).toEqual(["000001", "000002"]);       // 回注册序
  });
});

/* ============ 三、亦中：单器票行的跨器命中可见层 ============ */

describe("回归·单器票行跨器命中（亦中）", () => {
  it("cross_hits 渲染「亦中 #他器」chip；影子命中弱化标注在 title", async () => {
    vi.mocked(api.listScreenerPicks).mockResolvedValue([
      pick(1, {
        cross_hits: [
          { screener_id: 2, name: "Alpha", tier: "A", shadow: false },
          { screener_id: 3, name: "影子器", tier: "B", shadow: true },
        ],
        cross_hit_count: 2,
      }),
    ]);
    await mountWith([]);
    const t = screenText();
    expect(t).toContain("亦中 #2 #3");
    const titled = renderer.root.findAll((n) => typeof n.props?.title === "string");
    expect(titled.some((n) => (n.props.title as string).includes("影子器（影子）"))).toBe(true);
  });
});

/* ============ 四、盘面适配榜（/regime-fit） ============ */

describe("回归·盘面适配榜", () => {
  const openAuxRegimeFit = async () => {
    await click(button("辅助观测与实验室"));
    await click(button("今日盘面 · 器适配"));
  };

  it("渲染今日盘面档位徽标与各器证据卡（强→正→弱排序展示）", async () => {
    await mountWith([]);
    await openAuxRegimeFit();
    const t = screenText();
    expect(t).toContain("今日盘面 · 器适配");
    expect(t).toContain("普涨档");
    expect(t).toContain("沪深300");
    expect(t.indexOf("强证据")).toBeLessThan(t.indexOf("弱证据"));
  });

  it("点击器行切换当前选股器（「当前」标记随行移动）", async () => {
    await mountWith([]);
    await openAuxRegimeFit();
    const target = renderer.root
      .findAllByType("button")
      .find((n) => typeof n.props?.title === "string" && n.props.title.startsWith("切换到 #1"))!;
    await click(target);
    const row = target.parent!;
    expect(text(row)).toContain("当前");
  });

  it("行情档未知时显性降级：「行情档未知（基准缺失）」，不伪造档位", async () => {
    await mountWith([], { date: "2026-10-02", regime_tag: null, bench_pct: null, count: 0, items: [] });
    await click(button("辅助观测与实验室"));
    expect(screenText()).toContain("行情档未知（基准缺失）");
  });

  it("档切片样本闸（n<10）：适配榜 chip 以「（档样本不足）」明示，不拦截只标注", async () => {
    await mountWith([], {
      date: "2026-10-02", regime_tag: "普涨", bench_pct: 1.2, count: 1,
      items: [{
        screener_id: 2, name: "Alpha", tier: "A", tier_label: "现役",
        strength: "positive", strength_label: "正证据",
        chip: "现役·普涨档 n=6 胜55% 中位+0.8（档样本不足）", sort_order: 2,
      }],
    });
    await openAuxRegimeFit();
    expect(screenText()).toContain("（档样本不足）");
  });
});
