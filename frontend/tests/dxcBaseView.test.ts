import { readFileSync } from "node:fs";
import { createElement } from "react";
import { act, create, type ReactTestRenderer } from "react-test-renderer";
import { afterEach, describe, expect, it, vi } from "vitest";
import DxcBaseView from "@/components/DxcBaseView";
import { getDxcBase } from "@/lib/api";
import {
  changeText,
  changeTone,
  filterDxcRows,
  getIndustryStats,
  lotAllocation,
  marketLabel,
  sortDxcRows,
  tierLabel,
  valuationScore,
  zoneLabel,
} from "@/components/dxcBaseModel";
import type { DxcRow } from "@/types";

vi.mock("@/lib/api", () => ({ getDxcBase: vi.fn(), refreshDxcBase: vi.fn() }));

let renderer: ReactTestRenderer | null = null;

afterEach(async () => {
  if (renderer) await act(async () => renderer!.unmount());
  renderer = null;
  vi.clearAllMocks();
});

function row(over: Partial<DxcRow> = {}): DxcRow {
  return {
    symbol: "600001", name: "甲银行", industry: "银行", tier: "broad",
    market: "sh",
    pe: 5, pb: 0.4, dv: 6, mv_yi: 200,
    pe_pct: 20, pb_pct: 10, dv_pct: 70, spread: 4,
    cheap_zone: "hold", cyclical: false,
    ...over,
  };
}

describe("dxc cheapness model", () => {
  it("sorts buy zone first and insufficient last, then valuation score ascending", () => {
    const rows = [
      row({ symbol: "600003", cheap_zone: "rich", pb_pct: 5 }),
      row({ symbol: "600004", cheap_zone: "insufficient" }),
      row({ symbol: "600002", cheap_zone: "buy", pe_pct: 30, pb_pct: 10 }),
      row({ symbol: "600001", cheap_zone: "buy", pe_pct: 15, pb_pct: 10 }),
      row({ symbol: "600005", cheap_zone: "hold", pe_pct: 40, pb_pct: 35 }),
    ];
    expect(sortDxcRows(rows, null).map((r) => r.symbol)).toEqual([
      "600001", "600002", "600005", "600003", "600004",
    ]);
  });

  it("uses PB only for cyclicals and max(PE,PB) for non-cyclicals", () => {
    expect(valuationScore(row({ cheap_zone: "insufficient", pe_pct: 20, pb_pct: 20 }))).toBeNull();
    expect(valuationScore(row({ cheap_zone: null, pe_pct: 20, pb_pct: 20 }))).toBeNull();
    expect(valuationScore(row({ cyclical: true, pb_pct: 30, pe_pct: 5 }))).toBe(30);
    expect(valuationScore(row({ cyclical: false, pb_pct: 30, pe_pct: 15 }))).toBe(30);
  });

  it("renders zones and tiers without action language", () => {
    expect(zoneLabel("buy")).toBe("买入区");
    expect(zoneLabel("insufficient")).toBe("历史不足");
    expect(zoneLabel(null)).toBe("数据缺失");
    expect(tierLabel("core")).toBe("千亿");
    expect(tierLabel("broad")).toBe("百亿");
    expect(marketLabel("sh")).toBe("沪");
    expect(marketLabel("sz")).toBe("深");
  });

  it("renders pool hard events and keeps neutral tone", () => {
    expect(changeText({
      trade_date: "2026-10-24", view: "pool", symbol: "600001",
      name: "甲银行", direction: "out", detail: "dividend_shrinking",
    })).toBe("底仓池移出 甲银行");
    expect(changeTone("out")).toBe("dxc-tone-out");
  });

  it("filters industries and counts unique symbols", () => {
    const rows = [row(), row({ symbol: "600002", industry: "煤炭开采" })];
    expect(getIndustryStats(rows).map((r) => r.industry)).toEqual(["煤炭开采", "银行"]);
    expect(filterDxcRows(rows, "煤炭开采").map((r) => r.symbol)).toEqual(["600002"]);
  });

  it("still supports explicit numeric sorting", () => {
    const rows = [row({ dv: 5 }), row({ symbol: "600002", dv: 8 })];
    expect(sortDxcRows(rows, "dv", "desc")[0].symbol).toBe("600002");
  });

  it("places missing-zone rows after insufficient rows", () => {
    const rows = [
      row({ symbol: "600003", cheap_zone: null }),
      row({ symbol: "600004", cheap_zone: "insufficient" }),
      row({ symbol: "600002", cheap_zone: "hold" }),
    ];
    expect(sortDxcRows(rows, null).map((r) => r.symbol)).toEqual([
      "600002", "600004", "600003",
    ]);
  });

  it("preserves independent Shanghai and Shenzhen lot conversion", () => {
    const allocation = lotAllocation(10, 5, 4);
    expect(allocation.shMvWan).toBe(10);
    expect(allocation.szMvWan).toBe(5);
    expect(allocation.shPerStockWan).toBe(2);
    expect(allocation.szPerStockWan).toBe(1.3);
  });

  it("keeps null-zone rows visible under the all and industry filters", () => {
    const rows = [
      row({ symbol: "600001", industry: "银行", cheap_zone: null }),
      row({ symbol: "600002", industry: "煤炭", cheap_zone: "buy" }),
    ];
    expect(filterDxcRows(rows, null).map((item) => item.symbol)).toEqual(["600001", "600002"]);
    expect(filterDxcRows(rows, "银行").map((item) => item.symbol)).toEqual(["600001"]);
  });
});

describe("DxcBaseView source", () => {
  const src = readFileSync(new URL("../components/DxcBaseView.tsx", import.meta.url), "utf8");

  it("declares observatory status, explicitly not instructions", () => {
    expect(src).toContain("观察清单");
    expect(src).toContain("非买卖指令");
  });

  it("renders one pool table instead of two legacy views", () => {
    expect(src).toContain("统一底仓池");
    expect(src).not.toContain("简七清单");
    expect(src).not.toContain("高息低波");
  });

  it("shows KPI contract and bond-anchor degradation", () => {
    expect(src).toContain("池规模");
    expect(src).toContain("买入区");
    expect(src).toContain("中债 10 年");
    expect(src).toContain("下次重筛");
    expect(src).toContain("国债锚缺失");
    expect(src).toContain("只看估值分位");
  });

  it("keeps the lot calculator wired to unified-pool market counts", () => {
    expect(src).toContain("配号换算");
    expect(src).toContain("lotAllocation(lots, shCount, szCount)");
    expect(src).toContain("row.market === \"sh\"");
    expect(src).toContain("row.market === \"sz\"");
  });

  it("forwards symbol clicks and exports the whole panel", () => {
    expect(src).toContain("onPickStock(row.symbol, row.name)");
    expect(src).toContain("toPng");
    expect(src).toContain("data-dxc-no-export");
  });

  it("uses default cheapness sort and industry filtering", () => {
    expect(src).toContain("sortDxcRows(data?.pool ?? [], null)");
    expect(src).toContain("filterDxcRows");
    expect(src).toContain("dxc-filter-chip");
  });

  it("hides stale bond values and marks missing zones separately", async () => {
    vi.mocked(getDxcBase).mockResolvedValue({
      date: "2026-10-23",
      pool: [
        row({ cheap_zone: "insufficient", pe_pct: null, pb_pct: null }),
        row({ symbol: "600002", cheap_zone: null, pe_pct: null, pb_pct: null }),
      ],
      bond_y10: 1.64,
      bond_date: "2026-10-01",
      bond_stale: true,
      next_rescreen: "2027-05-01",
      changes: [],
    });
    await act(async () => {
      renderer = create(createElement(DxcBaseView));
    });
    const text = JSON.stringify(renderer?.toJSON());
    expect(text).toContain("国债锚已过期（超过 5 个交易日）");
    expect(text).not.toContain("1.64%");
    expect(text.match(/样本不足/g)).toHaveLength(1);
    expect(text.match(/数据缺失/g)?.length).toBeGreaterThanOrEqual(1);
  });

  it("allows DXC refresh to outlive the backend bond timeout", () => {
    const apiSource = readFileSync(new URL("../lib/api.ts", import.meta.url), "utf8");
    expect(apiSource).toContain('"POST", undefined, 360_000');
  });
});
