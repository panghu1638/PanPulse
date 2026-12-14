import { describe, expect, it } from "vitest";
import type { EtfShareHuijinPoint, EtfShareReviewResponse, EtfShareThemeRow } from "@/types";
import {
  fmtFlow, fmtMonthDay, huijinChart, huijinSummary, reviewBanner, themeRowLabel,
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
  const huijin = (points: EtfShareHuijinPoint[]) => ({ as_of: "2025年报", note: "", members: [], series: points });
  const point = (
    trade_date: string,
    flow_share_yi: number | null,
    flow_amt_yi: number | null,
    index_level: number | null,
  ): EtfShareHuijinPoint => ({ trade_date, flow_share_yi, flow_amt_yi, index_level });
  it("chart keeps gaps as null and trims range", () => {
    const chart = huijinChart(series, 2);
    expect(chart.dates).toEqual(["11-04", "11-05"]);
    expect(chart.flows).toEqual([2.5, null]);
    expect(chart.levels).toEqual([101, null]);
  });

  // 2026-12-10 进化审 P0：末点为 null 占位（stale 回落）时，三个读数必须来自同一个有效锚点。
  // 旧实现指数倒序取最后非空值、份额/金额却固定读末点 → 横幅写 12-08、指数 75.4、份额却「缺档」。
  it("P0：末点为 null 占位时，指数/份额/金额对齐到最新完整交易日并带出同一日期，不再显「缺档」", () => {
    const withoutDate = huijinSummary(huijin(series));
    expect(withoutDate).toEqual({
      level: "101.0", levelAsOfDate: "11-04", lastFlow: "+2.5亿份", lastAmt: "+10.0亿", asOfDate: "11-04",
    });
    // 传入 data.trade_date（面板实际用法）精确命中该日点，结果与倒序兜底一致
    expect(huijinSummary(huijin(series), "20261104")).toEqual(withoutDate);
    // 传入的请求日只有 null 占位点时同样回落到最新完整日，绝不返回缺档读数
    expect(huijinSummary(huijin(series), "20261105")).toEqual(withoutDate);
    expect(withoutDate.lastFlow).not.toContain("缺档");
    expect(withoutDate.lastAmt).not.toContain("缺档");
  });

  it("传入日期优先精确命中该日点（容忍 ISO 日期），不被更晚的占位点顶替", () => {
    expect(huijinSummary(huijin(series), "2026-11-04")).toEqual(huijinSummary(huijin(series), "20261104"));
    // 首日只有指数没有份额：如实显示当日份额缺档，日期与指数同源，不串到别的交易日
    expect(huijinSummary(huijin(series), "20261103")).toEqual({
      level: "100.0", levelAsOfDate: "11-03", lastFlow: "缺档", lastAmt: "缺档", asOfDate: "11-03",
    });
  });

  it("整条序列全缺时仍诚实显示「缺档」，不伪造日期", () => {
    expect(huijinSummary(huijin([point("20261104", null, null, null), point("20261105", null, null, null)]), "20261105"))
      .toEqual({ level: "缺档", levelAsOfDate: null, lastFlow: "缺档", lastAmt: "缺档", asOfDate: null });
    expect(huijinSummary(huijin([]))).toEqual({ level: "缺档", levelAsOfDate: null, lastFlow: "缺档", lastAmt: "缺档", asOfDate: null });
  });

  it("锚点当日指数缺档时保留倒序兜底，并以 levelAsOfDate 单独披露指数所属日期", () => {
    const summary = huijinSummary(huijin([
      point("20261104", 2.5, 10, 101),
      point("20261105", 3.5, 14, null),   // 当日份额已出、指数因成分缺档未算
    ]), "20261105");
    expect(summary).toEqual({
      level: "101.0", levelAsOfDate: "11-04", lastFlow: "+3.5亿份", lastAmt: "+14.0亿", asOfDate: "11-05",
    });
  });

  it("fmtMonthDay 只接受 8 位紧凑日期", () => {
    expect(fmtMonthDay("20261208")).toBe("12-08");
    expect(fmtMonthDay("2026-12-08")).toBeNull();
    expect(fmtMonthDay("202612")).toBeNull();
    expect(fmtMonthDay(undefined)).toBeNull();
  });
});
