"use client";

import { useState } from "react";

import { copyText } from "@/lib/clipboard";
import type { ReversalWarning } from "@/types";

const STAGE_HEADLINE: Record<string, string> = {
  none: "接力未触发",
  watch: "接力偏弱观察",
  warn: "冲高回落预警",
  confirm: "接力失败确认",
  unavailable: "接力监控不可用",
};

const STAGE_CLASS: Record<string, string> = {
  watch: "is-watch",
  warn: "is-warn",
  confirm: "is-confirm",
  unavailable: "is-unavailable",
};

const REASON_LABEL: Record<string, string> = {
  index_history_unavailable: "仅当日盘中有分时",
};

const fmtPct = (value: number | null | undefined) =>
  value == null ? "--" : `${value >= 0 ? "+" : ""}${value.toFixed(2)}%`;

const fmtRatio = (value: number | null | undefined) =>
  value == null ? "--" : `${(value * 100).toFixed(1)}%`;

const fmtNum = (value: number | null | undefined) =>
  value == null ? "--" : `${value}`;

const fmtYi = (value: number | null | undefined) =>
  value == null ? "--" : `${value >= 0 ? "+" : ""}${value.toFixed(1)}亿`;

export function buildShareCopy(warning: ReversalWarning): string {
  const stage = warning.stage || "unavailable";
  const headline = STAGE_HEADLINE[stage] || "接力监控";
  const prev = warning.prev_day;
  const open = warning.open_reception;
  const ecology = warning.limit_ecology;
  const summary = warning.case_summary;
  const lines = [`${warning.trade_date || ""} ${headline}`.trim()];
  if (prev) {
    lines.push(`昨日强势：涨停 ${fmtNum(prev.limit_up)} 家 / 上涨 ${fmtPct(prev.up_ratio)}`);
  }
  if (open) {
    lines.push(`今日首桶：${fmtNum(open.count)} 家 / 承接 ${fmtRatio(open.ratio)}`);
  }
  const indices = warning.index_structure ?? [];
  if (indices.length > 0) {
    lines.push(
      `指数自高点：${indices.slice(0, 3).map((item) => `${item.name} ${fmtPct(item.drawdown_pct)}`).join(" / ")}`,
    );
  }
  if (ecology?.broken_rate != null) {
    lines.push(
      `炸板率 ${fmtRatio(ecology.broken_rate)} / 涨停 ${fmtNum(ecology.current_up)}/${fmtNum(ecology.peak_up)}`,
    );
  }
  if (warning.main_net_yi != null) {
    lines.push(`主力净额 ${fmtYi(warning.main_net_yi)}`);
  }
  if (summary?.n) {
    lines.push(
      summary.status === "ok" && summary.n >= 8
        ? `同型样本 ${summary.n} 日：收跌 ${summary.negative_n}、深跌 ${summary.deep_drop_n}，中位 ${fmtPct(summary.median_next_index_pct)}`
        : `同型样本 ${summary.n} 日，样本不足`,
    );
  }
  const cases = warning.cases ?? [];
  if (cases.length > 0) {
    lines.push(
      `最近案例：${cases.slice(0, 3).map((item) => `${item.trade_date} ${item.outcome} ${fmtPct(item.next_index_pct)}`).join("；")}`,
    );
  }
  lines.push("风险提示：仅形态参考，不构成交易建议。");
  return lines.join("\n");
}

export default function ReversalWarningBlock({ warning }: { warning?: ReversalWarning }) {
  const [copyState, setCopyState] = useState<"idle" | "copied" | "failed">("idle");

  if (!warning) {
    return (
      <div className="oab-block oab-reversal is-unavailable" aria-label="接力失败预警">
        <strong>接力失败</strong>
        <small>暂未接入</small>
      </div>
    );
  }

  const stage = warning.stage || "unavailable";
  const headline = STAGE_HEADLINE[stage] || "接力监控";
  const displayHeadline = warning.is_today_live === false
    ? `${headline}（历史日）`
    : headline;
  const prev = warning.prev_day;
  const open = warning.open_reception;
  const ecology = warning.limit_ecology;
  const indices = warning.index_structure ?? [];
  const summary = warning.case_summary;
  const cases = warning.cases ?? [];
  const reason = warning.is_today_live === false
    ? "仅当日盘中有分时"
    : warning.reason
      ? REASON_LABEL[warning.reason] || warning.reason
      : warning.reasons?.[0] || warning.gaps?.[0] || "";

  if (stage === "unavailable") {
    return (
      <div className={`oab-block oab-reversal ${STAGE_CLASS[stage] || "is-unavailable"}`} aria-label="接力失败预警">
        <strong>接力失败</strong>
        <span className="oab-reversal-headline">{displayHeadline}</span>
        <small>{reason || "指数分时或涨停桶暂不可用"}</small>
      </div>
    );
  }

  const indexText = indices
    .slice(0, 3)
    .map((item) => `${item.name} ${fmtPct(item.drawdown_pct)}`)
    .join(" / ");
  const caseText = summary
    ? summary.status === "insufficient" || summary.n < 8
      ? `同型样本 ${summary.n} 日，样本不足`
      : `同型 ${summary.n} 日：收跌 ${summary.negative_n}、深跌 ${summary.deep_drop_n}，中位 ${fmtPct(summary.median_next_index_pct)}`
    : "同型样本不足";

  const onCopy = async () => {
    const ok = await copyText(buildShareCopy(warning));
    setCopyState(ok ? "copied" : "failed");
  };

  return (
    <div className={`oab-block oab-reversal ${STAGE_CLASS[stage] || ""}`} aria-label="接力失败预警">
      <strong>接力失败</strong>
      <span className={`oab-reversal-headline ${STAGE_CLASS[stage] || ""}`}>{displayHeadline}</span>
      {prev && (
        <small>
          昨日 {fmtNum(prev.limit_up)} 涨停 / 上涨 {fmtPct(prev.up_ratio)}
        </small>
      )}
      {open && (
        <small>
          今日首桶 {fmtNum(open.count)}（{fmtRatio(open.ratio)}）
        </small>
      )}
      {indices.length > 0 && (
        <small className="oab-reversal-index">{indexText}</small>
      )}
      {ecology?.broken_rate != null && (
        <small>
          炸板率 {fmtRatio(ecology.broken_rate)}
          {ecology.broken_rate_delta_pp != null
            ? `（较指数高点 +${ecology.broken_rate_delta_pp.toFixed(1)}pp）`
            : ""}
        </small>
      )}
      {ecology?.current_up != null && (
        <small>涨停 {ecology.current_up}/{fmtNum(ecology.peak_up)}</small>
      )}
      {warning.main_net_yi != null && (
        <small>主力 {fmtYi(warning.main_net_yi)}</small>
      )}
      {warning.reasons && warning.reasons.length > 0 && (
        <small className="oab-reversal-reasons">
          {warning.reasons.slice(0, 3).join(" · ")}
        </small>
      )}
      {reason && !(warning.reasons && warning.reasons.includes(reason)) && (
        <small className="oab-reversal-reasons">{reason}</small>
      )}
      {warning.actions && warning.actions.length > 0 && (
        <small className="oab-reversal-action">{warning.actions.join(" · ")}</small>
      )}
      <small className="oab-reversal-cases-summary">{caseText}</small>
      <button
        type="button"
        className="oab-reversal-copy"
        onClick={onCopy}
        title="复制盘后案例文案，可手动发小红书；不会自动发帖"
      >
        {copyState === "copied" ? "已复制" : copyState === "failed" ? "复制失败" : "复制案例文案"}
      </button>
      {cases.length > 0 && (
        <details className="oab-reversal-cases">
          <summary>最近案例</summary>
          <ul>
            {cases.slice(0, 3).map((item) => (
              <li key={item.trade_date}>
                {item.trade_date} · 前日 {item.prev_limit_up} 涨停 · 首桶 {item.next_open_reception}
                （{fmtRatio(item.open_ratio)}）· {item.outcome} {fmtPct(item.next_index_pct)}
              </li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}
