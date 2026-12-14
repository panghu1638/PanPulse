import { createElement } from "react";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import TestRenderer, { act } from "react-test-renderer";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { DailyPlanSyncView } from "@/types";

vi.mock("@/lib/api", () => ({
  getDailyPlanSync: vi.fn(),
}));

import { getDailyPlanSync } from "@/lib/api";
import OvernightPlanSyncBar from "@/components/intraday/OvernightPlanSyncBar";

function flatText(node: unknown): string {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(flatText).join("");
  if (typeof node === "object" && "children" in node) {
    return flatText((node as { children?: unknown }).children);
  }
  return "";
}

function makePlanView(overrides: Partial<DailyPlanSyncView> = {}): DailyPlanSyncView {
  return {
    status: "ok",
    trade_date: "2026-12-14",
    plan_date: "2026-12-11",
    target_trade_date: "2026-12-14",
    source_label: "周日深度复盘版·含周末增量",
    route: {
      code: "plan_b1",
      label: "Plan B1 · 一字堵死换身位",
      summary: "Plan A 核心一字买不到（主线未死），切换手前排 + 工作台试错主线",
      reasons: ["Plan A 一字买不到 4 只"],
      next_actions: [
        "出口① 计划内未一字换手前排：峨眉山Ａ、国光电器",
        "出口② 工作台试错/兑现主线：电力、汽车零部件",
      ],
      plan_c_triggered: false,
      empirical_note: "shadow 观察轨（未满50交易日不改服务端400硬闸）",
    },
    plan_a: {
      directions: ["大消费前排晋级战"],
      stocks: [
        {
          priority: 1,
          code: "000721",
          name: "西安饮食",
          prev_streak: "5板",
          price: 10.05,
          open_pct: 9.96,
          now_pct: 9.96,
          amount_yi: 3.01,
          state: "one_word_blocked",
          state_label: "一字买不到",
          state_note: "竞价一字顶死",
        },
        {
          priority: 3,
          code: "000530",
          name: "冰山冷热",
          prev_streak: "2板",
          price: 12.78,
          open_pct: -0.62,
          now_pct: -0.85,
          amount_yi: 24.85,
          state: "invalidated",
          state_label: "计划证伪",
          state_note: "开盘-0.62%低于红线+0.0%",
        },
        {
          priority: 4,
          code: "000888",
          name: "峨眉山Ａ",
          prev_streak: "3板",
          price: 15.86,
          open_pct: 2.5,
          now_pct: 9.99,
          amount_yi: 16.3,
          state: "triggered",
          state_label: "换手封板",
        },
      ],
      counts: { total: 3, one_word_blocked: 1, triggered: 1, invalidated: 1, watching: 0, quote_missing: 0 },
    },
    plan_b: {
      b1_plan_candidates: [],
      gpgzt_battle_targets: [{ sector: "电力", decision_label: "主动回流" }, { sector: "汽车零部件", decision_label: "轮动强势" }],
      linkage_fulfilled: [{ sector: "电力", live_pct: 2.25, verdict: "fulfilled" }],
      screener_ma5_picks: [
        { code: "000070", name: "特发信息", price: 11.98, open_pct: -0.4, now_pct: -5.15, ma5_defense: 12.1, ma5_broken: true, defense_label: "⚠️破MA5(12.10)" },
        { code: "300251", name: "光线传媒", price: 11.15, open_pct: -0.7, now_pct: -2.02, ma5_defense: 10.86, ma5_broken: false, defense_label: "守住MA5(10.86)" },
      ],
      screener_relay_picks: [],
    },
    plan_c: { triggered: false, triggers: [], action: "强制防守收缩" },
    avoid_list: [
      { code: "002642", name: "荣联科技", reason: "转弱边缘", open_pct: 6.19, now_pct: -9.28 },
      { code: "301252", name: "同星科技", reason: "图形破坏组", open_pct: 14.27, now_pct: 2.88 },
    ],
    avoid_codes: ["002642", "301252"],
    watch_sync_codes: ["000721", "000888", "300251"],
    ...overrides,
  };
}

describe("OvernightPlanSyncBar（昨夜规划对照与 Plan A/B/C 应对条）", () => {
  afterEach(() => {
    vi.clearAllMocks();
  });

  it("默认折叠一行摘要：展示规划日、路由胶囊、计数、#31破MA5 与硬回避，不撑开明细", async () => {
    vi.mocked(getDailyPlanSync).mockResolvedValue(makePlanView());
    let renderer!: TestRenderer.ReactTestRenderer;
    await act(async () => {
      renderer = TestRenderer.create(createElement(OvernightPlanSyncBar, { refreshTick: 0 }));
      await Promise.resolve();
    });
    const text = flatText(renderer.toJSON());
    for (const needle of ["昨夜规划", "2026-12-11", "Plan B1 · 一字堵死换身位", "一字 1", "可跟 1", "证伪 1", "#31破MA5 1", "硬回避 2", "展开应对 ▾"]) {
      expect(text).toContain(needle);
    }
    expect(text).not.toContain("西安饮食");
    expect(text).not.toContain("荣联科技");
  });

  it("展开后完整渲染 Plan A 实时状态、Plan B 试错方向、#31 MA5 破位与硬回避黑名单，并支持点股跳转", async () => {
    vi.mocked(getDailyPlanSync).mockResolvedValue(makePlanView());
    const onPickStock = vi.fn();
    let renderer!: TestRenderer.ReactTestRenderer;
    await act(async () => {
      renderer = TestRenderer.create(createElement(OvernightPlanSyncBar, { refreshTick: 0, onPickStock }));
      await Promise.resolve();
    });

    const toggle = renderer.root.findByType("button");
    await act(async () => {
      toggle.props.onClick();
    });

    const text = flatText(renderer.toJSON());
    for (const needle of [
      "西安饮食", "一字买不到",
      "冰山冷热", "计划证伪",
      "峨眉山Ａ", "换手封板",
      "联动兑现·电力 +2.25%", "试错·汽车零部件",
      "特发信息", "⚠️破MA5(12.10)",
      "荣联科技(-9.28%)", "同星科技(+2.88%)",
      "收起应对 ▴",
    ]) {
      expect(text).toContain(needle);
    }

    const stockBtn = renderer.root.findAllByType("button").find((b) => flatText(b) === "峨眉山Ａ");
    expect(stockBtn).toBeDefined();
    await act(async () => {
      stockBtn!.props.onClick();
    });
    expect(onPickStock).toHaveBeenCalledWith("000888", "峨眉山Ａ");
  });

  it("契约守卫：无自建定时器、无渲染期时钟、/intraday 与 /watch 接线完整且不碰共享 WatchTable", () => {
    const barSrc = readFileSync(resolve(__dirname, "../components/intraday/OvernightPlanSyncBar.tsx"), "utf-8");
    const intradaySrc = readFileSync(resolve(__dirname, "../components/IntradayRhythmPage.tsx"), "utf-8");
    const watchSrc = readFileSync(resolve(__dirname, "../components/watch/WatchlistMonitorPage.tsx"), "utf-8");

    expect(barSrc).not.toContain("setInterval");
    expect(barSrc).not.toContain("dayjs(");
    expect(intradaySrc).toContain("<OvernightPlanSyncBar");
    expect(intradaySrc).toContain("refreshTick={planCheckTick}");
    expect(watchSrc).toContain("同步昨夜计划");
    expect(watchSrc).toContain("getDailyPlanSync");
  });
});
