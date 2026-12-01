"use client";

import { signed as signedPercent } from "@/lib/format";
import { indexRegimeBadge } from "@/lib/openingDashboard";
import type { StyleIndexComparison } from "@/types";

/**
 * 指数 MA20 regime 条（2026-08-30 抽共享）：总览判词区与盘中节奏页共用，
 * variant 只切头部文案与 5 日相对强弱高亮——盘中版看 regime 锚点（MA20 上下），
 * 盘中价以看盘软件为准（收盘口径）。
 */
export default function StyleIndexesStrip({
  indexes,
  variant = "overview",
}: {
  indexes: StyleIndexComparison[];
  variant?: "overview" | "intraday";
}) {
  if (indexes.length === 0) return null;
  const overview = variant === "overview";
  const relatives = indexes
    .map((item) => item.relative_5d)
    .filter((value): value is number => value != null);
  const best = relatives.length ? Math.max(...relatives) : null;
  const worst = relatives.length ? Math.min(...relatives) : null;
  return (
    <div
      className={`style-index-strip${overview ? "" : " od-live-idx"}`}
      aria-label={overview ? "指数环境与大小盘风格" : "指数环境（收盘口径）"}
    >
      <div className="style-index-head">
        <strong>{overview ? "指数环境 · MA20 位置" : "指数环境 · MA20"}</strong>
        <small>{overview ? "点位 · 当日涨跌 · 距MA20 · 5日相对上证悬停可见" : "收盘口径 · 盘中价以看盘软件为准"}</small>
      </div>
      <div className="style-index-cells">
        {indexes.map((item) => {
          const hasRegime = item.above_ma20 != null && item.pct_vs_ma20 != null;
          return (
            <div
              key={item.ts_code}
              className={[
                "style-index-cell",
                hasRegime ? (item.above_ma20 ? "is-above" : "is-below") : "",
                overview && item.relative_5d != null && item.relative_5d === best ? "best" : "",
                overview && item.relative_5d != null && item.relative_5d === worst ? "worst" : "",
              ].join(" ").trim()}
              title={`${item.name} 收 ${item.close ?? "—"} · MA20 ${item.ma20 ?? "—"} · 5日 ${signedPercent(item.pct_chg_5d)} · 相对上证 ${item.relative_5d == null ? "—" : signedPercent(item.relative_5d)}`}
            >
              <span>{item.name}</span>
              <b className="si-close">{item.close != null ? item.close.toFixed(0) : "—"}</b>
              <div className="si-row">
                <b className={item.pct_chg >= 0 ? "text-up" : "text-down"}>
                  {signedPercent(item.pct_chg)}
                </b>
                <small className={!hasRegime ? "" : item.above_ma20 ? "text-up" : "text-down"}>
                  {indexRegimeBadge(item)}
                </small>
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}
