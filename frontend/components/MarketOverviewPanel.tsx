"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import type {
  DailyMemo,
  HoldingSectorAlert,
  MacroEventSummary,
  MarketOverview,
  MarketVerdictResponse,
} from "@/types";
import { getFamilyExitDiscipline, listScreeners, listScreenerPicks } from "@/lib/api";
import {
  gateHint,
  holdingActionText,
  pickSummaryText,
  pickTooltip,
  rhythmActionText,
  shadowTooltipNote,
  sortByTier,
  totalPickCount,
  type HoldingRiskSummary,
  type PickCountItem,
} from "./tomorrowAdviceModel";
import RadarDigestStrip from "./RadarDigestStrip";
import { signed as signedPercent } from "@/lib/format";

function StopLossDisciplineCheck({ holdingCount, missingStopCount, unconfirmedOrderCount }: {
  holdingCount: number;
  missingStopCount: number;
  unconfirmedOrderCount: number;
}) {
  const status = holdingCount === 0
    ? "no_position"
    : missingStopCount > 0 ? "pending" : unconfirmedOrderCount > 0 ? "warning" : "armed";
  const message = holdingCount === 0
    ? "今日没有持仓需要检查"
    : missingStopCount > 0
      ? `${missingStopCount}只持仓缺少防守价`
      : unconfirmedOrderCount > 0
        ? `${unconfirmedOrderCount}只持仓未确认止损条件单`
        : `${holdingCount}只持仓的止损条件单已全部确认`;
  return (
    <div className={`stop-loss-check ${status}`}>
      <div className="stop-loss-check-copy">
        <span>止损纪律 · 每日逐只核对</span>
        <strong>{message}</strong>
      </div>
      <span className="stop-loss-check-count">{holdingCount}只持仓</span>
    </div>
  );
}

function generatedTimeLabel(value?: string) {
  if (!value) return "本次未记录";
  return value.replace("T", " ").slice(0, 16);
}

export function DataFreshnessBar({ data }: { data: MarketOverview }) {
  return (
    <section
      className={`data-freshness-bar ${data.is_stale ? "stale" : "ready"}`}
      aria-label="收盘数据状态"
    >
      <div className="data-freshness-state">
        <span className="data-freshness-state-line">
          <i className="data-freshness-dot" aria-hidden="true" />
          <strong>{data.is_stale ? "缓存数据" : "收盘数据已就绪"}</strong>
        </span>
        <span className="data-freshness-purpose">
          {data.is_stale ? "使用前需核对" : "用于下一交易日预案"}
        </span>
      </div>
      <div className="data-freshness-meta">
        <div className="data-freshness-item">
          <span>数据日</span>
          <strong>{data.trade_date} · 09:30–15:00</strong>
        </div>
        <div className="data-freshness-item refresh-window">
          <span>刷新</span>
          <strong>交易日 15:30–18:30</strong>
        </div>
        <div className="data-freshness-item">
          <span>报告生成</span>
          <strong>{generatedTimeLabel(data.generated_at)}</strong>
        </div>
      </div>
    </section>
  );
}

function compactFlow(value: number | null) {
  if (value == null) return "--";
  return `${value > 0 ? "+" : ""}${value.toFixed(1)}亿`;
}

function DailyMemoPanel({
  memo, onChange, onSave, saving, msg,
}: {
  memo: DailyMemo;
  onChange: (memo: DailyMemo) => void;
  onSave: () => void;
  saving: boolean;
  msg: string;
}) {
  return (
    <div className="market-command-memo">
      <div className="market-memo-heading">
        <div>

          <h3>今日备忘录</h3>
        </div>
        <span>{memo.review_date}</span>
      </div>
      <textarea
        className="market-memo-input"
        aria-label="今日备忘录"
        value={memo.content}
        onChange={(event) => onChange({ ...memo, content: event.target.value })}
        placeholder="现在想到什么先记下来：明日预案、要执行的动作、不能忘记的提醒……"
        rows={6}
      />
      <div className="market-memo-footer">
        <span>
          {msg || (memo.is_carried && memo.source_date
            ? `沿用 ${memo.source_date} 的备忘录`
            : memo.updated_at ? `更新于 ${memo.updated_at.replace("T", " ").slice(0, 16)}` : "")}
        </span>
        <button type="button" className="memo-save-button" onClick={onSave} disabled={saving}>
          {saving ? "保存中..." : "保存备忘录"}
        </button>
      </div>
    </div>
  );
}

/** 复盘页紧凑摘要；盘面页使用完整主线作战条，避免重复计算和重复展示。 */
export function StrongWeakIndustries({ data }: { data: MarketOverview | null }) {
  if (!data) return null;
  return (
    <RadarDigestStrip
      digest={data.radar_digest}
      fallbackMainlines={data.strong_industries}
      fallbackRisks={data.weak_industries}
    />
  );
}

function getMarketRiskLabel(data: MarketOverview) {
  const relay = data.short_term_relay;
  if (data.sh_index_risk.risk_level === "defense") return "防守";
  if (data.sh_index_risk.risk_level === "risk") return "高风险";
  if (data.sh_index_risk.risk_level === "caution") return "谨慎";
  if (data.operation_score < 30 || data.limit_down >= 100 || relay.limit_down_state === "extreme_spread") {
    return "极端风险";
  }
  if (data.operation_score < 42 || data.limit_down >= 50 || relay.limit_down_state === "spreading") {
    return "高风险";
  }
  if (data.operation_score < 58 || data.limit_down >= 30) return "谨慎";
  return "正常";
}

function getRiskTrendLabel(data: MarketOverview) {
  const state = data.short_term_relay.limit_down_state;
  if (state === "extreme_spread") return "风险仍在极端扩散";
  if (state === "converging_negative") return "跌停数量收敛，但昨日跌停股仍在下跌";
  if (state === "spreading") return "风险正在扩散";
  if (state === "converging") return "风险开始收敛";
  return state === "unavailable" ? "风险状态待确认" : "风险方向反复";
}

/** 情绪热度五分项：宽度40 / 分布25 / 涨停活跃15 / 接力15 / 量能5。 */
function ScoreBreakdown({ data }: { data: MarketOverview }) {
  const components = data.score_components;
  if (!components) return null;
  const rows = [
    { label: "市场宽度", value: components.breadth, weight: 40 },
    { label: "涨跌分布", value: components.distribution, weight: 25 },
    { label: "涨停活跃", value: components.limit_activity, weight: 15 },
    { label: "接力反馈", value: components.relay, weight: 15 },
    { label: "量能", value: components.volume, weight: 5 },
  ];
  const capped = components.risk_cap < 100 && data.operation_score >= components.risk_cap;
  return (
    <details className="score-breakdown">
      <summary>分项拆解{capped ? " · 普跌封顶" : ""}</summary>
      <div className="score-breakdown-rows">
        {rows.map((row) => (
          <div key={row.label} className="score-breakdown-row">
            <span>{row.label}<small>/{row.weight}</small></span>
            <i><em style={{ width: `${Math.min(100, row.value / row.weight * 100)}%` }} /></i>
            <b>{row.value.toFixed(1)}</b>
          </div>
        ))}
      </div>
      <small>{data.score_basis}</small>
    </details>
  );
}

/** 近20日成交额迷你柱状图，今日高亮。 */
function AmountSparkline({ data }: { data: MarketOverview }) {
  const history = data.amount_history || [];
  if (history.length < 4) return null;
  const max = Math.max(...history.map((point) => point.amount_yi), 1);
  const min = Math.min(...history.map((point) => point.amount_yi));
  const span = Math.max(max - min, 1);
  return (
    <div
      className="amount-sparkline"
      title={history.map((point) => `${point.trade_date.slice(5)} ${point.amount_yi.toFixed(0)}亿`).join("\n")}
      aria-label="近20日成交额走势"
    >
      {history.map((point, index) => {
        const isToday = index === history.length - 1;
        return (
          <i
            key={point.trade_date}
            className={isToday ? "today" : ""}
            style={{ height: `${12 + (point.amount_yi - min) / span * 88}%` }}
          />
        );
      })}
    </div>
  );
}

/** 昨日判词回顾：昨日相位/姿态 → 今日实际验证（强势股溢价）。 */
function PreviousVerdictLine({ verdict }: { verdict: MarketVerdictResponse }) {
  const prev = verdict.previous_verdict;
  if (!prev || !prev.phase_label) return null;
  const stats = (verdict.posture_stats || []).find(
    (stat) => stat.posture_class === prev.posture_class,
  );
  const statText = stats
    ? ` · 该姿态历史中位溢价 ${signedPercent(stats.median_next_premium_pct, 1)}`
      + (stats.premium_positive_rate_pct != null
        ? ` · 胜率 ${stats.premium_positive_rate_pct.toFixed(0)}%(${stats.sample_count}次)`
        : ` · 样本${stats.sample_count}次`)
    : "";
  return (
    <div className="verdict-previous">
      <span>昨日判词回顾</span>
      <strong>
        {prev.phase_label}·{prev.posture_class_label || "—"}
        {verdict.evidence.premium != null
          ? ` → 今日强势股溢价 ${signedPercent(verdict.evidence.premium, 1)}`
          : " → 今日验证样本不足"}
        {verdict.evidence.premium_samples > 0 ? `（${verdict.evidence.premium_samples}只）` : ""}
      </strong>
      {statText ? <small>{statText.replace(" · ", "")}</small> : null}
    </div>
  );
}

/** 相位切换提示：昨日相位 vs 今日相位，含防抖候选说明。 */
function getPhaseTransitionLabel(verdict: MarketVerdictResponse) {
  const prev = verdict.previous_verdict;
  if (prev && prev.phase_label && prev.phase !== verdict.phase) {
    return `相位切换：${prev.phase_label} → ${verdict.phase_label}`;
  }
  const base = verdict.streak > 1
    ? `连续第${verdict.streak}日${verdict.phase_label}`
    : verdict.phase_label;
  return verdict.pending_note ? `${base} · ${verdict.pending_note}` : base;
}

function HoldingSectorAlerts({ alerts }: { alerts: HoldingSectorAlert[] }) {
  const risky = alerts.filter((alert) =>
    alert.validation_group === "avoid" || alert.etf_net_inflow_yi < 0
  );
  const supported = alerts.filter((alert) => !risky.includes(alert));
  return (
    <div className="holding-sector-alerts">
      <span>持仓×板块资金验证</span>
      {risky.length > 0 && (
        <strong className="text-down">
          {risky.length}只持仓所在板块资金撤退：{risky.map((a) => `${a.name || a.symbol}(${a.signal_label})`).join("、")}
        </strong>
      )}
      {supported.length > 0 && (
        <small>
          获资金支撑：{supported.map((a) => `${a.name || a.symbol} ${compactFlow(a.etf_net_inflow_yi)}`).join(" · ")}
        </small>
      )}
      {risky.length === 0 && supported.length === 0 && (
        <small>持仓板块暂未进入资金验证榜覆盖</small>
      )}
    </div>
  );
}

/** 当日宏观事件徽章：M2（2026-11-04）起由盘面总览 01 区复用（只加 export，实现不动） */
export function MacroEventBadge({ events }: { events: MacroEventSummary }) {
  return (
    <div className="macro-event-badge" title={events.latest.join("\n")}>
      <span>今日宏观事件</span>
      <strong>{events.count}条</strong>
      {events.latest[0] ? <small>{events.latest[0]}</small> : null}
    </div>
  );
}

/** 建议态新增层：②判定依据 + ③明日行动清单；出票汇总按交易日懒加载一次（本地轻查询）。 */
function TomorrowAdviceLayers({
  plan, verdict, holdingRiskSummary, tradeDate,
}: {
  plan: MarketOverview["tomorrow_plan"];
  verdict?: MarketVerdictResponse | null;
  holdingRiskSummary?: HoldingRiskSummary;
  tradeDate: string;
}) {
  const [pickStats, setPickStats] = useState<{
    items: PickCountItem[];
    uniqueCount: number;
  } | null>(null);
  const [exitDiscipline, setExitDiscipline] = useState<string>("");
  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const screeners = await listScreeners();
        const active = screeners.filter((screener) => !screener.archived);
        const batches = await Promise.all(
          active.map((screener) => listScreenerPicks(screener.id, tradeDate).catch(() => [])),
        );
        if (cancelled) return;
        // 影子票（防守日姿态闸冻结段样本）不进出票汇总与建议，只计提示数
        const realBatches = batches.map((batch) =>
          (batch || []).filter((pick) => !(pick.note || "").startsWith("影子·")),
        );
        setPickStats({
          items: active.map((screener, index) => ({
            id: screener.id,
            name: screener.name,
            count: realBatches[index].length,
            tier: screener.tier,
            shadowCount: (batches[index] || []).length - realBatches[index].length,
          })),
          // 跨器重复票按 symbol 去重：38 票次不等于 38 只
          uniqueCount: new Set(realBatches.flat().map((pick) => pick.symbol)).size,
        });
      } catch {
        if (!cancelled) setPickStats({ items: [], uniqueCount: 0 });
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [tradeDate]);
  // ① T+1 退出纪律（2026-09-16 拍板）：第2日边际按器现算，失败用兜底文案
  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const discipline = await getFamilyExitDiscipline();
        if (!cancelled) setExitDiscipline(discipline.text);
      } catch {
        if (!cancelled) setExitDiscipline("信号T→T+1买入→最早T+2可卖（T+1浮盈仅观察）；默认最早可卖日离场、不恋战（全家第2日边际普遍为负）");
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  const hint = gateHint(plan.permission);
  return (
    <>
      {plan.reasons.length > 0 ? (
        <div className="market-advice-reasons">
          <span>判定依据</span>
          <ul>
            {plan.reasons.slice(0, 6).map((reason) => (
              <li key={reason}>{reason}</li>
            ))}
          </ul>
        </div>
      ) : null}
      {plan.veto_notes && plan.veto_notes.length > 0 ? (
        <div className="market-advice-reasons">
          <span>竞价否决预警</span>
          <ul>
            {plan.veto_notes.map((note) => (
              <li key={note}>{note}</li>
            ))}
          </ul>
        </div>
      ) : null}
      <div className="market-advice-actions">
        <span>明日行动清单</span>
        <div className="market-advice-row">
          <em>持仓</em>
          <b>{holdingActionText(holdingRiskSummary)}</b>
        </div>
        <div className="market-advice-row">
          <em>新仓</em>
          {pickStats == null ? (
            <b>出票汇总加载中…</b>
          ) : totalPickCount(pickStats.items) === 0 ? (
            <b>{tradeDate} 各器无出票</b>
          ) : (
            <b title={[pickTooltip(sortByTier(pickStats.items)), shadowTooltipNote(pickStats.items)].filter(Boolean).join("\n")}>
              {tradeDate} 出票 {totalPickCount(pickStats.items)} 票次（去重 {pickStats.uniqueCount} 只 · {pickSummaryText(sortByTier(pickStats.items))}）
            </b>
          )}
          <Link className="market-advice-link" href="/?view=screener">选股跟踪</Link>
        </div>
        <div className="market-advice-row">
          <em>退出</em>
          <b title="口径：信号T→T+1开盘买入→最早T+2可卖（A股T+1制度，T+1收盘仅浮盈观察，最早可卖≠推荐退出、不保证成交）；第2日边际=终局超额−首日(T+1)超额，按各器现行代结算样本现算；例外=边际为正且n≥10的器">
            {exitDiscipline || "信号T→T+1买入→最早T+2可卖；默认最早可卖日离场、不恋战"}
          </b>
        </div>
        <div className="market-advice-row">
          <em>节奏</em>
          <b>{rhythmActionText(plan.permission, plan.primary_action, verdict?.action)}</b>
        </div>
        {hint ? <p className="market-advice-gate">{hint}</p> : null}
      </div>
    </>
  );
}

export function MarketCommandPanel({
  data, verdict, holdingSectorAlerts, macroEvents, holdingRiskSummary, dailyMemo,
  onDailyMemoChange, onDailyMemoSave,
  dailyMemoSaving = false, dailyMemoMsg = "",
}: {
  data: MarketOverview;
  verdict?: MarketVerdictResponse | null;
  holdingSectorAlerts?: HoldingSectorAlert[] | null;
  macroEvents?: MacroEventSummary | null;
  holdingRiskSummary?: HoldingRiskSummary;
  dailyMemo: DailyMemo;
  onDailyMemoChange: (memo: DailyMemo) => void;
  onDailyMemoSave: () => void;
  dailyMemoSaving?: boolean;
  dailyMemoMsg?: string;
}) {
  const [adviceMode, setAdviceMode] = useState(true);
  const marketRisk = getMarketRiskLabel(data);
  const marketRiskClass = marketRisk === "极端风险" || marketRisk === "高风险"
    ? "risk" : marketRisk === "谨慎" ? "warning" : "positive";
  const plan = data.tomorrow_plan;
  const permissionAction = plan.permission === "forbidden"
    ? "只减不加，逐只执行防守价"
    : plan.permission === "observe"
      ? "保持观察，不追高"
      : plan.permission === "trial" ? "只允许小仓分批试错" : "按计划分批执行";
  const zhaBanRate = verdict?.evidence.zha_ban_rate;

  return (
    <div className={`market-command ${marketRiskClass}`} aria-label="市场决策">
      <div className="market-command-risk">
        <div className="market-command-title">
          <div>

            <h2>市场风控状态</h2>
          </div>
          <span className="market-command-date">{data.trade_date}</span>
        </div>
        <div className="market-risk-state">
          <div>
            <span>市场阶段</span>
            <strong title={verdict ? verdict.summary : data.market_phase_detail}>
              {verdict ? verdict.phase_label : data.suggested_emotion}
            </strong>
            {verdict ? (
              <small className="verdict-posture-line">
                {verdict.posture}
                {verdict.is_preview ? " · 盘中预览" : ""}
              </small>
            ) : null}
            <small title={verdict ? verdict.regime.detail : data.market_phase_detail}>
              趋势环境 {verdict ? verdict.regime.phase || "--" : data.suggested_emotion}
            </small>
            <small>{verdict ? verdict.action : data.market_phase_transition}</small>
            {zhaBanRate != null ? <small>炸板率 {zhaBanRate.toFixed(0)}%</small> : null}
          </div>
          <b className="market-risk-badge">{marketRisk}</b>
        </div>
        <strong className="market-risk-trend">
          {verdict ? getPhaseTransitionLabel(verdict) : getRiskTrendLabel(data)}
        </strong>
        {verdict ? <PreviousVerdictLine verdict={verdict} /> : null}
        <div className="market-score-compact">
          <span>情绪热度</span>
          <strong>{data.operation_score}<small>/100</small></strong>
        </div>
        <ScoreBreakdown data={data} />
        <div className="market-score-compact">
          <span>量能</span>
          <strong>{data.volume_environment || "--"}<small>{data.amount_yi ? data.amount_yi.toFixed(0) + "亿" : ""}</small></strong>
        </div>
        <AmountSparkline data={data} />
        {holdingSectorAlerts && holdingSectorAlerts.length > 0 ? (
          <HoldingSectorAlerts alerts={holdingSectorAlerts} />
        ) : null}
        {macroEvents && macroEvents.count > 0 ? <MacroEventBadge events={macroEvents} /> : null}
      </div>
      <DailyMemoPanel
        memo={dailyMemo}
        onChange={onDailyMemoChange}
        onSave={onDailyMemoSave}
        saving={dailyMemoSaving}
        msg={dailyMemoMsg}
      />
      <div className={`market-command-permission ${plan.permission}${adviceMode ? " advice" : ""}`}>
        <div className="market-permission-mode segmented compact" aria-label="权限卡视图">
          <button type="button" className={adviceMode ? "active" : ""} onClick={() => setAdviceMode(true)}>建议</button>
          <button type="button" className={adviceMode ? "" : "active"} onClick={() => setAdviceMode(false)}>权限</button>
        </div>
        <div className="market-permission-title">
          <div>
            <span>{adviceMode ? "次日交易建议" : "明日交易权限"}</span>
            <h3>{plan.label}</h3>
          </div>
          <strong>{plan.max_position_pct}%<small>单票新增上限</small></strong>
        </div>
        <p>
          {adviceMode ? <em className="market-advice-base-tag">风控底线</em> : null}
          {permissionAction}
        </p>
        {adviceMode ? (
          <TomorrowAdviceLayers
            plan={plan}
            verdict={verdict}
            holdingRiskSummary={holdingRiskSummary}
            tradeDate={data.trade_date}
          />
        ) : null}
        <StopLossDisciplineCheck
          holdingCount={holdingRiskSummary?.holdingCount || 0}
          missingStopCount={holdingRiskSummary?.missingStopCount || 0}
          unconfirmedOrderCount={holdingRiskSummary?.unconfirmedOrderCount || 0}
        />
      </div>
    </div>
  );
}

