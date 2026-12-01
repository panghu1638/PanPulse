"use client";

import type { DisciplineAssessment } from "@/lib/discipline";
import type { NextAction } from "@/types";

function Metric({ label, value, tone }: { label: string; value: string; tone?: "danger" | "safe" }) {
  return (
    <div className="analytics-metric">
      <span>{label}</span>
    <strong className={tone === "danger" ? "risk-danger-text" : tone === "safe" ? "risk-safe-text" : ""}>{value}</strong>
    </div>
  );
}

function formatCapital(value: number) {
  if (value >= 10000) return `${(value / 10000).toFixed(value % 10000 === 0 ? 0 : 1)}万`;
  return `${value.toFixed(0)}元`;
}

export default function DisciplineCard({
  assessment,
  currentAction,
  onApplyRecommendation,
}: {
  assessment: DisciplineAssessment;
  currentAction?: NextAction;
  onApplyRecommendation?: (action: NextAction) => void;
}) {
  const hasIssues = assessment.issues.length > 0;
  const canApply = ["buy", "add", "hold", "reduce", "sell"].includes(assessment.recommendation.action)
    && currentAction !== assessment.recommendation.action;

  return (
    <section className={`tool-panel p-0 overflow-hidden discipline-panel ${assessment.blockingCount ? "has-blocks" : ""}`}>
      <header className="panel-header">
        <div>

          <div className="flex flex-wrap items-center gap-2 mt-1">
            <h2 className="section-title">交易纪律</h2>
            <span className="phase-tag">{assessment.marketPhase}</span>
          </div>
        </div>
        <div className="text-right">
          <span className="stat-label">当前结论</span>
          <strong className={assessment.blockingCount ? "risk-danger-text" : hasIssues ? "risk-warning-text" : "risk-safe-text"}>
            {assessment.blockingCount ? `${assessment.blockingCount} 项禁止条件` : hasIssues ? "需要补全" : "计划合规"}
          </strong>
        </div>
      </header>

      <div className={`discipline-recommendation ${assessment.recommendation.tone}`}>
        <div>
          <span>下一步建议</span>
          <strong>{assessment.recommendation.label}</strong>
          <p>{assessment.recommendation.detail}</p>
        </div>
        {canApply && onApplyRecommendation && (
          <button type="button" onClick={() => onApplyRecommendation(assessment.recommendation.action)}>
            采用建议
          </button>
        )}
      </div>

      <div className="grid grid-cols-2 md:grid-cols-3 xl:grid-cols-6 gap-px bg-gray-200 border-b border-gray-200">
        <Metric label="单票仓位上限" value={`${assessment.singlePositionLimitPct}%`} />
        <Metric label="当前标的投入" value={formatCapital(assessment.currentCapitalYuan)} />
        <Metric label="已记录总投入" value={formatCapital(assessment.totalCapitalYuan)} />
        <Metric label="持有交易日" value={assessment.holdingTradingDays == null ? "--" : `${assessment.holdingTradingDays}天`} />
        <Metric
          label="建议单票仓位"
          value={assessment.recommendedPositionPct == null ? "--" : `≤ ${assessment.recommendedPositionPct.toFixed(1)}%`}
        />
        <Metric label="预计止损金额" value={assessment.estimatedLossYuan == null ? "--" : formatCapital(assessment.estimatedLossYuan)} />
      </div>

      {assessment.positionCapReason ? (
        <p className="discipline-position-cap-reason">{assessment.positionCapReason}</p>
      ) : null}

      {hasIssues ? (
        <div className="discipline-list">
          {assessment.issues.map((issue) => (
            <div className={`discipline-issue ${issue.severity === "block" ? "blocking" : "warning"}`} key={issue.code}>
              <span>{issue.severity === "block" ? "禁止" : "补全"}</span>
              <div>
                <b>{issue.title}</b>
                <p>{issue.detail}</p>
              </div>
            </div>
          ))}
        </div>
      ) : (
        <div className="px-4 md:px-5 py-4 text-sm text-emerald-700 bg-emerald-50">当前计划没有触发纪律冲突。</div>
      )}
    </section>
  );
}
