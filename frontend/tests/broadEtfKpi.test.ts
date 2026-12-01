import { describe, expect, it } from "vitest";
import { buildBroadEtfKpi, type MarketFundBehavior } from "@/components/market-heat/today/broadEtfKpi";

type Item = MarketFundBehavior["items"][number];

function item(
  date: string, broad: number | null, weight: number | null, growth: number | null, sh: number | null,
  midsmall: number | null = null,
): Item {
  return {
    trade_date: date,
    main_net_yi: 0,
    main_net_ratio: null,
    super_large_net_yi: 0,
    large_net_yi: 0,
    etf_net_yi: broad,
    etf_all_net_yi: null,
    etf_broad_net_yi: broad,
    etf_core_broad_net_yi: null,
    etf_growth_broad_net_yi: growth,
    etf_weight_broad_net_yi: weight,
    etf_midsmall_broad_net_yi: midsmall,
    etf_non_broad_net_yi: null,
    sh_pct_chg: sh,
    sz_pct_chg: null,
  };
}

function behavior(
  items: Item[], status: MarketFundBehavior["status"] = "ready", extra: Partial<MarketFundBehavior> = {},
): MarketFundBehavior {
  return { status, trade_date: items.at(-1)?.trade_date ?? "", items, ...extra } as MarketFundBehavior;
}

describe("buildBroadEtfKpi", () => {
  it("shows unavailable without numbers", () => {
    const view = buildBroadEtfKpi(behavior([], "unavailable"));
    expect(view.value).toBe("--");
    expect(view.detail).toContain("暂不可用");
  });

  it("splits weight/growth buckets, sums 5 days, and labels by index direction", () => {
    const view = buildBroadEtfKpi(behavior([
      item("2026-10-29", 5, 3, 2, 0.5),
      item("2026-10-30", 4, 2, 2, 0.1),
      item("2026-10-31", 6, 4, 2, -0.2),
      item("2026-11-03", 2.7, 1, 1.7, 0.3),
      item("2026-11-04", 12.3, 8, 4.3, -1.2, -2.5),
    ]));
    expect(view.value).toBe("+12.3亿");
    expect(view.detail).toContain("权重 +8.0亿");
    expect(view.detail).toContain("中小盘 -2.5亿");
    expect(view.detail).toContain("成长 +4.3亿");
    expect(view.detail).toContain("5日 +30.0亿");
    expect(view.detail).toContain("逆势申购");
    expect(view.detail).not.toContain("/5日");
    expect(view.source).toContain("计入主升期确认");
    expect(view.tone).toBe("neutral");
  });

  it.each([
    [1, 0.5, "顺势申购"],
    [-1, 0.5, "逢高赎回"],
    [-1, -0.5, "同步赎回"],
  ])("labels flow %s with index %s as %s", (flow, sh, label) => {
    const view = buildBroadEtfKpi(behavior([item("2026-11-04", flow, null, null, sh)]));
    expect(view.detail).toContain(label);
  });

  it("does not fabricate today's number when the latest share archive is missing", () => {
    const view = buildBroadEtfKpi(behavior([
      item("2026-10-30", 4, 2, 2, 0.1),
      item("2026-10-31", 6, 4, 2, -0.2),
      item("2026-11-03", 5, 3, 2, 0.3),
      item("2026-11-04", null, null, null, -1.2),
    ]));
    expect(view.value).toBe("当日缺档");
    expect(view.detail).toContain("最新完整日 2026-11-03");
    expect(view.detail).toContain("+5.0亿");
    expect(view.detail).toContain("4日 +15.0亿（3/4日）");
    expect(view.tone).toBe("warn");
  });

  it("still shows live ETF numbers when only the main-flow source is down", () => {
    const view = buildBroadEtfKpi(behavior(
      [item("2026-11-04", 3, 2, 1, null)], "partial",
      { degraded: true, degraded_source: "etf_only", degraded_reason: "主力源失败" },
    ));
    expect(view.value).toBe("+3.0亿");
    expect(view.source).not.toContain("降级");
  });

  it("marks a snapshot fallback as degraded instead of passing it off as live", () => {
    const view = buildBroadEtfKpi(behavior(
      [item("2026-11-04", 3, 2, 1, -0.5)], "ready",
      { degraded: true, degraded_source: "snapshot", degraded_reason: "实时源均失败，回退本地快照（生成于 X）" },
    ));
    expect(view.source).toContain("降级·本地快照");
    expect(view.tone).toBe("warn");
  });
});
