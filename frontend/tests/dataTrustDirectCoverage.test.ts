import React from "react";
import { readFileSync } from "node:fs";
import dayjs from "dayjs";
import { act, create, type ReactTestInstance, type ReactTestRenderer } from "react-test-renderer";
import { afterEach, describe, expect, it } from "vitest";
import DataTrustBar from "@/components/market-heat/DataTrustBar";
import type { DecisionItem } from "@/components/market-heat/shared";
import type { MarketOverview } from "@/types";

let renderer: ReactTestRenderer | null = null;

async function renderTrust(
  items: DecisionItem[],
  directStatus?: "unavailable" | "degraded",
  technologyDate?: string,
  tradeDate = "2026-09-30",
) {
  const effectiveTechDate = technologyDate ?? tradeDate;
  await act(async () => {
    renderer = create(React.createElement(DataTrustBar, {
      data: { trade_date: tradeDate, generated_at: `${tradeDate}T19:07:00+08:00` } as MarketOverview,
      items,
      deferred: false,
      intradayData: null,
      technologyData: {
        trade_date: effectiveTechDate,
        direct_sector_funds: directStatus ? { status: directStatus } : undefined,
      } as never,
      lowEtfData: { trade_date: tradeDate } as never,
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

/** 详情浮层是否已挂载（默认折叠；只有用户点「详情」才渲染） */
function detailsMounted(): boolean {
  return renderer!.root.findAll((node) => node.type === "div" && node.props.className === "data-trust-details").length > 0;
}

function inlineAlerts(): string[] {
  return renderer!.root
    .findAll((node) => node.type === "span" && node.props.className === "data-trust-inline-alert")
    .map((node) => textOf(node));
}

function textOf(node: ReactTestInstance): string {
  return node.children.map((child) => (typeof child === "string" ? child : textOf(child))).join("");
}

function barClassName(): string {
  return renderer!.root.findByType("section").props.className as string;
}

async function clickDetails() {
  await act(async () => {
    renderer!.root.findByProps({ className: "data-trust-toggle" }).props.onClick();
  });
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
    // 2026-12-09 P0-1：故障原因直接在单行条内给出（行内告警 pill），不再靠自动撑开详情
    expect(inlineAlerts()).toEqual(["板块直连有效覆盖为0"]);
    expect(screenText()).toContain("板块直连有效覆盖为0");
    expect(screenText()).not.toContain("三源已对齐");
    expect(screenText()).not.toContain("三路齐备");
    expect(barClassName()).toContain("state-warning");
    // 硬故障也不再自动展开详情（首屏高度不变）；点开详情才看到完整错误行
    expect(detailsMounted()).toBe(false);
    await clickDetails();
    expect(detailsMounted()).toBe(true);
    expect(screenText()).toContain("板块直连有效覆盖为0");
  });

  it.each(["unavailable", "degraded"] as const)("shows the direct-source reason when status is %s", async (status) => {
    await renderTrust([{ directFundItem: { state: "insufficient" } } as DecisionItem], status);

    const reason = status === "unavailable" ? "板块直连不可用" : "板块直连报价降级";
    expect(screenText()).toContain(reason);
    expect(inlineAlerts()).toEqual([reason]);
    expect(detailsMounted()).toBe(false);
  });

  it("flags a trade-date mismatch inline with the offending source date, without auto-expanding details", async () => {
    await renderTrust([{ directFundItem: { state: "ready" } } as unknown as DecisionItem], undefined, "2026-09-29");

    expect(screenText()).toContain("交易日不一致");
    expect(inlineAlerts()).toEqual(["板块资金 09-29"]);
    expect(screenText()).not.toContain("存在缺口");
    expect(barClassName()).toContain("state-warning");
    expect(detailsMounted()).toBe(false);
    await clickDetails();
    expect(screenText()).toContain("交易日不一致：板块资金 2026-09-29");
  });
});

describe("DataTrustBar ETF whole-archive gap", () => {
  // 2026-12-09 P0-1 拍板：ETF 份额晚间/次日才清算，0/N 是「待清算」而非故障——不计入今日判定
  const etfMissing = {
    directFundItem: { state: "ready" },
    sector_etf_count: 1,
    recentEtfFlowYi: null,
  } as unknown as DecisionItem;

  it("treats today's 0/N ETF archive as neutral 待清算: no 存在缺口, aligned tone, details closed by default", async () => {
    const todayStr = dayjs().format("YYYY-MM-DD");
    await renderTrust([etfMissing, etfMissing], undefined, todayStr, todayStr);

    const text = screenText();
    expect(text).toContain("待清算");
    expect(text).not.toContain("整档缺");
    expect(text).not.toContain("存在缺口");
    expect(text).not.toContain("缺2");
    expect(text).toContain("三源已对齐");
    expect(barClassName()).toContain("state-ready");
    expect(inlineAlerts()).toEqual([]);
    // 其余两路无缺口仍给分数，ETF 以中性灰「待清算」占位（title 提示不计入今日判定）
    expect(text).toContain("直连2/2");
    expect(renderer!.root.findAll((node) => node.type === "span" && node.props.className === "is-pending")[0].props.title)
      .toBe("ETF份额晚间清算中，不计入今日判定");

    // 默认不展开详情，更不自动展开；点「详情」后才在底部看到中性注记，再点一次收起
    expect(detailsMounted()).toBe(false);
    expect(text).not.toContain("ETF份额晚间清算中，不计入今日判定");
    await clickDetails();
    expect(detailsMounted()).toBe(true);
    expect(screenText()).toContain("ETF份额晚间清算中，不计入今日判定");
    expect(screenText()).not.toContain("整档缺");
    await clickDetails();
    expect(detailsMounted()).toBe(false);
  });

  it("flags an older historical day's 0/N ETF archive as 整档缺 without auto-expanding details", async () => {
    await renderTrust([etfMissing, etfMissing], undefined, "2026-09-30", "2026-09-30");

    expect(screenText()).toContain("存在缺口");
    expect(screenText()).toContain("整档缺");
    expect(screenText()).not.toContain("待清算");
    expect(inlineAlerts()).toEqual(["ETF历史归档缺"]);
    expect(barClassName()).toContain("state-warning");
    expect(detailsMounted()).toBe(false);
  });

  it("keeps per-item miss counts when the ETF archive is only partially missing", async () => {
    await renderTrust([
      { directFundItem: { state: "ready" }, sector_etf_count: 1, recentEtfFlowYi: 1.2 } as unknown as DecisionItem,
      { directFundItem: { state: "ready" }, sector_etf_count: 1, recentEtfFlowYi: null } as unknown as DecisionItem,
    ]);

    expect(screenText()).toContain("1/2");
    expect(screenText()).toContain("缺1");
    expect(screenText()).not.toContain("整档缺");
    expect(screenText()).not.toContain("待清算");
    expect(detailsMounted()).toBe(false);
  });
});

describe("DataTrustBar source-level guards (P0-1)", () => {
  it("never auto-opens the details panel and keeps zero-render-time clock reads", () => {
    const source = readFileSync(new URL("../components/market-heat/DataTrustBar.tsx", import.meta.url), "utf8");
    expect(source).toContain('const [detailsOpen, setDetailsOpen] = useState(false);');
    // 自动展开副作用彻底移除：只能由用户点击 toggle / 外部点击 / Escape 改变
    expect(source).not.toContain("setDetailsOpen(true)");
    expect(source).not.toContain("const now = dayjs()");
    expect(source).toContain('const [today, setToday] = useState("")');
  });
});

afterEach(async () => {
  if (renderer) await act(async () => renderer!.unmount());
  renderer = null;
});
