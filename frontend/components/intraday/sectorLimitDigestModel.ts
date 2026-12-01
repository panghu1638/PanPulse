/** 涨停板块消化（定格分组）模型：三池代码按板块/概念线聚合的领域件（原 shared.ts 下沉）。
 *
 * 单一消费者 SectorLimitDigest.tsx + 对应单测；独立成文件便于直接测试。
 */
import type { MarketLimitSnapshotBaseline, MarketLimitSnapshotBucket, MarketLimitStock } from "@/types";

/** 最新时段新进池标记（学核心梯队徽章口径，2026-08-25 用户要求）：
 *  live=当前三池 vs 前一桶基线 diff（含未落库的分钟级漂移；不筛 streak——
 *  定格里 2 板新封也算新上榜，与梯队 NEW 只标首板不同，标注文字用「新上榜」区分）；
 *  收盘档=最后一桶的 new_*_symbols（尾段新进，15:00 后桶的盘后校正差额同计）。 */
export function buildRecentEntrants(
  snapshots: {
    baseline?: Pick<MarketLimitSnapshotBaseline, "up" | "down" | "broken"> | null;
    buckets?: Array<Pick<MarketLimitSnapshotBucket, "new_up_symbols" | "new_broken_symbols" | "new_down_symbols">>;
  } | null | undefined,
  pools: { up: MarketLimitStock[]; down: MarketLimitStock[]; broken: MarketLimitStock[] },
  mode: "live" | "archive",
): Record<"up" | "down" | "broken", Set<string>> {
  const marks: Record<"up" | "down" | "broken", Set<string>> = {
    up: new Set(), down: new Set(), broken: new Set(),
  };
  if (mode === "live") {
    const base = snapshots?.baseline;
    if (!base) return marks;
    const prev = { up: new Set(base.up), down: new Set(base.down), broken: new Set(base.broken) };
    for (const stock of pools.up) if (!prev.up.has(stock.ts_code)) marks.up.add(stock.ts_code);
    for (const stock of pools.down) if (!prev.down.has(stock.ts_code)) marks.down.add(stock.ts_code);
    for (const stock of pools.broken) if (!prev.broken.has(stock.ts_code)) marks.broken.add(stock.ts_code);
    return marks;
  }
  const last = (snapshots?.buckets || []).at(-1);
  if (!last) return marks;
  for (const code of last.new_up_symbols || []) marks.up.add(code);
  for (const code of last.new_down_symbols || []) marks.down.add(code);
  for (const code of last.new_broken_symbols || []) marks.broken.add(code);
  return marks;
}

/** 泛/壳行业：桶标签说明不了交易身份，这些行业的票在定格里优先用概念改判
 * 后的板块（board_display）分组——盘中概念预热富化后，下一分钟轮询自然
 * 聚成概念线组（液冷服务器×5式），不用等任何人修复。
 * 「综合」与「综合行业」两种写法都在表（东财 hybk 实际落「综合」）。
 * 与后端 concept_overlay.GENERIC_SHELL_INDUSTRIES 同步维护（2026-08-25）。 */
export const GENERIC_SHELL_INDUSTRIES = new Set([
  "一般零售", "综合行业", "综合", "多元化经营", "多元化", "贸易", "商业百货", "零售",
  "专用设备", "通用设备", "其他电源设备", "其他电子", "塑料", "包装印刷",
  "家电零部件", "IT服务",
]);

/** 强概念线门槛：概念池内聚集 ≥3 家（=组头 is-hot 的板块效应阈值）时，
 *  被改判的票随线入组（登海种业×2 弱线不偷真行业；8/25 DeepSeek×4
 *  梯队/定格口径不一致案）。 */
export const STRONG_LINE_MIN = 3;

export type SectorLimitDigestGroup = {
  /** 板块名：行业为纲（东财hybk，个股级覆盖在后端源头修正）；泛壳/强线票
   *  为当日概念线名（board_display） */
  board: string;
  count: number;
  stocks: MarketLimitStock[];
  /** 组序锚点：up/down=组内最早首封（升序破并列）；broken=组内最晚炸板（降序破并列） */
  anchorTime: string | null;
  /** 单家板块归并组（「其他」）：chip 内需内联展示各票自己的板块名 */
  misc?: boolean;
  /** 概念组的池内挂标家数（组员 concept_count 口径）：门槛(≥3家挂标)看它，
   *  组员数(count)是主身份口径——两个数刻意分开，组头悬浮对齐防误读
   *  （2026-08-25 外部审查案：乡村振兴池内5家挂标、随线仅2家） */
  poolTagCount?: number;
};

/** 桶快照反推各票最后炸板时间：每桶 new_broken_symbols=一次「封→炸」事件，
 *  最后一次事件落桶即末炸（5分钟粒度）；首桶种子覆盖开盘前已炸的票 */
export function buildLastBreakMap(
  snapshots: { buckets?: Array<Pick<MarketLimitSnapshotBucket, "bucket" | "new_broken_symbols">>; first_broken_pool?: string[] } | null | undefined,
): Map<string, string> {
  const map = new Map<string, string>();
  const buckets = snapshots?.buckets || [];
  if (!buckets.length) return map;
  const firstLabel = buckets[0].bucket.slice(11, 16);
  for (const code of snapshots?.first_broken_pool || []) map.set(code, firstLabel);
  for (const entry of buckets) {
    const label = entry.bucket.slice(11, 16);
    for (const code of entry.new_broken_symbols || []) map.set(code, label);
  }
  return map;
}

/** 桶快照反推各票首次跌停时间：首次进跌停池的桶≈首触跌停（5分钟粒度）。
 *  跌停池源数据无时间字段；开板再跌停只记首触（风险源头），首桶种子兜更早 */
export function buildFirstDownMap(
  snapshots: { buckets?: Array<Pick<MarketLimitSnapshotBucket, "bucket" | "new_down_symbols">>; first_down_pool?: string[] } | null | undefined,
): Map<string, string> {
  const map = new Map<string, string>();
  const buckets = snapshots?.buckets || [];
  if (!buckets.length) return map;
  const firstLabel = buckets[0].bucket.slice(11, 16);
  for (const code of snapshots?.first_down_pool || []) if (!map.has(code)) map.set(code, firstLabel);
  for (const entry of buckets) {
    const label = entry.bucket.slice(11, 16);
    for (const code of entry.new_down_symbols || []) if (!map.has(code)) map.set(code, label);
  }
  return map;
}

/**
 * 定格分组键：后端 digest_board（概念线为纲，2026-11-10 用户拍板）优先；
 * 旧档无该字段时回退 8/25 行业为纲口径——泛/壳行业票跟概念走；真行业票
 * 仅在「强线」（被改判且概念池内聚集≥3家）时随线入组（登海种业拍板
 * ×2 弱线不偷真行业）。跌停/炸板池恒行业。名牌/昨核/炸板关联同口径。
 */
export function digestBoardOf(stock: MarketLimitStock, direction: "up" | "down" | "broken"): string {
  if (stock.digest_board) return stock.digest_board;
  const industry = stock.industry || "";
  if (direction !== "up") return industry || stock.board_display || "";
  if (GENERIC_SHELL_INDUSTRIES.has(industry)) return stock.board_display || industry;
  if (stock.concept && (stock.concept_count ?? 0) >= STRONG_LINE_MIN) {
    return stock.board_display || industry;
  }
  return industry || stock.board_display || "";
}

/**
 * 板块涨停定格 digest：三池个股按板块分组的一屏纸（对标开盘啦「午间涨停」
 * 图形态）。分组键行业为纲、双通道（2026-08-25 定稿）：
 * - 真行业恒行业（东财 hybk 认知归一后）——概念天天变（登海种业种植业→
 *   乡村振兴），行业才是用户认知的稳定板块，概念不偷真行业；
 * - 例外两条随概念线入组：泛/壳行业票（GENERIC_SHELL_INDUSTRIES）恒用
 *   board_display；「强线」票（被改判且池内≥3家挂标，STRONG_LINE_MIN）
 *   随线入组（9d16610+6941ae1，梯队/定格口径对齐）。
 * 注意口径分离：门槛数=池内挂标家数（concept_count），≠组员数（随线的
 * 主身份家数）——有真行业同伴/连板身份的挂标票不进组，组头带 poolTagCount
 * 悬浮对齐（2026-08-25 外部审查案）。
 * 跨类错位票（白银有色·工业金属→贵金属）在后端源头用个股级覆盖表修正，
 * 前端无感。
 * 组内排序随方向：up/down=首封时间升序（涨停顺序）；broken=最后炸板时间
 * 降序（最新在前，炸板池源无 lbt，末炸由桶快照反推）。
 * 组间=家数降序（「其他」组恒置尾=设计例外，与降序并存），同家数按锚点
 * （up最早封板在前/broken最晚炸板在前）。
 * 单家板块不单列（长尾噪声），归并「其他」组——板块名降级为 chip 内联信息。
 */
export function buildSectorLimitDigest(
  stocks: MarketLimitStock[],
  direction: "up" | "down" | "broken",
  breakTimes?: Map<string, string>,
  downTimes?: Map<string, string>,
): SectorLimitDigestGroup[] {
  const boardKey = (stock: MarketLimitStock) => digestBoardOf(stock, direction);
  const bySealTime = (a: MarketLimitStock, b: MarketLimitStock) =>
    (a.first_limit_time || "99:99").localeCompare(b.first_limit_time || "99:99") ||
    (b.amount_yi || 0) - (a.amount_yi || 0);
  const breakOf = (stock: MarketLimitStock) => breakTimes?.get(stock.ts_code) || "";
  // 炸板池：末炸降序（最新炸的最需要盯），快照缺桶回退首封，都没有垫底
  const byLastBreak = (a: MarketLimitStock, b: MarketLimitStock) =>
    (breakOf(b) || b.first_limit_time || "").localeCompare(breakOf(a) || a.first_limit_time || "") ||
    (b.amount_yi || 0) - (a.amount_yi || 0);
  // 跌停池：首触升序（先跌停=风险源头，传导顺序），无桶数据垫底落成交额
  const downOf = (stock: MarketLimitStock) => downTimes?.get(stock.ts_code) || "";
  const byFirstDown = (a: MarketLimitStock, b: MarketLimitStock) =>
    (downOf(a) || "99:99").localeCompare(downOf(b) || "99:99") ||
    (b.amount_yi || 0) - (a.amount_yi || 0);
  const comparator =
    direction === "broken" ? byLastBreak : direction === "down" ? byFirstDown : bySealTime;
  const buckets = new Map<string, MarketLimitStock[]>();
  for (const stock of stocks) {
    const key = boardKey(stock) || "其他";
    const bucket = buckets.get(key);
    if (bucket) bucket.push(stock);
    else buckets.set(key, [stock]);
  }
  const groups: SectorLimitDigestGroup[] = [];
  const miscStocks: MarketLimitStock[] = [];
  for (const [board, list] of buckets) {
    const sorted = [...list].sort(comparator);
    const anchorTime =
      direction === "broken"
        ? breakOf(sorted[0]) || sorted[0]?.first_limit_time || null
        : direction === "down"
          ? downOf(sorted[0]) || null
          : sorted[0]?.first_limit_time ?? null;
    if (list.length === 1) {
      miscStocks.push(sorted[0]);
    } else {
      // 概念组的池内挂标家数（组员 concept_count 的池内标签口径）：与 count
      // （随线主身份家数）分开携带，组头悬浮「池内N家挂标·随线M家」对齐
      const tagCount = Math.max(0, ...list.map(
        (s) => s.digest_board
          ? s.digest_line_count ?? 0
          : s.concept === board ? s.concept_count ?? 0 : 0,
      ));
      groups.push({
        board, count: list.length, stocks: sorted, anchorTime,
        ...(tagCount > 0 ? { poolTagCount: tagCount } : {}),
      });
    }
  }
  groups.sort(
    (a, b) =>
      b.count - a.count ||
      (direction === "broken"
        ? (b.anchorTime || "").localeCompare(a.anchorTime || "")
        : (a.anchorTime || "99:99").localeCompare(b.anchorTime || "99:99")) ||
      a.board.localeCompare(b.board, "zh-CN"),
  );
  if (miscStocks.length) {
    miscStocks.sort(comparator);
    const anchorTime =
      direction === "broken"
        ? breakOf(miscStocks[0]) || miscStocks[0]?.first_limit_time || null
        : direction === "down"
          ? downOf(miscStocks[0]) || null
          : miscStocks[0]?.first_limit_time ?? null;
    groups.push({ board: "其他", count: miscStocks.length, stocks: miscStocks, anchorTime, misc: true });
  }
  return groups;
}
