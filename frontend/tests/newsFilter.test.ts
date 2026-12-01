import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

const panel = readFileSync(new URL("../components/RealtimeNewsPanel.tsx", import.meta.url), "utf8");

describe("focused realtime news", () => {
  it("renders only the focused feed with rule evidence", () => {
    expect(panel).toContain("符合规则的重点信息");
    expect(panel).toContain("item.matched_entities");
    expect(panel).toContain("item.matched_signals");
    expect(panel).toContain("!item.matched_entities.includes(keyword)");
    expect(panel).toContain("当前暂无符合规则的重点快讯");
  });

  it("turns directly named A-share companies into workspace jump chips", () => {
    expect(panel).toContain("item.stock_hits");
    expect(panel).toContain("news-stock-tag");
    expect(panel).toContain("onPickStock?.(hit.ts_code, hit.name)");
    expect(panel).toContain("点击进个股复盘工作区");
  });

  it("renders eastmoney board chips through the in-page drill callback and filters by day", () => {
    expect(panel).toContain("item.board_hits");
    expect(panel).toContain("news-board-tag");
    // 2026-10-02 阶段 1：板块片改同页回调直达（onPickSector → 主页 state 下钻），
    // 不再整页刷新 /?sector=…#decision-workbench；家族回退语义经回调参数保留
    expect(panel).toContain("onPickSector?.(hit.sector, hit.family)");
    expect(panel).toContain('key: "today", label: "今天"');
    expect(panel).toContain('key: "7d", label: "近7天"');
    expect(panel).toContain("withinRange");
  });

  it("does not expose the raw feed or source switching", () => {
    expect(panel).not.toContain("source_options.map");
    expect(panel).not.toContain("selectedSources");
    expect(panel).not.toContain("全部快讯");
  });

  it("aligns automatic refresh with the backend cache", () => {
    expect(panel).toContain("60_000");
    expect(panel).toContain("RefreshCw");
  });
});
