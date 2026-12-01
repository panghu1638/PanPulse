import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import VolumePriceStateStrip from "@/components/market-heat/VolumePriceStateStrip";
import type { VolumePriceState } from "@/types";

function state(patch: Partial<VolumePriceState> = {}): VolumePriceState {
  return {
    status: "ok",
    trade_date: "2026-10-23",
    grid: "平量涨",
    ratio: 1.187,
    near_threshold: true,
    alt_grids: ["放量涨", "平量涨"],
    history: {
      "5d": { samples: 499, excess_pct: -0.385, t_stat: -2.761, bonferroni_significant: false },
      "10d": { samples: 499, excess_pct: -0.642, t_stat: -3.05, bonferroni_significant: false },
    },
    verdict_note: "参考·量比贴近阈值，两档方向相反，不下结论",
    ...patch,
  };
}

function render(value: VolumePriceState | null) {
  return renderToStaticMarkup(createElement(VolumePriceStateStrip, { state: value }));
}

describe("VolumePriceStateStrip", () => {
  it("renders grid, volume ratio, history statistics, and disclaimer", () => {
    const html = render(state());
    expect(html).toContain("今日量价状态");
    expect(html).toContain("平量涨");
    expect(html).toContain("量比 1.187");
    expect(html).toContain("-0.39%");
    expect(html).toContain("t=-2.8");
    expect(html).toContain("n=499");
    expect(html).toContain("参考信息 · 不参与仓位权限");
  });

  it("hides the whole strip when unavailable", () => {
    expect(render(state({ status: "unavailable" }))).toBe("");
    expect(render(null)).toBe("");
  });

  it("shows the no-conclusion note near the volume threshold", () => {
    expect(render(state())).toContain("量比贴近阈值，两档方向相反，不下结论");
  });
});
