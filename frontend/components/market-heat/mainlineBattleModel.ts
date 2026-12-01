import type {
  BattlePlanItem,
  DecisionWorkbenchItem,
  MarketLimitStock,
} from "@/types";
import type { DecisionItem } from "./shared";

export type MainlineBattleStage =
  | "brewing"
  | "confirming"
  | "accelerating"
  | "divergence"
  | "retreat";

export type MainlineBattleLeader = {
  tsCode: string;
  symbol: string;
  name: string;
  streak: number;
  firstLimitTime: string | null;
};

export type MainlineBattleCard = {
  family: string;
  stage: MainlineBattleStage;
  stateLabel: string;
  previousStateLabel: string | null;
  /** 昨日状态是否已知（2026-11-04 R1/F1）：workbench 有该家族条目才为 true；
   *  false=接口失败/未覆盖，昨日状态是缺档不是空——消费方不得把缺档
   *  当「新进」或状态变化 */
  previousKnown: boolean;
  representativeSector: string;
  members: string[];
  directTodayNetYi: number | null;
  directFiveDayNetYi: number | null;
  sectorPct: number | null;
  breadth: number | null;
  score: number | null;
  leaders: MainlineBattleLeader[];
  riskLeaders: MainlineBattleLeader[];
  execTierLabel: string | null;
  capNote: string | null;
  invalidationReasons: string[];
  degraded: boolean;
  evidence: string;
};

export type MainlineBattleCardsInput = {
  items: DecisionItem[];
  workbench: Record<string, DecisionWorkbenchItem>;
  battle?: Record<string, BattlePlanItem>;
  limitUpStocks?: MarketLimitStock[];
  brokenStocks?: MarketLimitStock[];
};

export const MAINLINE_BATTLE_STAGES: Array<{
  key: MainlineBattleStage;
  label: string;
  action: string;
}> = [
  { key: "brewing", label: "发酵", action: "只跟踪" },
  { key: "confirming", label: "确认", action: "可准备" },
  { key: "accelerating", label: "加速", action: "可参与" },
  { key: "divergence", label: "分歧", action: "只防守" },
  { key: "retreat", label: "退潮", action: "回避" },
];

const STATE_LABELS: Record<string, string> = {
  mainline: "共振确认",
  reflow: "主动回流",
  repair: "修复",
  absorption: "被动承接",
  watch: "等待确认",
  distribution: "冲高兑现",
  retreat: "主动撤退",
};

const STAGE_BY_STATE: Record<string, MainlineBattleStage> = {
  watch: "brewing",
  reflow: "confirming",
  repair: "confirming",
  absorption: "confirming",
  mainline: "accelerating",
  distribution: "divergence",
  retreat: "retreat",
};

const STAGE_RANK: Record<MainlineBattleStage, number> = {
  accelerating: 0,
  confirming: 1,
  brewing: 2,
  divergence: 3,
  retreat: 4,
};

type FamilyGroup = {
  family: string;
  items: DecisionItem[];
};

function representativeRank(item: DecisionItem): number {
  if (item.directFundItem?.score != null) return item.directFundItem.score;
  if (item.directTodayNetYi != null) return item.directTodayNetYi;
  if (item.currentSectorPct != null) return item.currentSectorPct;
  return Number.NEGATIVE_INFINITY;
}

function uniqueNames(values: Array<string | null | undefined>): string[] {
  const seen = new Set<string>();
  const output: string[] = [];
  for (const value of values) {
    const name = value?.trim();
    if (!name || seen.has(name)) continue;
    seen.add(name);
    output.push(name);
  }
  return output;
}

function stageFor(state: string, extra: DecisionWorkbenchItem | undefined): MainlineBattleStage {
  if ((extra?.retreat_warning?.signal_count || 0) > 0) return "retreat";
  if (extra?.divergence_check?.quality === "malign") return "divergence";
  return STAGE_BY_STATE[state] || "brewing";
}

function toLeader(
  value: NonNullable<DecisionWorkbenchItem["leaders"]>[number],
): MainlineBattleLeader {
  return {
    tsCode: value.ts_code,
    symbol: value.symbol,
    name: value.name,
    streak: value.streak,
    firstLimitTime: null,
  };
}

function stockSectorNames(stock: MarketLimitStock): string[] {
  // board_display 是概念修正后的展示口径；存在时不再回退壳行业，避免“地产票
  // 因行业字段恰好叫半导体”被误挂到半导体家族。
  const display = stock.board_display?.trim();
  if (display) return [display];
  return uniqueNames([stock.industry, stock.concept]);
}

function exactStockMatch(
  stock: MarketLimitStock,
  sectors: Set<string>,
): boolean {
  return stockSectorNames(stock).some((name) => sectors.has(name));
}

function sortLeaders(leaders: MainlineBattleLeader[]): MainlineBattleLeader[] {
  return [...leaders].sort((left, right) =>
    right.streak - left.streak
    || (left.firstLimitTime || "99:99:99").localeCompare(right.firstLimitTime || "99:99:99")
    || left.name.localeCompare(right.name, "zh-CN"),
  );
}

function dedupeLeaders(leaders: MainlineBattleLeader[]): MainlineBattleLeader[] {
  const seen = new Set<string>();
  return leaders.filter((leader) => {
    const key = leader.tsCode || leader.symbol || leader.name;
    if (!key || seen.has(key)) return false;
    seen.add(key);
    return true;
  });
}

function buildLeaders(
  extra: DecisionWorkbenchItem | undefined,
  sectors: Set<string>,
  stocks: MarketLimitStock[],
): MainlineBattleLeader[] {
  const prepared = (extra?.board_leaders?.length ? extra.board_leaders : extra?.leaders || [])
    .map(toLeader);
  const fallback = stocks
    .filter((stock) => exactStockMatch(stock, sectors))
    .map((stock) => ({
      tsCode: stock.ts_code,
      symbol: stock.symbol,
      name: stock.name,
      streak: stock.streak,
      firstLimitTime: stock.first_limit_time,
    }));
  return sortLeaders(dedupeLeaders([...prepared, ...fallback])).slice(0, 4);
}

export function buildMainlineBattleCards({
  items,
  workbench,
  battle = {},
  limitUpStocks = [],
  brokenStocks = [],
}: MainlineBattleCardsInput): MainlineBattleCard[] {
  const groups = new Map<string, DecisionItem[]>();
  for (const item of items) {
    const family = item.family || item.sector;
    const group = groups.get(family) || [];
    group.push(item);
    groups.set(family, group);
  }

  const familyGroups: FamilyGroup[] = [...groups.entries()].map(([family, groupItems]) => ({
    family,
    items: groupItems,
  }));

  return familyGroups.map(({ family, items: groupItems }) => {
    const representative = [...groupItems].sort((left, right) =>
      representativeRank(right) - representativeRank(left)
      || left.sector.localeCompare(right.sector, "zh-CN"),
    )[0];
    const extra = workbench[representative.sector];
    const members = uniqueNames(groupItems.map((item) => item.sectorDisplay || item.sector));
    const sectors = new Set([representative.sector, ...members]);
    const familyState = extra?.family_state;
    const state = familyState || representative.decisionState;
    const stateLabel = familyState
      ? extra?.family_state_label || STATE_LABELS[familyState] || familyState
      : representative.decisionLabel;
    const previousStateLabel = familyState
      ? extra?.family_previous_state
        ? STATE_LABELS[extra.family_previous_state] || extra.family_previous_state
        : null
      : extra?.previous_label || null;
    // R1/F1（2026-11-04）：昨日状态已知性单列——extra 缺席时
    // previousStateLabel 虽为 null 但那是缺档，不是「昨日无状态」
    const previousKnown = extra != null;

    const invalidationReasons = uniqueNames([
      ...(extra?.retreat_warning?.reasons || []),
      ...(extra?.divergence_check?.quality === "malign"
        ? [extra.divergence_check.label, ...extra.divergence_check.reasons]
        : []),
    ]);

    const leaders = buildLeaders(extra, sectors, limitUpStocks);
    const riskLeaders = sortLeaders(dedupeLeaders(
      brokenStocks
        .filter((stock) => exactStockMatch(stock, sectors))
        .map((stock) => ({
          tsCode: stock.ts_code,
          symbol: stock.symbol,
          name: stock.name,
          streak: stock.streak,
          firstLimitTime: stock.first_limit_time,
        })),
    )).slice(0, 3);

    const plan = battle[representative.sector];
    return {
      family,
      stage: stageFor(state, extra),
      stateLabel,
      previousStateLabel,
      previousKnown,
      representativeSector: representative.sector,
      members,
      directTodayNetYi: representative.directTodayNetYi,
      directFiveDayNetYi: representative.directFiveDayNetYi,
      sectorPct: representative.currentSectorPct ?? representative.directFundItem?.pct_chg ?? null,
      breadth: representative.currentBreadth ?? representative.directFundItem?.up_ratio ?? null,
      score: representative.directFundItem?.score ?? null,
      leaders,
      riskLeaders,
      execTierLabel: plan?.exec_tier_label || null,
      capNote: plan?.cap_note || null,
      invalidationReasons,
      degraded: !extra || !representative.directFundItem || leaders.length === 0,
      evidence: representative.evidence,
    };
  }).sort((left, right) =>
    STAGE_RANK[left.stage] - STAGE_RANK[right.stage]
    || (right.score ?? Number.NEGATIVE_INFINITY) - (left.score ?? Number.NEGATIVE_INFINITY)
    || (right.directTodayNetYi ?? Number.NEGATIVE_INFINITY) - (left.directTodayNetYi ?? Number.NEGATIVE_INFINITY)
    || left.family.localeCompare(right.family, "zh-CN"),
  );
}
