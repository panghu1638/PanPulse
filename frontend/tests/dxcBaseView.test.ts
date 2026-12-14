import { readFileSync } from "node:fs";
import { createElement } from "react";
import { act, create, type ReactTestInstance, type ReactTestRenderer } from "react-test-renderer";
import { afterEach, describe, expect, it, vi } from "vitest";
import DxcBaseView from "@/components/DxcBaseView";
import { getDxcBase, refreshDxcBase } from "@/lib/api";
import {
  changeText,
  changeTone,
  dividendQualityBadge,
  filterDxcRows,
  getIndustryStats,
  hardEventDetailLabel,
  lotAllocation,
  marketLabel,
  sortDxcRows,
  tierLabel,
  valuationScore,
  zoneLabel,
} from "@/components/dxcBaseModel";
import type { DxcBaseResponse, DxcChangeItem, DxcRow } from "@/types";

vi.mock("@/lib/api", () => ({ getDxcBase: vi.fn(), refreshDxcBase: vi.fn() }));

let renderer: ReactTestRenderer | null = null;

afterEach(async () => {
  if (renderer) await act(async () => renderer!.unmount());
  renderer = null;
  // reset 而非 clear：连带清掉未消费完的 *Once 队列，避免泄漏到下一条用例。
  vi.resetAllMocks();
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

function change(detail: string, over: Partial<DxcChangeItem> = {}): DxcChangeItem {
  return {
    trade_date: "2026-10-24", view: "pool", symbol: "600001", name: "甲银行",
    direction: "out", detail, ...over,
  };
}

function response(over: Partial<DxcBaseResponse> = {}): DxcBaseResponse {
  return {
    date: "2026-10-23",
    pool: [row()],
    bond_y10: 1.64,
    bond_date: "2026-10-01",
    bond_stale: false,
    next_rescreen: "2027-05-01",
    changes: [],
    ...over,
  };
}

/** 递归拼接测试实例下的全部文本节点。 */
function textOf(node: ReactTestInstance): string {
  return node.children.map((child) => (typeof child === "string" ? child : textOf(child))).join("");
}

function fullText(): string {
  return renderer?.toJSON() ? JSON.stringify(renderer!.toJSON()) : "";
}

async function mount(): Promise<void> {
  await act(async () => {
    renderer = create(createElement(DxcBaseView));
  });
}

async function click(label: string): Promise<void> {
  const button = renderer!.root
    .findAllByType("button")
    .find((node) => textOf(node) === label);
  if (!button) throw new Error(`button "${label}" not found`);
  await act(async () => {
    button.props.onClick();
  });
}

/** 按代码定位池表格行，返回其 12 个单元格的文本。 */
function poolRowCells(symbol: string): string[] {
  const tr = renderer!.root.findAllByType("tr").find((node) => textOf(node).includes(symbol));
  if (!tr) throw new Error(`row ${symbol} not found`);
  return tr.findAllByType("td").map(textOf);
}

const DIV_COL = 8;
const MV_COL = 11;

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

describe("dxc hard-event labels (P1-4)", () => {
  it("maps backend detail codes to Chinese and passes unknown codes through", () => {
    expect(hardEventDetailLabel("name_changed_st")).toBe("变更为 ST / 退市风险");
    expect(hardEventDetailLabel("dividend_shrinking")).toBe("分红缩水（低于前3年均值70%）");
    expect(hardEventDetailLabel("rescreen_in")).toBe("rescreen_in");
  });

  it("renders empty detail as a dash", () => {
    expect(hardEventDetailLabel("")).toBe("—");
    expect(hardEventDetailLabel(null)).toBe("—");
    expect(hardEventDetailLabel(undefined)).toBe("—");
  });
});

describe("dxc dividend quality badge (P1-6)", () => {
  it("flags special dividends as warn with the continuity caveat", () => {
    expect(dividendQualityBadge({ div_warning: "special", div_note: null })).toEqual({
      label: "特别分红",
      tone: "warn",
      title: "近12个月实付分红显著高于前3年均值，需核实股息持续性",
    });
  });

  it("flags growing dividends as good", () => {
    expect(dividendQualityBadge({ div_note: "growing" })).toEqual({
      label: "分红成长",
      tone: "good",
      title: "最新完整年分红高于前3年均值2倍",
    });
  });

  it("prefers the warning when both flags are present", () => {
    expect(dividendQualityBadge({ div_warning: "special", div_note: "growing" })?.label).toBe("特别分红");
  });

  it("returns null for shrinking, unknown codes and missing data", () => {
    // shrinking 由池间硬事件表负责，不出角标
    expect(dividendQualityBadge({ div_warning: "shrinking", div_note: null })).toBeNull();
    expect(dividendQualityBadge({ div_warning: null, div_note: null })).toBeNull();
    expect(dividendQualityBadge({})).toBeNull();
    expect(dividendQualityBadge({ div_warning: "unknown", div_note: "growing" })?.tone).toBe("good");
    expect(dividendQualityBadge({ div_note: "shrinking" })).toBeNull();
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

  it("scopes the badge and error-state styles inside the .dxc block", () => {
    const css = readFileSync(new URL("../app/globals.css", import.meta.url), "utf8");
    for (const selector of [".dxc-div-badge", ".dxc-div-badge-warn", ".dxc-div-badge-good", ".dxc-error", ".dxc-notice"]) {
      expect(css, selector).toContain(selector);
    }
  });

  it("hides stale bond values and marks missing zones separately", async () => {
    vi.mocked(getDxcBase).mockResolvedValueOnce({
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
    await mount();
    const text = fullText();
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

describe("DxcBaseView component behaviour (P1-4 / P1-6)", () => {
  it("renders null market cap as — instead of 0 and keeps rounded numbers otherwise", async () => {
    vi.mocked(getDxcBase).mockResolvedValueOnce(response({
      pool: [row({ symbol: "600001", mv_yi: null }), row({ symbol: "600002", name: "乙银行", mv_yi: 200.4 })],
    }));
    await mount();
    const nullCells = poolRowCells("600001");
    expect(nullCells).toHaveLength(12);
    expect(nullCells[MV_COL]).toBe("—");
    expect(nullCells[MV_COL]).not.toBe("0");
    expect(poolRowCells("600002")[MV_COL]).toBe("200");
  });

  it("renders null valuation metrics as — in the PE / PB / dividend columns", async () => {
    vi.mocked(getDxcBase).mockResolvedValueOnce(response({
      pool: [row({ pe: null, pb: null, dv: null, pe_pct: null, pb_pct: null, dv_pct: null })],
    }));
    await mount();
    const cells = poolRowCells("600001");
    expect(cells.slice(6, 9)).toEqual(["— / —", "— / —", "— / —"]);
  });

  it("renders special-dividend and growing badges in the dividend column with titles", async () => {
    vi.mocked(getDxcBase).mockResolvedValueOnce(response({
      pool: [
        row({ symbol: "600001", div_warning: "special" }),
        row({ symbol: "600002", name: "乙银行", div_note: "growing" }),
        row({ symbol: "600003", name: "丙银行", div_warning: "shrinking" }),
      ],
    }));
    await mount();
    const badges = renderer!.root
      .findAll((node) => typeof node.props.className === "string" && node.props.className.includes("dxc-div-badge"));
    expect(badges).toHaveLength(2);

    const warn = badges.find((node) => textOf(node) === "特别分红");
    expect(warn?.props.className).toBe("dxc-div-badge dxc-div-badge-warn");
    expect(warn?.props.title).toBe("近12个月实付分红显著高于前3年均值，需核实股息持续性");
    const good = badges.find((node) => textOf(node) === "分红成长");
    expect(good?.props.className).toBe("dxc-div-badge dxc-div-badge-good");
    expect(good?.props.title).toBe("最新完整年分红高于前3年均值2倍");

    expect(poolRowCells("600001")[DIV_COL]).toBe("6.0 / 70.0%特别分红");
    expect(poolRowCells("600002")[DIV_COL]).toBe("6.0 / 70.0%分红成长");
    // shrinking 不出角标（由池间硬事件表负责）
    expect(poolRowCells("600003")[DIV_COL]).toBe("6.0 / 70.0%");
  });

  it("shows a load-failure card with retry instead of the snapshot-missing card", async () => {
    vi.mocked(getDxcBase).mockRejectedValueOnce(new Error("底仓读数接口异常"));
    await mount();
    let text = fullText();
    expect(text).toContain("底仓读数加载失败");
    expect(text).toContain("底仓读数接口异常");
    expect(text).toContain("重试");
    expect(text).not.toContain("快照未生成");
    expect(text).not.toContain("统一底仓池");

    vi.mocked(getDxcBase).mockResolvedValueOnce(response());
    await click("重试");
    text = fullText();
    expect(text).not.toContain("底仓读数加载失败");
    expect(text).not.toContain("重试");
    expect(text).toContain("甲银行");
    expect(text).toContain("统一底仓池");
  });

  it("falls back to a generic message when the load error is not an Error", async () => {
    vi.mocked(getDxcBase).mockRejectedValueOnce("boom");
    await mount();
    const text = fullText();
    expect(text).toContain("底仓读数加载失败");
    expect(text).toContain("底仓读数接口暂时不可用");
    expect(text).not.toContain("boom");
    expect(text).not.toContain("快照未生成");
  });

  it("keeps existing rows and shows a notice when refresh rejects, clearing it on success", async () => {
    vi.mocked(getDxcBase).mockResolvedValueOnce(response());
    vi.mocked(refreshDxcBase).mockRejectedValueOnce(new Error("选股跟踪操作超时，请稍后重试"));
    await mount();
    expect(fullText()).not.toContain("刷新失败");

    await click("刷新");
    let text = fullText();
    expect(text).toContain("刷新失败，当前保留旧读数");
    expect(text).toContain("选股跟踪操作超时，请稍后重试");
    expect(poolRowCells("600001")).toHaveLength(12);
    expect(text).not.toContain("底仓读数加载失败");

    vi.mocked(refreshDxcBase).mockResolvedValueOnce({
      date: "2026-10-24", added: 1, total: 1,
      overview: response({ date: "2026-10-24", pool: [row({ symbol: "600009", name: "乙银行" })] }),
    });
    await click("刷新");
    text = fullText();
    expect(text).not.toContain("刷新失败");
    expect(text).toContain("乙银行");
    expect(text).not.toContain("甲银行");
    const snapshot = renderer!.root.findByProps({ className: "dxc-snapshot" });
    expect(textOf(snapshot)).toBe("快照 2026-10-24");
  });

  it("does not claim old readings are kept when refresh fails without any data", async () => {
    vi.mocked(getDxcBase).mockRejectedValueOnce(new Error("底仓读数接口异常"));
    vi.mocked(refreshDxcBase).mockRejectedValueOnce(new Error("刷新失败"));
    await mount();
    await click("刷新");
    const text = fullText();
    expect(text).toContain("底仓读数加载失败");
    expect(text).toContain("刷新失败，暂无可用读数");
    expect(text).not.toContain("当前保留旧读数");
  });

  it("renders hard-event reasons in Chinese and passes unknown codes through", async () => {
    vi.mocked(getDxcBase).mockResolvedValueOnce(response({
      changes: [
        change("dividend_shrinking", { symbol: "600001", name: "甲银行" }),
        change("name_changed_st", { symbol: "600002", name: "乙银行" }),
        change("rescreen_in", { symbol: "600003", name: "丙银行", direction: "in" }),
      ],
    }));
    await mount();
    const text = fullText();
    expect(text).toContain("分红缩水（低于前3年均值70%）");
    expect(text).toContain("变更为 ST / 退市风险");
    expect(text).toContain("rescreen_in");
    expect(text).not.toContain("dividend_shrinking");
    expect(text).not.toContain("name_changed_st");
  });
});
