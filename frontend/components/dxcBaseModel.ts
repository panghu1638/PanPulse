// 打新底仓面板纯逻辑：默认排序、区间文案与行业过滤（供单测直接 import）。
// 数据语义见后端 dxc_screener 模块头——观察清单非指令，不做截面替代。
import type { DxcChangeItem, DxcRow } from "@/types";

export type DxcViewMode = "pool";
export type DxcSortKey = "dv" | "pe" | "pb" | "mv_yi" | "pe_pct" | "pb_pct" | "dv_pct";
export type DxcSortDirection = "asc" | "desc";
export type DxcZone = NonNullable<DxcRow["cheap_zone"]>;

export const DXC_VIEW_LABELS: Record<DxcViewMode, string> = {
  pool: "底仓池",
};

export const DXC_ZONE_ORDER: Record<DxcZone, number> = {
  buy: 0,
  hold: 1,
  rich: 2,
  insufficient: 3,
};

export const DXC_ZONE_LABELS: Record<DxcZone, string> = {
  buy: "买入区",
  hold: "持有区",
  rich: "高估区",
  insufficient: "历史不足",
};

export function viewLabel(view: string): string {
  return DXC_VIEW_LABELS[view as DxcViewMode] ?? view;
}

export function zoneLabel(zone: DxcRow["cheap_zone"]): string {
  return zone == null ? "数据缺失" : (DXC_ZONE_LABELS[zone] ?? "数据缺失");
}

export function tierLabel(tier: string): string {
  return tier === "core" ? "千亿" : "百亿";
}

export function marketLabel(market: string): string {
  return market === "sh" ? "沪" : "深";
}

export const SH_YUAN_PER_LOT = 10000;
export const SZ_YUAN_PER_LOT = 5000;

export interface LotAllocation {
  shMvWan: number;
  szMvWan: number;
  shPerStockWan: number | null;
  szPerStockWan: number | null;
}

export function lotAllocation(
  targetLots: number,
  shCount: number,
  szCount: number,
): LotAllocation {
  const lots = Math.max(0, Math.round(targetLots));
  const shMvWan = lots * (SH_YUAN_PER_LOT / 10000);
  const szMvWan = lots * (SZ_YUAN_PER_LOT / 10000);
  const round1 = (v: number) => Math.round(v * 10) / 10;
  return {
    shMvWan,
    szMvWan,
    shPerStockWan: shCount > 0 ? round1(shMvWan / shCount) : null,
    szPerStockWan: szCount > 0 ? round1(szMvWan / szCount) : null,
  };
}

export function valuationScore(r: DxcRow): number | null {
  if (r.cheap_zone === "insufficient" || r.cheap_zone == null) return null;
  return r.cyclical ? r.pb_pct : (r.pe_pct == null || r.pb_pct == null ? null : Math.max(r.pe_pct, r.pb_pct));
}

export function changeText(c: DxcChangeItem): string {
  const dir = c.direction === "in" ? "新进" : "移出";
  return `${viewLabel(c.view)}${dir} ${c.name || c.symbol}`;
}

export function changeTone(direction: string): string {
  return direction === "in" ? "dxc-tone-in" : "dxc-tone-out";
}

/**
 * 池间硬事件「原因」列文案（P1-4 2026-12-09）：后端 detail 是枚举码
 * （hard_exit_reason：name_changed_st / dividend_shrinking），表格里不能裸露英文码。
 * 未登记的码原样透出（不吞不猜），空值统一「—」。
 */
export function hardEventDetailLabel(detail: string | null | undefined): string {
  if (!detail) return "—";
  switch (detail) {
    case "name_changed_st":
      return "变更为 ST / 退市风险";
    case "dividend_shrinking":
      return "分红缩水（低于前3年均值70%）";
    default:
      return detail;
  }
}

export interface DxcDividendQualityBadge {
  label: string;
  tone: "warn" | "good";
  title: string;
}

/**
 * 分红质量角标（P1-6 2026-12-09）：只认后端三态里的 special（警示）与 growing（正面）。
 * special 与 growing 同时出现时警示优先；shrinking 由池间硬事件表负责，此处不出角标。
 * 其余（含缺档 null）返回 null——空白优于误导。
 */
export function dividendQualityBadge(
  row: Pick<DxcRow, "div_warning" | "div_note">,
): DxcDividendQualityBadge | null {
  if (row.div_warning === "special") {
    return {
      label: "特别分红",
      tone: "warn",
      title: "近12个月实付分红显著高于前3年均值，需核实股息持续性",
    };
  }
  if (row.div_note === "growing") {
    return {
      label: "分红成长",
      tone: "good",
      title: "最新完整年分红高于前3年均值2倍",
    };
  }
  return null;
}

/** 默认排序：买入区在最前，再按自身估值分位升序；显式排序尊重用户选择。 */
export function sortDxcRows(
  rows: DxcRow[],
  sortKey: DxcSortKey | null,
  direction: DxcSortDirection = "desc",
): DxcRow[] {
  if (!sortKey) {
    return [...rows].sort((a, b) =>
      zoneOrder(a.cheap_zone) - zoneOrder(b.cheap_zone) ||
      (valuationScore(a) ?? Infinity) - (valuationScore(b) ?? Infinity) ||
      a.symbol.localeCompare(b.symbol),
    );
  }
  return [...rows].sort((a, b) => {
    const valA = a[sortKey] ?? (direction === "asc" ? Infinity : -Infinity);
    const valB = b[sortKey] ?? (direction === "asc" ? Infinity : -Infinity);
    if (valA === valB) return 0;
    return direction === "asc" ? (valA < valB ? -1 : 1) : (valA > valB ? -1 : 1);
  });
}

function zoneOrder(zone: DxcRow["cheap_zone"]): number {
  return zone == null ? DXC_ZONE_ORDER.insufficient + 1 : DXC_ZONE_ORDER[zone];
}

export function getIndustryStats(rows: DxcRow[]): Array<{ industry: string; count: number }> {
  const map = new Map<string, Set<string>>();
  for (const r of rows) {
    if (!r.industry) continue;
    if (!map.has(r.industry)) map.set(r.industry, new Set());
    map.get(r.industry)!.add(r.symbol);
  }
  return Array.from(map.entries())
    .map(([industry, symbols]) => ({ industry, count: symbols.size }))
    .sort((a, b) => b.count - a.count || a.industry.localeCompare(b.industry, "zh-CN"));
}

export function filterDxcRows(rows: DxcRow[], industry: string | null): DxcRow[] {
  if (!industry) return rows;
  return rows.filter((r) => r.industry === industry);
}
