import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

import {
  pctText,
  pctTone,
  yiText,
  seatDisplayName,
} from "@/components/StockDragonTigerPanel";
import type { DragonTigerSeat } from "@/types";

// 个股复盘「龙虎榜」第四选项卡（9/5）：数据来自每日自动落库的
// Tushare top_list/top_inst，席位归因与 T+1/T+3 已在后端回填。
describe("stock dragon tiger display helpers", () => {
  it("formats percentages with sign, keeping null as --", () => {
    expect(pctText(null)).toBe("--");
    expect(pctText(undefined)).toBe("--");
    expect(pctText(3.656)).toBe("+3.66%");
    expect(pctText(-0.5)).toBe("-0.50%");
    expect(pctText(0)).toBe("0.00%");
  });

  it("tones by A-share convention: up red, down green, unknown muted", () => {
    expect(pctTone(1.2)).toContain("text-rose-600");
    expect(pctTone(-1.2)).toContain("text-emerald-600");
    expect(pctTone(null)).toBe("text-slate-400");
  });

  it("formats 亿元 amounts with sign for net figures", () => {
    expect(yiText(null)).toBe("--");
    expect(yiText(17.04)).toBe("+17.04亿");
    expect(yiText(-3.5)).toBe("-3.50亿");
  });

  it("prefers the attributed seat profile name over the raw branch name", () => {
    const withProfile = {
      seat: "华鑫证券有限责任公司上海分公司",
      appearances: 2,
      first_date: "2026-08-01",
      last_date: "2026-09-01",
      total_buy_yi: 1,
      total_sell_yi: 0,
      total_net_yi: 1,
      periods: ["当日榜"],
      latest_behavior: "净买入",
      profile: {
        key: "quant-huaxin",
        name: "华鑫量化通道观察",
        tier: "量化观察",
        confidence: "中",
        note: "华鑫多分支为量化通道常用，观察量化参与度",
      },
    } satisfies DragonTigerSeat;
    const withoutProfile: DragonTigerSeat = {
      ...withProfile,
      seat: "沪股通专用",
      profile: null,
    };
    expect(seatDisplayName(withProfile)).toBe("华鑫量化通道观察");
    expect(seatDisplayName(withoutProfile)).toBe("沪股通专用");
  });
});

// 接线锁：第四选项卡入口 + 面板数据通道 + 空态口径文案
describe("stock dragon tiger wiring", () => {
  const workspace = readFileSync(
    new URL("../components/StockWorkspace.tsx", import.meta.url),
    "utf8",
  );
  const panel = readFileSync(
    new URL("../components/StockDragonTigerPanel.tsx", import.meta.url),
    "utf8",
  );
  const api = readFileSync(new URL("../lib/api.ts", import.meta.url), "utf8");

  it("workspace adds the fourth analysis tab rendering the panel", () => {
    expect(workspace).toContain('"strength" | "news" | "health" | "dragon"');
    expect(workspace).toContain('setAnalysisTab("dragon")');
    expect(workspace).toContain("上榜历史与席位动向");
    expect(workspace).toContain("<StockDragonTigerPanel symbol={symbol} name={name}");
  });

  it("panel fetches via getStockDragonTiger and guards stale responses", () => {
    expect(panel).toContain("getStockDragonTiger(symbol)");
    expect(panel).toContain("let alive = true");
  });

  it("panel keeps the empty-state disclosure caveat", () => {
    expect(panel).toContain("席位未上榜不代表没有游资动作");
    expect(panel).toContain("公开市场常用归因");
  });

  it("api client targets the per-stock dragon-tiger endpoint", () => {
    expect(api).toContain("/api/stocks/${encodeURIComponent(symbol)}/dragon-tiger");
  });
});
