import { describe, expect, it } from "vitest";
import type { EtfShareReviewResponse, EtfShareThemeRow } from "@/types";
import {
  fmtFlow, huijinChart, huijinSummary, reviewBanner, themeRowLabel,
} from "@/components/market-heat/today/etfShareReviewModel";

function review(extra: Partial<EtfShareReviewResponse> = {}): EtfShareReviewResponse {
  return { status: "ready", trade_date: "20261105", requested_date: "20261105", stale: false, gaps: [], ...extra };
}

describe("fmtFlow", () => {
  it("shows 缺档 for missing values, never 0", () => {
    expect(fmtFlow(null)).toBe("缺档");
    expect(fmtFlow(undefined)).toBe("缺档");
  });
  it("signs and units", () => {
    expect(fmtFlow(12.345)).toBe("+12.3亿");
    expect(fmtFlow(-0.04)).toBe("-0.0亿");
    expect(fmtFlow(3.21, "亿份")).toBe("+3.2亿份");
  });
});

describe("reviewBanner", () => {
  it("ready without gaps shows nothing", () => {
    expect(reviewBanner(review())).toBeNull();
  });
  it("unavailable surfaces detail", () => {
    const b = reviewBanner(review({ status: "unavailable", trade_date: null, detail: "ETF 份额档为空" }));
    expect(b?.tone).toBe("warn");
    expect(b?.text).toContain("ETF 份额档为空");
  });
  it("stale falls back to latest complete day explicitly", () => {
    const b = reviewBanner(review({ status: "partial", stale: true, trade_date: "20261104", gaps: ["20261105"] }));
    expect(b?.text).toContain("当日缺档");
    expect(b?.text).toContain("2026-11-04");
  });
  it("partial with gaps discloses the count", () => {
    const b = reviewBanner(review({ status: "partial", gaps: ["20260601", "20260602"] }));
    expect(b?.text).toContain("2 个缺档日");
  });
});

describe("themeRowLabel", () => {
  const row = (over: Partial<EtfShareThemeRow>): EtfShareThemeRow => ({
    index_code: "931743", index_name: "中证半导体材料设备主题指数", sector: "半导体",
    flow_share_yi: -34, flow_amt_yi: -50, total_share_yi: 486, etfs: [], ...over,
  });
  it("names index and sector", () => {
    expect(themeRowLabel(row({}))).toEqual({ title: "中证半导体材料设备主题指数", sector: "半导体", mapped: true });
  });
  it("falls back to 未归板块 / 未映射", () => {
    expect(themeRowLabel(row({ sector: null, index_code: null, index_name: "某某主题" })))
      .toEqual({ title: "某某主题", sector: "未归板块", mapped: false });
  });
});

describe("huijin", () => {
  const series = [
    { trade_date: "20261103", flow_share_yi: null, flow_amt_yi: null, index_level: 100 },
    { trade_date: "20261104", flow_share_yi: 2.5, flow_amt_yi: 10, index_level: 101 },
    { trade_date: "20261105", flow_share_yi: null, flow_amt_yi: null, index_level: null },
  ];
  it("chart keeps gaps as null and trims range", () => {
    const chart = huijinChart(series, 2);
    expect(chart.dates).toEqual(["11-04", "11-05"]);
    expect(chart.flows).toEqual([2.5, null]);
    expect(chart.levels).toEqual([101, null]);
  });
  it("summary reads latest non-null point and labels gaps", () => {
    const s = huijinSummary({ as_of: "2025年报", note: "", members: [], series });
    expect(s.level).toBe("101.0");
    expect(s.lastFlow).toBe("缺档");
  });
});
