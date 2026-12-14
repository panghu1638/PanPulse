"use client";

import { memo, useState } from "react";
import Link from "next/link";
import type { EntryGateResponse } from "@/lib/api";
import type {
  BattlePlanResponse,
  HoldingSectorAlert,
  MacroEventSummary,
  MarketGpsResponse,
  MarketLimitStock,
  MarketOverview,
  MarketPulseDay,
  MarketVerdictResponse,
} from "@/types";
import { MacroEventBadge } from "../../MarketOverviewPanel";
import type { MainlineBattleCard } from "../mainlineBattleModel";
import MarketPulseStrip from "../MarketPulseStrip";
import StyleIndexesStrip from "../StyleIndexesStrip";
import VerdictAuditCard from "../VerdictAuditCard";
import VolumePriceStateStrip from "../VolumePriceStateStrip";
import { buildMarketReadout, sentimentPhases, signed } from "../shared";
import { buildTacticalHudModel } from "./tacticalHudModel";

function statValue(value: number | null, digits = 2, suffix = "%") {
  if (value == null) return "--";
  return `${value > 0 ? "+" : ""}${value.toFixed(digits)}${suffix}`;
}

function MarketTacticalHud({
  date,
  data,
  verdict,
  readout,
  gps,
  battlePlan,
  battlePlanError,
  entryGate,
  entryGateLoading,
  entryGateError,
  holdingSectorAlerts,
  macroEvents,
  mainlineBattleCards,
  upStocks,
  premiumTrend5d,
  pulseDays,
  pulseLoading,
  pulseError,
  exporting = false,
  onSelectDate,
  onSelectSector,
  onOpenHotMoney,
  onOpenLadder,
}: {
  date: string;
  data: MarketOverview;
  verdict: MarketVerdictResponse | null;
  readout: ReturnType<typeof buildMarketReadout>;
  gps: MarketGpsResponse | null;
  battlePlan: BattlePlanResponse | null;
  battlePlanError?: string;
  entryGate: EntryGateResponse | null;
  entryGateLoading: boolean;
  entryGateError: string;
  holdingSectorAlerts?: HoldingSectorAlert[];
  macroEvents?: MacroEventSummary | null;
  mainlineBattleCards: MainlineBattleCard[];
  upStocks: MarketLimitStock[];
  premiumTrend5d: Array<number | null>;
  pulseDays: MarketPulseDay[];
  pulseLoading: boolean;
  pulseError: string;
  exporting?: boolean;
  onSelectDate: (value: string) => void;
  onSelectSector: (sector: string) => void;
  onOpenHotMoney?: () => void;
  onOpenLadder?: () => void;
}) {
  const [evidenceOpen, setEvidenceOpen] = useState(false);
  const vm = buildTacticalHudModel({
    data,
    verdict,
    readout,
    gps,
    entryGate,
    entryGateLoading,
    entryGateError,
    holdingAlerts: holdingSectorAlerts,
    mainlineBattleCards,
    upStocks,
    premiumTrend5d,
  });

  const gate = vm.entryGateVm;
  const sentiment = gate.sentiment;
  const fmtNum = (v: number | null | undefined, suffix = "") => (v == null ? "--" : `${v}${suffix}`);
  const fmtRate = (v: number | null | undefined) => (v == null ? "--" : `${v.toFixed(1)}%`);
  const showEvidence = exporting || evidenceOpen;

  return (
    <div className={`tactical-hud level-${vm.redLineLevel}`} data-date={date}>
      {/* Row 1：顶部极简状态栏（01 标识 + 昨→今变化 + 宏观事件 + 依据折叠入口） */}
      <div className="tactical-hud-topbar">
        <div className="tactical-hud-brand">
          <span className="tactical-hud-badge">01</span>
          <h2>大盘战术 HUD</h2>
          <code className="tactical-hud-date">{data.trade_date}</code>
          <small className="tactical-hud-basis">
            {verdict ? (verdict.is_preview ? "盘中预亮" : "收盘已确认") : "收盘读数"}
          </small>
        </div>
        <div className="tactical-hud-delta" aria-label="今日与昨日变化摘要">
          {vm.dayDeltaItems.length > 0 ? (
            vm.dayDeltaItems.slice(0, 3).map((item, idx) => (
              <span key={`${idx}-${item}`} className="tactical-hud-delta-chip">{item}</span>
            ))
          ) : vm.dayDeltaReady ? (
            <span className="tactical-hud-delta-muted">较昨日无相位/环境/主线切换</span>
          ) : null}
          {macroEvents && macroEvents.count > 0 && (
            <button
              type="button"
              className="tactical-hud-macro-pill"
              title={`今日宏观事件 ${macroEvents.count} 条${macroEvents.latest?.[0] ? `：${macroEvents.latest[0]}` : ""}`}
              onClick={() => setEvidenceOpen(true)}
            >
              宏观 {macroEvents.count}条
            </button>
          )}
          <button
            type="button"
            className="tactical-hud-detail-btn"
            aria-expanded={showEvidence}
            onClick={() => setEvidenceOpen((open) => !open)}
          >
            {showEvidence ? "收起依据与历史 ▴" : "判词依据 · 20日脉搏 ▾"}
          </button>
        </div>
      </div>

      {/* Fail-Closed 纪律红线自动撑开条：有红线或闸不可用时自动撑开，绝不裁切 */}
      {vm.redLineAlerts.length > 0 && (
        <div
          className={`tactical-hud-redline is-${vm.redLineLevel}`}
          role="alert"
          data-testid="hud-redline-banner"
        >
          <span className="tactical-hud-redline-tag">
            {vm.redLineLevel === "unavailable"
              ? "⛔ 闸不可用 · FAIL-CLOSED"
              : vm.redLineLevel === "blocked"
                ? "⛔ 触发纪律红线 · 禁开新仓"
                : "⚠ 盘面红线预警"}
          </span>
          <div className="tactical-hud-redline-list">
            {vm.redLineAlerts.map((msg) => (
              <span key={msg}>{msg}</span>
            ))}
          </div>
        </div>
      )}

      {/* Row 2：三列核心战术带（左：判词/权限/开仓闸/做不做；中：风险锚点+高危+明日3验证；右：作战单执行入口） */}
      <div className="tactical-hud-body">
        <div className="tactical-hud-grid">
          {/* 左 5 列：结论、权限、服务端限仓闸、做/不做 */}
          <div className={`tactical-hud-col hud-col-verdict${verdict ? ` phase-${verdict.phase}` : ""}`}>
            <div className="hud-pills-row">
              {verdict ? (
                <strong className="hud-verdict-title">{verdict.display_title || verdict.title}</strong>
              ) : (
                <strong className="hud-verdict-title">{readout.verdict}</strong>
              )}
              {verdict && (
                <span className="hud-pill hud-pill-phase">
                  {verdict.phase_label} · {verdict.streak}日
                </span>
              )}
              {vm.permissionLabel && (
                <span
                  className={`verdict-permission-badge perm-${vm.permissionKey}`}
                  title={(verdict?.permission_reasons || []).join("；") || undefined}
                >
                  {vm.permissionLabel}
                </span>
              )}
              <span
                className={`entry-gate-badge ${gate.unavailable ? "is-off" : gate.blocked ? "is-blocked" : "is-open"}`}
                data-testid="entry-gate-badge"
                title={gate.unavailable ? gate.noteText : [gate.baseCapText, gate.factorAppliedText, ...gate.reasons].filter(Boolean).join(" · ")}
              >
                闸·{gate.badgeText}
              </span>
              {vm.totalGates > 0 && (
                <span
                  className="hud-pill hud-pill-gate"
                  title="MA20未站上时，阶梯四条全满足且杠杆非defense可替代解锁"
                >
                  门槛 {vm.achievedGates}/{vm.totalGates}
                </span>
              )}
              {vm.holdingRows.length > 0 ? (
                <span className={`hud-pill ${vm.riskyHoldingCount > 0 ? "hud-pill-danger" : "hud-pill-ok"}`}>
                  持仓 {vm.holdingRows.length}命中{vm.riskyHoldingCount > 0 ? ` · ${vm.riskyHoldingCount}风险` : " · 0红灯"}
                </span>
              ) : (
                <span className="hud-pill hud-pill-muted">持仓 0 红灯</span>
              )}
            </div>

            <div className="hud-action-line">
              {verdict ? (
                <>
                  <span><b>做：</b>{verdict.display_action || verdict.action}</span>
                  <i className="hud-sep" aria-hidden="true">|</i>
                  <span><b>不做：</b>{verdict.avoid || "--"}</span>
                </>
              ) : (
                <span><b>说明：</b>{readout.scope}（大盘判词引擎暂不可用，仅展示收盘读数）</span>
              )}
            </div>

            {/* 服务端开仓闸降级/拒因明文直露（fail-closed：不藏进折叠抽屉） */}
            {!gate.showBody ? (
              <div className="hud-gate-inline is-off" data-testid="entry-gate-fallback">
                {gate.noteText}
              </div>
            ) : (gate.factorAppliedText || gate.reasons.length > 0) ? (
              <div className="hud-gate-inline" data-testid="entry-gate-reasons">
                <span>{gate.baseCapText}</span>
                {gate.factorAppliedText && <b>{gate.factorAppliedText}</b>}
                {gate.reasons.slice(0, 2).map((reason) => (
                  <em key={reason}>{reason}</em>
                ))}
              </div>
            ) : null}
          </div>

          {/* 中 4 列：风险锚点 + 断板高危计数 + 明日只验证三件事 */}
          <div className={`tactical-hud-col hud-col-risk${readout.repairFailed ? " is-warning" : ""}`}>
            <div className="hud-kv-line">
              <span className="hud-kv-label">风险锚点</span>
              <strong className="hud-kv-value" title={readout.riskNames.join(" · ") || "跌停风险较低"}>
                {readout.riskNames.join(" · ") || "跌停风险较低"}
              </strong>
              <button
                type="button"
                className={`hud-highrisk-chip${vm.highRiskStocks.length > 0 ? " has-risk" : ""}`}
                onClick={onOpenLadder}
                title={vm.highRiskStocks.length > 0
                  ? `点击切至梯队图谱查看断板高危：${vm.highRiskStocks.map((s) => `${s.name}(${s.streak}板)`).join("、")}`
                  : "当前连板梯队换手与开板均在阈值内，点击查看梯队图谱"}
              >
                断板高危 {vm.highRiskStocks.length}
              </button>
            </div>
            <div className="hud-kv-line hud-verify-line" title={readout.verification}>
              <span className="hud-kv-label">明日3验证</span>
              <span className="hud-kv-text">{readout.verification || "观察次日情绪与核心承接"}</span>
            </div>
          </div>

          {/* 右 3 列：作战单极简执行入口（打哪里 + 避险/逆势 + 打什么→龙虎榜） */}
          <div className="tactical-hud-col hud-col-plan">
            <div className="hud-plan-head">
              <span className="hud-kv-label">作战单</span>
              <Link
                className="hud-hotmoney-link"
                href="/?view=hotmoney"
                aria-label="打什么"
                onClick={onOpenHotMoney ? (event) => { event.preventDefault(); onOpenHotMoney(); } : undefined}
              >
                打什么 · 龙虎榜{battlePlan && battlePlan.picks.length > 0 ? `(${battlePlan.picks.length})` : ""} ↗
              </Link>
            </div>
            {battlePlanError ? (
              <div className="hud-plan-empty text-down">作战单暂不可用</div>
            ) : !battlePlan ? (
              <div className="hud-plan-empty">作战单读取中…</div>
            ) : (
              <div className="hud-plan-chips">
                {battlePlan.targets.length > 0 ? (
                  battlePlan.targets.slice(0, 3).map((target) => (
                    <a
                      key={target.sector}
                      href="#decision-workbench"
                      className={`battle-plan-chip tier-${target.exec_tier}`}
                      title={[target.decision_label, target.lifecycle_label, target.cap_note].filter(Boolean).join(" · ")}
                      onClick={() => onSelectSector(target.sector)}
                    >
                      <b>{target.sector_display || target.sector}</b>
                      <i>{target.exec_tier_label}{target.capped ? "·盖帽" : ""}</i>
                    </a>
                  ))
                ) : (
                  <span className="hud-plan-none" title={battlePlan.note}>
                    无确认主线{battlePlan.capped_count > 0 ? `(${battlePlan.capped_count}盖帽)` : ""}
                  </span>
                )}
                {(battlePlan.haven_watch ?? []).slice(0, 2).map((item) => (
                  <a
                    key={`haven-${item.sector}`}
                    href="#decision-workbench"
                    className="battle-plan-chip is-haven"
                    title={item.cap_note || "避险观察，只看不进攻"}
                    onClick={() => onSelectSector(item.sector)}
                  >
                    <b>避险:{item.sector_display || item.sector}</b>
                    {item.sector_pct != null && <i>{signed(item.sector_pct, 1)}</i>}
                  </a>
                ))}
                {battlePlan.contrarian.slice(0, 2).map((item) => (
                  <a
                    key={`ctr-${item.sector}`}
                    href="#decision-workbench"
                    className="battle-plan-chip is-contrarian"
                    title={`${item.decision_label} · 今日${signed(item.sector_pct)}`}
                    onClick={() => onSelectSector(item.sector)}
                  >
                    <b>逆势:{item.sector_display || item.sector}</b>
                  </a>
                ))}
              </div>
            )}
          </div>
        </div>

        {/* 若有持仓命中资金验证榜，以极紧凑单行带直接外露，绝不藏匿持仓风险（M1 契约） */}
        {vm.holdingRows.length > 0 && (
          <div className="hud-holding-strip" aria-label="我的持仓与今日盘面对照">
            <span className="hud-kv-label">持仓对照</span>
            <div className="hud-holding-items">
              {vm.holdingRows.map((row) => (
                <span key={row.symbol} className={`hud-holding-item${row.risky ? " is-risky" : ""}`}>
                  <b>{row.name}</b>
                  <small>{row.sector} · {row.signalLabel}</small>
                  <em>{row.stageLabel ? `${row.stageLabel}${row.stageAction ? `·${row.stageAction}` : ""}` : "—"}</em>
                </span>
              ))}
            </div>
          </div>
        )}

        {/* Row 3：底部单行 7 格紧凑底数带（6 大 KPI + 指数 MA20 内联） */}
        <div className="tactical-hud-kpis" aria-label="盘面核心底数仪表带">
          {vm.kpis.map((cell) => (
            <div key={cell.key} className={`hud-kpi tone-${cell.tone}`} title={cell.title}>
              <span>{cell.label}</span>
              <strong>{cell.value}</strong>
              <small>{cell.sub}</small>
            </div>
          ))}
        </div>
      </div>

      {/* 折叠依据与历史检验抽屉（默认收起，0 首屏占位；保留全部明细与近20日脉搏/判词验收） */}
      {showEvidence && (
        <div className="tactical-hud-drawer" aria-label="判词依据与近20日历史检验">
          {macroEvents && macroEvents.count > 0 && (
            <div className="tactical-hud-drawer-section">
              <MacroEventBadge events={macroEvents} />
            </div>
          )}
          <div className="tactical-hud-drawer-section">
            <h3>指数环境 · 全部 MA20 对比</h3>
            <StyleIndexesStrip indexes={data.style_indexes || []} />
          </div>

          {gate.showBody && (
            <div className="tactical-hud-drawer-section">
              <h3>服务端开仓闸输入明细</h3>
              <div className="entry-gate-sentiment" data-testid="entry-gate-sentiment">
                <span>{gate.baseCapText}</span>
                {gate.factorAppliedText && <span>{gate.factorAppliedText}</span>}
                {sentiment?.available ? (
                  <>
                    <span>闸输入 · 涨停池 {fmtNum(sentiment.pool)}</span>
                    <span>最高板 {fmtNum(sentiment.top_streak)}</span>
                    <span>炸板率 {fmtRate(sentiment.broken_rate)}</span>
                    <span>板高变动 {fmtNum(sentiment.streak_delta, "板")}</span>
                    <span>（日档 {sentiment.trade_date}）</span>
                    {sentiment.factor_reasons && sentiment.factor_reasons.length > 0 && (
                      <em>{sentiment.factor_reasons.join("；")}</em>
                    )}
                  </>
                ) : (
                  <span>{sentiment?.reason || "情绪日档缺失或未收档"}</span>
                )}
              </div>
            </div>
          )}

          {verdict && (
            <div className="tactical-hud-drawer-section verdict-evidence-body">
              <h3>情绪判词依据 · 门槛明细 / 转强条件 / 量价 / 战绩</h3>
              <div className="verdict-cycle-mini" aria-label="情绪相位轮转">
                {sentimentPhases.map((p) => (
                  <span key={p.value} className={verdict.phase === p.value ? "active" : ""}>{p.label}</span>
                ))}
              </div>
              <small>{verdict.emotion_subtitle || `交易姿态 ${verdict.posture}`} · 上涨 {verdict.up_ratio.toFixed(0)}% / 下跌 {verdict.down_ratio.toFixed(0)}%</small>
              {verdict.summary && <small>{verdict.summary}</small>}
              {verdict.combined_note && <small className="verdict-combined-note">{verdict.combined_note}</small>}
              {(verdict.permission_gates || []).length > 0 && (
                <ul className="verdict-unlock-list" aria-label="仓位门槛">
                  {(verdict.permission_gates || []).map((g) => (
                    <li key={g.label} className={g.achieved == null ? "na" : g.achieved ? "ok" : "no"}>
                      <i aria-hidden="true">{g.achieved == null ? "·" : g.achieved ? "●" : "○"}</i>
                      <span>{g.label}</span>
                      <em>{g.current} / 目标{g.target}</em>
                    </li>
                  ))}
                </ul>
              )}
              {verdict.unlock_conditions.length > 0 && (
                <ul className={`verdict-unlock-list ${verdict.is_preview ? "is-preview" : ""}`} aria-label="情绪转强条件">
                  {verdict.unlock_conditions.map((cond) => (
                    <li key={cond.label} className={cond.achieved == null ? "na" : cond.achieved ? "ok" : "no"}>
                      <i aria-hidden="true">{cond.achieved == null ? "·" : cond.achieved ? "●" : "○"}</i>
                      <span>{cond.label}</span>
                      <em>{cond.current} / 目标{cond.target}</em>
                    </li>
                  ))}
                </ul>
              )}
              <VolumePriceStateStrip state={data.volume_price_state || null} />
              {verdict.posture_stats.length > 0 && (
                <div className="verdict-evidence-table">
                  <table>
                    <thead>
                      <tr><th>姿态</th><th>等权样本</th><th>次日等权</th><th>涨跌比变化</th><th>等权为正</th><th>强势股溢价</th></tr>
                    </thead>
                    <tbody>
                      {verdict.posture_stats.map((stat) => (
                        <tr key={stat.posture_class}>
                          <td>{stat.posture_class_label}</td>
                          <td>{stat.next_eqw_samples ?? 0}</td>
                          <td>{statValue(stat.next_eqw_return_pct ?? null)}</td>
                          <td>{stat.next_up_ratio_delta_pct == null ? "--" : `${stat.next_up_ratio_delta_pct > 0 ? "+" : ""}${stat.next_up_ratio_delta_pct.toFixed(1)}pp`}</td>
                          <td>{stat.eqw_positive_rate_pct == null ? "样本不足" : `${stat.eqw_positive_rate_pct.toFixed(0)}%`}</td>
                          <td>{statValue(stat.avg_next_premium_pct)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          )}

          <div className="tactical-hud-drawer-section market-heat-history-content">
            <h3>历史检验 · 近20日脉搏与判词验收</h3>
            <MarketPulseStrip
              days={pulseDays}
              loading={pulseLoading}
              error={pulseError}
              currentDate={data.trade_date}
              onSelectDate={onSelectDate}
            />
            <VerdictAuditCard days={pulseDays} loading={pulseLoading} error={pulseError} />
          </div>
        </div>
      )}
    </div>
  );
}

export default memo(MarketTacticalHud);
