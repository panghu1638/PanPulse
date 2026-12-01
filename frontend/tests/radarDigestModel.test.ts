import { describe, expect, it } from "vitest";
import { buildRadarDigestGroups, radarDigestEvidence, radarDigestState } from "@/components/radarDigestModel";
import type { MarketRadarDigest } from "@/types";

function digest(overrides: Partial<MarketRadarDigest> = {}): MarketRadarDigest {
  return {
    status: "ready",
    status_label: "板块雷达正常",
    trade_date: "2026-08-07",
    generated_at: "2026-08-08T01:43:15+08:00",
    coverage: 97.9,
    confidence: "high",
    snapshot_age_seconds: 120,
    mainlines: [
      { name: "PCB", pct_chg: 5.6, amount_yi: 100, stocks: 20, today_net_yi: 10, five_day_net_yi: 40, up_ratio: 90 },
      { name: "半导体", pct_chg: 4.2, amount_yi: 80, stocks: 15, today_net_yi: 8, five_day_net_yi: 30, up_ratio: 80 },
      { name: "存储芯片", pct_chg: 3.1, amount_yi: 60, stocks: 12, today_net_yi: 5, five_day_net_yi: 20, up_ratio: 75 },
      { name: "重复项", pct_chg: 2, amount_yi: 30, stocks: 4 },
    ],
    watch: [],
    risks: [{ name: "银行", pct_chg: -1.2, amount_yi: 90, stocks: 30, today_net_yi: -6, five_day_net_yi: -20, up_ratio: 20 }],
    ...overrides,
  };
}

describe("radar digest model", () => {
  it("returns three compact mutually exclusive lanes with a stable limit", () => {
    const groups = buildRadarDigestGroups(digest(), 3);

    expect(groups.map((group) => group.key)).toEqual(["mainlines", "watch", "risks"]);
    expect(groups[0].items).toHaveLength(3);
    expect(groups[2].items.map((item) => item.name)).toEqual(["银行"]);
  });

  it("does not present partial data as confirmed", () => {
    expect(radarDigestState(digest({ status: "partial", status_label: "部分数据" }))).toEqual("partial");
    expect(radarDigestState(null)).toEqual("unavailable");
  });

  it("shows active flow rather than leaving the amount ambiguous", () => {
    expect(radarDigestEvidence(digest().mainlines[0])).toContain("今日主动资金 +10.0亿");
    expect(radarDigestEvidence(digest().mainlines[0])).toContain("成交额 100亿");
  });
});
