/** 体检面板（2026-11-10 P1）格式化纯函数：只摆事实，缺档显式，不下结论。 */
import type {
  PositionConclusion,
  PositionVerdictGroup,
  PositionVerdictStats,
  WatchHealthFlowDay,
  WatchHealthMissing,
  WatchHealthSentiment,
  WatchVerdict,
} from "@/types";

import { fmtPct, fmtYi } from "./watchFormat";

const RELATIVE_DAYS = ["今天·盘中", "昨天", "前天"];

export function flowDayRows(days: WatchHealthFlowDay[]) {
  const liveTail = days.length > 0 && days[days.length - 1].live;
  return days.map((d, i) => ({
    key: d.date,
    label: liveTail ? RELATIVE_DAYS[days.length - 1 - i] ?? d.date.slice(5) : d.date.slice(5),
    amount: fmtYi(d.main_net),
    pct: d.float_pct == null ? "--" : `${fmtPct(d.float_pct)}%`,
    value: d.main_net,
  }));
}

export function layerMissingText(layer: WatchHealthMissing): string {
  return layer.reason ? `缺档 · ${layer.reason}` : "缺档";
}

export function holdingDaysText(days: number | null, max: number | null): string {
  const limit = max ?? 2;
  const over = days != null && days > limit ? "（超期）" : "";
  return `${days ?? "--"} / ${limit} 日${over}`;
}

const VERDICT_LABELS: Record<WatchVerdict["verdict"], string> = {
  real: "真拉", doubt: "存疑", trap: "疑似诱多", unknown: "判不了", flat: "未拉升",
  dump: "疑似出货", washout: "疑似洗盘(已降级)", pullback_doubt: "回落存疑",
};
const VOTE_NAMES: Record<string, string> = { flow: "资金", vwap: "均价", volume: "量价", sector: "板块", seal: "封板" };
const VOTE_MARKS: Record<string, string> = { "1": "+", "0": "0", "-1": "−" };

export function verdictText(verdict: WatchVerdict | null): string {
  if (!verdict) return "非交易时段，未判";
  const votes = Object.entries(verdict.votes)
    .map(([key, value]) => `${VOTE_NAMES[key] ?? key}${value == null ? "?" : VOTE_MARKS[String(value)]}`)
    .join(" ");
  return votes ? `${VERDICT_LABELS[verdict.verdict]} · ${votes}` : VERDICT_LABELS[verdict.verdict];
}

export function sentimentText(sentiment: WatchHealthSentiment): string {
  if (!sentiment.available) return sentiment.reason ? `情绪缺档 · ${sentiment.reason}` : "情绪缺档";
  const reasons = (sentiment.factor_reasons ?? []).join("；");
  const day = sentiment.trade_date ? `（${sentiment.trade_date.slice(5)} 收档）` : "";
  return `情绪系数 ${sentiment.factor ?? "--"}${day}${reasons ? ` · ${reasons}` : ""}`;
}

export const LOGIC_STATUS_LABELS: Record<string, string> = {
  valid: "有效", weakened: "削弱", invalid: "失效",
};

// ---------------- 持仓结论（2026-11-11 P3） ----------------

const LAYER_NAMES: Array<[keyof PositionConclusion["votes"], string]> = [
  ["intraday", "分时"], ["flow", "资金"], ["sector", "板块"], ["market", "大盘"],
];

export function conclusionVotesText(votes: PositionConclusion["votes"]): string {
  return LAYER_NAMES.map(([key, name]) => {
    const v = votes[key];
    return `${name}${v == null ? "?" : VOTE_MARKS[String(v)]}`;
  }).join(" ");
}

function signedPct(value: number | null): string {
  return value == null ? "--" : `${fmtPct(value)}%`;
}

function ciText(ci?: [number, number]): string {
  return ci ? ` [${fmtPct(ci[0])}, ${fmtPct(ci[1])}]` : "";
}

function groupText(label: string, g: PositionVerdictGroup): string {
  if (g.n === 0) return `${label} 无样本`;
  return `${label} n=${g.n}（${g.days}日）T+1净${signedPct(g.mean_t1_net)}${ciText(g.ci_t1)} T+3净${signedPct(g.mean_t3_net)}${ciText(g.ci_t3)}`;
}

/** 结论战绩一行：减/清组 vs 持有组；未达门槛只报计数均值并写明门槛，不出结论。 */
export function positionStatsText(stats: PositionVerdictStats | null): string {
  if (!stats) return "结论战绩暂不可用";
  const gate = stats.verdict === "样本不足" ? `样本不足，各组需≥${stats.min_days}交易日；` : "";
  return `${groupText("减/清", stats.groups.exit)} · ${groupText("持有", stats.groups.hold)}（${gate}扣往返${stats.cost_pct}%）`;
}
