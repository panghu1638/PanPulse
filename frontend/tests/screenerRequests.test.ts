import React from "react";
import { act, create, type ReactTestInstance, type ReactTestRenderer } from "react-test-renderer";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import ScreenerTracker from "@/components/ScreenerTracker";
import * as api from "@/lib/api";
import { getRegimeRoute } from "@/lib/api";
import type { Screener, ScreenerPick, ScreenerScanStatus, ScreenerStats } from "@/types";

vi.mock("next/dynamic", () => ({ default: () => () => null }));
vi.mock("@/lib/echartsCore", () => ({ default: {} }));
// 内嵌形态猎人面板的复盘直达 hook 依赖 app router（node 测试环境无）：
// 桩成 no-op，面板其余行为不受影响
vi.mock("@/components/useReviewStockNavigation", () => ({
  useNavigateToReviewStock: () => () => undefined,
}));
vi.mock("@/lib/api", () => ({
  listScreeners: vi.fn(), listScreenerPicks: vi.fn(), getScreenerStats: vi.fn(),
  refreshScreenerStats: vi.fn(), addScreenerPicks: vi.fn(), deleteScreenerPick: vi.fn(),
  addReviewPoolItem: vi.fn(), getScreenersAttribution: vi.fn(),
  getScreenerAttributionDetail: vi.fn(), getScreenerScanStatus: vi.fn(),
  getTodayOverview: vi.fn(), getShapePatterns: vi.fn(), getShapeScan: vi.fn(), getScreenerRegimeFit: vi.fn(),
  getRegimeRoute: vi.fn().mockResolvedValue({ status: "unavailable", recommend: [], rest: [], neutral: [], collecting: [] }),
  getScreenerCourt: vi.fn().mockRejectedValue(new Error("stub")),
  getScreenerCourtDetail: vi.fn().mockRejectedValue(new Error("stub")),
  createScreenerCourtSnapshot: vi.fn().mockRejectedValue(new Error("stub")),
  listScreenerCourtSnapshots: vi.fn().mockResolvedValue({ items: [] }),
}));

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (error: Error) => void;
  const promise = new Promise<T>((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}

function screener(id: number): Screener {
  return { id, name: id === 1 ? "Alpha" : "Beta", description: "", hold_days: 2,
    target_pct: 10, benchmark: "000300.SH", color: "", sort_order: id,
    archived: false, pick_count: 1, created_at: "", updated_at: "" };
}

function pick(id: number): ScreenerPick {
  return { id, screener_id: id, pick_date: "2026-09-08", symbol: `00000${id}`,
    name: `Stock${id}`, entry_close: 10, entry_trade_date: "2026-09-08", note: "",
    sector: "test", risk_level: "", day_returns: [], day_excess: [], settled: false,
    max_return_pct: null, end_return_pct: null, next_day_return_pct: null,
    max_excess_pct: null, end_excess_pct: null, next_day_excess_pct: null,
    available_days: 0, evaluated_at: "", created_at: "" };
}

function stats(id: number, value = id): ScreenerStats {
  return { screener_id: id, name: screener(id).name, hold_days: 2,
    target_pct: 10, benchmark: "000300.SH", benchmark_name: "CSI300", window: "all",
    total_picks: 1, settled_picks: 0, curve: [], curve_excess: [], avg_end_excess: value,
    avg_max_return: null, avg_end_return: null, avg_next_day_return: null,
    win_end: null, win_max: null, win_next: null, hit_end: null, hit_max: null, hit_next: null,
    avg_max_excess: null, avg_next_excess: null,
    win_end_excess: null, win_max_excess: null, win_next_excess: null,
    hit_end_excess: null, hit_max_excess: null, hit_next_excess: null,
    median_end_return: null, median_end_excess: null, best_exit_day: null };
}

function text(node: ReactTestInstance | string): string {
  return typeof node === "string" ? node : node.children.map(text).join("");
}

let renderer: ReactTestRenderer;
function button(label: string) {
  return renderer.root.findAllByType("button").find((node) => text(node).includes(label))!;
}
function screen() { return text(renderer.root); }
async function mount() {
  await act(async () => { renderer = create(React.createElement(ScreenerTracker, {})); });
}
async function click(label: string) {
  await act(async () => { button(label).props.onClick(); });
}

beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(getRegimeRoute).mockResolvedValue({ status: "unavailable", recommend: [], rest: [], neutral: [], collecting: [] });
  vi.stubGlobal("window", {
    setInterval, clearInterval, setTimeout, clearTimeout,
    document: { visibilityState: "hidden", addEventListener: vi.fn(), removeEventListener: vi.fn() },
  });
  vi.mocked(api.listScreeners).mockResolvedValue([screener(1), screener(2)]);
  vi.mocked(api.listScreenerPicks).mockImplementation(async (id) => [pick(id)]);
  vi.mocked(api.getScreenerStats).mockImplementation(async (id) => stats(id));
  vi.mocked(api.getScreenersAttribution).mockResolvedValue([]);
  vi.mocked(api.getScreenerAttributionDetail).mockResolvedValue({ sector: [], risk: [] });
  vi.mocked(api.getScreenerScanStatus).mockRejectedValue(new Error("unavailable"));
  vi.mocked(api.getTodayOverview).mockResolvedValue({ date: null, count: 0, items: [] });
  // 内嵌形态猎人面板：挂载只拉目录（最小目录即可；扫描永不自动发起）
  vi.mocked(api.getShapePatterns).mockResolvedValue({
    patterns: [{
      id: "box_breakout", name: "平台突破（测试）", description: "近似口径：日档无量。",
      params: [{ key: "box_days", label: "箱体根数", type: "int", default: 20, min: 5, max: 60 }],
    }],
    t_options: [1, 3, 5], t_default: 3, t_min: 1, t_max: 10, min_samples: 20,
    source: "stock_daily_archive", source_note: "", universe_note: "",
  });
  vi.mocked(api.getScreenerRegimeFit).mockResolvedValue({ date: null, regime_tag: null, bench_pct: null, items: [], count: 0 });
});

afterEach(async () => {
  if (renderer) await act(async () => renderer.unmount());
  vi.unstubAllGlobals();
});

describe("screener request ownership", () => {
  it("applies a refresh for the current screener", async () => {
    vi.mocked(api.refreshScreenerStats).mockResolvedValue(stats(1, 77.7));
    await mount();
    await click("刷新统计");
    expect(screen()).toContain("77.7");
    expect(screen()).toContain("已用最新行情重算");
    expect(button("刷新统计").props.disabled).toBeFalsy();
  });

  it.each([false, true])("ignores a delayed delete after switching screeners (failure=%s)", async (fails) => {
    const pending = deferred<void>();
    vi.mocked(api.deleteScreenerPick).mockReturnValue(pending.promise);
    await mount();
    const remove = renderer.root.findAllByType("button").find((node) => node.props["aria-label"] === "删除Stock1")!;
    await act(async () => { remove.props.onClick(); });
    await click("Beta");
    await act(async () => {
      if (fails) pending.reject(new Error("old delete failed"));
      else pending.resolve();
    });
    expect(screen()).toContain("Stock2");
    expect(screen()).not.toContain("Stock1");
    expect(screen()).not.toContain("old delete failed");
    expect(api.listScreenerPicks).toHaveBeenCalledTimes(2);
  });

  it("does not let an older stats read overwrite a completed refresh", async () => {
    const pending = deferred<ScreenerStats>();
    vi.mocked(api.getScreenerStats).mockReturnValueOnce(pending.promise);
    vi.mocked(api.refreshScreenerStats).mockResolvedValue(stats(1, 77.7));
    await mount();
    await click("刷新统计");
    await act(async () => pending.resolve(stats(1, 11.1)));
    expect(screen()).toContain("77.7");
    expect(screen()).not.toContain("11.1");
  });

  it("keeps a pending pick response when only the statistics window changes", async () => {
    const pending = deferred<ScreenerPick[]>();
    vi.mocked(api.listScreenerPicks).mockReturnValueOnce(pending.promise);
    await mount();
    await click("近 30 日");
    await act(async () => pending.resolve([pick(1)]));
    expect(screen()).toContain("Stock1");
  });

  it("discards a refresh response after switching to another screener", async () => {
    const pending = deferred<ScreenerStats>();
    vi.mocked(api.refreshScreenerStats).mockReturnValue(pending.promise);
    await mount();
    await click("刷新统计");
    await click("Beta");
    await act(async () => pending.resolve(stats(1, 77.7)));
    expect(screen()).toContain("Stock2");
    expect(screen()).not.toContain("Stock1");
    expect(screen()).not.toContain("77.7");
  });

  it("discards a refresh response after changing the statistics window", async () => {
    const pending = deferred<ScreenerStats>();
    vi.mocked(api.refreshScreenerStats).mockReturnValue(pending.promise);
    await mount();
    await click("刷新统计");
    await click("近 30 日");
    await act(async () => pending.resolve(stats(1, 77.7)));
    expect(screen()).not.toContain("77.7");
    expect(screen()).toContain("Stock1");
  });

  it("does not repopulate the old screener after a delayed add", async () => {
    const pending = deferred<ScreenerPick[]>();
    vi.mocked(api.addScreenerPicks).mockReturnValue(pending.promise);
    await mount();
    const input = renderer.root.findAllByType("input").find((node) => String(node.props.placeholder).includes("六位"))!;
    await act(async () => input.props.onChange({ target: { value: "000001" } }));
    const add = renderer.root.findAllByType("button").find((node) => text(node).includes("录入") && !node.props.disabled)!;
    await act(async () => { add.props.onClick(); });
    await click("Beta");
    await act(async () => pending.resolve([pick(1)]));
    expect(screen()).toContain("Stock2");
    expect(screen()).not.toContain("Stock1");
  });
});


function scanStatus(lastRuns: Record<string, string>, scannedToday: boolean): ScreenerScanStatus {
  return {
    today: "2026-09-23",
    signal_chain: {
      updated_at: "2026-09-23T15:00:00+08:00",
      today: "2026-09-23",
      state: "scanning",
      probe_date: "",
      reason: "test",
      last_runs: Object.fromEntries(Object.entries(lastRuns).filter(([key]) => key !== "offense")),
    },
    decision_chain: {
      updated_at: "2026-09-23T15:00:00+08:00",
      today: "2026-09-23",
      state: "done",
      probe_date: "2026-09-23",
      reason: "test",
      last_runs: Object.fromEntries(Object.entries(lastRuns).filter(([key]) => key === "offense")),
    },
    screeners: [
      { id: 1, name: "Alpha", archived: false, latest_pick_date: "2026-09-22", scanned_today: scannedToday },
      { id: 2, name: "Beta", archived: false, latest_pick_date: "2026-09-22", scanned_today: scannedToday },
    ],
  };
}

describe("screener loading and scheduler refresh ownership", () => {
  it("picks/stats pending render loading states instead of fake empty states", async () => {
    const pendingPicks = deferred<ScreenerPick[]>();
    const pendingStats = deferred<ScreenerStats>();
    vi.mocked(api.listScreenerPicks).mockReturnValueOnce(pendingPicks.promise);
    vi.mocked(api.getScreenerStats).mockReturnValueOnce(pendingStats.promise);
    await mount();

    expect(screen()).toContain("正在读取入选记录...");
    expect(screen()).toContain("正在读取统计...");
    expect(button("导出 TXT").props.disabled).toBeTruthy();

    await act(async () => { pendingPicks.resolve([pick(1)]); });
    expect(screen()).toContain("Stock1");
    expect(screen()).toContain("正在读取统计...");

    await act(async () => { pendingStats.resolve(stats(1)); });
    expect(screen()).not.toContain("正在读取统计...");
  });

  it("follows the parent review date until the user edits the entry date", async () => {
    await mount();
    const dateInput = () => renderer.root.findAllByType("input").find((node) => node.props.type === "date")!;
    await act(async () => {
      renderer.update(React.createElement(ScreenerTracker, { reviewDate: "2026-09-22" }));
    });
    expect(dateInput().props.value).toBe("2026-09-22");

    await act(async () => { dateInput().props.onChange({ target: { value: "2026-09-18" } }); });
    await act(async () => {
      renderer.update(React.createElement(ScreenerTracker, { reviewDate: "2026-09-23" }));
    });
    expect(dateInput().props.value).toBe("2026-09-18");
  });

  it("discards a delayed add-to-pool response after switching screeners", async () => {
    const pending = deferred<unknown>();
    vi.mocked(api.addReviewPoolItem).mockReturnValueOnce(pending.promise as never);
    await mount();
    const poolButton = renderer.root.findAllByType("button")
      .find((node) => node.props["aria-label"] === "Stock1加入复盘池")!;
    await act(async () => { poolButton.props.onClick(); });
    await click("Beta");
    await act(async () => { pending.resolve({}); });
    expect(screen()).not.toContain("已把 Stock1");
  });

  it("scheduler last_runs changes refresh picks, stats, overview, and attribution once", async () => {
    vi.useFakeTimers();
    vi.stubGlobal("window", {
      setInterval, clearInterval, setTimeout, clearTimeout,
      document: { visibilityState: "hidden", addEventListener: vi.fn(), removeEventListener: vi.fn() },
    });
    const same = scanStatus({ sector: "2026-09-23", offense: "2026-09-23" }, true);
    const changed = scanStatus({ sector: "2026-09-23", offense: "2026-09-23", oversold_launch: "2026-09-23" }, true);
    vi.mocked(api.getScreenerScanStatus).mockResolvedValueOnce(same);

    try {
      await mount();
      const reads = [
        api.listScreenerPicks, api.getScreenerStats, api.getTodayOverview,
        api.getScreenersAttribution, api.getScreenerAttributionDetail,
      ];
      for (const read of reads) vi.mocked(read).mockClear();

      vi.mocked(api.getScreenerScanStatus).mockResolvedValueOnce(same);
      await act(async () => { vi.advanceTimersByTime(60_000); });
      for (const read of reads) expect(read).toHaveBeenCalledTimes(0);

      vi.mocked(api.getScreenerScanStatus).mockResolvedValueOnce(changed);
      await act(async () => { vi.advanceTimersByTime(60_000); });
      for (const read of reads) expect(read).toHaveBeenCalledTimes(1);
    } finally {
      await act(async () => { renderer.unmount(); });
      vi.useRealTimers();
    }
  });
});
