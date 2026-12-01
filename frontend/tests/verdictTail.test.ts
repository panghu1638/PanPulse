import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import VerdictHeroStrip from "@/components/market-heat/VerdictHeroStrip";
import type { MarketVerdictResponse } from "@/types";
import { verdict } from "./verdictHeroAlignment.test";

function render(patch: Partial<MarketVerdictResponse>) {
  return renderToStaticMarkup(createElement(VerdictHeroStrip, {
    verdict: verdict(patch),
    readout: {
      verdict: "备用读数",
      scope: "备用范围",
      repairFailed: false,
      previousLimitUp: 33,
      previousLimitDown: 6,
      limitUpChangePct: 100,
      damageConverging: true,
      sectorNames: [],
      leaderNames: [],
      riskNames: [],
      verification: "",
    },
  }));
}

describe("VerdictHeroStrip tail metrics", () => {
  it("renders current phase and flip warning without repeating GPS color blocks", () => {
    const html = render({
      phase_sequence: [
        { trade_date: "2026-10-21", phase: "divergence", phase_label: "分歧", posture_class: "trial" },
        { trade_date: "2026-10-22", phase: "retreat", phase_label: "退潮", posture_class: "defend" },
        { trade_date: "2026-10-23", phase: "repair", phase_label: "修复", posture_class: "trial" },
      ],
      phase_flips_10d: 7,
    });
    expect(html).toContain("当前：修复 · 持续1日");
    expect(html).toContain("近10日切换7次，轮动反复，非趋势");
    expect(html).not.toContain('title="2026-10-21 分歧"');
    expect(html).not.toContain('class="phase-divergence"');
  });

  it("does not show repeated warning when flips are below threshold", () => {
    const html = render({
      phase_sequence: [
        { trade_date: "2026-10-23", phase: "repair", phase_label: "修复", posture_class: "trial" },
      ],
      phase_flips_10d: 4,
    });
    expect(html).not.toContain("verdict-phase-sequence");
    expect(html).toContain("当前：修复 · 持续1日");
    expect(html).not.toContain("轮动反复");
  });
});
