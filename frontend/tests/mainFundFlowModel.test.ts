import { describe, expect, it } from "vitest";
import type { MainFundFlowDay, MainFundFlowResponse, MainFundFlowWindow } from "@/types";
import {
  flowBanner, flowChart, fmtAmount, fmtNet, pctileText, windowRows,
} from "@/components/market-heat/today/mainFundFlowModel";

function day(date: string, net: number | null): MainFundFlowDay {
  return net == null
    ? { date, main_buy: null, main_sell: null, main_net: null, elg_net: null, lg_net: null, retail_net: null, turnover: null, net_ratio_pct: null }
    : { date, main_buy: 4000, main_sell: 4000 - net, main_net: net, elg_net: net, lg_net: 0, retail_net: -net, turnover: 19000, net_ratio_pct: net / 190 };
}

function win(days: number, net: number | null, gaps: string[] = []): MainFundFlowWindow {
  return { days, net, buy: net == null ? null : 28000, sell: net == null ? null : 28000 - net, ratio_pct: net == null ? null : -1.23, gaps };
}

function resp(extra: Partial<MainFundFlowResponse> = {}): MainFundFlowResponse {
  return { status: "ready", trade_date: "2026-11-12", requested_date: "2026-11-12", stale: false, gaps: [], ...extra };
}

describe("format", () => {
  it("缺档 never renders as 0", () => {
    expect(fmtNet(null)).toBe("缺档");
    expect(fmtAmount(undefined)).toBe("缺档");
  });
  it("signs net, plain amounts", () => {
    expect(fmtNet(-516.04)).toBe("-516.0亿");
    expect(fmtNet(201.3)).toBe("+201.3亿");
    expect(fmtAmount(4702.6)).toBe("4703亿");
  });
});

describe("flowBanner", () => {
  it("ready without gaps shows nothing", () => {
    expect(flowBanner(resp())).toBeNull();
  });
  it("unavailable surfaces detail", () => {
    expect(flowBanner(resp({ status: "unavailable", trade_date: null, detail: "主力资金档为空" }))?.text).toContain("主力资金档为空");
  });
  it("stale says today unpublished and shows the latest complete day", () => {
    const b = flowBanner(resp({ status: "partial", stale: true, requested_date: "2026-11-13" }));
    expect(b?.text).toContain("2026-11-12");
    expect(b?.text).toContain("盘后");
  });
  it("gaps are counted", () => {
    expect(flowBanner(resp({ status: "partial", gaps: ["2026-11-04"] }))?.text).toContain("1 个缺档日");
  });
});

describe("flowChart", () => {
  it("takes the last n days, keeps gaps as null and plots sell negative", () => {
    const days = [day("2026-11-03", 10), day("2026-11-04", null), day("2026-11-05", -20)];
    const chart = flowChart(days, 2);
    expect(chart.dates).toEqual(["11-04", "11-05"]);
    expect(chart.buy).toEqual([null, 4000]);
    expect(chart.sell).toEqual([null, -4020]);
    expect(chart.net).toEqual([null, -20]);
  });
});

describe("windowRows / pctile", () => {
  it("formats each window and flags gap windows", () => {
    const rows = windowRows({ "7": win(7, -1200), "20": win(20, null, ["2026-11-04"]), "60": win(60, 300) });
    expect(rows.map((r) => r.label)).toEqual(["近7日", "近20日", "近60日"]);
    expect(rows[0].net).toBe("-1200.0亿");
    expect(rows[0].tone).toBe("down");
    expect(rows[1].net).toBe("缺档");
    expect(rows[1].note).toContain("1 日缺档");
    expect(rows[2].tone).toBe("up");
  });
  it("pctile needs a value", () => {
    expect(pctileText(null, 10)).toContain("样本不足");
    expect(pctileText(12.5, 60)).toBe("近60日 13% 分位");
  });
});
