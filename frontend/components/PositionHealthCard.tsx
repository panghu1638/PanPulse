"use client";

import type { PositionHealth } from "@/lib/positionHealth";
import type { Quote, Review } from "@/types";

import { signed } from "@/lib/format";

const formatPct = signed;

function formatMoney(value: number | null) {
  if (value == null) return "--";
  if (Math.abs(value) >= 100000000) return `${value > 0 ? "+" : ""}${(value / 100000000).toFixed(2)}亿`;
  if (Math.abs(value) >= 10000) return `${value > 0 ? "+" : ""}${(value / 10000).toFixed(1)}万`;
  return `${value > 0 ? "+" : ""}${value.toFixed(0)}元`;
}

function HealthMetric({ label, value, tone }: { label: string; value: string; tone?: "up" | "down" }) {
  return (
    <div className="analytics-metric">
      <span>{label}</span>
      <strong className={tone === "up" ? "text-up" : tone === "down" ? "text-down" : ""}>{value}</strong>
    </div>
  );
}

export default function PositionHealthCard({
  quote, review, health,
}: {
  quote: Quote;
  review: Review;
  health: PositionHealth;
}) {
  // 已了结的票按卖出价结算，不再有"现价 vs 成本"的浮盈亏——不该渲染持仓健康卡
  if (review.position_status === "exited") return null;
  if (review.holding_cost == null || review.holding_cost <= 0 || quote.close == null) return null;
  const logicLabel = review.logic_status === "invalid" ? "逻辑失效" : review.logic_status === "weakened" ? "逻辑弱化" : "逻辑有效";
  const riskTone = health.riskScore >= 60 ? "risk-danger-text" : health.riskScore >= 30 ? "risk-warning-text" : "risk-safe-text";

  return (
    <section className="tool-panel p-0 overflow-hidden">
      <header className="panel-header">
        <div>

          <div className="flex items-center gap-2 mt-1">
            <h2 className="section-title">持仓健康</h2>
            <span className="phase-tag">{logicLabel}</span>
          </div>
        </div>
        <div className="text-right">
          <span className="stat-label">风险分</span>
          <strong className={`text-xl font-mono ${riskTone}`}>{health.riskScore}<small className="text-xs text-gray-600 font-normal"> / 100</small></strong>
        </div>
      </header>

      <div className="grid grid-cols-2 md:grid-cols-4 xl:grid-cols-8 gap-px bg-gray-200 border-b border-gray-200">
        <HealthMetric label="持有成本" value={review.holding_cost.toFixed(2)} />
        <HealthMetric label="单票仓位" value={review.current_position == null ? "--" : `${review.current_position.toFixed(0)}%`} />
        <HealthMetric label="浮动收益" value={formatPct(health.unrealizedPct)} tone={(health.unrealizedPct ?? 0) >= 0 ? "up" : "down"} />
        <HealthMetric label="浮盈亏金额" value={formatMoney(health.unrealizedAmount)} tone={(health.unrealizedAmount ?? 0) >= 0 ? "up" : "down"} />
        <HealthMetric label="持有交易日" value={health.holdingDays == null ? "--" : `${health.holdingDays}天`} />
        <HealthMetric label="最高收益" value={formatPct(health.peakReturnPct)} tone={(health.peakReturnPct ?? 0) >= 0 ? "up" : "down"} />
        <HealthMetric label="高点回撤" value={formatPct(health.drawdownFromPeakPct)} tone="down" />
        <HealthMetric label="现价距防守价" value={formatPct(health.stopDistancePct)} tone={(health.stopDistancePct ?? 1) > 0 ? undefined : "down"} />
      </div>

      <div className="px-4 md:px-5 py-4 bg-gray-50">
        <span className="stat-label">智能摘要</span>
        <p className="text-sm leading-6 text-gray-700">{health.summary}</p>
      </div>
    </section>
  );
}
