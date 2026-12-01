import React from "react";
import { act, create, type ReactTestInstance, type ReactTestRenderer } from "react-test-renderer";
import { afterEach, describe, expect, it } from "vitest";
import DataTrustBar from "@/components/market-heat/DataTrustBar";
import type { DecisionItem } from "@/components/market-heat/shared";
import type { MarketOverview } from "@/types";

let renderer: ReactTestRenderer | null = null;

async function renderTrust(
  items: DecisionItem[],
  directStatus?: "unavailable" | "degraded",
) {
  await act(async () => {
    renderer = create(React.createElement(DataTrustBar, {
      data: { trade_date: "2026-09-30", generated_at: "2026-10-01T19:07:00+08:00" } as MarketOverview,
      items,
      deferred: false,
      intradayData: null,
      technologyData: {
        trade_date: "2026-09-30",
        direct_sector_funds: directStatus ? { status: directStatus } : undefined,
      } as never,
      lowEtfData: { trade_date: "2026-09-30" } as never,
      technologyLoading: false,
      lowEtfLoading: false,
      technologyError: "",
      lowEtfError: "",
    } as never));
  });
}

function screenText(): string {
  function text(node: ReactTestInstance | string): string {
    return typeof node === "string" ? node : node.children.map(text).join("");
  }
  return text(renderer!.root);
}

describe("DataTrustBar direct-source coverage", () => {
  it("does not claim three sources aligned when every direct item is insufficient", async () => {
    await renderTrust([
      { directFundItem: { state: "insufficient" } } as DecisionItem,
      { directFundItem: { state: "insufficient" } } as DecisionItem,
    ]);

    expect(screenText()).toContain("存在缺口");
    expect(screenText()).toContain("直连");
    expect(screenText()).toContain("0/2");
    expect(screenText()).toContain("缺2");
    expect(screenText()).toContain("板块直连有效覆盖为0");
    expect(screenText()).not.toContain("三源已对齐");
    expect(screenText()).not.toContain("三路齐备");
  });

  it.each(["unavailable", "degraded"] as const)("shows the direct-source reason when status is %s", async (status) => {
    await renderTrust([{ directFundItem: { state: "insufficient" } } as DecisionItem], status);

    expect(screenText()).toContain(
      status === "unavailable" ? "板块直连不可用" : "板块直连报价降级",
    );
  });
});

describe("DataTrustBar ETF whole-archive gap", () => {
  it("collapses a 0/N ETF archive into one source-gap line instead of N red misses", async () => {
    const etfMissing = {
      directFundItem: { state: "ready" },
      sector_etf_count: 1,
      recentEtfFlowYi: null,
    } as unknown as DecisionItem;
    await renderTrust([etfMissing, etfMissing]);

    expect(screenText()).toContain("整档缺");
    expect(screenText()).toContain("ETF份额整档缺，不计入今日判定");
    expect(screenText()).toContain("存在缺口");
    expect(screenText()).not.toContain("缺2");
  });

  it("keeps per-item miss counts when the ETF archive is only partially missing", async () => {
    await renderTrust([
      { directFundItem: { state: "ready" }, sector_etf_count: 1, recentEtfFlowYi: 1.2 } as unknown as DecisionItem,
      { directFundItem: { state: "ready" }, sector_etf_count: 1, recentEtfFlowYi: null } as unknown as DecisionItem,
    ]);

    expect(screenText()).toContain("1/2");
    expect(screenText()).toContain("缺1");
    expect(screenText()).not.toContain("整档缺");
  });
});

afterEach(async () => {
  if (renderer) await act(async () => renderer!.unmount());
  renderer = null;
});
