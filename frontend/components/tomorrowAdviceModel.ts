/** 次日交易建议卡纯逻辑：与渲染解耦，真单测见 tests/tomorrowAdvice.test.ts。 */

export interface PickCountItem {
  id: number;
  name: string;
  count: number;
  tier?: string;      // 准入分级（2026-09-16 拍板C）：A现役排前
  shadowCount?: number; // 影子票（不计入 count，只作提示）
}

export interface HoldingRiskSummary {
  holdingCount: number;
  missingStopCount: number;
  unconfirmedOrderCount: number;
}

/** 准入分级排序：A现役 → B观察（C退役器在归档后不再出现）；级内保持原次序。 */
export function sortByTier(items: PickCountItem[]): PickCountItem[] {
  const rank = { A: 0, B: 1, C: 2 } as Record<string, number>;
  return [...items].sort(
    (a, b) => (rank[a.tier || "B"] ?? 1) - (rank[b.tier || "B"] ?? 1),
  );
}

/** 出票摘要行："#11×2 · #13×1"（紧凑，全名进 tooltip）；零票返回空串由调用方兜底。 */
export function pickSummaryText(items: PickCountItem[]): string {
  return items
    .filter((item) => item.count > 0)
    .map((item) => `#${item.id}×${item.count}`)
    .join(" · ");
}

export function pickTooltip(items: PickCountItem[]): string {
  return items
    .filter((item) => item.count > 0)
    .map((item) => `#${item.id} ${item.name} ×${item.count}`)
    .join("\n");
}

/** 影子票合计提示：姿态闸冻结段样本不进出票汇总，只在 tooltip 说明去向。 */
export function shadowTooltipNote(items: PickCountItem[]): string | null {
  const shadow = items.reduce((sum, item) => sum + (item.shadowCount || 0), 0);
  return shadow > 0
    ? `另有影子票 ${shadow} 只（防守日姿态闸冻结段样本，不计战绩与建议，跟踪页可查）`
    : null;
}

export function totalPickCount(items: PickCountItem[]): number {
  return items.reduce((sum, item) => sum + item.count, 0);
}

/**
 * 节奏行：风控权限优先于情绪相位。forbidden/observe 时只给权限动作，
 * 避免同卡出现「禁止新开仓」+「小范围验证主线前排」的打架文案
 * （2026-10-18 复盘卡审查 P1）。情绪相位文案仍保留在「市场风控状态」区。
 */
export function rhythmActionText(
  permission: string,
  primaryAction: string,
  verdictAction?: string | null,
): string {
  if (permission === "forbidden" || permission === "observe") return primaryAction;
  return verdictAction || primaryAction;
}

/** 持仓行动项：补防守价 > 确认条件单 > 无待办；空仓单列（明日只剩防守动作）。 */
export function holdingActionText(holding: HoldingRiskSummary | undefined): string {
  if (!holding || holding.holdingCount === 0) return "空仓：明日只有防守动作，无持仓待办";
  if (holding.missingStopCount > 0) {
    return `先补 ${holding.missingStopCount} 只持仓的防守价，再考虑任何新仓`;
  }
  if (holding.unconfirmedOrderCount > 0) {
    return `确认 ${holding.unconfirmedOrderCount} 只持仓的止损条件单`;
  }
  return "持仓止损已全部确认，无持仓待办";
}

/**
 * forbidden/observe 两档纪律闸门拦 buy/add（discipline.ts tomorrow_gate_closed），
 * 而选股器出票走独立的情绪门禁——此行专防「权限影响出票」的误解。
 */
export function gateHint(permission: string): string | null {
  return permission === "forbidden" || permission === "observe"
    ? "出票不受权限影响，但手动买入/加仓会被纪律闸门拦截"
    : null;
}
