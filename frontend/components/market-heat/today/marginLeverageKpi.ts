import type { MarketOverview } from "@/types";

export type MarginLeverageRisk = MarketOverview["margin_leverage_risk"];

export interface MarginLeverageKpiView {
  value: string;
  detail: string;
  tone: "down" | "warn" | "neutral";
  source: string;
}

/** M3（2026-11-04，总览全局优化）：两融杠杆 KPI 视图（01 区 KPI 第 6 格）。
 *  数据后端已下发（data.margin_leverage_risk）；这里只展示，
 *  不参与任何闸值/纪律判定（宪法：纪律堤坝链不许被展示层反向影响）。 */
export function buildMarginLeverageKpi(risk: MarginLeverageRisk): MarginLeverageKpiView {
  const tone: MarginLeverageKpiView["tone"] =
    risk.risk_level === "defense" ? "down"
    : risk.risk_level === "watch" ? "warn"
    : "neutral";
  const complete = risk.latest_complete_trade_date;
  const source = complete && complete !== risk.trade_date
    ? `最新完整日 ${complete}`
    : `数据日 ${risk.trade_date}`;
  if (risk.status === "unavailable") {
    return { value: "--", detail: "两融数据暂不可用", tone, source };
  }
  const balance = risk.financing_balance_yi;
  const change = risk.financing_balance_change_yi;
  const detail = [
    `融资余额 ${balance == null ? "--" : `${balance.toFixed(0)}亿`}`,
    `较前日 ${change == null ? "--" : `${change > 0 ? "+" : ""}${change.toFixed(1)}亿`}`,
    risk.relation_label || "--",
  ].join(" · ") + (risk.status === "partial" && risk.coverage_label ? ` · ${risk.coverage_label}` : "");
  return { value: risk.risk_label || "--", detail, tone, source };
}
