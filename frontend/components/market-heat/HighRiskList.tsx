"use client";

import { highRiskReasonText } from "@/lib/openingDashboard";
import type { OpeningHighRiskStock } from "@/types";
import PickableStockName from "./PickableStockName";

/**
 * 断板高危名单列表（2026-08-30 抽共享）：总览开盘面板（归档口径）与
 * 盘中节奏页炸板预警面板（live 口径）共用同一渲染；两份数据结构同形
 * （OpeningHighRiskStock），阈值文案在 lib/openingDashboard.ts 与后端同源。
 */
export default function HighRiskList({
  stocks,
  loading = false,
  emptyText,
  onPickStock,
}: {
  stocks: OpeningHighRiskStock[];
  loading?: boolean;
  emptyText?: string;
  /** ↗ 直达个股复盘（总览嵌入时传入；盘中页嵌入不传零视觉变化） */
  onPickStock?: (symbol: string, name: string) => void;
}) {
  if (stocks.length === 0) {
    return (
      <div className="od-risk-empty">
        {loading ? "正在读取实时池…" : (emptyText ?? "当前连板梯队无断板高危票（换手/开板均在阈值内）")}
      </div>
    );
  }
  return (
    <ul className="od-risk-list">
      {stocks.map((s) => (
        <li key={s.ts_code} className="od-risk-item">
          <span className="od-risk-streak">{s.streak}板</span>
          <div className="od-risk-main">
            <div className="od-risk-title">
              <strong>
                <PickableStockName name={s.name || s.ts_code} tsCode={s.ts_code} onPickStock={onPickStock} />
              </strong>
              <em>{s.industry}</em>
            </div>
            <div className="od-risk-meta">
              换手{s.turnover_rate == null ? "—" : `${s.turnover_rate.toFixed(1)}%`}
              {" · "}
              {s.circ_mv_yi == null ? "市值—" : `${s.circ_mv_yi.toFixed(0)}亿`}
              {" · "}
              {s.open_count == null ? "开板—" : `开板${s.open_count}次`}
              {s.first_limit_time ? ` · 首封${s.first_limit_time}` : ""}
            </div>
          </div>
          <span className="od-risk-reasons">{highRiskReasonText(s.reasons)}</span>
        </li>
      ))}
    </ul>
  );
}
