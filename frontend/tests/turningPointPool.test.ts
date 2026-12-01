/** 转折窗口首板观察池（10-17-turning-point-pool）前端契约。
 * 联审修正案②：与涨停梯队重叠标的显式「梯」双标记；
 * 修正案③：collecting 期不渲染任何晋级率百分比结论。 */
import { readFileSync } from "node:fs";
import { createElement } from "react";
import { create } from "react-test-renderer";
import { describe, expect, it } from "vitest";
import TurningPointPoolPanel from "@/components/market-heat/TurningPointPoolPanel";
import type { MarketLimitStock, TurningPointPoolResponse } from "@/types";

const read = (path: string) => readFileSync(new URL(path, import.meta.url), "utf8");

const baseData: TurningPointPoolResponse = {
  trade_date: "2026-10-17",
  rule_version: 1,
  is_turning: true,
  turn_type: "ice_warm",
  turn_type_label: "冰转暖",
  factors: { up_ratio: 0.56, up_ratio_prev: 0.30, highest_board: 4, highest_board_prev: 4, broken_rate: 0.12 },
  phase: "collecting",
  turning_day_count: 3,
  min_stat_days: 20,
  pool_promotion_pct: null,
  baseline_promotion_pct: null,
  rows: [
    { ts_code: "000001.SZ", name: "甲股", industry: "银行", first_limit_time: "09:31", open_pct: 2.1, outcome: "pending", next_streak: null },
    { ts_code: "000002.SZ", name: "乙股", industry: "地产", first_limit_time: "10:05", open_pct: -0.5, outcome: "promoted", next_streak: 2 },
  ],
  history: [
    { trade_date: "2026-10-17", turn_type: "ice_warm", turn_type_label: "冰转暖", pool_size: 2, promoted: 1, failed: 0, pending: 1 },
  ],
};

const ladder: MarketLimitStock[] = [
  { symbol: "000001", ts_code: "000001.SZ", name: "甲股", industry: "银行", price: 10, pct_chg: 10, streak: 1 } as unknown as MarketLimitStock,
];

function render(props: Partial<Parameters<typeof TurningPointPoolPanel>[0]> = {}) {
  return create(createElement(TurningPointPoolPanel, {
    data: baseData, loading: false, error: "", limitUpStocks: ladder, ...props,
  })).toJSON();
}

/** 扁平化 react-test-renderer 树的文本（JSX 插值会拆成多个子节点）。 */
function flatText(node: unknown): string {
  if (typeof node === "string") return node;
  if (Array.isArray(node)) return node.map(flatText).join("");
  if (node && typeof node === "object" && "children" in (node as Record<string, unknown>)) {
    return flatText((node as { children: unknown }).children);
  }
  return "";
}

const textOf = (json: unknown) => flatText(json);

describe("TurningPointPoolPanel", () => {
  it("collecting 期：出池列表+攒样本徽章，不渲染任何晋级率百分比", () => {
    const text = textOf(render());
    expect(text).toContain("攒样本期");
    expect(text).toContain("3/20");
    expect(text).toContain("样本充足前不展示晋级率结论");
    // 修正案③：百分比结论不得出现（池晋级/基准%文案只在 statistical 期渲染）
    expect(text).not.toContain("池累计晋级率");
    expect(text).not.toContain("自然晋级基准");
  });

  it("statistical 期：渲染池晋级率与基准对照", () => {
    const text = textOf(render({
      data: { ...baseData, phase: "statistical", turning_day_count: 20, pool_promotion_pct: 48.5, baseline_promotion_pct: 31.2 },
    }));
    expect(text).toContain("池累计晋级率 48.5%");
    expect(text).toContain("31.2%");
    expect(text).toContain("持续跑赢基准");
  });

  it("修正案②：与涨停梯队重叠的标的打「梯」双标记，非重叠不打", () => {
    const json = render();
    const text = textOf(json);
    expect(text).toContain("梯");
    // 甲股在梯队→有「梯」；乙股不在→全文只出现 1 次
    expect(text.match(/梯/g)?.length).toBe(1);
    const raw = JSON.stringify(json);
    expect(raw).toContain("turning-point-dual-tag");
  });

  it("非转折日：不渲染当日池表，展示近轮转折日档案", () => {
    const text = textOf(render({ data: { ...baseData, is_turning: false, turn_type: "", turn_type_label: "" } }));
    expect(text).toContain("今日非转折窗口");
    expect(text).toContain("近 1 轮转折日档案");
  });

  it("错误且无数据：静默隐藏（非核心面板不打扰主流程）", () => {
    expect(render({ data: null, error: "接口失败" })).toBeNull();
  });

  it("面板挂载在主线决策区（沙盘与判词工作台之间）+ hash 直达白名单（不加导航 chip，遵循 8-22 板块雷达先例）", () => {
    const dashboard = read("../components/MarketHeatDashboard.tsx");
    const battleIdx = dashboard.indexOf("<MainlineBattleMap");
    const poolIdx = dashboard.indexOf("<TurningPointPoolPanel");
    // <DecisionWorkbench 首次出现在早期注释/引用里，取 JSX 实际挂载处（最后一次）
    const wbIdx = dashboard.lastIndexOf("<DecisionWorkbench");
    expect(battleIdx).toBeGreaterThan(-1);
    expect(poolIdx).toBeGreaterThan(battleIdx);
    expect(wbIdx).toBeGreaterThan(poolIdx);
    // 数据链：useResource 接线 + 日期驱动加载
    expect(dashboard).toContain('"turning-point-pool", getTurningPointPool');
    expect(dashboard).toContain("turningPointPool.load(result.trade_date, parentGuard)");
    // hash 深链白名单（不动导航 chip）
    expect(dashboard).toContain('"turning-point-pool",');
    const panel = read("../components/market-heat/TurningPointPoolPanel.tsx");
    expect(panel).toContain('id="turning-point-pool"');
    // 导航 chip 不加（五大区保持简洁）
    const nav = read("../components/market-heat/MarketSectionNav.tsx");
    expect(nav).not.toContain("turning-point-pool");
  });
});
