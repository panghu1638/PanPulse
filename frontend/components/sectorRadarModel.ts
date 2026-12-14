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

// ---------------- 02 未覆盖异动发现（2026-12-10 进化审） ----------------
// 03「02 参与向核验」面板下线后，其唯一仍有独立信息量的「异动发现」并入板块资金核验。
// 口径严格对齐 backend/verification_matrix.py 的 SCOPE_STATES / pick_anomalies（预注册规则，
// 阈值写死为常量，改动须另立任务）；结论是描述性提示，不进评分、不入信号账本、不作买点。
// 由 03 雷达快照 + 02 判词纯前端派生，不新增任何请求。

/** 02 参与向：作战计划自身档 ≥1（可攻/试错），这些方向已被 02 覆盖，不算「未覆盖异动」 */
const ANOMALY_SCOPE_STATES: ReadonlySet<string> = new Set(["mainline", "reflow", "repair"]);
const ANOMALY_MIN_PCTILE = 85;
const ANOMALY_MIN_DAYS = 2;
export const ANOMALY_DEFAULT_LIMIT = 8;

/** 统计/风格类板块（非可交易主线）：sector_family._STATISTICAL_SECTOR_PATTERN
 *  ∪ linkage_fund_radar._EXTRA_STATISTICAL_PATTERN 同口径，两处后端正则改词须同步此处 */
const STATISTICAL_SECTOR_PATTERN = new RegExp(
  // sector_family._STATISTICAL_SECTOR_PATTERN
  "昨日|连板|多板|历史新高|热股|题材股|趋势股|权重股|行业龙头|AH股|风格|涨停|跌停"
  + "|破净|市净率|低价股|高价股|微盘|大盘|中盘|小盘|次新|ST板|绩优|亏损股|扭亏"
  + "|周期股|红利|价值股|股权集中|券商金股|宁组合|创业成份|央视"
  // linkage_fund_radar._EXTRA_STATISTICAL_PATTERN
  + "|增仓|重仓|市盈率|高股息|人气|百元|茅指数|MSCI|标普|富时|融资融券|沪股通"
  + "|深股通|AB股|注册制|高送转|分红|指数|基金减仓|外资背景|连续亏损|百日新高|保险新进",
);

export function isStatisticalSectorName(name: string): boolean {
  return STATISTICAL_SECTOR_PATTERN.test(name);
}

/** 资金理由（tooltip）：与后端 pick_anomalies 的 reason 同形——分位 · 当日净额 · 连续N日/5日净额 */
export function anomalyReason(item: Pick<DirectSectorFundItem, "score_pctile" | "today_net_yi" | "five_day_net_yi" | "consecutive_days">): string {
  const days = item.consecutive_days ?? 0;
  const continuity = days >= ANOMALY_MIN_DAYS ? `连续 ${days} 日` : `5日 ${flow(item.five_day_net_yi)}`;
  return `分位 ${item.score_pctile} · 当日 ${flow(item.today_net_yi)} · ${continuity}`;
}

/**
 * 02 未覆盖异动：board_code 非空、分位 ≥85、当日净流入 >0，且（连续 ≥2 日 或 5日净额 >0）；
 * 排除 02 参与向（mainline/reflow/repair）与统计类板块；按 board_code 去重后按分位降序取前 limit 条。
 * workbench 未加载时无法排除参与向，结果只可能偏多（宁多报不漏报），绝不凭空造异动。
 */
export function pickUncoveredAnomalies(
  items: DirectSectorFundItem[],
  workbench: Record<string, Pick<DecisionWorkbenchItem, "decision_state">> = {},
  limit: number = ANOMALY_DEFAULT_LIMIT,
): DirectSectorFundItem[] {
  const isCountable = (value: number | null | undefined): value is number => typeof value === "number" && Number.isFinite(value);
  return uniqueRadarItems(items)
    .filter((item) => {
      if (!item.board_code) return false;
      if (ANOMALY_SCOPE_STATES.has(workbench[item.sector]?.decision_state || "")) return false;
      if (isStatisticalSectorName(item.sector)) return false;
      const pctile = item.score_pctile;
      const today = item.today_net_yi;
      if (!isCountable(pctile) || pctile < ANOMALY_MIN_PCTILE || !isCountable(today) || today <= 0) return false;
      const days = item.consecutive_days ?? 0;
      const five = item.five_day_net_yi;
      return days >= ANOMALY_MIN_DAYS || (isCountable(five) && five > 0);
    })
    // 与后端一致：只按分位降序（稳定排序，同分位保持快照原序），不混入绝对分次序
    .sort((left, right) => (right.score_pctile ?? -1) - (left.score_pctile ?? -1))
    .slice(0, limit);
}
