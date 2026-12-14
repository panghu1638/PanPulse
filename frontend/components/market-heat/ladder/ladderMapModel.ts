import { buildLiveHighRisk, highRiskReasonText } from "@/lib/openingDashboard";
import type { MarketLimitStock, MarketOverview } from "@/types";

export type LadderPoolKind = "up" | "broken" | "down";
export type LadderSealKind = "one_word" | "early" | "turnover" | "late" | "broken" | "down";
export type LadderTimeSlotId = "auction" | "early" | "morning" | "afternoon" | "late";

export interface LadderTimeSlotMeta {
  id: LadderTimeSlotId;
  label: string;
  range: string;
}

/**
 * A 股首封时间黄金 5 时段弹性分栏（2026-12-09 L2 进化审方案 A）：
 * 实盘 10 日（n=1,075）验证 09:25–09:45 集中 30%~60% 涨停，线性轴必然叠死；
 * 改为按真实成交节奏切分的 5 个弹性时段列，每列内流式排列全名名片，彻底实现 0 重叠。
 */
export const LADDER_TIME_SLOTS: readonly LadderTimeSlotMeta[] = [
  { id: "auction", label: "竞价/秒板", range: "09:25–09:35" },
  { id: "early", label: "早盘先手", range: "09:36–10:00" },
  { id: "morning", label: "上午承接", range: "10:01–11:30" },
  { id: "afternoon", label: "午后发力", range: "13:00–14:30" },
  { id: "late", label: "尾盘/缺档", range: "14:31–15:00" },
] as const;

/** 保留旧刻度常量导出供兼容引用 */
export const LADDER_TIME_TICKS = [
  { label: "09:25", caption: "一字", xPct: 2 },
  { label: "09:45", caption: "早盘", xPct: 10 },
  { label: "10:30", caption: "上午", xPct: 27 },
  { label: "11:30", caption: "午盘", xPct: 48 },
  { label: "14:00", caption: "午后", xPct: 71 },
  { label: "15:00", caption: "尾盘", xPct: 90 },
  { label: "缺档", caption: "无时", xPct: 96 },
] as const;

export interface SectorPoolBattleStat {
  sector: string;
  upCount: number;
  multiCount: number;
  brokenCount: number;
  downCount: number;
  highestStreak: number;
  /** 封板胜率 = up / (up + broken)，无攻防样本为 null */
  sealSuccessRate: number | null;
  totalAmountYi: number;
  battleScore: number;
}

export interface LadderMapNode {
  stock: MarketLimitStock;
  pool: LadderPoolKind;
  sector: string;
  streak: number;
  slotId: LadderTimeSlotId;
  xPct: number;
  timeMissing: boolean;
  timeLabel: string;
  amountYi: number;
  /** 相对当日三池最大成交额占比（0.08..1），驱动名片底部热力条 */
  amountRatio: number;
  /** 大容量中军标记（成交额 ≥ 15亿） */
  isHeavyAmount: boolean;
  sealKind: LadderSealKind;
  isHighRisk: boolean;
  highRiskText: string;
}

export interface LadderTierLane {
  streak: number;
  label: string;
  /** 真实全量家数（严禁以截断后长度冒充全量） */
  totalCount: number;
  /** 当前展示的节点列表 */
  nodes: LadderMapNode[];
  /** 未展开隐藏的家数（0 = 已 100% 全量展示） */
  hiddenCount: number;
  bySlot: Record<LadderTimeSlotId, LadderMapNode[]>;
  promoLabel: string | null;
}

export interface LadderRiskLane {
  pool: "broken" | "down";
  label: string;
  subtitle: string;
  totalCount: number;
  nodes: LadderMapNode[];
  hiddenCount: number;
  bySlot: Record<LadderTimeSlotId, LadderMapNode[]>;
}

export interface LadderMapModel {
  sectorStats: SectorPoolBattleStat[];
  tiers: LadderTierLane[];
  brokenLane: LadderRiskLane;
  downLane: LadderRiskLane;
  /** 兼容直读字段 */
  brokenNodes: LadderMapNode[];
  downNodes: LadderMapNode[];
  slotCounts: Record<LadderTimeSlotId, number>;
  filteredCounts: {
    up: number;
    multi: number;
    broken: number;
    down: number;
  };
  maxAmountYi: number;
  highRiskCount: number;
}

export function stockSectorKey(stock: MarketLimitStock): string {
  return (stock.board_display || stock.industry || stock.digest_l2 || stock.digest_board || "其他").trim() || "其他";
}

/**
 * 解析首封时间 `"HH:MM"` / `"HH:MM:SS"` / `"HHMMSS"` 到连续交易分钟 [0, 245]。
 * 午休（11:31~12:59）折叠到 125；缺档或无法解析返回 null（绝不伪造时间）。
 */
export function parseTradingMinutes(raw: string | null | undefined): number | null {
  if (!raw) return null;
  const cleaned = raw.trim();
  if (!cleaned) return null;
  let hh = -1;
  let mm = -1;
  const colonMatch = cleaned.match(/^(\d{1,2}):(\d{2})(?::\d{2})?$/);
  if (colonMatch) {
    hh = Number(colonMatch[1]);
    mm = Number(colonMatch[2]);
  } else if (/^\d{6}$/.test(cleaned)) {
    hh = Number(cleaned.slice(0, 2));
    mm = Number(cleaned.slice(2, 4));
  } else if (/^\d{4}$/.test(cleaned)) {
    hh = Number(cleaned.slice(0, 2));
    mm = Number(cleaned.slice(2, 4));
  } else {
    return null;
  }
  if (!Number.isFinite(hh) || !Number.isFinite(mm) || hh < 9 || hh > 15 || mm < 0 || mm > 59) {
    return null;
  }
  const absMin = hh * 60 + mm;
  const startMin = 9 * 60 + 25;
  const morningEnd = 11 * 60 + 30;
  const afternoonStart = 13 * 60;
  const afternoonEnd = 15 * 60;
  if (absMin <= startMin) return 0;
  if (absMin <= morningEnd) return absMin - startMin;
  if (absMin < afternoonStart) return morningEnd - startMin;
  if (absMin <= afternoonEnd) return (morningEnd - startMin) + (absMin - afternoonStart);
  return (morningEnd - startMin) + (afternoonEnd - afternoonStart);
}

export function minutesToXPct(minutes: number | null): number {
  if (minutes == null) return 96;
  const clamped = Math.max(0, Math.min(245, minutes));
  return 2 + (clamped / 245) * 88;
}

/** 将连续交易分钟映射到 A 股黄金 5 时段槽位；13:00 午后开盘归入午后发力，时间缺失归入尾盘/缺档 */
export function assignTimeSlot(minutes: number | null, rawTime?: string | null): LadderTimeSlotId {
  if (minutes == null) return "late";
  if (rawTime && /^13:00(?::\d{2})?$/.test(rawTime.trim())) return "afternoon";
  if (minutes <= 10) return "auction";     // 09:25–09:35
  if (minutes <= 35) return "early";       // 09:36–10:00
  if (minutes <= 125) return "morning";    // 10:01–11:30
  if (minutes <= 215) return "afternoon";  // 13:00–14:30
  return "late";                           // 14:31–15:00
}

function classifySealKind(stock: MarketLimitStock, pool: LadderPoolKind, minutes: number | null): LadderSealKind {
  if (pool === "broken") return "broken";
  if (pool === "down") return "down";
  if (stock.board_type === "一字" || (minutes != null && minutes <= 5 && stock.open_count === 0)) {
    return "one_word";
  }
  if (stock.open_count >= 2) return "turnover";
  if (minutes != null && minutes <= 35) return "early";
  if (minutes != null && minutes > 215) return "late";
  return "turnover";
}

function emptySlotBuckets(): Record<LadderTimeSlotId, LadderMapNode[]> {
  return {
    auction: [],
    early: [],
    morning: [],
    afternoon: [],
    late: [],
  };
}

function groupBySlot(nodes: LadderMapNode[], sortBy: "time" | "amount"): Record<LadderTimeSlotId, LadderMapNode[]> {
  const buckets = emptySlotBuckets();
  for (const node of nodes) {
    buckets[node.slotId].push(node);
  }
  for (const slot of LADDER_TIME_SLOTS) {
    buckets[slot.id].sort((a, b) => {
      if (sortBy === "amount") {
        if (b.amountYi !== a.amountYi) return b.amountYi - a.amountYi;
        return a.xPct - b.xPct;
      }
      if (a.timeMissing !== b.timeMissing) return a.timeMissing ? 1 : -1;
      if (a.xPct !== b.xPct) return a.xPct - b.xPct;
      return b.amountYi - a.amountYi;
    });
  }
  return buckets;
}

/** 聚合三池板块攻防统计：按板块展示名统计 涨停 / 连板 / 炸板 / 跌停 / 封板胜率 */
export function buildSectorPoolStats(
  upStocks: MarketLimitStock[],
  brokenStocks: MarketLimitStock[],
  downStocks: MarketLimitStock[],
): SectorPoolBattleStat[] {
  const map = new Map<string, SectorPoolBattleStat>();
  const ensure = (sector: string): SectorPoolBattleStat => {
    let row = map.get(sector);
    if (!row) {
      row = {
        sector,
        upCount: 0,
        multiCount: 0,
        brokenCount: 0,
        downCount: 0,
        highestStreak: 0,
        sealSuccessRate: null,
        totalAmountYi: 0,
        battleScore: 0,
      };
      map.set(sector, row);
    }
    return row;
  };

  for (const stock of upStocks) {
    const row = ensure(stockSectorKey(stock));
    row.upCount += 1;
    if (stock.streak >= 2) row.multiCount += 1;
    if (stock.streak > row.highestStreak) row.highestStreak = stock.streak;
    row.totalAmountYi += stock.amount_yi || 0;
  }
  for (const stock of brokenStocks) {
    const row = ensure(stockSectorKey(stock));
    row.brokenCount += 1;
    row.totalAmountYi += stock.amount_yi || 0;
  }
  for (const stock of downStocks) {
    const row = ensure(stockSectorKey(stock));
    row.downCount += 1;
    row.totalAmountYi += stock.amount_yi || 0;
  }

  return [...map.values()]
    .map((row) => {
      const denom = row.upCount + row.brokenCount;
      const sealSuccessRate = denom > 0 ? Math.round((row.upCount / denom) * 100) : null;
      const battleScore = row.upCount * 3 + row.multiCount * 4 + row.highestStreak * 2 + row.brokenCount + row.downCount * 1.5;
      return { ...row, sealSuccessRate, battleScore };
    })
    .sort((a, b) => (
      b.battleScore - a.battleScore
      || b.upCount - a.upCount
      || b.totalAmountYi - a.totalAmountYi
      || a.sector.localeCompare(b.sector, "zh-CN")
    ));
}

export const DEFAULT_FIRST_BOARD_CAP = 30;
export const DEFAULT_MULTI_BOARD_SOFT_CAP = 40;
export const DEFAULT_BROKEN_CAP = 24;
export const DEFAULT_DOWN_CAP = 20;

export function buildLadderMapModel({
  upStocks,
  brokenStocks,
  downStocks,
  relay,
  sectorFilter = "",
  sortBy = "time",
  expandedLanes = {},
  expandAll = false,
}: {
  upStocks: MarketLimitStock[];
  brokenStocks: MarketLimitStock[];
  downStocks: MarketLimitStock[];
  relay?: MarketOverview["short_term_relay"];
  sectorFilter?: string;
  sortBy?: "time" | "amount";
  /** 按泳道键展开全部（如 "tier-1" / "tier-2" / "broken" / "down"） */
  expandedLanes?: Record<string, boolean>;
  /** 全局一键展开全部，零折叠 */
  expandAll?: boolean;
}): LadderMapModel {
  const sectorStats = buildSectorPoolStats(upStocks, brokenStocks, downStocks);
  const highRiskList = buildLiveHighRisk(upStocks);
  const highRiskMap = new Map(highRiskList.map((item) => [item.ts_code, highRiskReasonText(item.reasons)]));

  const matchSector = (stock: MarketLimitStock) => !sectorFilter || stockSectorKey(stock) === sectorFilter;
  const fUp = upStocks.filter(matchSector);
  const fBroken = brokenStocks.filter(matchSector);
  const fDown = downStocks.filter(matchSector);

  const allAmounts = [...fUp, ...fBroken, ...fDown].map((s) => s.amount_yi || 0);
  const maxAmountYi = Math.max(...allAmounts, 5);
  const fullDisplay = expandAll || Boolean(sectorFilter);

  const makeNode = (stock: MarketLimitStock, pool: LadderPoolKind): LadderMapNode => {
    const rawTime = stock.first_limit_time || stock.last_limit_time;
    const mins = parseTradingMinutes(rawTime);
    const amountYi = stock.amount_yi || 0;
    const hrReason = pool === "up" ? (highRiskMap.get(stock.ts_code) || "") : "";
    const ratio = Math.max(0.08, Math.min(1, Math.sqrt(Math.max(amountYi, 0.2) / maxAmountYi)));
    return {
      stock,
      pool,
      sector: stockSectorKey(stock),
      streak: Math.max(1, stock.streak || 1),
      slotId: assignTimeSlot(mins, rawTime),
      xPct: minutesToXPct(mins),
      timeMissing: mins == null,
      timeLabel: rawTime ? rawTime.slice(0, 5) : "缺档",
      amountYi,
      amountRatio: Math.round(ratio * 100) / 100,
      isHeavyAmount: amountYi >= 15,
      sealKind: classifySealKind(stock, pool, mins),
      isHighRisk: hrReason.length > 0,
      highRiskText: hrReason,
    };
  };

  const promoByFrom = new Map<number, { rate: number; promoted: number; base: number }>();
  for (const row of relay?.promotion_matrix || []) {
    promoByFrom.set(row.from_board + 1, {
      rate: row.rate,
      promoted: row.promoted_count,
      base: row.base_count,
    });
  }

  const slotCounts: Record<LadderTimeSlotId, number> = {
    auction: 0,
    early: 0,
    morning: 0,
    afternoon: 0,
    late: 0,
  };

  const tierMap = new Map<number, LadderMapNode[]>();
  const upNodes = fUp.map((stock) => {
    const node = makeNode(stock, "up");
    slotCounts[node.slotId] += 1;
    return node;
  });
  for (const node of upNodes) {
    const bucket = tierMap.get(node.streak) || [];
    bucket.push(node);
    tierMap.set(node.streak, bucket);
  }

  const tiers: LadderTierLane[] = [...tierMap.entries()]
    .sort((a, b) => b[0] - a[0])
    .map(([streak, allNodes]) => {
      const laneKey = `tier-${streak}`;
      const isExpanded = fullDisplay || Boolean(expandedLanes[laneKey]);
      const cap = streak === 1 ? DEFAULT_FIRST_BOARD_CAP : DEFAULT_MULTI_BOARD_SOFT_CAP;
      const prioritized = [...allNodes].sort((a, b) => {
        if (sortBy === "amount") return b.amountYi - a.amountYi || a.xPct - b.xPct;
        // 默认保留早封先手与高成交核心
        if (streak === 1 && !isExpanded) return b.amountYi - a.amountYi || a.xPct - b.xPct;
        return a.xPct - b.xPct || b.amountYi - a.amountYi;
      });
      const shown = isExpanded ? prioritized : prioritized.slice(0, cap);
      const promo = promoByFrom.get(streak);
      const promoLabel = promo
        ? `${streak - 1}进${streak} ${promo.rate.toFixed(0)}% (${promo.promoted}/${promo.base})`
        : null;
      return {
        streak,
        label: streak === 1 ? "首板" : `${streak}板`,
        totalCount: allNodes.length,
        nodes: shown,
        hiddenCount: Math.max(0, allNodes.length - shown.length),
        bySlot: groupBySlot(shown, sortBy),
        promoLabel,
      };
    });

  const allBrokenNodes = fBroken
    .map((stock) => makeNode(stock, "broken"))
    .sort((a, b) => (a.stock.pct_chg ?? 0) - (b.stock.pct_chg ?? 0) || b.amountYi - a.amountYi);
  const brokenExpanded = fullDisplay || Boolean(expandedLanes.broken);
  const brokenShown = brokenExpanded ? allBrokenNodes : allBrokenNodes.slice(0, DEFAULT_BROKEN_CAP);
  const brokenLane: LadderRiskLane = {
    pool: "broken",
    label: "炸板池",
    subtitle: "冲高回落陷阱",
    totalCount: allBrokenNodes.length,
    nodes: brokenShown,
    hiddenCount: Math.max(0, allBrokenNodes.length - brokenShown.length),
    bySlot: groupBySlot(brokenShown, sortBy),
  };

  const allDownNodes = fDown
    .map((stock) => makeNode(stock, "down"))
    .sort((a, b) => b.streak - a.streak || b.amountYi - a.amountYi);
  const downExpanded = fullDisplay || Boolean(expandedLanes.down);
  const downShown = downExpanded ? allDownNodes : allDownNodes.slice(0, DEFAULT_DOWN_CAP);
  const downLane: LadderRiskLane = {
    pool: "down",
    label: "跌停池",
    subtitle: "亏钱效应锚",
    totalCount: allDownNodes.length,
    nodes: downShown,
    hiddenCount: Math.max(0, allDownNodes.length - downShown.length),
    bySlot: groupBySlot(downShown, sortBy),
  };

  return {
    sectorStats,
    tiers,
    brokenLane,
    downLane,
    brokenNodes: brokenShown,
    downNodes: downShown,
    slotCounts,
    filteredCounts: {
      up: fUp.length,
      multi: fUp.filter((s) => s.streak >= 2).length,
      broken: fBroken.length,
      down: fDown.length,
    },
    maxAmountYi,
    highRiskCount: fUp.filter((s) => highRiskMap.has(s.ts_code)).length,
  };
}
