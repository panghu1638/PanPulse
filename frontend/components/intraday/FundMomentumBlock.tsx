"use client";

import { useState } from "react";

import { copyText } from "@/lib/clipboard";
import type { FundMomentumCase, FundMomentumWarning } from "@/types";

const CASE_LIMIT = 2;

const STAGE_HEADLINE: Record<string, string> = {
  none: "资金动能正常",
  watch: "资金动能观察",
  decay: "资金动能衰减",
  outflow: "流入转流出",
  unavailable: "资金动能监控不可用",
};

const STAGE_CLASS: Record<string, string> = {
  watch: "is-watch",
  decay: "is-decay",
  outflow: "is-outflow",
  unavailable: "is-unavailable",
};

const fmtYi = (value: number | null | undefined) =>
  value == null ? "--" : `${value >= 0 ? "+" : ""}${value.toFixed(1)}亿`;

const fmtPct = (value: number | null | undefined) =>
  value == null ? "--" : `${value >= 0 ? "+" : ""}${value.toFixed(2)}%`;

const fmtGiveback = (value: number | null | undefined) =>
  value == null ? "--" : `${value.toFixed(1)}%`;

const usableCases = (warning: FundMomentumWarning): FundMomentumCase[] => {
  const tradeDate = warning.trade_date || "";
  return (warning.cases ?? []).filter(
    (item) => item.trade_date && (!tradeDate || item.trade_date < tradeDate),
  );
};

const closeSegment = (item: FundMomentumCase): string => {
  if (!item.close_bucket) return "收盘 ";
  const label = item.close_bucket === "15:00" ? "收盘" : "末档";
  return `${item.close_bucket} ${label} `;
};

const caseLine = (item: FundMomentumCase): string =>
  `案例：${item.trade_date} ${item.peak_bucket} 峰值 ${fmtYi(item.peak_yi)} → ` +
  `${item.trigger_bucket} 触发 ${fmtYi(item.trigger_yi)} → ` +
  `${closeSegment(item)}${fmtYi(item.close_yi)}，${item.outcome}` +
  (item.match_note ? `（${item.match_note}）` : "");

const caseText = (warning: FundMomentumWarning): string => {
  const summary = warning.case_summary;
  if (!summary || !summary.n) return "历史样本不足";
  const suffix =
    summary.status === "ok" && summary.n >= 8 ? "" : "，样本不足";
  return `历史样本 ${summary.n} 例：继续流出 ${summary.continued_n}、午后回流 ${summary.recovered_n}${suffix}`;
};

export function buildShareCopy(warning: FundMomentumWarning): string {
  const stage = warning.stage || "unavailable";
  const headline = STAGE_HEADLINE[stage] || "资金动能";
  const lines = [`${warning.trade_date || ""} ${headline}`.trim()];
  if (warning.peak_net_yi != null || warning.current_net_yi != null) {
    lines.push(
      `${warning.peak_bucket || "--"} 峰值 ${fmtYi(warning.peak_net_yi)} → ` +
        `${warning.current_bucket || "--"} ${fmtYi(warning.current_net_yi)}`,
    );
  }
  if (stage === "outflow") {
    lines.push("主力净额由正转负");
    if (warning.peak_net_yi != null && warning.current_net_yi != null) {
      lines.push(
        `峰值至今回落 ${Math.abs(
          warning.peak_net_yi - warning.current_net_yi,
        ).toFixed(1)}亿`,
      );
    }
  } else if (warning.consecutive_down != null || warning.giveback_pct != null) {
    lines.push(
      `连续 ${warning.consecutive_down ?? "--"} 档下降，回吐 ${fmtGiveback(warning.giveback_pct)}`,
    );
  }
  const indices = warning.index_structure ?? [];
  if (indices.length > 0) {
    lines.push(
      `指数自高点：${indices
        .slice(0, 3)
        .map((item) => `${item.name} ${fmtPct(item.drawdown_pct)}`)
        .join(" / ")}`,
    );
  }
  const actions = warning.actions ?? [];
  if (actions.length > 0) lines.push(`动作：${actions.join("、")}`);
  lines.push(caseText(warning));
  lines.push(...usableCases(warning).slice(0, CASE_LIMIT).map(caseLine));
  lines.push("风险提示：仅形态参考，不构成交易建议。");
  return lines.join("\n");
}

export default function FundMomentumBlock({
  warning,
}: {
  warning?: FundMomentumWarning;
}) {
  const [copyState, setCopyState] = useState<"idle" | "copied" | "failed">("idle");

  if (!warning) {
    return (
      <div className="oab-block oab-momentum is-unavailable" aria-label="资金动能预警">
        <strong>资金动能</strong>
        <small>暂未接入</small>
      </div>
    );
  }

  const stage = warning.stage || "unavailable";
  const headline = STAGE_HEADLINE[stage] || "资金动能";
  const displayHeadline =
    warning.is_today_live === false ? `${headline}（历史日）` : headline;
  const indices = warning.index_structure ?? [];
  const actions = warning.actions ?? [];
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
        className={`oab-block oab-momentum ${STAGE_CLASS[stage] || "is-unavailable"}`}
        aria-label="资金动能预警"
      >
        <strong>资金动能</strong>
        <span className="oab-momentum-headline">{displayHeadline}</span>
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
      className={`oab-block oab-momentum ${STAGE_CLASS[stage] || ""}`}
      aria-label="资金动能预警"
    >
      <strong>资金动能</strong>
      <span className={`oab-momentum-headline ${STAGE_CLASS[stage] || ""}`}>
        {displayHeadline}
      </span>
      {(warning.peak_net_yi != null || warning.current_net_yi != null) && (
        <small>
          {warning.peak_bucket || "--"} {fmtYi(warning.peak_net_yi)} →{" "}
          {warning.current_bucket || "--"} {fmtYi(warning.current_net_yi)}
        </small>
      )}
      {stage === "outflow" ? (
        <small>主力净额由正转负</small>
      ) : (
        (warning.consecutive_down != null || warning.giveback_pct != null) && (
          <small>
            连续 {warning.consecutive_down ?? "--"} 档 · 回吐{" "}
            {fmtGiveback(warning.giveback_pct)}
          </small>
        )
      )}
      {indices.length > 0 && (
        <small className="oab-momentum-index">
          {indices
            .slice(0, 3)
            .map((item) => `${item.name} ${fmtPct(item.drawdown_pct)}`)
            .join(" / ")}
        </small>
      )}
      {actions.length > 0 && (
        <small className="oab-momentum-action">{actions.join(" · ")}</small>
      )}
      <small className="oab-momentum-cases-summary">{caseText(warning)}</small>
      {shownCases.map((item) => (
        <small className="oab-momentum-case" key={item.trade_date}>
          {caseLine(item)}
        </small>
      ))}
      <button
        type="button"
        className="oab-momentum-copy"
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
        <details className="oab-momentum-cases">
          <summary>更早历史样本</summary>
          <ul>
            {restCases.map((item) => (
              <li key={item.trade_date}>
                {caseLine(item)}
              </li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}
