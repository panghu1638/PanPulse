import type { MarketPulseDay } from "@/types";

export type VerdictOutcome = "hit" | "miss" | "neutral" | "no_data";

export type VerdictAuditRecord = {
  planDate: string;
  resultDate: string;
  planPermission: MarketPulseDay["plan_permission"];
  planLabel: string;
  planSource: MarketPulseDay["plan_source"];
  phase: string;
  outcome: VerdictOutcome;
  reason: string;
  premiumPct: number | null;
  score: number | null;
  limitDown: number | null;
};

export type VerdictAuditStats = {
  records: VerdictAuditRecord[];
  latest: VerdictAuditRecord | null;
  hits: number;
  misses: number;
  neutrals: number;
  scored: number;
  hitRatePct: number | null;
  byPhase: Array<{ phase: string; hits: number; misses: number; hitRatePct: number | null }>;
  backfillCount: number;
};

const outcomeLabels: Record<VerdictOutcome, string> = {
  hit: "命中",
  miss: "偏差",
  neutral: "中性",
  no_data: "无数据",
};

export function verdictOutcomeLabel(outcome: VerdictOutcome) {
  return outcomeLabels[outcome];
}

function premiumText(premium: number) {
  return `${premium >= 0 ? "+" : ""}${premium.toFixed(2)}%`;
}

/**
 * 用 D+1 的实际反馈验证 D 日收盘生成的明日预案。
 * 主证据是 D+1 的昨日涨停溢价（即 D 日强势股在 D+1 的真实回报），
 * 溢价缺失时退回 D+1 情绪评分。
 */
export function evaluatePlanOutcome(
  plan: MarketPulseDay,
  result: MarketPulseDay,
): { outcome: VerdictOutcome; reason: string } {
  const permission = plan.plan_permission;
  if (!permission) return { outcome: "no_data", reason: "该日没有留存预案" };
  const premium = result.next_day_premium_pct;
  const score = result.operation_score;
  const limitDown = result.limit_down;

  if (premium == null && score == null) {
    return { outcome: "no_data", reason: "次日反馈数据缺失" };
  }

  const defensive = permission === "forbidden" || permission === "observe";
  if (defensive) {
    if (premium != null) {
      if (premium < 1) return { outcome: "hit", reason: `次日强势股溢价仅 ${premiumText(premium)}，回避正确` };
      if (premium >= 2) return { outcome: "miss", reason: `次日强势股溢价 ${premiumText(premium)}，防守错过了赚钱窗口` };
      return { outcome: "neutral", reason: `次日溢价 ${premiumText(premium)}，参与与否差异不大` };
    }
    if (score! < 50) return { outcome: "hit", reason: `次日情绪评分 ${score}，环境确实偏弱` };
    if (score! >= 65) return { outcome: "miss", reason: `次日情绪评分回升到 ${score}，防守偏保守` };
    return { outcome: "neutral", reason: `次日情绪评分 ${score}，环境中性` };
  }

  if (permission === "trial") {
    if (premium != null) {
      if (premium >= 0.5) return { outcome: "hit", reason: `次日强势股溢价 ${premiumText(premium)}，试错有正反馈` };
      if (premium <= -1.5) return { outcome: "miss", reason: `次日强势股溢价 ${premiumText(premium)}，试错会直接亏损` };
      return { outcome: "neutral", reason: `次日溢价 ${premiumText(premium)}，试错盈亏接近打平` };
    }
    if (score! >= 55) return { outcome: "hit", reason: `次日情绪评分 ${score}，试错环境成立` };
    if (score! < 40) return { outcome: "miss", reason: `次日情绪评分仅 ${score}，试错环境恶化` };
    return { outcome: "neutral", reason: `次日情绪评分 ${score}，环境中性` };
  }

  // normal：允许正常试仓，要求次日兑现且亏钱效应可控
  if (premium != null) {
    if (premium >= 1 && (limitDown == null || limitDown <= 20)) {
      return { outcome: "hit", reason: `次日强势股溢价 ${premiumText(premium)} 且跌停可控，开仓正确` };
    }
    if (premium < 0 || (limitDown != null && limitDown > 30)) {
      return { outcome: "miss", reason: `次日溢价 ${premiumText(premium)}${limitDown != null && limitDown > 30 ? `、跌停 ${limitDown} 家` : ""}，正常开仓过于激进` };
    }
    return { outcome: "neutral", reason: `次日溢价 ${premiumText(premium)}，兑现程度一般` };
  }
  if (score! >= 58) return { outcome: "hit", reason: `次日情绪评分 ${score}，开仓环境延续` };
  if (score! < 45) return { outcome: "miss", reason: `次日情绪评分回落到 ${score}，开仓判断偏差` };
  return { outcome: "neutral", reason: `次日情绪评分 ${score}，环境中性` };
}

export function buildVerdictAudit(days: MarketPulseDay[]): VerdictAuditStats {
  const ordered = [...days].sort((a, b) => a.trade_date.localeCompare(b.trade_date));
  const records: VerdictAuditRecord[] = [];
  for (let index = 1; index < ordered.length; index += 1) {
    const plan = ordered[index - 1];
    const result = ordered[index];
    const { outcome, reason } = evaluatePlanOutcome(plan, result);
    records.push({
      planDate: plan.trade_date,
      resultDate: result.trade_date,
      planPermission: plan.plan_permission,
      planLabel: plan.plan_label,
      planSource: plan.plan_source,
      phase: plan.phase,
      outcome,
      reason,
      premiumPct: result.next_day_premium_pct,
      score: result.operation_score,
      limitDown: result.limit_down,
    });
  }

  const scoredRecords = records.filter((record) => record.outcome === "hit" || record.outcome === "miss");
  const hits = scoredRecords.filter((record) => record.outcome === "hit").length;
  const misses = scoredRecords.length - hits;
  const phaseMap = new Map<string, { hits: number; misses: number }>();
  for (const record of scoredRecords) {
    const phase = record.phase || "未记录";
    const entry = phaseMap.get(phase) || { hits: 0, misses: 0 };
    if (record.outcome === "hit") entry.hits += 1;
    else entry.misses += 1;
    phaseMap.set(phase, entry);
  }
  const byPhase = [...phaseMap.entries()]
    .map(([phase, entry]) => ({
      phase,
      hits: entry.hits,
      misses: entry.misses,
      hitRatePct: entry.hits + entry.misses > 0
        ? Math.round(entry.hits / (entry.hits + entry.misses) * 100)
        : null,
    }))
    .sort((a, b) => (b.hits + b.misses) - (a.hits + a.misses));

  return {
    records,
    latest: records.length ? records[records.length - 1] : null,
    hits,
    misses,
    neutrals: records.filter((record) => record.outcome === "neutral").length,
    scored: scoredRecords.length,
    hitRatePct: scoredRecords.length ? Math.round(hits / scoredRecords.length * 100) : null,
    byPhase,
    backfillCount: records.filter((record) => record.planSource === "backfill").length,
  };
}
