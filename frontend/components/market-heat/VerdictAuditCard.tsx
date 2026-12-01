"use client";

import { memo, useMemo } from "react";
import type { MarketPulseDay } from "@/types";
import { buildVerdictAudit, verdictOutcomeLabel } from "./verdictAudit";

function VerdictAuditCard({
  days,
  loading,
  error,
}: {
  days: MarketPulseDay[];
  loading: boolean;
  error: string;
}) {
  const audit = useMemo(() => buildVerdictAudit(days), [days]);

  if (error || (loading && days.length === 0)) {
    return (
      <div className="verdict-audit-card">
        <div className="verdict-audit-head"><h3>大盘判词验收</h3></div>
        <div className="market-pulse-empty">{error || "正在核对历史判词..."}</div>
      </div>
    );
  }
  if (!audit.latest) return null;

  const latest = audit.latest;
  return (
    <div className="verdict-audit-card" aria-label="大盘判词验收">
      <div className="verdict-audit-head">
        
        <h3>大盘判词验收</h3>
        <em>用次日实际反馈校验前一日预案，规则引擎的可信度在这里量化</em>
        {audit.hitRatePct != null && (
          <b className={`verdict-audit-rate ${audit.hitRatePct >= 60 ? "good" : audit.hitRatePct < 45 ? "bad" : ""}`}>
            近{audit.records.length}日命中率 {audit.hitRatePct}%
            <small>命中{audit.hits} · 偏差{audit.misses} · 中性{audit.neutrals}</small>
          </b>
        )}
      </div>
      <div className="verdict-audit-latest">
        <div className="verdict-audit-plan">
          <span>{latest.planDate.slice(5)} 收盘预案</span>
          <strong>{latest.planLabel || "未留存"}</strong>
          {latest.planSource === "backfill" && <small>回溯估算（不含指数/杠杆闸门）</small>}
        </div>
        <div className="verdict-audit-arrow" aria-hidden="true">→</div>
        <div className="verdict-audit-actual">
          <span>{latest.resultDate.slice(5)} 实际反馈</span>
          <strong>
            溢价 {latest.premiumPct == null ? "--" : `${latest.premiumPct >= 0 ? "+" : ""}${latest.premiumPct.toFixed(2)}%`}
            {" · "}评分 {latest.score ?? "--"}
            {" · "}跌停 {latest.limitDown ?? "--"}
          </strong>
        </div>
        <div className={`verdict-audit-outcome outcome-${latest.outcome}`}>
          <strong>{verdictOutcomeLabel(latest.outcome)}</strong>
          <small>{latest.reason}</small>
        </div>
      </div>
      {audit.byPhase.length > 0 && (
        <div className="verdict-audit-phases">
          {audit.byPhase.map((entry) => (
            <span key={entry.phase} title={`${entry.phase} 判词命中 ${entry.hits} / ${entry.hits + entry.misses}`}>
              {entry.phase} <b>{entry.hitRatePct == null ? "--" : `${entry.hitRatePct}%`}</b>
              <small>{entry.hits}/{entry.hits + entry.misses}</small>
            </span>
          ))}
          {audit.backfillCount > 0 && (
            <em>含 {audit.backfillCount} 天回溯估算预案，命中率随每日实际留存逐步收敛</em>
          )}
        </div>
      )}
    </div>
  );
}

export default memo(VerdictAuditCard);
