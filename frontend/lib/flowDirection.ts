import type { DecisionWorkbenchItem } from "@/types";

/**
 * 资金方向纯函数（每日决策简报第三节）。
 *
 * 设计约定（与后端 ai_briefing._briefing_direction_items 同规则）：
 * - 方向按家族判词划分：家族=仓位决策单位，主线家族的撤退成员板是
 *   成员轮动不占防御席位（AI应用·通信算力案例），家族无账回退单板判词；
 * - 排序主键=判词强度（共振确认>回流>修复>被动承接；撤退>兑现），
 *   次键=5日净额率（净额/成交额%，无量纲——绝对额让巨型板块靠体量
 *   霸榜、纯比率让小成交板块抢跑），三键当日净额，RS 收尾；
 * - 资金/强弱全空的快照概念板不进方向列表（旧版把无数据当最弱排
 *   防御首位，真实出血点反被挤出）。
 */

const OFFENSE_STATES = new Set(["mainline", "reflow", "repair"]);
const DEFENSE_STATES = new Set(["distribution", "retreat"]);
const OFFENSE_RANK: Record<string, number> = { mainline: 0, reflow: 1, repair: 2, absorption: 3 };
const DEFENSE_RANK: Record<string, number> = { retreat: 0, distribution: 1 };

/** 当日净额：大单口径为主，缺失用直接口径兜底 */
export function flowToday(item: DecisionWorkbenchItem): number | null {
  return item.large_order_net_yi ?? item.direct_today_net_yi ?? null;
}

/** 5日净额率（%）：后端预计算的 flow_rate_5d_pct 为单一事实源，旧缓存回退本地算 */
export function flowRate5d(item: DecisionWorkbenchItem): number | null {
  if (item.flow_rate_5d_pct != null) return item.flow_rate_5d_pct;
  if (item.direct_five_day_net_yi == null || !item.amount_yi) return null;
  return (item.direct_five_day_net_yi / item.amount_yi) * 100;
}

/** 有无方向证据：资金/强弱全空的快照板不进方向列表 */
export function hasDirectionEvidence(item: DecisionWorkbenchItem): boolean {
  return item.relative_strength_5d != null || flowToday(item) != null
    || item.direct_five_day_net_yi != null;
}

/** 方向按家族判词划分（家族=仓位决策单位），家族无账回退单板判词 */
export function familySide(item: DecisionWorkbenchItem): "offense" | "defense" {
  if (OFFENSE_STATES.has(item.family_state || "")) return "offense";
  if (DEFENSE_STATES.has(item.family_state || "")) return "defense";
  return OFFENSE_STATES.has(item.decision_state) ? "offense" : "defense";
}

/** 家族去重 + 排序取前 N：worstFirst=防御（出血最狠在前） */
export function pickDirectionRows(
  source: DecisionWorkbenchItem[],
  worstFirst: boolean,
  limit = 6,
): DecisionWorkbenchItem[] {
  const rankOf = (item: DecisionWorkbenchItem) =>
    (worstFirst ? DEFENSE_RANK : OFFENSE_RANK)[item.decision_state] ?? 9;
  const sentinel = worstFirst ? Infinity : -Infinity;
  const sorted = [...source].sort((a, b) => {
    const rankDelta = rankOf(a) - rankOf(b);
    if (rankDelta !== 0) return rankDelta;
    const rateA = flowRate5d(a) ?? sentinel;
    const rateB = flowRate5d(b) ?? sentinel;
    if (rateA !== rateB) return worstFirst ? rateA - rateB : rateB - rateA;
    const flowA = flowToday(a) ?? sentinel;
    const flowB = flowToday(b) ?? sentinel;
    if (flowA !== flowB) return worstFirst ? flowA - flowB : flowB - flowA;
    const rsA = a.relative_strength_5d ?? -999;
    const rsB = b.relative_strength_5d ?? -999;
    return worstFirst ? rsA - rsB : rsB - rsA;
  });
  const seen = new Set<string>();
  const picked: DecisionWorkbenchItem[] = [];
  for (const item of sorted) {
    const family = item.family || item.sector;
    if (seen.has(family)) continue;
    seen.add(family);
    picked.push(item);
    if (picked.length >= limit) break;
  }
  return picked;
}

/** 进攻/防御两列（先按家族分向，再做证据过滤与排序） */
export function buildDirectionColumns(items: DecisionWorkbenchItem[]): {
  offense: DecisionWorkbenchItem[];
  defense: DecisionWorkbenchItem[];
  excludedCount: number;
} {
  const offenseAll = items.filter((item) => familySide(item) === "offense");
  const defenseAll = items.filter((item) => familySide(item) === "defense");
  const offenseEvidenced = offenseAll.filter(hasDirectionEvidence);
  const defenseEvidenced = defenseAll.filter(hasDirectionEvidence);
  return {
    offense: pickDirectionRows(offenseEvidenced, false),
    defense: pickDirectionRows(defenseEvidenced, true),
    excludedCount:
      offenseAll.length - offenseEvidenced.length + defenseAll.length - defenseEvidenced.length,
  };
}

type LeaderEntry = {
  ts_code: string;
  symbol: string;
  name: string;
  streak: number;
  pct_chg: number | null;
  concept?: string | null;
};

export type LeaderRowMode = "board" | "verified-empty" | "unverified";

/**
 * 「板块内龙头」展示行解析（用户拍板：家族池彻底不进板块行）：
 * - board=本板 BK 成分内核验过的涨停票（唯一展示口径）；
 * - verified-empty=核验过但本板今日无成分内涨停 → 明说，不拿家族池垫；
 * - unverified=成分接口失败未核验 → 也不显示家族池（宁缺毋滥）。
 */
export function leaderRow(
  _leaders: LeaderEntry[] | undefined,
  boardLeaders: LeaderEntry[] | undefined,
): { list: LeaderEntry[]; mode: LeaderRowMode } {
  if (boardLeaders && boardLeaders.length > 0) {
    return { list: boardLeaders, mode: "board" };
  }
  if (boardLeaders) {
    return { list: [], mode: "verified-empty" };
  }
  return { list: [], mode: "unverified" };
}
