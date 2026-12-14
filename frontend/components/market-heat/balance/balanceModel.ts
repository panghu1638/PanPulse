import type {
  SectorBalanceFrame,
  SectorBalanceTimelineItem,
  SectorBalanceTimelineResponse,
  SectorCamp,
  StyleIndexComparison,
} from "@/types";
import type { DecisionItem, DecisionState, Group } from "../shared";

/** intraday_delta（2026-12-10 盘中特别版）：不进 BALANCE_LAYOUT_OPTIONS（主页原版保持 4 项），
 *  由 IntradayBalanceRadar 自带的精简控制条驱动。 */
export type BalanceLayoutMode = "tug" | "pullback" | "camps" | "siphon" | "intraday_delta";
export type BalanceSizeMode = "amount" | "index_weight" | "abs_net";
export type BalanceColorMode = "pct_chg" | "flow_rate_pct" | "pullback_pct";
export type BalanceScopeMode = "pure_industry" | "with_concepts";

export const BALANCE_LAYOUT_OPTIONS: Array<{ value: BalanceLayoutMode; label: string; hint: string }> = [
  { value: "tug", label: "多空拉锯天平", hint: "左吸压盘/流出/兑现，右吸拉盘/回流" },
  { value: "pullback", label: "冲高回落分层", hint: "按峰谷回撤与资金回吐纵向分层" },
  { value: "camps", label: "九大阵营星团", hint: "按九大互斥阵营聚类，标净额与成交占比" },
  { value: "siphon", label: "量能虹吸星轨", hint: "核心圆吞噬前40%成交额，识别抽血源" },
];

export const BALANCE_SIZE_OPTIONS: Array<{ value: BalanceSizeMode; label: string }> = [
  { value: "amount", label: "成交额" },
  { value: "index_weight", label: "权重代理" },
  { value: "abs_net", label: "|主力净额|" },
];

export const BALANCE_COLOR_OPTIONS: Array<{ value: BalanceColorMode; label: string }> = [
  { value: "pct_chg", label: "涨跌幅" },
  { value: "flow_rate_pct", label: "主力净占比" },
  { value: "pullback_pct", label: "冲高回落度" },
];

export const NINE_CAMPS: Array<{ side: SectorCamp; title: string; short: string; accent: string }> = [
  { side: "technology", title: "科技细分", short: "科技", accent: "#2b5b84" },
  { side: "defense", title: "防守对手盘", short: "防守", accent: "#9a6718" },
  { side: "finance", title: "大金融", short: "金融", accent: "#7c3aed" },
  { side: "cyclical", title: "周期资源", short: "周期", accent: "#b45309" },
  { side: "healthcare", title: "医药", short: "医药", accent: "#0f766e" },
  { side: "newenergy", title: "新能源", short: "新能", accent: "#2563eb" },
  { side: "military", title: "军工", short: "军工", accent: "#475569" },
  { side: "auto", title: "汽车", short: "汽车", accent: "#0369a1" },
  { side: "emerging", title: "动态新方向", short: "新兴", accent: "#6b7280" },
];

export const CAMP_LABEL_MAP: Record<SectorCamp, string> = Object.fromEntries(
  NINE_CAMPS.map((c) => [c.side, c.title]),
) as Record<SectorCamp, string>;

/**
 * 指数权重代理表（相对量级 0~100）：
 * 用于面积切换「指数权重代理」，凸显银行/白酒/非银/电力/石油/半导体/电池等
 * 对上证50/沪深300/创业板指具有决定性拉压权重的板块，直观解释「指数为何滞涨」。
 */
export const INDEX_WEIGHT_PROXY: Record<string, number> = {
  银行: 100,
  白酒: 84,
  保险: 74,
  证券: 72,
  电力: 68,
  石油: 66,
  半导体: 64,
  电池: 62,
  红利: 60,
  消费: 56,
  煤炭: 54,
  通信: 50,
  有色: 48,
  人工智能: 44,
  互联网金融: 42,
  乘用车: 40,
  化工: 38,
  消费电子: 38,
  CPO: 36,
  机械: 36,
  计算机: 36,
  光伏: 34,
  化学制药: 34,
  机器人: 34,
  汽车零部件: 32,
  钢铁: 30,
  PCB: 30,
  黄金: 28,
  军工电子: 26,
  航空装备: 26,
  医疗器械: 26,
  中药: 24,
  风电: 24,
  多元金融: 24,
  数字芯片设计: 26,
  半导体设备: 24,
  半导体材料: 20,
  模拟芯片设计: 20,
  集成电路封测: 20,
};

const HAVEN_FALLBACK_SECTORS = new Set(["黄金", "银行", "白酒", "红利", "电力", "石油", "煤炭", "保险"]);
const WEIGHT_BENCHMARK_SECTORS = new Set(["银行", "白酒", "保险", "证券", "电力", "石油", "红利", "煤炭", "消费", "互联网金融"]);

export interface BalanceBubbleDatum {
  sector: string;
  sectorDisplay: string;
  boardCode: string;
  boardKind: "industry" | "theme" | "concept" | "";
  taxonomyLevel: string;
  parentSector: string | null;
  side: SectorCamp;
  sideLabel: string;
  isDynamic: boolean;
  isBroadConcept: boolean;
  hasQuote: boolean;
  pctChg: number;
  pctChgRaw: number | null;
  todayNetYi: number;
  flowRatePct: number;
  amountYi: number;
  upRatio: number | null;
  peakPct: number;
  peakTime: string | null;
  pullbackPct: number;
  peakNetYi: number;
  flowGivebackYi: number;
  indexWeightProxy: number;
  /** 价涨钱出（冲高兑现背离） */
  isDivergent: boolean;
  /** 跌中主动承接（价跌钱进，承接原价格×主力左上象限语义） */
  isAbsorbing: boolean;
  /** 纪律语义（来自 DecisionItem，动态板无判词时为空） */
  decisionState: DecisionState | null;
  decisionLabel: string;
  inWorkbench: boolean;
  isHaven: boolean;
  quotaDemoted: boolean;
  /** 是否命中当前 group 透镜 */
  matchesGroup: boolean;
  /** 视觉派生 */
  radius: number;
  ghostRadius: number | null;
  ghostColor: string | null;
  fillColor: string;
  textColor: string;
  /** 量能虹吸分层：core(前40%) | mid(次35%) | outer(末25%) */
  siphonTier: "core" | "mid" | "outer";
  /** 近 N 分钟边际（仅盘中特别版载荷注入；无对比数据/行情降级为 null，绝不抹零） */
  deltaPctChg?: number | null;
  deltaNetYi?: number | null;
  deltaFlowRatePct?: number | null;
  /** 对比帧同名板块值 */
  prevPctChg?: number | null;
  prevTodayNetYi?: number | null;
  prevFlowRatePct?: number | null;
  /** 位移尾迹起点（画布 CSS 像素坐标）：画布层按固定物理尺度每帧回填；null=无对比数据不画尾迹 */
  trailOriginX?: number | null;
  trailOriginY?: number | null;
}

export interface LayoutTarget {
  x: number;
  y: number;
  strengthX: number;
  strengthY: number;
}

export interface CampClusterSummary {
  side: SectorCamp;
  title: string;
  short: string;
  accent: string;
  cx: number;
  cy: number;
  count: number;
  netYi: number;
  amountSharePct: number;
}

export interface BalanceScaleSummary {
  suppressTop3: BalanceBubbleDatum[];
  pullTop3: BalanceBubbleDatum[];
  suppressNetYi: number;
  pullNetYi: number;
  /** 0~100，左侧压制占比，用于天平指针 */
  leftSharePct: number;
  amountYi: number | null;
  amountChangePct: number | null;
  scissorDiffPct: number | null;
  scissorLabel: string;
}

export type BalanceRegimeCode =
  | "weight_drag_theme_active"
  | "weight_support_small_bleed"
  | "stock_wall_broad_fade"
  | "volume_resonance"
  | "haven_solo"
  | "chop_rotation"
  | "data_degraded"
  | "replay_frame";

export interface BalanceRegimeDiagnosis {
  code: BalanceRegimeCode;
  label: string;
  tone: "warm" | "cool" | "danger" | "haven" | "neutral";
  reason: string;
}

export function clamp(val: number, min: number, max: number): number {
  return Math.max(min, Math.min(max, val));
}

export function getIndexWeightProxy(sector: string, amountYi: number): number {
  if (INDEX_WEIGHT_PROXY[sector] != null) return INDEX_WEIGHT_PROXY[sector];
  return clamp(12 + Math.sqrt(Math.max(0, amountYi)) * 0.65, 12, 34);
}

/**
 * 价涨钱出（冲高兑现背离）判定：
 * 板块翻红但主力显著净流出，最易被单看涨跌幅的表象漏掉
 * （2026-12-08 基准例：互联网金融 +1.55%/-17.1亿、红利 +0.99%/-16.1亿、消费 +1.34%/-16.1亿、电力 +2.0%/-4.0亿）。
 */
export function isPriceFlowDivergence(
  pctChg: number | null,
  todayNetYi: number | null,
  flowRatePct: number | null,
): boolean {
  if (pctChg == null || todayNetYi == null) return false;
  if (pctChg > 0.3 && todayNetYi <= -3.0) return true;
  if (pctChg > 0.5 && todayNetYi <= -1.2 && flowRatePct != null && flowRatePct <= -1.2) return true;
  return false;
}

/**
 * 跌中主动承接（价跌钱进）判定（2026-12-09 方案 B）：
 * 与 isPriceFlowDivergence 对偶，承接原「价格 × 主力」左上象限的逆势低吸语义：
 * 板块翻绿但主力显著净流入，识别恐慌回撤中的真实承接盘。
 */
export function isDipAbsorption(
  pctChg: number | null,
  todayNetYi: number | null,
  flowRatePct: number | null,
): boolean {
  if (pctChg == null || todayNetYi == null) return false;
  if (pctChg < -0.3 && todayNetYi >= 3.0) return true;
  if (pctChg < -0.5 && todayNetYi >= 1.2 && flowRatePct != null && flowRatePct >= 1.2) return true;
  return false;
}

/** 按「纯行业去重 / 含核心概念」过滤帧内条目（两种口径均剔除宽概念虚胖与重叠克隆板）。 */
export function filterItemsByScope(
  items: SectorBalanceTimelineItem[],
  scope: BalanceScopeMode,
): {
  kept: SectorBalanceTimelineItem[];
  filteredBroadCount: number;
  filteredDynamicCount: number;
  filteredOverlapCount: number;
} {
  let filteredBroadCount = 0;
  let filteredDynamicCount = 0;
  let filteredOverlapCount = 0;
  const kept: SectorBalanceTimelineItem[] = [];

  for (const item of items) {
    if (item.is_broad_concept) {
      filteredBroadCount += 1;
      continue;
    }
    if (item.is_overlap_clone) {
      filteredOverlapCount += 1;
      continue;
    }
    if (scope === "pure_industry" && item.is_dynamic && item.board_kind !== "industry") {
      filteredDynamicCount += 1;
      continue;
    }
    kept.push(item);
  }
  return { kept, filteredBroadCount, filteredDynamicCount, filteredOverlapCount };
}

/** 仅在分时接口不可用时，用收盘 DecisionItem 组装降级单帧（诚实态：无虚线回落环）。 */
export function buildStaticFallbackFrame(decisionItems: DecisionItem[]): SectorBalanceFrame {
  const items: SectorBalanceTimelineItem[] = [];
  for (const d of decisionItems) {
    const df = d.directFundItem;
    const pct = d.currentSectorPct ?? df?.pct_chg ?? null;
    const net = d.directTodayNetYi ?? df?.today_net_yi ?? null;
    const amount = df?.amount_yi ?? null;
    const flowRate = d.directFlowRatePct ?? df?.flow_rate_pct ?? (
      net != null && amount != null && amount > 0 ? Number(((net / amount) * 100).toFixed(2)) : null
    );
    if (pct == null && net == null) continue;
    const side: SectorCamp = df?.side || (d.camp === "technology" ? "technology" : d.camp === "defense" ? "defense" : "emerging");
    items.push({
      sector: d.sector,
      sector_display: d.sectorDisplay,
      board_code: d.boardCode,
      board_kind: d.boardKind,
      side,
      taxonomy_level: df?.taxonomy_level || "",
      parent_sector: df?.parent_sector || null,
      is_dynamic: d.isDynamic,
      is_broad_concept: false,
      pct_chg: pct,
      today_net_yi: net,
      flow_rate_pct: flowRate,
      amount_yi: amount,
      up_ratio: d.currentBreadth ?? df?.up_ratio ?? null,
      peak_pct: pct,
      peak_time: null,
      pullback_pct: 0,
      peak_net_yi: net,
      flow_giveback_yi: 0,
    });
  }
  return {
    time: "收盘",
    missing: items.length === 0,
    market_main_net_yi: null,
    broken_count: null,
    items,
  };
}

function lerpColor(a: [number, number, number], b: [number, number, number], t: number): string {
  const k = clamp(t, 0, 1);
  const r = Math.round(a[0] + (b[0] - a[0]) * k);
  const g = Math.round(a[1] + (b[1] - a[1]) * k);
  const bl = Math.round(a[2] + (b[2] - a[2]) * k);
  return `rgb(${r}, ${g}, ${bl})`;
}

/** A 股红涨绿跌 / 冲高回落定量填色（契合冷灰/白底量化终端视觉体系）。 */
export function computeBubbleColors(
  item: { pctChg: number; flowRatePct: number; pullbackPct: number },
  colorMode: BalanceColorMode,
): { fillColor: string; textColor: string } {
  const neutral: [number, number, number] = [238, 242, 246];
  const upMid: [number, number, number] = [235, 118, 108];
  const upStrong: [number, number, number] = [185, 42, 42];
  const downMid: [number, number, number] = [74, 179, 157];
  const downStrong: [number, number, number] = [16, 112, 98];

  if (colorMode === "pullback_pct") {
    const pb = Math.max(0, item.pullbackPct);
    if (pb < 0.2) return { fillColor: "#f1f4f7", textColor: "#25313c" };
    if (pb < 1.0) {
      const t = (pb - 0.2) / 0.8;
      return {
        fillColor: lerpColor([254, 243, 199], [245, 158, 11], t),
        textColor: t > 0.65 ? "#ffffff" : "#422006",
      };
    }
    const t = clamp((pb - 1.0) / 1.5, 0, 1);
    return {
      fillColor: lerpColor([234, 88, 12], [153, 27, 27], t),
      textColor: "#ffffff",
    };
  }

  const val = colorMode === "pct_chg" ? item.pctChg : item.flowRatePct;
  const scale = colorMode === "pct_chg" ? 5.5 : 7.5;
  const mag = clamp(Math.abs(val) / scale, 0, 1);

  if (Math.abs(val) < 0.12) {
    return { fillColor: "#eef2f6", textColor: "#28333e" };
  }
  if (val > 0) {
    const fillColor = mag < 0.45
      ? lerpColor(neutral, upMid, mag / 0.45)
      : lerpColor(upMid, upStrong, (mag - 0.45) / 0.55);
    return { fillColor, textColor: mag >= 0.48 ? "#ffffff" : "#4a1717" };
  }
  const fillColor = mag < 0.45
    ? lerpColor(neutral, downMid, mag / 0.45)
    : lerpColor(downMid, downStrong, (mag - 0.45) / 0.55);
  return { fillColor, textColor: mag >= 0.48 ? "#ffffff" : "#0e473f" };
}

export function computeBubbleRadius(
  metric: number,
  maxMetric: number,
  sizeMode: BalanceSizeMode,
): number {
  const safeMax = Math.max(maxMetric, 1);
  const ratio = clamp(Math.max(0, metric) / safeMax, 0, 1);
  const minR = 16;
  const maxR = sizeMode === "index_weight" ? 46 : 50;
  return Number((minR + Math.sqrt(ratio) * (maxR - minR)).toFixed(1));
}

export function computeGhostRing(
  radius: number,
  peakPct: number,
  pctChg: number,
  pullbackPct: number,
): { ghostRadius: number | null; ghostColor: string | null } {
  const flippedRedToGreen = peakPct > 0.15 && pctChg < 0;
  if (pullbackPct < 0.35 && !flippedRedToGreen) {
    return { ghostRadius: null, ghostColor: null };
  }
  const effectiveDrop = Math.max(pullbackPct, flippedRedToGreen ? peakPct - pctChg : 0);
  const gap = clamp(3.5 + effectiveDrop * 5.2, 4, 19);
  // 盘中翻红后转绿或高位大幅回吐，用红色虚环警示（形成「红环套绿芯」直觉）
  const ghostColor = peakPct > 0 ? "#c83d3d" : "#b45309";
  return {
    ghostRadius: Number((radius + gap).toFixed(1)),
    ghostColor,
  };
}

/** 将原始帧条目与判词上下文、口径、视觉模式合并为可渲染气泡数据集。 */
export function buildBalanceBubbles(params: {
  frameItems: SectorBalanceTimelineItem[];
  decisionItems: DecisionItem[];
  visibleItems: DecisionItem[];
  group: Group;
  scope: BalanceScopeMode;
  sizeMode: BalanceSizeMode;
  colorMode: BalanceColorMode;
  quoteDegraded?: boolean;
}): {
  bubbles: BalanceBubbleDatum[];
  filteredBroadCount: number;
  filteredDynamicCount: number;
  filteredOverlapCount: number;
  unmatchedWorkbenchCount: number;
} {
  const {
    frameItems,
    decisionItems,
    visibleItems,
    group,
    scope,
    sizeMode,
    colorMode,
    quoteDegraded = false,
  } = params;
  const {
    kept,
    filteredBroadCount,
    filteredDynamicCount,
    filteredOverlapCount,
  } = filterItemsByScope(frameItems, scope);

  const decisionBySector = new Map<string, DecisionItem>();
  for (const d of decisionItems) decisionBySector.set(d.sector, d);
  const visibleSet = new Set(visibleItems.map((v) => v.sector));

  // 量能虹吸分层（按成交额降序，累计前 40% = core，次 35% = mid，其余 = outer）
  const totalAmount = kept.reduce((acc, it) => acc + Math.max(0, it.amount_yi ?? 0), 0);
  const sortedByAmt = [...kept].sort((a, b) => (b.amount_yi ?? 0) - (a.amount_yi ?? 0));
  const tierBySector = new Map<string, "core" | "mid" | "outer">();
  let cumAmount = 0;
  for (let i = 0; i < sortedByAmt.length; i += 1) {
    const it = sortedByAmt[i];
    const amt = Math.max(0, it.amount_yi ?? 0);
    const prevShare = totalAmount > 0 ? cumAmount / totalAmount : 1;
    cumAmount += amt;
    if (i === 0 || prevShare < 0.4) {
      tierBySector.set(it.sector, "core");
    } else if (prevShare < 0.75) {
      tierBySector.set(it.sector, "mid");
    } else {
      tierBySector.set(it.sector, "outer");
    }
  }

  const rawMetrics = kept.map((it) => {
    const amt = Math.max(0, it.amount_yi ?? 0);
    if (sizeMode === "amount") return quoteDegraded && amt === 0 ? Math.abs(it.today_net_yi ?? 0) : amt;
    if (sizeMode === "index_weight") return getIndexWeightProxy(it.sector, amt);
    return Math.abs(it.today_net_yi ?? 0);
  });
  const maxMetric = Math.max(...rawMetrics, 1);

  let unmatchedWorkbenchCount = 0;
  const bubbles: BalanceBubbleDatum[] = kept.map((it, idx) => {
    const dItem = decisionBySector.get(it.sector) || null;
    if (!dItem) unmatchedWorkbenchCount += 1;

    const hasQuote = !quoteDegraded && it.pct_chg != null;
    const pctChg = it.pct_chg ?? 0;
    const todayNetYi = it.today_net_yi ?? 0;
    const amountYi = Math.max(0, it.amount_yi ?? 0);
    const flowRatePct = it.flow_rate_pct ?? (amountYi > 0 ? Number(((todayNetYi / amountYi) * 100).toFixed(2)) : 0);
    const peakPct = hasQuote ? (it.peak_pct ?? pctChg) : 0;
    const pullbackPct = hasQuote ? (it.pullback_pct ?? Math.max(0, Number((peakPct - pctChg).toFixed(2)))) : 0;
    const peakNetYi = it.peak_net_yi ?? todayNetYi;
    const flowGivebackYi = it.flow_giveback_yi ?? Math.max(0, Number((peakNetYi - todayNetYi).toFixed(2)));

    const radius = computeBubbleRadius(rawMetrics[idx], maxMetric, sizeMode);
    const { ghostRadius, ghostColor } = hasQuote
      ? computeGhostRing(radius, peakPct, pctChg, pullbackPct)
      : { ghostRadius: null, ghostColor: null };
    const { fillColor, textColor } = hasQuote || colorMode === "flow_rate_pct"
      ? computeBubbleColors({ pctChg, flowRatePct, pullbackPct }, colorMode)
      : { fillColor: "#eef2f6", textColor: "#475569" };
    const isDivergent = hasQuote ? isPriceFlowDivergence(it.pct_chg, it.today_net_yi, flowRatePct) : false;
    const isAbsorbing = hasQuote ? isDipAbsorption(it.pct_chg, it.today_net_yi, flowRatePct) : false;

    const matchesGroup = group === "all" ? true : visibleSet.has(it.sector);

    return {
      sector: it.sector,
      sectorDisplay: dItem?.sectorDisplay || it.sector_display || it.sector,
      boardCode: it.board_code || dItem?.boardCode || "",
      boardKind: it.board_kind || dItem?.boardKind || "",
      taxonomyLevel: it.taxonomy_level || "",
      parentSector: it.parent_sector || null,
      side: it.side || "emerging",
      sideLabel: CAMP_LABEL_MAP[it.side || "emerging"] || "动态新方向",
      isDynamic: it.is_dynamic,
      isBroadConcept: it.is_broad_concept,
      hasQuote,
      pctChg,
      pctChgRaw: it.pct_chg,
      todayNetYi,
      flowRatePct,
      amountYi,
      upRatio: it.up_ratio,
      peakPct,
      peakTime: it.peak_time,
      pullbackPct,
      peakNetYi,
      flowGivebackYi,
      indexWeightProxy: getIndexWeightProxy(it.sector, amountYi),
      isDivergent,
      isAbsorbing,
      decisionState: dItem?.decisionState ?? null,
      decisionLabel: dItem?.decisionLabel ?? (it.taxonomy_level === "child" ? "细分行业" : "未入判词"),
      inWorkbench: Boolean(dItem),
      isHaven: dItem?.isHaven ?? HAVEN_FALLBACK_SECTORS.has(it.sector),
      quotaDemoted: dItem?.quotaDemoted ?? false,
      matchesGroup,
      radius,
      ghostRadius,
      ghostColor,
      fillColor,
      textColor,
      siphonTier: tierBySector.get(it.sector) || "outer",
      deltaPctChg: it.delta_pct_chg ?? null,
      deltaNetYi: it.delta_net_yi ?? null,
      deltaFlowRatePct: it.delta_flow_rate_pct ?? null,
      prevPctChg: it.prev_pct_chg ?? null,
      prevTodayNetYi: it.prev_today_net_yi ?? null,
      prevFlowRatePct: it.prev_flow_rate_pct ?? null,
      trailOriginX: null,
      trailOriginY: null,
    };
  });

  return {
    bubbles,
    filteredBroadCount,
    filteredDynamicCount,
    filteredOverlapCount,
    unmatchedWorkbenchCount,
  };
}

/** 计算九大阵营在画布内的 3×3 聚类锚点与阵营资金汇总。 */
export function buildCampClusters(
  bubbles: BalanceBubbleDatum[],
  width: number,
  height: number,
): CampClusterSummary[] {
  const padX = Math.max(66, width * 0.15);
  const padTop = 58;
  const padBottom = 48;
  const cols = 3;
  const rows = 3;
  const cellW = (width - padX * 2) / (cols - 1);
  const cellH = (height - padTop - padBottom) / (rows - 1);

  const totalAmount = bubbles.reduce((acc, b) => acc + b.amountYi, 0);
  const grouped = new Map<SectorCamp, BalanceBubbleDatum[]>();
  for (const b of bubbles) {
    const arr = grouped.get(b.side) || [];
    arr.push(b);
    grouped.set(b.side, arr);
  }

  return NINE_CAMPS.map((camp, idx) => {
    const col = idx % cols;
    const row = Math.floor(idx / cols);
    const members = grouped.get(camp.side) || [];
    const netYi = members.reduce((acc, m) => acc + m.todayNetYi, 0);
    const amt = members.reduce((acc, m) => acc + m.amountYi, 0);
    return {
      ...camp,
      cx: padX + col * cellW,
      cy: padTop + row * cellH,
      count: members.length,
      netYi: Number(netYi.toFixed(1)),
      amountSharePct: totalAmount > 0 ? Number(((amt / totalAmount) * 100).toFixed(1)) : 0,
    };
  });
}

function stableHash(str: string): number {
  let h = 2166136261;
  for (let i = 0; i < str.length; i += 1) {
    h ^= str.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  return (h >>> 0) / 4294967295;
}

/** 拉锯类布局（tug / intraday_delta）共用的行位：按九大阵营序分带 + 板块名稳定微扰。 */
function tugRowNorm(bubble: BalanceBubbleDatum): number {
  const campOrder = NINE_CAMPS.findIndex((c) => c.side === bubble.side);
  return clamp(
    0.16 + ((campOrder >= 0 ? campOrder : 4) / 8) * 0.68 + (stableHash(bubble.sector) - 0.5) * 0.14,
    0.1,
    0.9,
  );
}

/** 边际拉锯轴的固定物理尺度：px/得分 = (画布宽 − 2×DELTA_AXIS_MARGIN_X) × 0.46。
 *  跨度用常量边距而非气泡自身半径（半径来自各帧 maxMetric 归一，逐帧漂移会制造伪位移）。 */
export const DELTA_SCORE_PX_RATIO = 0.46;
export const DELTA_AXIS_MARGIN_X = 60;
/** 位移尾迹最小可见位移（px）：小于该值不画尾迹，防视觉噪点。 */
export const DELTA_TRAIL_MIN_PX = 10;

function deltaAxisSpanPx(safeW: number): number {
  return Math.max(safeW - DELTA_AXIS_MARGIN_X * 2, 1);
}

/**
 * 盘中特别版「边际拉锯（近20m）」横轴得分（纯函数，固定尺度，全程不使用 radius / maxMetric）：
 * - Δ涨跌与 Δ主力皆在：score = clamp((Δ涨跌/2.2)×0.55 + (Δ主力/18)×0.45, -1, 1)；
 *   价涨钱出（Δ涨跌 > 0.05% 而 Δ主力 < 0）属冲高兑现背离，适度向左偏移 0.22；
 * - 行情降级或缺 Δ涨跌：只认资金边际 clamp(Δ主力/18, -1, 1)（绝不拿 0 伪造 Δ涨跌）；
 * - 仅有 Δ涨跌：clamp(Δ涨跌/2.2, -1, 1)；
 * - 无任何边际数据：返回 null（布局居中保守定位，不画尾迹）。
 */
export function computeDeltaAxisScore(
  bubble: Pick<BalanceBubbleDatum, "hasQuote" | "deltaPctChg" | "deltaNetYi">,
): number | null {
  const dPct = bubble.hasQuote ? bubble.deltaPctChg ?? null : null;
  const dNet = bubble.deltaNetYi ?? null;
  if (dPct == null && dNet == null) return null;
  if (dPct != null && dNet != null) {
    let score = (dPct / 2.2) * 0.55 + (dNet / 18.0) * 0.45;
    if (dPct > 0.05 && dNet < 0) score -= 0.22;
    return clamp(score, -1, 1);
  }
  if (dNet != null) return clamp(dNet / 18.0, -1, 1);
  return clamp((dPct ?? 0) / 2.2, -1, 1);
}

/**
 * 盘中特别版「20 分钟位移尾迹」起点（纯函数，固定物理尺度）。
 *
 * 坐标语义（与 computeLayoutTarget 的 intraday_delta 分支严格同一尺度）：
 * - 当前帧气泡横轴目标位置 targetX = 中轴 + score × (画布宽 − 2×60) × 0.46，score = computeDeltaAxisScore；
 * - 「20 分钟前」在边际轴上的对应位置 = 边际变化为 0 的历史基准点 = 中轴（score ≡ 0）——
 *   边际轴编码的是「近 20 分钟的净变化」，20 分钟前该变化恒为 0，故起点必落在中轴；
 * - 尾迹向量 dx = targetX − origin.x = score × (画布宽 − 2×60) × 0.46：
 *   向左 = 近 20 分钟净撤压盘（Δ<0，急撤兑现），向右 = 脉冲回流（Δ>0），
 *   长度与边际得分严格成正比（固定 px/得分），箭头长度与方向 100% 反映 20 分钟内的净位移；
 * - 全程不依赖各帧 maxMetric 半径归一（最大成交额逐帧漂移会制造伪位移）；
 * - 缺对比数据（无 Δ涨跌且无 Δ主力）返回 null，不画尾迹（fail-closed）。
 *
 * 画布层把该向量平移到气泡实际渲染位置（起点 = (node.x − dx, node.y)），
 * 碰撞形变只整体平移尾迹，不改变其长度与方向。返回的 y 为该气泡在拉锯类布局中的行位。
 */
export function computeDeltaTrailOrigin(
  bubble: BalanceBubbleDatum,
  width: number,
  height: number,
): { x: number; y: number } | null {
  if (computeDeltaAxisScore(bubble) == null) return null;
  const safeW = Math.max(width, 320);
  const safeH = Math.max(height, 300);
  const usableH = safeH - 44 - 38;
  return { x: safeW * 0.5, y: 44 + tugRowNorm(bubble) * usableH };
}

/**
 * 五种力场的目标坐标纯函数（完全解耦于 d3-force，便于 Vitest 精确单测）：
 * 1. tug：中央垂直零轴，左侧压盘/流出/价涨钱出兑现，右侧拉盘/主动回流
 * 2. pullback：按峰谷回落 + 资金回吐纵向分层，高回落沉入底部警示带
 * 3. camps：九大阵营 3×3 星团中心
 * 4. siphon：同心圆轨道，核心圆吞噬前 40% 成交额
 * 5. intraday_delta（盘中特别版）：横轴 = 近 20 分钟边际得分（见 computeDeltaAxisScore），
 *    左=急撤压盘 / 右=脉冲回流；无边际数据居中保守定位
 */
export function computeLayoutTarget(
  bubble: BalanceBubbleDatum,
  index: number,
  allBubbles: BalanceBubbleDatum[],
  mode: BalanceLayoutMode,
  width: number,
  height: number,
  campClusters?: CampClusterSummary[],
): LayoutTarget {
  const safeW = Math.max(width, 320);
  const safeH = Math.max(height, 300);
  const marginX = Math.max(46, bubble.radius + 14);
  const marginTop = 44;
  const marginBottom = 38;
  const usableW = safeW - marginX * 2;
  const usableH = safeH - marginTop - marginBottom;

  if (mode === "tug") {
    // 综合拉锯得分：涨幅 + 主力净占比；价涨钱出背离显式向左拉偏（暴露隐性兑现压力）
    let score = (bubble.pctChg / 4.2) * 0.5 + (bubble.flowRatePct / 5.5) * 0.5;
    if (bubble.isDivergent) {
      score = Math.min(score - 0.58, -0.22 - Math.min(0.6, Math.abs(bubble.todayNetYi) / 35));
    } else if (bubble.todayNetYi <= -8 && bubble.pctChg <= 0.4) {
      score = Math.min(score, -0.45);
    }
    const clampedScore = clamp(score, -1, 1);
    // 避开正中轴死挤，给出清晰的左右势能分离
    const x = safeW * 0.5 + clampedScore * (usableW * 0.46);
    return {
      x: clamp(x, marginX, safeW - marginX),
      y: marginTop + tugRowNorm(bubble) * usableH,
      strengthX: 0.24,
      strengthY: 0.1,
    };
  }

  if (mode === "intraday_delta") {
    const score = computeDeltaAxisScore(bubble);
    // 无任何边际数据：居中保守定位（±2.5% 半幅内的稳定微扰，仅让碰撞力场自然疏散）
    const axis = score ?? (stableHash(bubble.sector) - 0.5) * 0.05;
    // 固定尺度：不随气泡半径（maxMetric 归一）漂移；marginX 钳制只防出界，不改变尺度
    return {
      x: clamp(safeW * 0.5 + axis * deltaAxisSpanPx(safeW) * DELTA_SCORE_PX_RATIO, marginX, safeW - marginX),
      y: marginTop + tugRowNorm(bubble) * usableH,
      strengthX: 0.26,
      strengthY: 0.1,
    };
  }

  if (mode === "pullback") {
    // 纵向分层：顶部稳健留存 -> 中部温和分歧 -> 底部冲高回落/资金回吐警示带
    const pbScore = clamp(bubble.pullbackPct / 1.8, 0, 1);
    const givebackScore = clamp(bubble.flowGivebackYi / 22, 0, 1);
    const divergentBoost = bubble.isDivergent ? 0.35 : 0;
    const severity = clamp(Math.max(pbScore, givebackScore * 0.85) + divergentBoost * 0.5, 0, 1);
    const y = marginTop + (0.14 + severity * 0.74) * usableH;
    const xNorm = clamp(0.5 + (bubble.pctChg / 7.0) * 0.44, 0.08, 0.92);
    return {
      x: marginX + xNorm * usableW,
      y: clamp(y, marginTop + 18, safeH - marginBottom - 16),
      strengthX: 0.14,
      strengthY: 0.28,
    };
  }

  if (mode === "camps") {
    const clusters = campClusters || buildCampClusters(allBubbles, safeW, safeH);
    const targetCluster = clusters.find((c) => c.side === bubble.side) || clusters[clusters.length - 1];
    const jitterAngle = stableHash(bubble.sector) * Math.PI * 2;
    return {
      x: clamp(targetCluster.cx + Math.cos(jitterAngle) * 14, marginX, safeW - marginX),
      y: clamp(targetCluster.cy + Math.sin(jitterAngle) * 12, marginTop + 14, safeH - marginBottom - 14),
      strengthX: 0.24,
      strengthY: 0.24,
    };
  }

  // siphon: 量能虹吸同心星轨
  const cx = safeW * 0.5;
  const cy = safeH * 0.5 + 4;
  const maxOrbit = Math.min(safeW * 0.42, safeH * 0.42);
  const tierItems = allBubbles.filter((b) => b.siphonTier === bubble.siphonTier);
  const tierIdx = Math.max(0, tierItems.findIndex((b) => b.sector === bubble.sector));
  const angle = (tierIdx / Math.max(1, tierItems.length)) * Math.PI * 2 - Math.PI / 2;
  const orbitR =
    bubble.siphonTier === "core"
      ? (tierItems.length <= 1 ? 0 : maxOrbit * 0.26)
      : bubble.siphonTier === "mid"
        ? maxOrbit * 0.62
        : maxOrbit * 0.95;

  return {
    x: clamp(cx + Math.cos(angle) * orbitR * 1.18, marginX, safeW - marginX),
    y: clamp(cy + Math.sin(angle) * orbitR * 0.92, marginTop + 16, safeH - marginBottom - 16),
    strengthX: 0.22,
    strengthY: 0.22,
  };
}

/** 计算上证50 vs 中证1000 指数剪刀差（无数据时诚实返回 null）。 */
export function computeStyleScissor(styleIndexes?: StyleIndexComparison[]): {
  diffPct: number | null;
  label: string;
} {
  if (!styleIndexes?.length) return { diffPct: null, label: "指数剪刀差 --" };
  const findByName = (kw: string) =>
    styleIndexes.find((idx) => idx.name.includes(kw) || idx.ts_code.includes(kw));
  const small = findByName("中证1000") || findByName("000852");
  const big = findByName("上证50") || findByName("000016") || findByName("沪深300") || findByName("000300");
  if (!small || !big || small.pct_chg == null || big.pct_chg == null) {
    return { diffPct: null, label: "指数剪刀差 --" };
  }
  const diff = Number((small.pct_chg - big.pct_chg).toFixed(2));
  const bigName = big.name.includes("50") ? "上证50" : "沪深300";
  return {
    diffPct: diff,
    label: `剪刀差(1000-${bigName}) ${diff >= 0 ? "+" : ""}${diff.toFixed(2)}%`,
  };
}

/**
 * 顶部「制衡天平条」统计：始终基于全口径 bubbles 计算（不受 group 透镜过滤扭曲）。
 */
export function buildBalanceScaleSummary(params: {
  bubbles: BalanceBubbleDatum[];
  marketAmountYi?: number | null;
  marketAmountChangePct?: number | null;
  styleIndexes?: StyleIndexComparison[];
}): BalanceScaleSummary {
  const { bubbles, marketAmountYi = null, marketAmountChangePct = null, styleIndexes } = params;

  const suppressCandidates = bubbles
    .filter((b) => b.todayNetYi < 0 || b.pctChg < 0 || b.isDivergent)
    .map((b) => {
      // 压制力综合分：净流出 + 跌幅权重 + 资金回吐 + 权重放大
      const weightBoost = 1 + (b.indexWeightProxy / 100) * 0.45;
      const pressure =
        (Math.max(0, -b.todayNetYi) * 1.15
          + Math.max(0, -b.pctChg) * 6.0
          + b.flowGivebackYi * 0.35
          + (b.isDivergent ? 5 : 0))
        * weightBoost;
      return { bubble: b, pressure };
    })
    .sort((a, b) => b.pressure - a.pressure);

  const pullCandidates = bubbles
    .filter((b) => b.todayNetYi > 0 && b.pctChg > 0 && !b.isDivergent)
    .map((b) => {
      const weightBoost = 1 + (b.indexWeightProxy / 100) * 0.25;
      const lift = (b.todayNetYi * 1.15 + Math.max(0, b.pctChg) * 4.2) * weightBoost;
      return { bubble: b, lift };
    })
    .sort((a, b) => b.lift - a.lift);

  const suppressTop3 = suppressCandidates.slice(0, 3).map((x) => x.bubble);
  const pullTop3 = pullCandidates.slice(0, 3).map((x) => x.bubble);

  const suppressNetYi = Number(
    bubbles.filter((b) => b.todayNetYi < 0).reduce((acc, b) => acc + b.todayNetYi, 0).toFixed(1),
  );
  const pullNetYi = Number(
    bubbles.filter((b) => b.todayNetYi > 0).reduce((acc, b) => acc + b.todayNetYi, 0).toFixed(1),
  );
  const absSuppress = Math.abs(suppressNetYi);
  const absPull = Math.abs(pullNetYi);
  const leftSharePct = absSuppress + absPull > 0
    ? Number(clamp((absSuppress / (absSuppress + absPull)) * 100, 10, 90).toFixed(1))
    : 50;

  const scissor = computeStyleScissor(styleIndexes);

  return {
    suppressTop3,
    pullTop3,
    suppressNetYi,
    pullNetYi,
    leftSharePct,
    amountYi: marketAmountYi,
    amountChangePct: marketAmountChangePct,
    scissorDiffPct: scissor.diffPct,
    scissorLabel: scissor.label,
  };
}

/**
 * 右上角只读制衡诊断标签（仅作复盘参考，永不参与服务端闸链放行）：
 * 2026-12-09 L2 进化审基于 56 日全量实盘校准（6 档无伪兜底）：
 * 避险独红 / 权重护盘·中小失血 / 增量共振 / 存量撞墙·冲高普吐 / 权重压盘·题材活跃 / 震荡轮动 + 行情缺档。
 * 2026-12-10 同族修复：回放时点帧（isReplayFrame）单独归 replay_frame——该时点没有对应的
 * 分时量能与指数剪刀差（拿到的是全日值或 null），而传 null 会误命中「量能缺档时强共振」的
 * 增量共振分支，故显式 fail-closed：只作结构观察，定性以收盘帧为准。
 */
export function classifyBalanceRegime(params: {
  bubbles: BalanceBubbleDatum[];
  marketAmountChangePct?: number | null;
  styleIndexes?: StyleIndexComparison[];
  brokenCount?: number | null;
  quoteDegraded?: boolean;
  /** 回放时点帧（非最新有效帧）：必须严格 === true 才短路，传 null/undefined 不生效 */
  isReplayFrame?: boolean;
}): BalanceRegimeDiagnosis {
  const {
    bubbles,
    marketAmountChangePct = null,
    styleIndexes,
    brokenCount = null,
    quoteDegraded = false,
    isReplayFrame = false,
  } = params;
  if (isReplayFrame === true) {
    return {
      code: "replay_frame",
      label: "回放观测 · 见收盘定性",
      tone: "neutral",
      reason: "回放时点无对应分时量能与指数剪刀差，遵循 fail-closed 仅作结构观察，不混用全日收盘指标归类。",
    };
  }
  if (bubbles.length === 0) {
    return {
      code: "data_degraded",
      label: "数据缺档 · 暂不归类",
      tone: "neutral",
      reason: "当前帧无可用板块快照，遵循 fail-closed 不作推断。",
    };
  }

  const quotedBubbles = bubbles.filter((b) => b.hasQuote);
  if (quoteDegraded || quotedBubbles.length / bubbles.length < 0.5) {
    return {
      code: "data_degraded",
      label: "行情缺档 · 暂不归类",
      tone: "neutral",
      reason: "当前帧板块行情字段大面积缺失（仅资金流可用），遵循 fail-closed 不作 0% 伪造与模式归类。",
    };
  }

  const weights = quotedBubbles.filter((b) => WEIGHT_BENCHMARK_SECTORS.has(b.sector) || b.indexWeightProxy >= 55);
  const growth = quotedBubbles.filter((b) => !WEIGHT_BENCHMARK_SECTORS.has(b.sector) && !b.isHaven);
  const havens = quotedBubbles.filter((b) => b.isHaven);

  const avg = (arr: BalanceBubbleDatum[], fn: (b: BalanceBubbleDatum) => number) =>
    arr.length ? arr.reduce((s, b) => s + fn(b), 0) / arr.length : 0;

  const weightAvgPct = avg(weights, (b) => b.pctChg);
  const weightNetSum = weights.reduce((s, b) => s + b.todayNetYi, 0);
  const growthAvgPct = avg(growth, (b) => b.pctChg);
  const havenAvgPct = avg(havens, (b) => b.pctChg);

  const risingRatio = quotedBubbles.filter((b) => b.pctChg > 0).length / quotedBubbles.length;
  const heavyPullbackCount = quotedBubbles.filter((b) => b.pullbackPct >= 1.0).length;
  const heavyPullbackShare = heavyPullbackCount / quotedBubbles.length;
  const avgPullback = avg(quotedBubbles, (b) => b.pullbackPct);
  const divergentCount = quotedBubbles.filter((b) => b.isDivergent).length;
  const scissor = computeStyleScissor(styleIndexes).diffPct;

  // 1. 避险独红：避险明显走强，进攻承压且全场偏弱（56日校准：2026-11-26、2026-12-07）
  if (havenAvgPct >= 0.6 && growthAvgPct <= -0.3 && (havenAvgPct - growthAvgPct) >= 1.2 && risingRatio < 0.48) {
    return {
      code: "haven_solo",
      label: "避险独红",
      tone: "haven",
      reason: `避险均涨 +${havenAvgPct.toFixed(1)}%，进攻板块均涨 ${growthAvgPct.toFixed(1)}%（Risk-Off 防守主导）`,
    };
  }

  // 2. 权重护盘·中小失血：权重翻红护盘，非权重明显走弱或剪刀差显著为负
  if (
    (weightAvgPct >= 0.2 && growthAvgPct <= -0.3 && (weightAvgPct - growthAvgPct) >= 0.8)
    || (scissor != null && scissor <= -1.2 && weightAvgPct >= 0)
  ) {
    return {
      code: "weight_support_small_bleed",
      label: "权重护盘·中小失血",
      tone: "cool",
      reason: `权重均涨 ${weightAvgPct >= 0 ? "+" : ""}${weightAvgPct.toFixed(1)}%，题材均涨 ${growthAvgPct.toFixed(1)}%`,
    };
  }

  // 3. 增量共振：必须真增量（或量能缺档时强共振）且权重主力不净流出（防缩量权重砸盘日如 2026-12-08 误标增量共振）
  const volumePositive = marketAmountChangePct == null ? false : marketAmountChangePct >= 2.0;
  const notShrinking = marketAmountChangePct == null || marketAmountChangePct >= 0;
  if (
    weightNetSum >= 0
    && notShrinking
    && ((volumePositive && risingRatio >= 0.68 && growthAvgPct >= 1.0 && weightAvgPct >= 0.4 && avgPullback < 0.75)
      || (marketAmountChangePct == null && risingRatio >= 0.8 && weightAvgPct >= 0.8 && growthAvgPct >= 1.2 && avgPullback < 0.65))
  ) {
    return {
      code: "volume_resonance",
      label: "增量共振",
      tone: "warm",
      reason: `放量且权重(+${weightAvgPct.toFixed(1)}%/主力+${weightNetSum.toFixed(0)}亿)与题材(+${growthAvgPct.toFixed(1)}%)同步走强，上涨板块 ${Math.round(risingRatio * 100)}%`,
    };
  }

  // 4. 存量撞墙·冲高普吐：非增量环境下大面积冲高回落或高炸板伴价涨钱出
  const notExpanding = marketAmountChangePct == null || marketAmountChangePct <= 3.0;
  if (
    notExpanding
    && ((heavyPullbackShare >= 0.35 && avgPullback >= 0.9)
      || (avgPullback >= 0.85 && (brokenCount ?? 0) >= 20 && divergentCount >= 3))
  ) {
    return {
      code: "stock_wall_broad_fade",
      label: "存量撞墙·冲高普吐",
      tone: "danger",
      reason: `平均峰谷回落 -${avgPullback.toFixed(2)}%（回落≥1% 占 ${Math.round(heavyPullbackShare * 100)}%），背离兑现 ${divergentCount} 板`,
    };
  }

  // 5. 权重压盘·题材活跃：典型 2026-12-08 结构（权重资金净流出或滞涨，题材强势 + 剪刀差拉大）
  const weightDragging = weightNetSum < -10
    || weights.some((b) => (b.sector === "银行" || b.sector === "白酒") && (b.pctChg <= 0 || b.todayNetYi <= -5));
  if (
    growthAvgPct >= 1.2
    && (weightDragging || (scissor != null && scissor >= 1.2))
    && (weightAvgPct < growthAvgPct - 1.0 || weightNetSum < 0)
  ) {
    return {
      code: "weight_drag_theme_active",
      label: "权重压盘·题材活跃",
      tone: "warm",
      reason: `权重主力 ${weightNetSum >= 0 ? "+" : ""}${weightNetSum.toFixed(0)}亿压制指数，题材均涨 +${growthAvgPct.toFixed(1)}%（价涨钱出 ${divergentCount} 板）`,
    };
  }

  // 6. 诚实中性档：温和震荡轮动，不再误标成「存量撞墙·冲高普吐」
  return {
    code: "chop_rotation",
    label: "震荡轮动",
    tone: "neutral",
    reason: `权重 ${weightAvgPct >= 0 ? "+" : ""}${weightAvgPct.toFixed(1)}% / 题材 ${growthAvgPct >= 0 ? "+" : ""}${growthAvgPct.toFixed(1)}%，平均回落 -${avgPullback.toFixed(2)}%`,
  };
}

/** 选出时间轴默认游标索引：优先最后一个非未到/非缺档/非行情降级帧；全降级则退最后非缺档帧。 */
export function resolveDefaultFrameIndex(timeline: SectorBalanceTimelineResponse | null): number {
  if (!timeline?.frames.length) return 0;
  for (let i = timeline.frames.length - 1; i >= 0; i -= 1) {
    const f = timeline.frames[i];
    if (!f.future && !f.missing && !f.quote_degraded) return i;
  }
  for (let i = timeline.frames.length - 1; i >= 0; i -= 1) {
    const f = timeline.frames[i];
    if (!f.future && !f.missing) return i;
  }
  return 0;
}
