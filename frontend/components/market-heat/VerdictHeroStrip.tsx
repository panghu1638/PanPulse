"use client";

import { memo } from "react";
import type { MarketVerdictResponse } from "@/types";
import { buildMarketReadout, sentimentPhases } from "./shared";
import type { VolumePriceState } from "@/types";
import VolumePriceStateStrip from "./VolumePriceStateStrip";

const PERMISSION_LABELS: Record<string, string> = {
  forbidden: "禁止新开仓",
  observe: "只观察",
  trial: "小仓试错",
  normal: "正常试仓",
};

function permissionLabel(p: string) {
  return PERMISSION_LABELS[p] || p;
}

function statValue(value: number | null, digits = 2, suffix = "%") {
  if (value == null) return "--";
  return `${value > 0 ? "+" : ""}${value.toFixed(digits)}${suffix}`;
}

function VerdictHeroStrip({
  verdict,
  readout,
  volumePriceState,
}: {
  verdict: MarketVerdictResponse | null;
  readout: ReturnType<typeof buildMarketReadout>;
  volumePriceState?: VolumePriceState | null;
}) {
  const headId = "verdict-hero-title";
  const head = (
    <div className="verdict-hero-head">
      <span className="market-heat-overline" id={headId}>
        情绪相位判词{verdict ? ` · ${verdict.trade_date}` : ""}
      </span>
      {verdict && (
        <small>{verdict.is_preview ? "盘中预亮 · 收盘 15:15 后确认" : "收盘口径 · 相位与姿态已确认"}</small>
      )}
    </div>
  );
  if (!verdict) {
    return (
      <>
        {head}
        <div className="verdict-hero-grid" aria-labelledby={headId} aria-label="大盘判词">
          <div className="verdict-card verdict-conclusion">
            <span>今日结论</span>
            <strong>{readout.verdict}</strong>
            <em>{readout.scope}</em>
            <p>大盘判词引擎暂不可用，仅展示收盘读数。</p>
          </div>
        </div>
      </>
    );
  }
  const permissionGates = verdict.permission_gates || [];
  const achievedGates = permissionGates.filter((gate) => gate.achieved === true).length;

  return (
    <>
      {head}
      <div className={`verdict-card verdict-hero-summary phase-${verdict.phase}`} aria-labelledby={headId}>
          <span>今日结论</span>
          <strong>{verdict.display_title || verdict.title}</strong>
          <div className="verdict-summary-badges">
            {verdict.effective_permission && (
              <small
                className={`verdict-permission-badge perm-${verdict.effective_permission}`}
                title={(verdict.permission_reasons || []).join("；") || undefined}
              >
                {/* D3（2026-11-04）：权限看判词卡只留权限词；「上限 X%」数字口径看闸卡
                    （闸实际限仓 = min(EXPOSURE_LIMITS, max_position_pct)×情绪系数，
                    与徽章后缀可不同数，同屏两数打架） */}
                {permissionLabel(verdict.effective_permission)}
              </small>
            )}
            {permissionGates.length > 0 && (
              <small className="verdict-gate-badge" title="MA20未站上时，阶梯四条全满足且杠杆非defense可替代解锁">
                仓位门槛 {achievedGates}/{permissionGates.length}
              </small>
            )}
          </div>
          <p>
            <strong>做：</strong>{verdict.display_action || verdict.action}
            <br />
            <strong>不做：</strong>{verdict.avoid || "--"}
          </p>
          <small className="verdict-phase-line">
            当前：{verdict.phase_label} · 持续{verdict.streak}日
            {(verdict.phase_flips_10d || 0) >= 5 ? ` · 近10日切换${verdict.phase_flips_10d}次，轮动反复，非趋势` : ""}
          </small>
          {/* 2026-12-09 方案 B：风险锚点与明日只验证三件事直嵌判词卡底栏，撤掉独立抽屉壳 */}
          <div className={`verdict-readout-inline${readout.repairFailed ? " warning" : ""}`} aria-label="风险与明日验证">
            <div>
              <span>风险锚点</span>
              <strong>{readout.riskNames.join(" · ") || "跌停风险较低"}</strong>
            </div>
            <div>
              <span>明日只验证三件事</span>
              <strong>{readout.verification}</strong>
            </div>
          </div>
      </div>
      <details className="verdict-evidence-drawer">
        <summary>判词依据 · 门槛明细/情绪条件/量价/战绩</summary>
        <div className="verdict-evidence-body">
          <div className="verdict-cycle-mini" aria-label="情绪相位轮转（冰点→修复→发酵→高潮→分歧→退潮）">
            {sentimentPhases.map((p) => (
              <span key={p.value} className={verdict.phase === p.value ? "active" : ""}>{p.label}</span>
            ))}
          </div>
          {(() => {
            const stat = verdict.transition_stats.find((t) => t.phase === verdict.phase);
            const top = stat?.next_distribution?.[0];
            if (!stat || !top || top.pct == null) return null;
            return (
              <small className="verdict-transition-line">
                历史规律：此相位后 {top.pct.toFixed(0)}% 转向{top.phase_label}（{stat.run_count} 段样本，相位迁移概率非涨跌预测）
              </small>
            );
          })()}
          <small>{verdict.emotion_subtitle || `交易姿态 ${verdict.posture}`}</small>
          {/* 占比只在这里出现一次（首屏不再重复）；emotion_subtitle 恒有值，
              写成 ||  回退会让占比整句消失，故单独一行 */}
          <small>上涨 {verdict.up_ratio.toFixed(0)}% / 下跌 {verdict.down_ratio.toFixed(0)}%</small>
          <small>{verdict.summary}</small>
          <small>{verdict.scope}</small>
          {verdict.combined_note && <small className="verdict-combined-note">{verdict.combined_note}</small>}
          {(() => {
            if (!permissionGates.length) return null;
            return (
            <ul className="verdict-unlock-list" aria-label="仓位门槛">
              <li className="verdict-gate-summary">
                <i aria-hidden="true">●</i>
                <span>仓位门槛</span>
                <em>
                  {permissionGates.filter((gate) => gate.achieved === true).length}/
                  {permissionGates.length}（MA20未站上时，阶梯四条全满足且杠杆非defense可替代解锁）
                </em>
              </li>
              {permissionGates.map((gate) => (
                <li key={gate.label} className={gate.achieved == null ? "na" : gate.achieved ? "ok" : "no"}>
                  <i aria-hidden="true">{gate.achieved == null ? "·" : gate.achieved ? "●" : "○"}</i>
                  <span>{gate.label}</span>
                  <em>{gate.current} / 目标{gate.target}</em>
                </li>
              ))}
            </ul>
            );
          })()}
          <ul className={`verdict-unlock-list ${verdict.is_preview ? "is-preview" : ""}`} aria-label="情绪转强条件">
            {verdict.unlock_conditions.map((cond) => (
              <li key={cond.label} className={cond.achieved == null ? "na" : cond.achieved ? "ok" : "no"}>
                <i aria-hidden="true">{cond.achieved == null ? "·" : cond.achieved ? "●" : "○"}</i>
                <span>{cond.label}</span>
                <em>{cond.current} / 目标{cond.target}</em>
              </li>
            ))}
          </ul>
          {verdict.is_preview && (
            <small className="verdict-preview-note">解锁灯为盘中口径预亮（跌停可翻板），收盘 15:15 后确认</small>
          )}
          <small className="verdict-regime-line">
            趋势环境 {verdict.regime.phase || "--"}
            {verdict.regime.transition && verdict.regime.transition !== "阶段延续" ? ` · ${verdict.regime.transition}` : ""}
          </small>
          {verdict.pending_note && <small className="verdict-pending-note">{verdict.pending_note}</small>}
          <VolumePriceStateStrip state={volumePriceState} />
          <div className="verdict-evidence-table">
          <table>
            <thead>
                    <tr><th>姿态</th><th>等权样本</th><th>次日等权</th><th>涨跌比变化</th><th>等权为正</th><th>强势股溢价</th></tr>
            </thead>
            <tbody>
              {verdict.posture_stats.map((stat) => (
                <tr key={stat.posture_class}>
                  <td>{stat.posture_class_label}</td>
                  <td>
                    {stat.next_eqw_samples ?? 0}
                    {stat.next_eqw_missing_days ? <small>缺{stat.next_eqw_missing_days}日</small> : null}
                  </td>
                  <td>{statValue(stat.next_eqw_return_pct ?? null)}</td>
                  <td>{stat.next_up_ratio_delta_pct == null ? "--" : `${stat.next_up_ratio_delta_pct > 0 ? "+" : ""}${stat.next_up_ratio_delta_pct.toFixed(1)}pp`}</td>
                  <td>{stat.eqw_positive_rate_pct == null ? "样本不足" : `${stat.eqw_positive_rate_pct.toFixed(0)}%`}</td>
                  <td>{statValue(stat.avg_next_premium_pct)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <div className="verdict-transition-list">
            {verdict.transition_stats.map((stat) => (
              <p key={stat.phase}>
                <strong>{stat.phase_label}</strong>
                <span>
                  平均持续 {stat.avg_days} 天（{stat.run_count} 段）
                  {stat.next_distribution[0]
                    ? ` · 其后 ${stat.next_distribution[0].pct?.toFixed(0) ?? "--"}% 转向${stat.next_distribution[0].phase_label}`
                    : ""}
                </span>
              </p>
            ))}
          </div>
          </div>
          <small>{verdict.stats_note}</small>
        </div>
      </details>
    </>
  );
}

export default memo(VerdictHeroStrip);
