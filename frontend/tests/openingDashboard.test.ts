import { describe, expect, it } from "vitest";
import {
  buildSentimentChartOption,
  highRiskReasonText,
  indexRegimeBadge,
  rotationTagLabel,
  streakTrendNote,
} from "@/lib/openingDashboard";
import type { OpeningSentimentDay, StyleIndexComparison } from "@/types";

function day(
  date: string,
  pool: number,
  top_streak: number,
  lianban: number,
): OpeningSentimentDay {
  return { date, pool, top_streak, lianban, broken: null, broken_rate: null };
}

describe("buildSentimentChartOption", () => {
  const days = [
    day("2026-08-26", 56, 5, 13),
    day("2026-08-27", 78, 6, 16),
    day("2026-08-28", 83, 7, 18),
  ];

  it("builds ascending MM/DD axis from iso dates", () => {
    const option = buildSentimentChartOption(days);
    expect(option.xAxis.data).toEqual(["08/26", "08/27", "08/28"]);
  });

  it("maps pool to bar and streaks to right-axis lines", () => {
    const option = buildSentimentChartOption(days);
    const [poolBar, topLine, lianbanLine] = option.series;
    expect(poolBar.type).toBe("bar");
    expect(poolBar.data).toEqual([56, 78, 83]);
    expect(topLine.yAxisIndex).toBe(1);
    expect(topLine.data).toEqual([5, 6, 7]);
    expect(lianbanLine.yAxisIndex).toBe(1);
    expect(lianbanLine.data).toEqual([13, 16, 18]);
  });

  it("uses exactly two y axes (家 / 板)", () => {
    const option = buildSentimentChartOption(days);
    expect(option.yAxis).toHaveLength(2);
  });
});

describe("indexRegimeBadge", () => {
  const base = {
    ts_code: "000300.SH", name: "沪深300",
    pct_chg: -0.46, pct_chg_5d: -0.21, relative_5d: -1.41,
  } as StyleIndexComparison;

  it("renders above/below with signed distance", () => {
    expect(
      indexRegimeBadge({ ...base, above_ma20: true, pct_vs_ma20: 0.92 }),
    ).toBe("MA20 上 +0.9%");
    expect(
      indexRegimeBadge({ ...base, above_ma20: false, pct_vs_ma20: -2.73 }),
    ).toBe("MA20 下 -2.7%");
  });

  it("falls back to dash when regime fields missing (historical cache)", () => {
    expect(indexRegimeBadge(base)).toBe("MA20 —");
  });
});

describe("streakTrendNote", () => {
  it("detects sustained rise as recovery phase", () => {
    const days = [4, 5, 6, 7].map((s, i) => day(`2026-08-2${5 + i}`, 60, s, 10));
    expect(streakTrendNote(days)).toBe("高度连续抬升 · 修复上行段");
  });

  it("detects sustained decay", () => {
    const days = [9, 8, 7, 6].map((s, i) => day(`2026-08-2${5 + i}`, 60, s, 10));
    expect(streakTrendNote(days)).toBe("高度连续回落 · 衰减段");
  });

  it("labels zigzag as range", () => {
    const days = [5, 7, 4, 6].map((s, i) => day(`2026-08-2${5 + i}`, 60, s, 10));
    expect(streakTrendNote(days)).toBe("高度震荡");
  });

  it("stays quiet on short windows", () => {
    expect(streakTrendNote([day("2026-08-28", 83, 7, 18)])).toBe("");
  });
});

describe("label helpers", () => {
  it("maps rotation tags to chinese labels", () => {
    expect(rotationTagLabel("sustained")).toBe("连续聚集");
    expect(rotationTagLabel("emerging")).toBe("新起");
    expect(rotationTagLabel("fading")).toBe("消散");
    expect(rotationTagLabel("")).toBe("");
  });

  it("joins high risk reasons with dot separator", () => {
    expect(highRiskReasonText(["换手25%>20%", "开板14次"])).toBe("换手25%>20% · 开板14次");
  });
});
