import dayjs from "dayjs";
import type { DecisionWorkbenchItem, DirectSectorFundItem, DirectSectorFundSnapshot, LowPositionEtfItem, LowPositionEtfOverview, MarketLimitSnapshotBaseline, MarketLimitSnapshotBucket, MarketLimitStock, MarketOverview, RotationFlowDay, SectorFlowValidation, StyleScoreDay, TechnologyFlowItem, TechnologyFlowOverview } from "@/types";
import { radarStructureSummary } from "../sectorRadarModel";

export type Group = "all" | "repair" | "confirmed" | "watch" | "avoid";
export type SentimentPhase = "ice" | "repair" | "ferment" | "climax" | "divergence" | "retreat";

export type DecisionState = "mainline" | "reflow" | "repair" | "absorption" | "watch" | "distribution" | "retreat";

const DECISION_STATE_LABELS: Record<DecisionState, string> = {
  mainline: "共振确认",
  reflow: "主动回流",
  repair: "修复",
  absorption: "被动承接",
  watch: "等待确认",
  distribution: "冲高兑现",
  retreat: "主动撤退",
};

export type DecisionItem = {
  sector: string;
  sectorDisplay: string;
  boardCode: string;
  boardKind: "industry" | "theme" | "concept" | "";
  isDynamic: boolean;
  ts_code: string;
  name: string;
  etfCode: string;
  etfName: string;
  /** exact=同名行业ETF / theme=主题关键词对应 / family=家族默认 / 空=无对应ETF */
  etfMatch: string;
  manager: string;
  sector_etf_count: number | null;
  sector_stocks: number | null;
  relative_strength_5d: number | null;
  flow_trend_label: string;
  camp: "technology" | "defense" | "other";
  campLabel: string;
  decisionState: DecisionState;
  decisionLabel: string;
  currentSectorPct: number | null;
  currentBreadth: number | null;
  largeOrderNetYi: number | null;
  largeOrderNetRatio: number | null;
  directTodayNetYi: number | null;
  directFiveDayNetYi: number | null;
  directTenDayNetYi: number | null;
  directFlowRatePct: number | null;
  actualStateLabel: string;
  actualScore: number | null;
  recentEtfFlowYi: number | null;
  etfFlowWindow: "3日" | "5日";
  repairItem: LowPositionEtfItem | null;
  rotationItem: TechnologyFlowItem | null;
  directFundItem: DirectSectorFundItem | null;
  evidence: string;
  /** 主题家族：后端判词计数层单位；计数/去重按家族，执行仍逐板块 */
  family: string;
  familyMemberCount: number;
  /** 避险阵营票（黄金/银行/白酒/红利/金价下游等）：走强=risk-off证据，图上虚线圈标注 */
  isHaven: boolean;
  /** 家族名额降级：当日确认主线满2个，本族降回流观察（图上灰虚线圈） */
  quotaDemoted: boolean;
};

type DecisionTransitionKind = "new" | "upgrade" | "downgrade" | "risk" | "changed";

type DecisionTransition = {
  sector: string;
  sectorDisplay: string;
  campLabel: string;
  fromLabel: string;
  toLabel: string;
  fromState: DecisionState | null;
  toState: DecisionState;
  kind: DecisionTransitionKind;
  kindLabel: string;
  evidence: string;
  divergenceQuality: "benign" | "malign" | "neutral" | null;
  divergenceLabel: string | null;
  retreatSignalCount: number;
};

export const groupLabels: Record<Group, string> = {
  all: "全市场",
  repair: "修复雷达",
  confirmed: "共振确认",
  watch: "观察与轮动",
  avoid: "撤退风险",
};

export const sentimentPhases: Array<{ value: SentimentPhase; label: string }> = [
  { value: "ice", label: "冰点" },
  { value: "repair", label: "修复" },
  { value: "ferment", label: "发酵" },
  { value: "climax", label: "高潮" },
  { value: "divergence", label: "分歧" },
  { value: "retreat", label: "退潮" },
];

export const campColors: Record<DecisionItem["camp"], string> = {
  technology: "#315f86",
  defense: "#a06b19",
  other: "#68737d",
};

// 全站格式化收敛到 lib/format；这里保留 re-export，market-heat 下 20+ 文件的既有 import 不动
import { flow, signed } from "@/lib/format";
export { signed, flow };

// 命中率对照基准：跑赢标红（A股语境红=正向），跑输标灰
export function rateClass(ratePct: number, baselinePct: number | null | undefined) {
  if (baselinePct == null) return "";
  return ratePct >= baselinePct ? "beats" : "lags";
}

type LimitPoolDiff = {
  /** 前一桶不在炸板池、当前在：陷阱实时报警 */
  newBroken: Set<string>;
  /** 前一桶不在跌停池、当前在：风险新增 */
  newDown: Set<string>;
  /** 新上榜首板 */
  newFirstBoard: Set<string>;
  /** 连板数比前一桶提高（2板及以上）：梯队扩容 */
  promoted: Map<string, number>;
};

/** 当前三池 vs 前一桶快照基线的 diff；无基线（历史回看/首桶）返回全空。 */
export function diffLimitPools(
  baseline: MarketLimitSnapshotBaseline | null,
  pools: { up: MarketLimitStock[]; down: MarketLimitStock[]; broken: MarketLimitStock[] },
): LimitPoolDiff {
  if (!baseline) {
    return { newBroken: new Set(), newDown: new Set(), newFirstBoard: new Set(), promoted: new Map() };
  }
  const prevUp = new Set(baseline.up);
  const prevDown = new Set(baseline.down);
  const prevBroken = new Set(baseline.broken);
  const newBroken = new Set(pools.broken.map((s) => s.ts_code).filter((code) => !prevBroken.has(code)));
  const newDown = new Set(pools.down.map((s) => s.ts_code).filter((code) => !prevDown.has(code)));
  const newFirstBoard = new Set(
    pools.up.filter((s) => s.streak === 1 && !prevUp.has(s.ts_code)).map((s) => s.ts_code),
  );
  const promoted = new Map<string, number>();
  for (const stock of pools.up) {
    // 晋级=N板→N+1板的前排扩容：必须前一桶就在涨停池（prevUp）。
    // 炸板后回封的股票连板数没变，只是失而复得——不在池的 streak 记为 0，
    // 若不加 prevUp 确认会把「回封」错报成「↑N板晋级」
    if (!prevUp.has(stock.ts_code)) continue;
    const previousStreak = baseline.streaks[stock.ts_code] ?? 0;
    if (stock.streak >= 2 && stock.streak > previousStreak) promoted.set(stock.ts_code, stock.streak);
  }
  return { newBroken, newDown, newFirstBoard, promoted };
}

type SectorSealStat = {
  board: string;
  count: number;
  /** 分歧回流：此前已进过涨停池的再进（炸后回封按回封时段计） */
  reSealCount: number;
};

type SectorBrokenStat = {
  board: string;
  count: number;
  /** 再炸：此前已进过炸板池的再进（炸→回封→再炸） */
  reBreakCount: number;
};

type SectorSealSegment = {
  /** 段起始 HH:mm */
  label: string;
  endLabel: string;
  /** 该段新进总家数（含归属不到当日池的代码） */
  total: number;
  /** 板块新进统计（家数降序） */
  stats: SectorSealStat[];
  /** 该段新进炸板池家数（口径与新封对称：本桶炸板池−上一桶） */
  brokenTotal: number;
  /** 新炸板块统计（家数降序） */
  brokenStats: SectorBrokenStat[];
  /** 记录断档段（早盘/盘中断档）：该段家数跨越断档窗口，无法精确归到某半小时 */
  gapNote?: string;
};

/**
 * 时段板块新进带：每桶「新进涨停池/新进炸板池」的代码按当日池板块归属聚合成
 * N 分钟段（默认 10；双流：绿=新封，红=新炸）。口径=池间 diff 而非首次封板时间——
 * 炸后回封按回封时段再计一次（回流可见）、回封后再炸同样再计（再炸可见），
 * 首桶整池视为当天首波；板块名取当日池的 board_display（概念修正），炸板票回退行业。
 * 安静窗口（该段无新封也无新炸）不返回——10 分钟粒度下空段是常态，
 * 「无新进」行不再有信息量（30 分钟时段时代曾整段空显示）。
 */
export function buildSectorSealSegments(
  buckets: Array<Pick<MarketLimitSnapshotBucket, "bucket" | "new_up_symbols" | "new_broken_symbols">>,
  pools: { up: MarketLimitStock[]; broken: MarketLimitStock[] },
  options: {
    minutes?: number;
    /** 首桶 up 池种子（快照响应的 first_up_pool）：识别回封的「再进」 */
    firstUpPool?: string[];
    /** 首桶 broken 池种子（first_broken_pool）：识别回封后再炸的「再炸」 */
    firstBrokenPool?: string[];
    /** live：当前桶新进涨停（当前涨停池 − 前一桶基线）；同键覆盖已落库桶，更新则追加 */
    liveEntrants?: { bucket: string; codes: string[] } | null;
    /** live：当前桶新进炸板（当前炸板池 − 前一桶基线），覆盖/追加规则同上 */
    liveBrokenEntrants?: { bucket: string; codes: string[] } | null;
  } = {},
): SectorSealSegment[] {
  const minutes = options.minutes ?? 10;
  if (!buckets.length) return [];
  const boardOf = new Map<string, string>();
  for (const stock of pools.up) boardOf.set(stock.ts_code, stock.board_display || stock.industry);
  for (const stock of pools.broken) {
    if (!boardOf.has(stock.ts_code)) boardOf.set(stock.ts_code, stock.industry);
  }

  const events: Array<{ bucket: string; seals: string[]; breaks: string[] }> = [
    {
      bucket: buckets[0].bucket,
      seals: options.firstUpPool || [],
      breaks: options.firstBrokenPool || [],
    },
    ...buckets.slice(1).map((entry) => ({
      bucket: entry.bucket,
      seals: entry.new_up_symbols || [],
      breaks: entry.new_broken_symbols || [],
    })),
  ];
  // live 场景当前桶与并发落库竞态：用「当前池 − 前一桶基线」的新进覆盖同键桶
  // （不覆盖首桶——首桶整池即种子），快照尚无该桶则追加
  const mergeLive = (live: { bucket: string; codes: string[] } | null | undefined, key: "seals" | "breaks") => {
    if (!live?.codes.length) return;
    const sameIndex = events.findIndex((event) => event.bucket === live.bucket);
    if (sameIndex > 0) {
      const target = { ...events[sameIndex] };
      // 只接受不小于落库记录的覆盖：live 池可能被请求 limit 截断，
      // 用截断子集覆盖全量落库桶会把该桶的板块新进带冲小
      if (live.codes.length >= (target[key] as string[]).length) {
        target[key] = live.codes;
        events[sameIndex] = target;
      }
    } else if (sameIndex < 0 && live.bucket > events[events.length - 1].bucket) {
      const appended = { bucket: live.bucket, seals: [] as string[], breaks: [] as string[] };
      appended[key] = live.codes;
      events.push(appended);
    }
  };
  mergeLive(options.liveEntrants, "seals");
  mergeLive(options.liveBrokenEntrants, "breaks");

  const segments = new Map<string, {
    total: number;
    boards: Map<string, SectorSealStat>;
    brokenTotal: number;
    brokenBoards: Map<string, SectorBrokenStat>;
    gapNote?: string;
  }>();
  const seenSealEver = new Set<string>();
  const seenBrokenEver = new Set<string>();
  const accumulate = (
    segment: {
      total: number;
      boards: Map<string, SectorSealStat>;
      brokenTotal: number;
      brokenBoards: Map<string, SectorBrokenStat>;
    },
    seals: string[],
    breaks: string[],
  ) => {
    for (const code of seals) {
      segment.total += 1;
      const board = boardOf.get(code);
      if (board) {
        const stat = segment.boards.get(board) || { board, count: 0, reSealCount: 0 };
        stat.count += 1;
        if (seenSealEver.has(code)) stat.reSealCount += 1;
        segment.boards.set(board, stat);
      }
      seenSealEver.add(code);
    }
    for (const code of breaks) {
      segment.brokenTotal += 1;
      const board = boardOf.get(code);
      if (board) {
        const stat = segment.brokenBoards.get(board) || { board, count: 0, reBreakCount: 0 };
        stat.count += 1;
        if (seenBrokenEver.has(code)) stat.reBreakCount += 1;
        segment.brokenBoards.set(board, stat);
      }
      seenBrokenEver.add(code);
    }
  };
  const minuteOfDay = (value: dayjs.Dayjs) => value.hour() * 60 + value.minute();
  let prevBucket: string | null = null;
  let eventIndex = 0;
  for (const event of events) {
    const current = dayjs(event.bucket);
    if (!current.isValid()) {
      prevBucket = event.bucket;
      eventIndex += 1;
      continue;
    }
    const gapMinutes = prevBucket ? current.diff(dayjs(prevBucket), "minute") : null;
    const prevMinutes = prevBucket ? minuteOfDay(dayjs(prevBucket)) : null;
    const curMinutes = minuteOfDay(current);
    // 午休跳桶（≤11:35 → ≥12:55 且 ≤100 分钟）属预期：午休无成交，
    // 13:00 桶新进确实是 13:00 后封的，正常归段
    const lunchJump = gapMinutes != null && gapMinutes > 5
      && prevMinutes != null && prevMinutes <= 11 * 60 + 35
      && curMinutes >= 12 * 60 + 55 && gapMinutes <= 100;
    const isFirst = eventIndex === 0;
    // 记录断档：首桶晚于 09:45（晚开页）或盘中相邻桶间隔 >15 分钟（关页重连）。
    // 断档期间封的板无法精确归到某半小时，单独成段避免冒充相邻时段
    const isOpenGap = isFirst && curMinutes > 9 * 60 + 45;
    const isMidGap = !isFirst && gapMinutes != null && gapMinutes > 15 && !lunchJump;
    if (isOpenGap || isMidGap) {
      const gapNote = isOpenGap
        ? `开盘至${current.format("HH:mm")}已在涨停/炸板池（早于当日桶记录起点，非该时段新进）`
        : `${dayjs(prevBucket!).format("HH:mm")}–${current.format("HH:mm")}记录断档，期间新进归本段（无法精确到半小时）`;
      const gapKey = `${isOpenGap ? "gap:open:" : "gap:"}${event.bucket}`;
      segments.set(gapKey, { total: 0, boards: new Map(), brokenTotal: 0, brokenBoards: new Map(), gapNote });
      accumulate(segments.get(gapKey)!, event.seals, event.breaks);
      prevBucket = event.bucket;
      eventIndex += 1;
      continue;
    }
    // 新进发生在 (上一桶, 本桶]：常规 5 分钟间隔回退 5 分钟归段；
    // 午休跳桶不回退，13:00 桶的新进归 13:00 段
    let effective = current;
    if (gapMinutes != null && gapMinutes <= 5) {
      effective = current.subtract(5, "minute");
    }
    // 集合竞价桶（09:25）的一字板归开盘首段，避免出现 09:00 起的段标签
    if (minuteOfDay(effective) < 9 * 60 + 30) {
      effective = effective.hour(9).minute(30);
    }
    const floored = effective.minute() - effective.minute() % minutes;
    const key = effective.minute(floored).format("YYYY-MM-DD HH:mm");
    const segment = segments.get(key) || { total: 0, boards: new Map(), brokenTotal: 0, brokenBoards: new Map() };
    accumulate(segment, event.seals, event.breaks);
    segments.set(key, segment);
    prevBucket = event.bucket;
    eventIndex += 1;
  }

  // 事件按时间顺序处理，Map 插入序即展示序（含 gap 段穿插在对应位置）；
  // 空段（无新封无新炸）不出行，断档/早盘段即使为空也保留——它们解释数据缺口
  return [...segments.entries()]
    .filter(([, segment]) => segment.gapNote || segment.total > 0 || segment.brokenTotal > 0)
    .map(([key, segment]) => {
    const stats = [...segment.boards.values()].sort(
      (a, b) => b.count - a.count || a.board.localeCompare(b.board, "zh-CN"),
    );
    const brokenStats = [...segment.brokenBoards.values()].sort(
      (a, b) => b.count - a.count || a.board.localeCompare(b.board, "zh-CN"),
    );
    if (segment.gapNote) {
      const bucketTime = dayjs(key.replace(/^gap:(open:)?/, ""), "YYYY-MM-DD HH:mm");
      return {
        label: key.startsWith("gap:open:") ? "早盘" : "断档",
        endLabel: bucketTime.isValid() ? bucketTime.format("HH:mm") : "",
        total: segment.total,
        stats,
        brokenTotal: segment.brokenTotal,
        brokenStats,
        gapNote: segment.gapNote,
      };
    }
    const start = dayjs(key, "YYYY-MM-DD HH:mm");
    return {
      label: start.format("HH:mm"),
      endLabel: start.add(minutes, "minute").format("HH:mm"),
      total: segment.total,
      stats,
      brokenTotal: segment.brokenTotal,
      brokenStats,
    };
  });
}

function rotationTrailEvidence(day: StyleScoreDay) {
  const technologyFlow = day.technology_large_order_ratio;
  const defenseFlow = day.defense_large_order_ratio;
  const technologyEtf = day.technology_etf_flow_yi;
  const defenseEtf = day.defense_etf_flow_yi;
  if ((technologyFlow ?? 0) < 0 && (defenseFlow ?? 0) < 0) return "主动资金双流出";
  if ((technologyFlow ?? 0) > 0 && (defenseFlow ?? 0) <= 0) {
    return (technologyEtf ?? 0) < 0 ? "科技主动回流，ETF仍兑现" : "科技主动资金占优";
  }
  if ((defenseFlow ?? 0) > 0 && (technologyFlow ?? 0) <= 0) {
    return (defenseEtf ?? 0) < 0 ? "价值侧主动回流，ETF仍兑现" : "价值侧主动资金占优";
  }
  if ((technologyFlow ?? 0) > 0 && (defenseFlow ?? 0) > 0) return "两侧主动资金同步回流";
  return "主动资金方向未确认";
}

function rotationTrailTitle(day: StyleScoreDay, raw?: RotationFlowDay) {
  if (!raw) return day.state_label;
  return [
    `科技：价格${signed(raw.technology_pct, 1)}，广度${raw.technology_up_ratio == null ? "--" : `${raw.technology_up_ratio.toFixed(0)}%`}，大单率${signed(raw.technology_large_order_net_ratio, 1)}，ETF${flow(raw.technology_etf_flow_yi)}`,
    `价值侧：价格${signed(raw.defense_pct, 1)}，广度${raw.defense_up_ratio == null ? "--" : `${raw.defense_up_ratio.toFixed(0)}%`}，大单率${signed(raw.defense_large_order_net_ratio, 1)}，ETF${flow(raw.defense_etf_flow_yi)}`,
  ].join("；");
}

export function styleScoreTooltip(day: StyleScoreDay, raw?: RotationFlowDay, includeEvidence = false) {
  const lines = [
    day.trade_date,
    day.state_label,
    `科技强度 ${signed(day.technology_score, 1, "")} · 价值侧强度 ${signed(day.defense_score, 1, "")} · 差值 ${signed(day.spread, 1, "")}${day.risk_appetite == null ? "" : ` · 风险偏好 ${signed(day.risk_appetite, 0, "")}`}`,
  ];
  if (!includeEvidence) return lines.join("\n");
  lines.push(`可信 ${day.confidence.toFixed(0)}% · ${rotationTrailEvidence(day)}`);
  if (raw) lines.push(...rotationTrailTitle(day, raw).split("；"));
  return lines.join("\n");
}

function rotationRelativeStrength5d(item: TechnologyFlowItem | null) {
  if (!item) return null;
  const days = item.days
    .filter((day) => day.sector_pct != null && day.all_a_pct != null)
    .slice(-5);
  if (days.length < 5) return null;
  const sectorReturn = days.reduce((value, day) => value * (1 + (day.sector_pct as number) / 100), 1) - 1;
  const allAReturn = days.reduce((value, day) => value * (1 + (day.all_a_pct as number) / 100), 1) - 1;
  return Number(((sectorReturn - allAReturn) * 100).toFixed(2));
}

const VALID_DECISION_STATES: DecisionState[] = [
  "mainline", "reflow", "repair", "absorption", "watch", "distribution", "retreat",
];

type BackendVerdict = {
  decision_state: string;
  decision_label: string;
  sector_display?: string;
  camp?: string;
  board_code?: string;
  board_kind?: "industry" | "theme" | "";
  is_dynamic?: boolean;
  name?: string;
  etf_code?: string;
  etf_name?: string;
  etf_match?: string;
  current_sector_pct?: number | null;
  current_breadth?: number | null;
  large_order_net_yi?: number | null;
  large_order_net_ratio?: number | null;
  direct_today_net_yi?: number | null;
  direct_five_day_net_yi?: number | null;
  direct_ten_day_net_yi?: number | null;
  direct_flow_rate_pct?: number | null;
  direct_state_label?: string;
  direct_score?: number | null;
  recent_etf_flow_yi?: number | null;
  etf_flow_window?: "3日" | "5日";
  evidence?: string;
  /** 主题家族（后端计数层单位）：未命中关键词的板块自成单板家族 */
  family?: string | null;
  family_state?: string | null;
  family_state_label?: string | null;
  family_previous_state?: string | null;
  family_member_count?: number | null;
  /** 避险阵营票：走强=risk-off证据，永不领主线称号 */
  haven_board?: boolean | null;
  /** 家族名额降级：当日确认主线满2个 */
  family_quota_demoted?: boolean | null;
};

/**
 * 判词唯一事实源在后端（decision_engine.py）；本函数只做数据拼装与展示字段，
 * 不再计算判词。verdicts 缺失的板块显示「等待确认」。
 */
export function buildDecisionItems(
  items: SectorFlowValidation[],
  rotationData: TechnologyFlowOverview | null,
  repairData: LowPositionEtfOverview | null,
  directFundsFallback?: DirectSectorFundSnapshot | null,
  verdicts?: Record<string, BackendVerdict>,
): DecisionItem[] {
  const rotationItems = [...(rotationData?.items || []), ...(rotationData?.defense_items || [])];
  const rotationBySector = new Map(rotationItems.map((item) => [item.sector, item]));
  const repairItems = repairData?.items || [];
  const repairBySector = new Map(repairItems.map((item) => [item.sector, item]));
  const validationBySector = new Map(items.map((item) => [item.sector, item]));
  const directSnapshot = rotationData?.direct_sector_funds || directFundsFallback || null;
  const directFundItems = (directSnapshot?.items || []).filter((item) => item.taxonomy_level !== "child");
  const directFundBySector = new Map(directFundItems.map((item) => [item.sector, item]));
  const hasCanonicalVerdicts = Object.keys(verdicts || {}).length > 0;
  // 动态概念板进表格宇宙（2026-08-21 K1 拍板）：后端给动态板判词并记账，
  // 表格不显示=「记账却不给看」，作战条计数与表格口径也会打架。
  // 徽章区分（SectorTable sector-dynamic-chip），家族去重照常参与
  const snapshotSectors = directFundItems
    .filter((item) => item.board_code && (!hasCanonicalVerdicts || Boolean(verdicts?.[item.sector])))
    .map((item) => item.sector);
  const verdictSectors = Object.entries(verdicts || {})
    .filter(([, verdict]) => verdict.board_code)
    .map(([sector]) => sector);
  const sectors = Array.from(new Set(snapshotSectors.length ? snapshotSectors : verdictSectors));

  return sectors.map((sector) => {
    const item = validationBySector.get(sector) || null;
    const rotationItem = rotationBySector.get(sector) || null;
    const repairItem = repairBySector.get(sector) || null;
    const directFundItem = directFundBySector.get(sector) || null;
    const verdict = verdicts?.[sector];
    const backendCamp = verdict?.camp;
    const camp: DecisionItem["camp"] = backendCamp === "technology" || backendCamp === "defense" || backendCamp === "other"
      ? backendCamp
      : rotationItem?.side === "technology"
        ? "technology"
        : rotationItem?.side === "defense"
          ? "defense"
          : directFundItem?.side === "technology"
            ? "technology"
            : directFundItem?.side === "defense"
              ? "defense"
        : repairItem?.role === "科技"
          ? "technology"
          : repairItem?.role === "防守"
            ? "defense"
            : "other";
    const campLabel = camp === "technology" ? "科技" : camp === "defense" ? "价值侧" : "其他";
    const currentSectorPct = directFundItem?.pct_chg ?? verdict?.current_sector_pct ?? null;
    const currentBreadth = directFundItem?.up_ratio ?? verdict?.current_breadth ?? null;
    const largeOrderNetYi = rotationItem?.latest_large_order_net_yi ?? repairItem?.large_order_net_yi ?? verdict?.large_order_net_yi ?? null;
    const largeOrderNetRatio = rotationItem?.latest_large_order_net_ratio ?? repairItem?.large_order_net_ratio ?? verdict?.large_order_net_ratio ?? null;
    const directTodayNetYi = directFundItem?.today_net_yi ?? verdict?.direct_today_net_yi ?? null;
    const directFiveDayNetYi = directFundItem?.five_day_net_yi ?? verdict?.direct_five_day_net_yi ?? null;
    const directTenDayNetYi = directFundItem?.ten_day_net_yi ?? verdict?.direct_ten_day_net_yi ?? null;
    const directFlowRatePct = directFundItem?.flow_rate_pct ?? verdict?.direct_flow_rate_pct ?? null;
    const actualStateLabel = directFundItem?.state_label || verdict?.direct_state_label || "等待板块资金";
    const actualScore = directFundItem?.score ?? verdict?.direct_score ?? null;
    const recentEtfFlowYi = rotationItem?.recent_3d_flow_yi ?? repairItem?.flow_3d_yi ?? item?.etf_net_inflow_5d_yi ?? verdict?.recent_etf_flow_yi ?? null;
    const etfFlowWindow: DecisionItem["etfFlowWindow"] = verdict?.etf_flow_window || (rotationItem || repairItem ? "3日" : "5日");
    const relativeStrength5d = item?.relative_strength_5d ?? rotationRelativeStrength5d(rotationItem);
    const decisionState: DecisionState = verdict
      && VALID_DECISION_STATES.includes(verdict.decision_state as DecisionState)
      ? verdict.decision_state as DecisionState
      : "watch";
    const decisionLabel = verdict?.decision_label || "等待确认";

    const directEvidence = ` · 板块主力今日${flow(directTodayNetYi)}/5日${flow(directFiveDayNetYi)}`;
    const structureEvidence = directFundItem?.structure_label ? ` · ${radarStructureSummary(directFundItem)}` : "";
    const evidence = verdict?.evidence || `今日${signed(currentSectorPct)} · 上涨${currentBreadth == null ? "--" : `${currentBreadth.toFixed(0)}%`} · 大单${flow(largeOrderNetYi)}${directEvidence}${structureEvidence}`;
    const boardCode = directFundItem?.board_code || verdict?.board_code || "";
    const boardKind = directFundItem?.board_kind || verdict?.board_kind || "";
    const etfCode = item?.ts_code || repairItem?.ts_code || verdict?.etf_code || "";
    const etfName = item?.name || repairItem?.name || verdict?.etf_name || "";
    return {
      sector,
      sectorDisplay: verdict?.sector_display || rotationItem?.sector_display || directFundItem?.sector_display || repairItem?.sector_display || sector,
      boardCode,
      boardKind,
      isDynamic: directFundItem?.is_dynamic ?? verdict?.is_dynamic ?? false,
      isHaven: Boolean(verdict?.haven_board),
      quotaDemoted: Boolean(verdict?.family_quota_demoted),
      ts_code: etfCode,
      name: directFundItem?.board_name || verdict?.name || sector,
      etfCode,
      etfName,
      etfMatch: verdict?.etf_match || (etfCode ? "exact" : ""),
      manager: item?.manager || repairItem?.manager || "",
      sector_etf_count: item?.sector_etf_count ?? null,
      sector_stocks: directFundItem
        ? directFundItem.up + directFundItem.down + directFundItem.flat
        : item?.sector_stocks ?? null,
      relative_strength_5d: relativeStrength5d,
      flow_trend_label: item?.flow_trend_label || rotationItem?.state_label || repairItem?.stage_label || "等待更多数据",
      camp,
      campLabel,
      decisionState,
      decisionLabel,
      currentSectorPct,
      currentBreadth,
      largeOrderNetYi,
      largeOrderNetRatio,
      directTodayNetYi,
      directFiveDayNetYi,
      directTenDayNetYi,
      directFlowRatePct,
      actualStateLabel,
      actualScore,
      recentEtfFlowYi,
      etfFlowWindow,
      repairItem,
      rotationItem,
      directFundItem,
      evidence,
      family: verdict?.family || sector,
      familyMemberCount: verdict?.family_member_count ?? 1,
    };
  });
}

function buildDecisionTransitions(
  currentItems: DecisionItem[],
  workbench: Record<string, DecisionWorkbenchItem>,
) {
  // 昨日状态取后端 sector_decision_history 落库记录（workbench 每项自带
  // previous_state/previous_label），与表格 ↑↓ 箭头同一事实源；
  // 前端不再重算前一交易日，previous_state 为 null 即"未纳入"。
  const opportunityStates: DecisionState[] = ["mainline", "reflow", "repair"];
  const riskStates: DecisionState[] = ["distribution", "retreat"];
  const stateRank: Record<DecisionState, number> = {
    retreat: 0,
    distribution: 1,
    watch: 2,
    absorption: 3,
    repair: 4,
    reflow: 5,
    mainline: 6,
  };
  const transitions = currentItems.flatMap((current): DecisionTransition[] => {
    const extra = workbench[current.sector];
    if (!extra) return [];
    const previousState = (extra.previous_state || null) as DecisionState | null;
    if (previousState === current.decisionState) return [];
    const currentIsRisk = riskStates.includes(current.decisionState);
    const previousIsRisk = previousState ? riskStates.includes(previousState) : false;
    const currentIsOpportunity = opportunityStates.includes(current.decisionState);
    const previousIsOpportunity = previousState ? opportunityStates.includes(previousState) : false;
    const isMaterialTransition = !previousState
      ? currentIsRisk || currentIsOpportunity
      : currentIsRisk !== previousIsRisk
        || currentIsOpportunity !== previousIsOpportunity
        || current.decisionState === "mainline" && previousState !== "mainline"
        || previousState === "mainline" && current.decisionState !== "mainline";
    if (!isMaterialTransition) return [];
    let kind: DecisionTransitionKind = "changed";
    let kindLabel = "状态变化";

    if (currentIsRisk && !previousIsRisk) {
      kind = "risk";
      kindLabel = "风险新增";
    } else if (currentIsRisk && previousIsRisk) {
      kind = "changed";
      kindLabel = "风险变化";
    } else if (!previousState && currentIsOpportunity) {
      kind = "new";
      kindLabel = "新纳入";
    } else if (
      current.decisionState === "repair"
      && previousState
      && ["watch", "absorption", "retreat", "distribution"].includes(previousState)
    ) {
      kind = "new";
      kindLabel = "新触发";
    } else if (currentIsOpportunity && !previousIsOpportunity) {
      kind = "upgrade";
      kindLabel = "转强";
    } else if (previousState && stateRank[current.decisionState] > stateRank[previousState]) {
      kind = "upgrade";
      kindLabel = "转强";
    } else if (previousIsOpportunity && !currentIsOpportunity) {
      kind = "downgrade";
      kindLabel = "转弱";
    } else if (previousState && stateRank[current.decisionState] < stateRank[previousState]) {
      kind = "downgrade";
      kindLabel = "降级";
    }

    return [{
      sector: current.sector,
      sectorDisplay: current.sectorDisplay,
      campLabel: current.campLabel,
      fromLabel: extra.previous_label || "未纳入",
      toLabel: current.decisionLabel,
      fromState: previousState,
      toState: current.decisionState,
      kind,
      kindLabel,
      evidence: current.evidence,
      divergenceQuality: extra.divergence_check?.quality || null,
      divergenceLabel: extra.divergence_check?.label || null,
      retreatSignalCount: extra.retreat_warning?.signal_count || 0,
    }];
  });
  const kindRank: Record<DecisionTransitionKind, number> = { risk: 0, downgrade: 1, new: 2, upgrade: 3, changed: 4 };
  return transitions.sort((a, b) => kindRank[a.kind] - kindRank[b.kind] || a.sector.localeCompare(b.sector, "zh-CN"));
}

// 可操作三态：进入才算真转强；等待确认/被动承接只是观察态，不虚增转强计数
const TRANSITION_ACTIONABLE_STATES: DecisionState[] = ["mainline", "reflow", "repair"];
const TRANSITION_OBSERVER_STATES: DecisionState[] = ["watch", "absorption"];

type TransitionSummary = {
  /** 实质切换总数（跨阵营迁移或主线进出，含金量口径的 分母） */
  total: number;
  weakCount: number;
  strongCount: number;
  /** 从风险阵营爬回观察态（等待确认/被动承接）：边际改善但不可操作 */
  observerReturnCount: number;
  netStrong: number;
  densityHigh: boolean;
  weakTop: Array<{ sector: string; toLabel: string }>;
  strongTop: Array<{ sector: string; toLabel: string }>;
};

export function buildTransitionSummary(
  currentItems: DecisionItem[],
  workbench: Record<string, DecisionWorkbenchItem>,
): TransitionSummary {
  // 家族为计数单位：同主题多板块同日切换只计 1 次（9 板通信共振=1 次转强）。
  // 后端未下发 family_state（旧缓存/降级）时回退逐板块口径。
  const hasFamilyStates = currentItems.some((item) => {
    const extra = workbench[item.sector];
    return extra?.family_state != null;
  });
  if (!hasFamilyStates) {
    return buildBoardTransitionSummary(currentItems, workbench);
  }
  const familyItems: DecisionItem[] = [];
  const familyWorkbench: Record<string, DecisionWorkbenchItem> = {};
  const seen = new Set<string>();
  for (const item of currentItems) {
    const extra = workbench[item.sector];
    const family = item.family || extra?.family || item.sector;
    if (seen.has(family)) continue;
    seen.add(family);
    if (extra?.family_state == null) continue; // 家族分歧/观察态：无可操作判词不计数
    familyItems.push({
      ...item,
      sector: family,
      sectorDisplay: family,
      decisionState: extra.family_state as DecisionState,
      // 家族标签优先用后端 family_state_label（含名额降级的「候选主线」语义），
      // 前端旧映射只在后端未下发时兜底——否则版图摘要与表格判词同屏打架
      decisionLabel: extra.family_state_label || DECISION_STATE_LABELS[extra.family_state as DecisionState] || extra.family_state,
    });
    familyWorkbench[family] = {
      ...(extra || {}),
      previous_state: extra?.family_previous_state ?? null,
    } as DecisionWorkbenchItem;
  }
  return buildBoardTransitionSummary(familyItems, familyWorkbench);
}

function buildBoardTransitionSummary(
  currentItems: DecisionItem[],
  workbench: Record<string, DecisionWorkbenchItem>,
): TransitionSummary {
  const all = buildDecisionTransitions(currentItems, workbench);
  const weak = all.filter((item) => item.kind === "risk" || item.kind === "downgrade" || item.kindLabel === "风险变化");
  const strong = all.filter(
    (item) => (item.kind === "new" || item.kind === "upgrade") && TRANSITION_ACTIONABLE_STATES.includes(item.toState),
  );
  const classified = new Set([...weak, ...strong]);
  const observerReturn = all.filter(
    (item) => !classified.has(item) && TRANSITION_OBSERVER_STATES.includes(item.toState),
  );
  return {
    total: all.length,
    weakCount: weak.length,
    strongCount: strong.length,
    observerReturnCount: observerReturn.length,
    netStrong: strong.length - weak.length,
    densityHigh: all.length >= 30,
    weakTop: weak.slice(0, 3).map((item) => ({ sector: item.sectorDisplay, toLabel: item.toLabel })),
    strongTop: strong.slice(0, 3).map((item) => ({ sector: item.sectorDisplay, toLabel: item.toLabel })),
  };
}

export function isDecisionRepair(item: DecisionItem) {
  return item.decisionState === "repair" || item.decisionState === "absorption";
}

export function sortByMode(items: DecisionItem[], group: Group) {
  return [...items].sort((a, b) => {
    if (group === "repair") {
      return (b.directFundItem?.score || 0) - (a.directFundItem?.score || 0)
        || (b.directTodayNetYi || 0) - (a.directTodayNetYi || 0);
    }
    if (group === "confirmed") {
      return (b.directFundItem?.score || 0) - (a.directFundItem?.score || 0)
        || (b.directTodayNetYi || 0) - (a.directTodayNetYi || 0);
    }
    if (group === "avoid") {
      return (a.directFundItem?.score || 0) - (b.directFundItem?.score || 0)
        || (a.directTodayNetYi || 0) - (b.directTodayNetYi || 0);
    }
    if (group === "watch") {
      return (b.directTodayNetYi || 0) - (a.directTodayNetYi || 0)
        || (b.directFundItem?.score || 0) - (a.directFundItem?.score || 0);
    }
    const stateRank: Record<DecisionState, number> = {
      mainline: 0,
      reflow: 1,
      repair: 2,
      absorption: 3,
      distribution: 4,
      retreat: 5,
      watch: 6,
    };
    const flowStates: DecisionState[] = ["reflow", "repair", "absorption"];
    const bothFlow = flowStates.includes(a.decisionState) && flowStates.includes(b.decisionState);
    return stateRank[a.decisionState] - stateRank[b.decisionState]
      || (bothFlow
        ? (b.directTodayNetYi || 0) - (a.directTodayNetYi || 0)
        : (b.directFundItem?.score || 0) - (a.directFundItem?.score || 0))
      || (b.directTodayNetYi || 0) - (a.directTodayNetYi || 0);
  });
}

// 情绪相位/姿态状态机已后端化（backend/market_verdict.py 为唯一事实源），
// 前端通过 /market/verdict 读取；这里只保留展示所需的读数聚合。
export function buildMarketReadout(
  data: MarketOverview,
  items: DecisionItem[],
  upStocks: MarketLimitStock[],
  downStocks: MarketLimitStock[],
) {
  const total = data.up + data.flat + data.down;
  const downRatio = total > 0 ? data.down / total * 100 : 0;
  const previousLimitUp = data.short_term_relay.previous_limit_up_count || 0;
  const previousLimitDown = data.short_term_relay.previous_limit_down_count || 0;
  const repairFailed = previousLimitUp >= 60 && data.limit_up <= previousLimitUp * 0.6 && downRatio >= 60;
  const limitUpChangePct = previousLimitUp > 0 ? (data.limit_up / previousLimitUp - 1) * 100 : null;
  const damageConverging = previousLimitDown > 0 && data.limit_down < previousLimitDown;
  const focusSectors = [...items]
    .filter((item) => ["mainline", "reflow"].includes(item.decisionState))
    .sort((a, b) => (b.currentSectorPct || 0) - (a.currentSectorPct || 0))
    .slice(0, 3);
  const leaders = [...upStocks]
    .filter((stock) => stock.streak >= 2)
    .sort((a, b) => b.streak - a.streak || (b.amount_yi || 0) - (a.amount_yi || 0))
    .slice(0, 3);
  const riskByAmount = [...downStocks].sort((a, b) => (b.amount_yi || 0) - (a.amount_yi || 0))[0];
  const riskByStreak = [...downStocks].sort((a, b) => b.streak - a.streak)[0];
  const riskNames = [riskByAmount, riskByStreak]
    .filter((stock, index, stocks): stock is MarketLimitStock => Boolean(stock) && stocks.findIndex((item) => item?.ts_code === stock?.ts_code) === index)
    .map((stock) => stock.name);
  const sectorNames = focusSectors.map((item) => item.sector);
  const leaderNames = leaders.map((stock) => `${stock.name}${stock.streak}板`);
  const scope = data.breadth_state === "extremely_weak"
    ? "全市场亏钱效应"
    : data.short_term_relay.state === "clustered" || (downRatio >= 60 && data.limit_down < 20)
      ? "局部抱团"
      : data.short_term_relay.state_label;
  const verdict = data.breadth_state === "extremely_weak"
    ? "全市场普跌 · 控仓位优先"
    : repairFailed
      ? "普涨结束 · 强分歧"
    : data.limit_down >= 30
      ? "亏钱扩散 · 先控仓"
      : data.short_term_relay.state === "strengthening"
        ? "赚钱扩散 · 聚焦主线"
        : `${data.short_term_relay.state_label} · ${data.amount_trend}`;
  const verification = [
    leaderNames.length ? `${leaders.slice(0, 2).map((stock) => stock.name).join("、")}能否继续正反馈` : "最高板能否维持正反馈",
    sectorNames.length ? `${sectorNames[0]}分歧后的承接` : "最强方向能否走出持续性",
    riskNames.length ? `${riskNames[0]}是否继续传导` : "跌停是否继续扩散",
  ].join("；");

  return {
    verdict,
    scope,
    repairFailed,
    previousLimitUp,
    previousLimitDown,
    limitUpChangePct,
    damageConverging,
    sectorNames,
    leaderNames,
    riskNames,
    verification,
  };
}
