"use client";

/** 风险与失效提示层：常显状态条 + 四源时间对齐披露。禁止缺数据时显示「正常」。 */
import type { LinkageFundRadarResponse, LinkageRiskWarning } from "@/types";

const SOURCE_LABELS: { key: keyof LinkageFundRadarResponse["source_time"]; label: string }[] = [
  { key: "market", label: "盘面" },
  { key: "sector_fund", label: "板块资金" },
  { key: "stock_fund", label: "个股资金" },
  { key: "board_member", label: "成分映射" },
];

function sourceDay(value: string | null | undefined): string {
  return value ? value.slice(0, 10) : "";
}

export default function LinkageRiskBar({
  warnings,
  sourceTime,
}: {
  warnings: LinkageRiskWarning[];
  sourceTime: LinkageFundRadarResponse["source_time"];
}) {
  const days = SOURCE_LABELS.map(({ key }) => sourceDay(sourceTime[key])).filter(Boolean);
  const uniqueDays = new Set(days);
  const timeAligned = uniqueDays.size <= 1 && days.length > 0;
  return (
    <section id="linkage-risk-notes" className="lfr-risk-bar" aria-label="风险与失效提示层">
      <div className="lfr-risk-head">
        {/* 口径/数据日/as_of 已由钻探面板 summary 单源披露（2026-11-03 去重） */}
        <b>风险与失效提示</b>
      </div>
      <ul className="lfr-risk-list">
        {warnings.length === 0 ? (
          <li className="lfr-risk-item lfr-level-warn">本层无输出即异常：未收到任何风险披露时不应视为「资金完整」。</li>
        ) : (
          warnings.map((warning, index) => (
            <li
              key={`${warning.code}-${index}`}
              className={`lfr-risk-item ${warning.level === "warn" ? "lfr-level-warn" : "lfr-level-info"}`}
            >
              <span className="lfr-risk-code">{warning.code}</span>
              {warning.message}
            </li>
          ))
        )}
      </ul>
      <div className={`lfr-time-line${timeAligned ? "" : " lfr-time-mismatch"}`}>
        <span className="lfr-metric-label">数据时间对齐（铁律：四源同日）</span>
        {SOURCE_LABELS.map(({ key, label }) => (
          <span key={key} className="lfr-time-chip" title={`${label} source_time`}>
            {label} {sourceTime[key] || "缺数据"}
          </span>
        ))}
      </div>
    </section>
  );
}
