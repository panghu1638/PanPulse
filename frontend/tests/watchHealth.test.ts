import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

import {
  conclusionVotesText,
  flowDayRows,
  holdingDaysText,
  layerMissingText,
  positionStatsText,
  sentimentText,
  verdictText,
} from "@/components/watch/watchHealth";
import type { PositionVerdictStats, WatchHealthFlowDay, WatchVerdict } from "@/types";

/** 体检面板（2026-11-10 P1）：五层证据只摆事实；缺档显式；不轮询。 */

const day = (date: string, main_net: number, float_pct: number | null, live = false): WatchHealthFlowDay => ({
  date, main_net, float_pct, live,
});

describe("资金三日", () => {
  it("末日为盘中实时：按 前天/昨天/今天·盘中 标注", () => {
    const rows = flowDayRows([
      day("2026-11-06", -3e7, -0.6), day("2026-11-07", -5e7, -1.0), day("2026-11-10", 1e7, 0.2, true),
    ]);
    expect(rows.map((r) => r.label)).toEqual(["前天", "昨天", "今天·盘中"]);
    expect(rows[0].amount).toBe("-0.30亿");
    expect(rows[0].pct).toBe("-0.60%");
    expect(rows[2].amount).toBe("+0.10亿");
  });

  it("末日不是盘中（收盘后/非交易日）：按日期标注，不冒充今天", () => {
    const rows = flowDayRows([day("2026-11-06", 1e7, null), day("2026-11-07", -1e7, null)]);
    expect(rows.map((r) => r.label)).toEqual(["11-06", "11-07"]);
    expect(rows[0].pct).toBe("--");
  });
});

describe("各层文案", () => {
  it("缺档显式写出原因", () => {
    expect(layerMissingText({ status: "missing", reason: "大盘源断" })).toBe("缺档 · 大盘源断");
    expect(layerMissingText({ status: "missing", reason: "" })).toBe("缺档");
  });

  it("持有天数超上限要标出", () => {
    expect(holdingDaysText(3, 2)).toBe("3 / 2 日（超期）");
    expect(holdingDaysText(1, 2)).toBe("1 / 2 日");
    expect(holdingDaysText(null, 2)).toBe("-- / 2 日");
  });

  it("判词全文：标签 + 各票", () => {
    const verdict: WatchVerdict = {
      verdict: "flat", votes: { vwap: -1, volume: 0, sector: null }, branch: "normal", hhmm: "10:30", price: 10,
    };
    expect(verdictText(verdict)).toBe("未拉升 · 均价− 量价0 板块?");
    expect(verdictText(null)).toBe("非交易时段，未判");
    expect(verdictText({ ...verdict, verdict: "dump", branch: "pullback", votes: { flow: -1 } })).toBe("疑似出货 · 资金−");
    expect(verdictText({ ...verdict, verdict: "washout", branch: "pullback", votes: {} })).toBe("疑似洗盘(已降级)");
  });

  it("情绪：系数 + 原因；缺档不臆造", () => {
    expect(sentimentText({ available: true, factor: 0.5, factor_reasons: ["退潮"] })).toBe("情绪系数 0.5 · 退潮");
    expect(sentimentText({ available: true, factor: 1, factor_reasons: [] })).toBe("情绪系数 1");
    expect(sentimentText({ available: true, trade_date: "2026-11-10", factor: 1, factor_reasons: [] }))
      .toBe("情绪系数 1（11-10 收档）");
    expect(sentimentText({ available: false, reason: "情绪日档缺失" })).toBe("情绪缺档 · 情绪日档缺失");
  });
});

describe("持仓结论（2026-11-11 P3）", () => {
  it("四层投票文案", () => {
    expect(conclusionVotesText({ intraday: -1, flow: 0, sector: null, market: 0 })).toBe("分时− 资金0 板块? 大盘0");
  });

  const group = (n: number, days: number, t1: number | null, t3: number | null) => ({
    n, days, mean_t1_net: t1, mean_t3_net: t3,
  });

  it("战绩：样本不足时只报计数与均值，标明门槛", () => {
    const stats: PositionVerdictStats = {
      groups: { exit: group(3, 2, -1.2, null), hold: group(0, 0, null, null) },
      min_days: 50, cost_pct: 0.3, verdict: "样本不足",
    };
    expect(positionStatsText(stats))
      .toBe("减/清 n=3（2日）T+1净-1.20% T+3净-- · 持有 无样本（样本不足，各组需≥50交易日；扣往返0.3%）");
  });

  it("战绩：达门槛附区间", () => {
    const stats: PositionVerdictStats = {
      groups: {
        exit: { ...group(80, 55, -0.8, -1.5), ci_t1: [-1.2, -0.4] },
        hold: { ...group(90, 60, 0.3, 0.6), ci_t1: [-0.1, 0.7] },
      },
      min_days: 50, cost_pct: 0.3, verdict: "已达样本门槛",
    };
    expect(positionStatsText(stats)).toBe(
      "减/清 n=80（55日）T+1净-0.80% [-1.20, -0.40] T+3净-1.50% · 持有 n=90（60日）T+1净+0.30% [-0.10, +0.70] T+3净+0.60%（扣往返0.3%）",
    );
    expect(positionStatsText(null)).toBe("结论战绩暂不可用");
  });
});

describe("面板结构约束", () => {
  const read = (path: string) => readFileSync(new URL(path, import.meta.url), "utf8");

  it("面板只在打开时读一次，不裸 setInterval", () => {
    const panel = read("../components/watch/WatchHealthPanel.tsx");
    expect(panel).toContain("getWatchHealth");
    expect(panel).not.toContain("setInterval");
  });

  it("盯单页行操作区有体检入口", () => {
    const page = read("../components/watch/WatchlistMonitorPage.tsx");
    expect(page).toContain("setHealthStock(row)");
    expect(page).toContain("<WatchHealthPanel");
  });
});
