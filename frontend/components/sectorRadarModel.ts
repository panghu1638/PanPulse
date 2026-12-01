import type { DecisionWorkbenchItem, DirectSectorFundItem, DirectSectorFundSnapshot, MarketBoard } from "@/types";

export type RadarGroupKey = "mainlines" | "new" | "risks";

export type RadarGroup = {
  key: RadarGroupKey;
  eyebrow: string;
  title: string;
  items: DirectSectorFundItem[];
  empty: string;
};

export type RadarHealth = {
  confidence: number;
  coverage: number;
  ageMinutes: number | null;
  ageLabel: string;
  confidenceLabel: string;
};

type CanonicalSectorVerdict = Pick<
  DecisionWorkbenchItem,
  "decision_state" | "decision_label" | "family" | "family_member_count"
>;

type CompatibleRadarSnapshot = DirectSectorFundSnapshot & {
  confidence?: unknown;
  confidence_score?: unknown;
  coverage?: unknown;
  coverage_pct?: unknown;
  snapshot_age?: unknown;
  snapshot_age_seconds?: unknown;
  snapshot_age_minutes?: unknown;
};

function finiteNumber(value: unknown): number | null {
  if (typeof value === "number" && Number.isFinite(value)) return value;
  if (typeof value === "string" && value.trim()) {
    const parsed = Number(value);
    return Number.isFinite(parsed) ? parsed : null;
  }
  return null;
}

export function clampPercent(value: number) {
  return Math.round(Math.max(0, Math.min(100, value)));
}

export function radarItemKey(item: Pick<DirectSectorFundItem, "board_code" | "sector">) {
  return item.board_code || item.sector;
}

export function uniqueRadarItems(items: DirectSectorFundItem[]) {
  const seen = new Set<string>();
  return items.filter((item) => {
    const key = radarItemKey(item);
    if (!key || seen.has(key)) return false;
    seen.add(key);
    return true;
  });
}

/**
 * The legacy payload exposes three independently-computed arrays. Present them
 * as exclusive command lanes so one sector cannot look bullish and risky at
 * the same time. Risk wins over mainline; mainline wins over a new-entry tag.
 */
export function buildExclusiveRadarGroups(snapshot: DirectSectorFundSnapshot | null | undefined, limit = 3): RadarGroup[] {
  const radar = snapshot?.radar;
  const assigned = new Set<string>();
  const take = (items: DirectSectorFundItem[]) => uniqueRadarItems(items).filter((item) => {
    const key = radarItemKey(item);
    if (assigned.has(key)) return false;
    assigned.add(key);
    return true;
  });

  const risks = take(radar?.risks || []);
  const mainlines = take(radar?.mainlines || []);
  const newEntries = take(radar?.new_entries || []);
  return [
    { key: "mainlines", eyebrow: "主线", title: "主线前排", items: mainlines.slice(0, limit), empty: "暂无共振主线" },
    { key: "new", eyebrow: "新启动", title: "新启动方向", items: newEntries.slice(0, limit), empty: "暂无独立新方向" },
    { key: "risks", eyebrow: "风险", title: "退潮风险", items: risks.slice(0, limit), empty: "暂无重点退潮风险" },
  ];
}

/**
 * The verdict ledger counts theme families, not boards: a hot family would
 * otherwise fill every spotlight slot with near-identical "共振确认" cards.
 * Keep the strongest board per family, and let earlier lanes claim the family
 * first (mainline > risk > reflow), matching the radar digest priority.
 *
 * The reflow lane sorts by today's main net inflow instead of the composite
 * score: the score rewards continuity and can bury a strong single-day reflow
 * such as 液冷服务器 (+86.5亿, 5日 still -235亿) behind broad but tiny inflows.
 */
export function buildCanonicalRadarGroups(
  snapshot: DirectSectorFundSnapshot | null | undefined,
  verdicts: Record<string, CanonicalSectorVerdict>,
  limit = 3,
): RadarGroup[] {
  const items = uniqueRadarItems((snapshot?.items || []).filter((item) => item.taxonomy_level !== "child"));
  const claimedFamilies = new Set<string>();
  const byStates = (states: string[], riskOrder = false, flowOrder = false) => {
    const matched = items
      .filter((item) => states.includes(verdicts[item.sector]?.decision_state || ""))
      .sort((left, right) => riskOrder
        ? (left.score || 0) - (right.score || 0)
        : flowOrder
          ? (right.today_net_yi || 0) - (left.today_net_yi || 0)
            || (right.score || 0) - (left.score || 0)
        : (right.score || 0) - (left.score || 0));
    const picked: DirectSectorFundItem[] = [];
    for (const entry of matched) {
      const family = verdicts[entry.sector]?.family || entry.sector;
      if (claimedFamilies.has(family)) continue;
      claimedFamilies.add(family);
      picked.push(entry);
      if (picked.length >= limit) break;
    }
    return picked;
  };

  const mainlines = byStates(["mainline"]);
  const risks = byStates(["distribution", "retreat"], true);
  const reflows = byStates(["reflow", "repair", "absorption"], false, true);
  return [
    { key: "mainlines", eyebrow: "主线", title: "主线前排", items: mainlines, empty: "暂无确认主线" },
    { key: "new", eyebrow: "回流机会", title: "回流 / 修复", items: reflows, empty: "暂无回流修复方向" },
    { key: "risks", eyebrow: "风险", title: "兑现 / 撤退", items: risks, empty: "暂无重点撤退风险" },
  ];
}

function deriveCoverage(items: DirectSectorFundItem[]) {
  if (!items.length) return 0;
  const fields: Array<keyof DirectSectorFundItem> = ["score", "today_net_yi", "five_day_net_yi", "pct_chg", "up_ratio"];
  let available = 0;
  for (const item of items) {
    for (const field of fields) {
      const value = item[field];
      if (value !== null && value !== undefined && !(typeof value === "number" && Number.isNaN(value))) available += 1;
    }
  }
  return clampPercent((available / (items.length * fields.length)) * 100);
}

function parseAgeMinutes(snapshot: CompatibleRadarSnapshot, nowMs: number) {
  const explicitMinutes = finiteNumber(snapshot.snapshot_age_minutes);
  if (explicitMinutes !== null) return Math.max(0, Math.round(explicitMinutes));
  const explicitSeconds = finiteNumber(snapshot.snapshot_age_seconds) ?? finiteNumber(snapshot.snapshot_age);
  if (explicitSeconds !== null) return Math.max(0, Math.round(explicitSeconds / 60));
  const generatedMs = Date.parse(snapshot.generated_at || "");
  if (!Number.isFinite(generatedMs)) return null;
  return Math.max(0, Math.round((nowMs - generatedMs) / 60_000));
}

function ageLabel(ageMinutes: number | null) {
  if (ageMinutes === null) return "时间未知";
  if (ageMinutes < 1) return "刚刚更新";
  if (ageMinutes < 60) return `${ageMinutes}分钟前`;
  if (ageMinutes < 24 * 60) return `${Math.floor(ageMinutes / 60)}小时前`;
  return `${Math.floor(ageMinutes / (24 * 60))}天前`;
}

export function buildRadarHealth(snapshot: DirectSectorFundSnapshot | null | undefined, nowMs = Date.now()): RadarHealth {
  if (!snapshot) {
    return { confidence: 0, coverage: 0, ageMinutes: null, ageLabel: "时间未知", confidenceLabel: "等待数据" };
  }
  const compatible = snapshot as CompatibleRadarSnapshot;
  const derivedCoverage = deriveCoverage(snapshot.items || []);
  const explicitCoverage = finiteNumber(compatible.coverage_pct) ?? finiteNumber(compatible.coverage);
  const coverage = snapshot.status === "unavailable" ? 0 : clampPercent(explicitCoverage ?? derivedCoverage);
  const derivedConfidence = snapshot.status === "ready"
    ? Math.min(96, Math.round(coverage * 0.78 + 18))
    : snapshot.status === "partial"
      ? Math.min(72, Math.round(coverage * 0.62 + 10))
      : 0;
  const explicitConfidence = finiteNumber(compatible.confidence_score) ?? finiteNumber(compatible.confidence);
  let confidence = clampPercent(explicitConfidence ?? derivedConfidence);
  if (snapshot.status === "partial") confidence = Math.min(confidence, 72);
  if (snapshot.status === "unavailable") confidence = 0;
  const ageMinutes = parseAgeMinutes(compatible, nowMs);
  return {
    confidence,
    coverage,
    ageMinutes,
    ageLabel: ageLabel(ageMinutes),
    confidenceLabel: confidence >= 80 ? "高" : confidence >= 55 ? "中" : confidence > 0 ? "低" : "不可用",
  };
}

import { flow, signed as _signed } from "@/lib/format";

// 板块雷达口径：百分比固定 1 位小数
const signed = (value: number | null, digits = 1, suffix = "%") => _signed(value, digits, suffix);

export function radarEvidence(item: DirectSectorFundItem) {
  return `资金今日 ${flow(item.today_net_yi)} / 5日 ${flow(item.five_day_net_yi)} · 价格 ${signed(item.pct_chg)} · 上涨 ${item.up_ratio == null ? "--" : `${item.up_ratio.toFixed(0)}%`}`;
}

export function radarStructureSummary(item: DirectSectorFundItem) {
  if (!item.structure_label || !item.leading_subsector) return "";
  const lead = item.leading_subsector_pct == null
    ? item.leading_subsector
    : `${item.leading_subsector} ${signed(item.leading_subsector_pct)}`;
  const breadth = item.strong_subsector_count == null || item.subsector_count == null
    ? ""
    : ` · ${item.strong_subsector_count}/${item.subsector_count}转强`;
  return `${item.structure_label} · ${lead}${breadth}`;
}

export function radarInvalidation(item: DirectSectorFundItem) {
  if (item.lifecycle === "retreat") return "解除条件：资金转正、价格企稳且上涨家数回到50%以上";
  if (item.lifecycle === "divergence") return "失效条件：资金继续转负且上涨家数跌破40%";
  if (item.lifecycle === "launch" || item.lifecycle === "strengthening") return "失效条件：资金转负、价格转弱或上涨家数跌破45%";
  if (item.lifecycle === "warming") return "失效条件：次日无增量资金或价格/广度不再改善";
  return "观察条件：资金、价格与广度至少两项同步改善";
}

function normalizedBoardName(value: string) {
  return value
    .toLowerCase()
    .replace(/[\s·]/g, "")
    .replace(/(概念|行业|板块)$/g, "")
    .replace(/[ⅰⅠ]/g, "i")
    .replace(/[ⅱⅡ]/g, "ii")
    .replace(/[ⅲⅢ]/g, "iii");
}

export function matchRadarBoard(item: DirectSectorFundItem, boards: MarketBoard[]) {
  const preferredCode = item.leading_subsector_board_code || item.board_code;
  const exactCode = boards.find((board) => board.code === preferredCode);
  if (exactCode) return exactCode;
  const candidates = [item.board_name, item.sector].filter(Boolean).map(normalizedBoardName);
  return boards.find((board) => {
    const name = normalizedBoardName(board.name);
    return candidates.some((candidate) => candidate === name || (candidate.length >= 3 && (candidate.includes(name) || name.includes(candidate))));
  }) || null;
}
