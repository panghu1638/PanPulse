import { describe, expect, it } from "vitest";

import {
  alertTabTitle,
  currentBrokenBaseline,
  detectRhythmAlerts,
} from "../components/intraday/rhythmAlerts";
import type { MarketLimitSnapshotBucket, MarketLimitStock } from "../types";

function bucket(bucket: string, over: Partial<MarketLimitSnapshotBucket> = {}): MarketLimitSnapshotBucket {
  return {
    bucket, up: 50, down: 2, broken: 5, broken_rate: 0.1,
    highest_board: 4, new_up_symbols: [], new_broken_symbols: [], ...over,
  };
}

function stock(symbol: string, streak = 1): MarketLimitStock {
  const digits = symbol.replace(/\D/g, "");
  return {
    symbol, name: `N${digits.slice(-2)}`, streak,
    board_display: "", industry: "",
  } as unknown as MarketLimitStock;
}

describe("detectRhythmAlerts（盘中突变判定纯函数）", () => {
  it("最近桶新增炸板身份 ≥2 → break-surge", () => {
    const events = detectRhythmAlerts(
      [bucket("2026-09-24 10:00"), bucket("2026-09-24 10:05", {
        new_broken_symbols: ["600001.SZ", "600002.SH", "600003.SZ"],
      })],
      [], [], null,
      "2026-09-24 10:00", // 基线桶已建（非首轮）：净新增 3 家 → 告警
    );
    expect(events).toHaveLength(1);
    expect(events[0].kind).toBe("break-surge");
    expect(events[0].title).toContain("新炸3家");
  });

  it("首轮（lastSeenBreakSurgeBucket=null）静默建基线：不补响存量炸板潮（2026-10-08 审查 P2-3）", () => {
    // 重开页面/历史切回今天：打开前的存量炸板潮不得当实时突变报出
    const events = detectRhythmAlerts(
      [bucket("2026-09-24 10:00"), bucket("2026-09-24 10:05", {
        new_broken_symbols: ["600001.SZ", "600002.SH", "600003.SZ"],
      })],
      [], [], null,
    );
    expect(events).toHaveLength(0);
  });

  it("新增炸板 <2 不告警（净身份而非计数抖动）", () => {
    const events = detectRhythmAlerts(
      [bucket("2026-09-24 10:00", { new_broken_symbols: ["600001.SZ"] }),
       bucket("2026-09-24 10:05", { new_broken_symbols: ["600001.SZ"] })],
      [], [], null,
    );
    expect(events).toHaveLength(0);
  });

  it("前桶缺 new_broken_symbols（null）不误报", () => {
    const events = detectRhythmAlerts(
      [bucket("2026-09-24 10:00", { new_broken_symbols: null as unknown as string[] }),
       bucket("2026-09-24 10:05", { new_broken_symbols: ["600001.SZ", "600002.SH"] })],
      [], [], null,
    );
    // prev.new_broken_symbols 为 null：?. 链守卫，不进 break-surge 分支
    expect(events.filter((e) => e.kind === "break-surge")).toHaveLength(0);
  });

  it("高标（streak≥3）新进炸板池 → high-board-broken，名字进标题", () => {
    const baseline = currentBrokenBaseline([stock("600001.SZ", 5)]);
    const events = detectRhythmAlerts(
      [bucket("2026-09-24 13:35")],
      [],
      [stock("600001.SZ", 5), stock("600099.SH", 3)],
      baseline,
    );
    expect(events).toHaveLength(1);
    expect(events[0].kind).toBe("high-board-broken");
    expect(events[0].title).toContain("N99"); // 新进的高标名
  });

  it("已在基线里的高标（持续炸板）不重复告警", () => {
    // 基线经 currentBrokenBaseline 归一（六位码）——与生产链路同构
    const baseline = currentBrokenBaseline([stock("600001.SZ", 5)]);
    const events = detectRhythmAlerts(
      [bucket("2026-09-24 13:35")],
      [],
      [stock("600001.SZ", 5)],
      baseline,
    );
    expect(events).toHaveLength(0);
  });

  it("首轮（lastSeen=null）静默建基线：不告警", () => {
    const events = detectRhythmAlerts(
      [bucket("2026-09-24 13:35")],
      [],
      [stock("600001.SZ", 5)],
      null,
    );
    // break-surge 无前桶也不报 → 空事件（重开不补响语义）
    expect(events).toHaveLength(0);
  });

  it("低标（streak<3）新炸不触发 high-board-broken", () => {
    const events = detectRhythmAlerts(
      [bucket("2026-09-24 13:35")],
      [],
      [stock("600001.SZ", 2)],
      new Set<string>(),
    );
    expect(events).toHaveLength(0);
  });

  it("空桶序列返回空（开盘初/历史缺口不误报）", () => {
    expect(detectRhythmAlerts([], [], [], null)).toHaveLength(0);
    expect(detectRhythmAlerts(null, [], [], null)).toHaveLength(0);
  });
});

describe("currentBrokenBaseline / alertTabTitle", () => {
  it("基线集合=当前炸板池六位码", () => {
    const base = currentBrokenBaseline([stock("600001.SZ"), stock("000002.SZ")]);
    expect(base.has("600001")).toBe(true);
    expect(base.has("000002")).toBe(true);
    expect(base.size).toBe(2);
  });

  it("Tab 标题格式：炸板潮带数量、高标炸板带名字", () => {
    expect(alertTabTitle({
      kind: "break-surge", title: "5分钟内新炸3家", symbols: [],
    })).toBe("[⚠炸板潮·新炸3家] 盘中节奏");
    expect(alertTabTitle({
      kind: "high-board-broken", title: "高标炸板：N99", symbols: ["600099"],
    })).toBe("[⚠高标炸板] 盘中节奏");
  });
});
