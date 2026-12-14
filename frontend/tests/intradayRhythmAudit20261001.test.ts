import { readFileSync } from "node:fs";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import AlertRail from "@/components/intraday/AlertRail";
import IntradaySentimentPanel from "@/components/intraday/IntradaySentimentPanel";
import type { LiveLimitPools } from "@/components/intraday/LiveCoreLadder";
import {
  detectRhythmAlerts,
  latestAlertBucket,
} from "@/components/intraday/rhythmAlerts";
import type { MarketLimitSnapshotBucket } from "@/types";

const page = readFileSync(new URL("../components/IntradayRhythmPage.tsx", import.meta.url), "utf8");
const live = readFileSync(new URL("../components/intraday/LiveCoreLadder.tsx", import.meta.url), "utf8");
const clock = readFileSync(new URL("../components/useIntradayClock.ts", import.meta.url), "utf8");
const sentiment = readFileSync(new URL("../components/intraday/IntradaySentimentPanel.tsx", import.meta.url), "utf8");
const alertRail = readFileSync(new URL("../components/intraday/AlertRail.tsx", import.meta.url), "utf8");
const alerts = readFileSync(new URL("../components/intraday/rhythmAlerts.ts", import.meta.url), "utf8");

function pools(isLiveToday: boolean): LiveLimitPools {
  return {
    upStocks: [],
    downStocks: [],
    brokenStocks: [],
    upTotal: 0,
    downTotal: 0,
    brokenTotal: 0,
    snapshots: null,
    poolTradeDate: isLiveToday ? "2026-10-01" : "2026-09-30",
    prevTradeDate: "2026-09-30",
    fetchedAt: "17:30",
    loading: false,
    error: "",
    isLiveToday,
    currentBucket: null,
  };
}

describe("盘中节奏 2026-10-01 审查", () => {
  it("keeps clock reads out of the prerendered render path", () => {
    expect(page).toContain('const isToday = date !== "" && date === mountedMaxDate;');
    expect(page).not.toContain("const isToday = date === dayjs().format");
    // 2026-12-09 瘦身主包：原 today={mountedMaxDate} 的唯一消费方 RoundChangeDigest 挂载下线
    // （文件保留供单测与回退）；挂载落定日期纪律由 isToday 与日期选择器上限承接
    expect(page).not.toContain("<RoundChangeDigest");
    expect(page).toContain("max={mountedMaxDate || undefined}");
    expect(page).not.toContain("today={dayjs().format");
    expect(live).toContain("useIntradayClientSession()");
    expect(live).toContain("currentBucket: clientSession?.currentBucket ?? null");
    expect(live).not.toContain("const today = dayjs().format");
    expect(live).not.toContain("inWindow: isIntradayRefreshWindow()");
    expect(clock).toContain("export function useIntradayClientSession()");
  });

  it("uses the latest data bucket rather than request time as snapshot fallback", () => {
    expect(page).toContain("const poolsLatestAt = pools.snapshots?.buckets?.at(-1)?.bucket");
    expect(page).toContain("?? poolsLatestAt");
    expect(page).not.toContain("|| pools.fetchedAt");
  });

  it("labels sentiment as archive instead of live for fallback/history pools", () => {
    const html = renderToStaticMarkup(createElement(IntradaySentimentPanel, {
      date: "2026-10-01",
      pools: pools(false),
    }));

    expect(html).toContain("ARCHIVE");
    expect(html).toContain("情绪周期 · 档案");
    // 2026-12-09 瘦身主包：右栏「题材聚集 · 接力对照」下线（SectorContinuityBar 已提供概念线
    // 口径的新旧对照），副标题去掉「题材接力」，单栏铺满
    expect(html).toContain("归档对照 · 周期位置");
    expect(html).not.toContain(">LIVE<");
    expect(html).not.toContain("较昨变化");
    expect(html).not.toContain("题材聚集");
    expect(html).not.toContain("od-rotation-panel");
    expect(sentiment).not.toContain("od-rotation-panel");
    expect(sentiment).not.toContain("od-relay");
  });

  it("does not duplicate yesterday's closing index strip inside live sentiment panel", () => {
    expect(sentiment).not.toContain("getMarketOverview");
    expect(sentiment).not.toContain("<StyleIndexesStrip");
    expect(page).toContain("<IndexTrendsStrip date={date} todayIsTradingDay={todayIsTradingDay} />");
  });

  it("keeps current pool metrics in console header and cycle deltas in sentiment panel", () => {
    expect(sentiment).not.toContain("<span>涨停池");
    expect(sentiment).not.toContain("<span>最高板");
    expect(sentiment).not.toContain("<span>炸板率</span>");
    expect(sentiment).toContain("<span>池量较昨</span>");
    expect(sentiment).toContain("<span>高度较昨</span>");
    expect(sentiment).toContain("<span>炸板率较昨</span>");
    expect(sentiment).toContain("<span>连板数</span>");
  });

  it("keeps sentiment gate in console header only", () => {
    expect(sentiment).not.toContain("情绪门（池≥40或高度≥4）");
    expect(sentiment).not.toContain("sentimentGateOpen");
  });

  it("keeps archive high-risk signals non-pulsing in the alert rail", () => {
    const html = renderToStaticMarkup(createElement(AlertRail, {
      highRiskCount: 1,
      alerts: [],
      sealDecayCount: 0,
      expanded: false,
      live: false,
      onToggle: () => {},
    } as never, createElement("div", null, "drawer")));

    expect(html).toContain("档案高危 1");
    expect(html).not.toContain("animate-pulse");
    expect(alertRail).toContain("live = true");
  });

  it("deduplicates break-surge within the same five-minute bucket", () => {
    const buckets: MarketLimitSnapshotBucket[] = [
      { bucket: "2026-10-01 10:00", new_broken_symbols: [] } as unknown as MarketLimitSnapshotBucket,
      { bucket: "2026-10-01 10:05", new_broken_symbols: ["600001.SZ", "600002.SZ"] } as unknown as MarketLimitSnapshotBucket,
    ];

    expect(latestAlertBucket(buckets)).toBe("2026-10-01 10:05");
    expect(detectRhythmAlerts(buckets, [], [], null, "2026-10-01 10:05")
      .filter((event) => event.kind === "break-surge")).toHaveLength(0);
    expect(detectRhythmAlerts(buckets, [], [], null, "2026-10-01 10:00")
      .filter((event) => event.kind === "break-surge").length).toBeGreaterThan(0);
    expect(alerts).toContain("lastSeenBreakSurgeBucket");
    expect(page).toContain("breakSurgeSeenRef.current");
  });

  it("does not hijack browser combination shortcuts for stage keys", () => {
    // 2026-10-17 守卫随数字键逻辑收敛进共享 hook（本页换用 useAnchorNumberKeys）
    const hook = readFileSync(new URL("../components/useAnchorNumberKeys.ts", import.meta.url), "utf8");
    expect(hook).toContain("if (e.altKey || e.ctrlKey || e.metaKey) return;");
    expect(page).toContain("useAnchorNumberKeys(");
  });
});
