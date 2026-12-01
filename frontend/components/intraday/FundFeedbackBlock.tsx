"use client";

import { useState } from "react";

import { copyText } from "@/lib/clipboard";
import type {
  FundFeedbackBreadth,
  FundFeedbackCase,
  FundFeedbackSector,
  FundFeedbackWarning,
} from "@/types";

const CASE_LIMIT = 2;

const STAGE_HEADLINE: Record<string, string> = {
  none: "未见正反馈",
  inflow_watch: "资金流入观察",
  inflow_confirm: "正反馈确认",
  overheat: "资金高位钝化",
  unavailable: "资金反馈不可用",
};

const STAGE_CLASS: Record<string, string> = {
  inflow_watch: "is-watch",
  inflow_confirm: "is-confirm",
  overheat: "is-overheat",
  unavailable: "is-unavailable",
};

const fmtYi = (value: number | null | undefined) =>
  value == null ? "--" : `${value >= 0 ? "+" : ""}${value.toFixed(1)}亿`;

const fmtPct = (value: number | null | undefined) =>
  value == null ? "--" : `${value >= 0 ? "+" : ""}${value.toFixed(2)}%`;

const fmtRatio = (value: number | null | undefined) =>
  value == null ? "--" : `${value >= 0 ? "+" : ""}${value.toFixed(1)}pp`;

const usableCases = (warning: FundFeedbackWarning): FundFeedbackCase[] => {
  const tradeDate = warning.trade_date || "";
  return (warning.cases ?? []).filter(
    (item) => item.trade_date && (!tradeDate || item.trade_date < tradeDate),
  );
};

const closeSegment = (item: FundFeedbackCase): string => {
  if (!item.close_bucket) return "收盘 ";
  const label = item.close_bucket === "15:00" ? "收盘" : "末档";
  return `${item.close_bucket} ${label} `;
};

const caseLine = (item: FundFeedbackCase): string => {
  const peakBucket = item.peak_bucket || item.trigger_bucket;
  const showPeak =
    peakBucket !== item.trigger_bucket && peakBucket !== item.close_bucket;
  const peakSegment = showPeak
    ? ` → ${peakBucket} 峰值 ${fmtYi(item.peak_yi)}`
    : "";
  const peakNote =
    !showPeak &&
    item.peak_yi != null &&
    item.peak_yi - item.trigger_yi >= 30
      ? `（盘中最高 ${fmtYi(item.peak_yi)}）`
      : "";
  const giveback =
    item.outcome === "高位回落" &&
    item.peak_yi != null &&
    item.close_yi != null
      ? `（自峰值回吐 ${Math.abs(item.peak_yi - item.close_yi).toFixed(1)}亿）`
      : "";
  return (
    `案例：${item.trade_date} ${item.trigger_bucket} ${fmtYi(item.trigger_yi)}` +
    `${peakSegment} → ${closeSegment(item)}${fmtYi(item.close_yi)}` +
    `${peakNote}，${item.outcome}${giveback}` +
    (item.match_note ? `（${item.match_note}）` : "")
  );
};

const caseText = (warning: FundFeedbackWarning): string => {
  const summary = warning.case_summary;
  if (!summary || !summary.n) return "历史资金腿样本不足";
  const suffix =
    summary.status === "ok" && summary.n >= 8 ? "" : "，样本不足";
  return (
    `历史资金腿样本 ${summary.n} 例：延续流入 ${summary.continued_n ?? 0}、` +
    `高位回落 ${summary.fade_n ?? 0}、震荡 ${summary.range_n ?? 0}${suffix}（仅资金腿）`
  );
};

const breadthText = (breadth: FundFeedbackBreadth | null | undefined): string => {
  if (!breadth) return "";
  const delta =
    breadth.up_30m_ago == null
      ? ""
      : `（30分钟 ${
          breadth.up - breadth.up_30m_ago >= 0 ? "+" : ""
        }${breadth.up - breadth.up_30m_ago}）`;
  const rateDelta =
    breadth.broken_rate_30m_ago == null
      ? ""
      : `（${fmtRatio(
          breadth.broken_rate - breadth.broken_rate_30m_ago,
        )}）`;
  return (
    `涨停 ${breadth.up} 家${delta} · ` +
    `炸板率 ${breadth.broken_rate.toFixed(1)}%${rateDelta}`
  );
};

const sectorText = (sector: FundFeedbackSector | null | undefined): string => {
  if (!sector) return "";
  const top = sector.top;
  const base = `板块共振 ${sector.strong_count} 个`;
  if (!top) return base;
  return (
    `${base} · ${top.sector} ${fmtYi(top.net_yi)} / ` +
    `${fmtPct(top.pct_chg)} / 红盘 ${top.up_ratio ?? "--"}%`
  );
};

const indexText = (warning: FundFeedbackWarning): string => {
  const rows = warning.index_structure ?? [];
  if (!rows.length) return "";
  return (
    "指数：" +
    rows
      .slice(0, 3)
      .map(
        (item) =>
          `${item.name} 自高 ${fmtPct(item.drawdown_pct)} / 对开 ${fmtPct(
            item.vs_open_pct,
          )}`,
      )
      .join(" · ")
  );
};

export function buildShareCopy(warning: FundFeedbackWarning): string {
  const stage = warning.stage || "unavailable";
  const headline = STAGE_HEADLINE[stage] || "资金反馈";
  const lines = [`${warning.trade_date || ""} ${headline}`.trim()];
  if (
    stage === "overheat" &&
    warning.peak_net_yi != null &&
    warning.giveback_pct != null
  ) {
    lines.push(
      `${warning.peak_bucket || "--"} 峰值 ${fmtYi(warning.peak_net_yi)} → ` +
        `${warning.current_bucket || "--"} ${fmtYi(warning.current_net_yi)}，` +
        `回吐 ${warning.giveback_pct.toFixed(1)}%`,
    );
  } else if (warning.trigger_yi != null || warning.current_net_yi != null) {
    const steps =
      (warning.rise_steps ?? 0) > 0
        ? `，连续 ${warning.rise_steps} 档上升`
        : "";
    lines.push(
      `${warning.trigger_bucket || "--"} ${fmtYi(warning.trigger_yi)} → ` +
        `${warning.current_bucket || "--"} ${fmtYi(warning.current_net_yi)}${steps}`,
    );
  }
  const breadth = breadthText(warning.breadth);
  if (breadth) lines.push(`广度：${breadth}`);
  const sector = sectorText(warning.sector);
  if (sector) lines.push(sector);
  const index = indexText(warning);
  if (index) lines.push(index);
  const actions = warning.actions ?? [];
  if (actions.length > 0) lines.push(`动作：${actions.join("、")}`);
  lines.push(caseText(warning));
  lines.push(...usableCases(warning).slice(0, CASE_LIMIT).map(caseLine));
  lines.push("风险提示：仅形态参考，不构成交易建议。");
  return lines.join("\n");
}

export default function FundFeedbackBlock({
  warning,
}: {
  warning?: FundFeedbackWarning;
}) {
  const [copyState, setCopyState] = useState<"idle" | "copied" | "failed">("idle");

  if (!warning) {
    return (
      <div className="oab-block oab-feedback is-unavailable" aria-label="资金反馈">
        <strong>资金反馈</strong>
        <small>暂未接入</small>
      </div>
    );
  }

  const stage = warning.stage || "unavailable";
  const headline = STAGE_HEADLINE[stage] || "资金反馈";
  const displayHeadline =
    warning.is_today_live === false ? `${headline}（历史日）` : headline;
  const breadth = warning.breadth;
  const sector = warning.sector;
  const indices = warning.index_structure ?? [];
  const actions = warning.actions ?? [];
  const reasons = warning.reasons ?? [];
  const cases = usableCases(warning);
  const shownCases = cases.slice(0, CASE_LIMIT);
  const restCases = cases.slice(CASE_LIMIT);
  const reason =
    warning.is_today_live === false
      ? "仅当日盘中有分时"
      : warning.reason || warning.gaps?.[0] || "";

  if (stage === "unavailable") {
    return (
      <div
        className={`oab-block oab-feedback ${
          STAGE_CLASS[stage] || "is-unavailable"
        }`}
        aria-label="资金反馈"
      >
        <strong>资金反馈</strong>
        <span className="oab-feedback-headline">{displayHeadline}</span>
        <small>{reason || "资金序列或指数分时暂不可用"}</small>
      </div>
    );
  }

  const onCopy = async () => {
    const ok = await copyText(buildShareCopy(warning));
    setCopyState(ok ? "copied" : "failed");
  };

  return (
    <div
      className={`oab-block oab-feedback ${STAGE_CLASS[stage] || ""}`}
      aria-label="资金反馈"
    >
      <strong>资金反馈</strong>
      <span className={`oab-feedback-headline ${STAGE_CLASS[stage] || ""}`}>
        {displayHeadline}
      </span>
      {stage === "overheat" && warning.peak_net_yi != null ? (
        <small>
          {warning.peak_bucket || "--"} 峰值 {fmtYi(warning.peak_net_yi)} →{" "}
          {warning.current_bucket || "--"} {fmtYi(warning.current_net_yi)} · 回吐{" "}
          {warning.giveback_pct != null
            ? `${warning.giveback_pct.toFixed(1)}%`
            : "--"}
        </small>
      ) : stage === "none" ? (
        <small>
          当前 {warning.current_bucket || "--"} {fmtYi(warning.current_net_yi)}
        </small>
      ) : (
        (warning.trigger_yi != null || warning.current_net_yi != null) && (
          <small>
            {warning.trigger_bucket || "--"} {fmtYi(warning.trigger_yi)} →{" "}
            {warning.current_bucket || "--"} {fmtYi(warning.current_net_yi)}
            {(warning.rise_steps ?? 0) > 0
              ? ` · 连续 ${warning.rise_steps} 档上升`
              : ""}
          </small>
        )
      )}
      {breadth && <small className="oab-feedback-breadth">{breadthText(breadth)}</small>}
      {sector && <small className="oab-feedback-sector">{sectorText(sector)}</small>}
      {indices.length > 0 && (
        <small className="oab-feedback-index">{indexText(warning)}</small>
      )}
      {reasons.length > 0 && stage !== "none" && (
        <small className="oab-feedback-reasons">{reasons.join(" · ")}</small>
      )}
      {actions.length > 0 && (
        <small
          className={`oab-feedback-action ${
            stage === "overheat" ? "is-overheat" : ""
          }`}
        >
          {actions.join(" · ")}
        </small>
      )}
      <small className="oab-feedback-cases-summary">{caseText(warning)}</small>
      {shownCases.map((item) => (
        <small className="oab-feedback-case" key={item.trade_date}>
          {caseLine(item)}
        </small>
      ))}
      <button
        type="button"
        className="oab-feedback-copy"
        onClick={onCopy}
        title="复制盘中文案，可手动发小红书；不会自动发帖"
      >
        {copyState === "copied"
          ? "已复制"
          : copyState === "failed"
            ? "复制失败"
            : "复制案例文案"}
      </button>
      {restCases.length > 0 && (
        <details className="oab-feedback-cases">
          <summary>其他历史样本</summary>
          <ul>
            {restCases.map((item) => (
              <li key={item.trade_date}>{caseLine(item)}</li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}
