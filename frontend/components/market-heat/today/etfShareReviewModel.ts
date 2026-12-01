import type { EtfShareHuijinPoint, EtfShareReviewResponse, EtfShareThemeRow } from "@/types";

/** ETF 份额复盘（2026-11-05 P1）纯函数：缺档一律显示「缺档」，绝不渲染成 0。 */
export function fmtFlow(value: number | null | undefined, unit = "亿"): string {
  if (value == null || Number.isNaN(value)) return "缺档";
  return `${value >= 0 ? "+" : "-"}${Math.abs(value).toFixed(1)}${unit}`;
}

export function fmtDate(compact: string | null | undefined): string {
  if (!compact || compact.length !== 8) return "--";
  return `${compact.slice(0, 4)}-${compact.slice(4, 6)}-${compact.slice(6)}`;
}

export interface ReviewBanner {
  tone: "warn" | "neutral";
  text: string;
}

export function reviewBanner(data: EtfShareReviewResponse): ReviewBanner | null {
  if (data.status === "unavailable") {
    return { tone: "warn", text: `ETF份额暂不可用：${data.detail || "无归档"}` };
  }
  if (data.stale) {
    return { tone: "warn", text: `当日缺档，显示最新完整日 ${fmtDate(data.trade_date)}` };
  }
  const gaps = data.gaps?.length ?? 0;
  if (data.status === "partial" || gaps > 0) {
    return { tone: "warn", text: `回填区间有 ${gaps} 个缺档日，跨缺档的窗口不计数` };
  }
  return null;
}

export function themeRowLabel(row: EtfShareThemeRow): { title: string; sector: string; mapped: boolean } {
  return {
    title: row.index_name || "未映射指数",
    sector: row.sector || "未归板块",
    mapped: row.index_code != null,
  };
}

export function huijinChart(series: EtfShareHuijinPoint[], lastN: number) {
  const points = series.slice(-lastN);
  return {
    dates: points.map((p) => `${p.trade_date.slice(4, 6)}-${p.trade_date.slice(6)}`),
    flows: points.map((p) => p.flow_share_yi),
    levels: points.map((p) => p.index_level),
  };
}

export function huijinSummary(huijin: NonNullable<EtfShareReviewResponse["huijin"]>) {
  const last = huijin.series.at(-1);
  const lastLevel = [...huijin.series].reverse().find((p) => p.index_level != null);
  return {
    level: lastLevel?.index_level != null ? lastLevel.index_level.toFixed(1) : "缺档",
    lastFlow: fmtFlow(last?.flow_share_yi, "亿份"),
    lastAmt: fmtFlow(last?.flow_amt_yi),
  };
}
