import type { NewsItem, NewsResponse, NewsStockHit } from "@/types";

/**
 * 电报流（Ticker）与快讯元数据纯函数：盘中高密度扫读形态。
 *
 * 与故事章节流（newsChapters）的分工：章节流按关键字线索讲故事（复盘梳理），
 * 电报流按时间倒序铺电报（盘中盯盘）——最新在顶、秒级时间、原生重要级+强信号红字。
 *
 * 2026-12-20 P0+P1 升级：
 * - 恢复直连源原生红标（importance_level >= 1），并与窄集 FLASH_SIGNALS 并轨；
 * - 补齐首发归因与传播时滞格式化（first_mover_source + corroboration_lag_sec）；
 * - 补齐增量游标（since_seq）客户端无损 upsert 合并；
 * - 补齐个股芯片涨跌幅/连板身位与行情基准日格式化。
 */

/** 强信号词（盘中瞬时高影响，红字依据）：刻意保持窄，红字须是少数派 */
export const FLASH_SIGNALS = [
  "降息", "加息", "降准",
  "关税", "制裁", "禁令", "出口管制",
  "超预期", "不及预期",
  "停火",
  "涨停", "跌停", "停牌", "复牌", "要约收购",
] as const;

const SOURCE_COLOR_MAP: Record<string, string> = {
  "财联社电报": "#c0392b",
  "金十数据": "#d4a017",
  "华尔街见闻": "#2980b9",
  "东方财富": "#7d3c98",
  "同花顺7×24": "#d35400",
  "新浪7×24": "#c84b31",
  "巨潮公告": "#0f766e",
  "格隆汇": "#27ae60",
};

export function sourceColorOf(source: string): string {
  return SOURCE_COLOR_MAP[source] || "#666";
}

/** 是否属于原生特级突发 */
export function isBreakingItem(item: NewsItem): boolean {
  return (item.importance_level ?? 0) >= 2;
}

/** 命中原生编辑红标（importance_level>=1）或强信号词=红字电报（仍排除 ETF 溢价例行停牌） */
export function isFlashItem(item: NewsItem): boolean {
  const titleLower = (item.title || "").toLowerCase();
  if (
    titleLower.includes("etf")
    && (titleLower.includes("停牌") || titleLower.includes("溢价"))
    && !titleLower.includes("重组")
    && !titleLower.includes("要约收购")
  ) {
    return false;
  }
  if ((item.importance_level ?? 0) >= 1) {
    return true;
  }
  const text = `${item.title} ${item.detail}`;
  return FLASH_SIGNALS.some((signal) => text.includes(signal));
}

/** 电报行时间：精确到秒（HH:MM:SS），后端 pub_date 本就是秒级、旧形态刻意只显到分 */
export function tickerTime(pubDate: string): string {
  return pubDate.slice(11, 19);
}

/** 格式化传播时滞（秒 → 同刻 / +12s / +8m） */
export function formatLagSeconds(lagSec: number | null | undefined): string {
  if (lagSec == null || !Number.isFinite(lagSec) || lagSec < 0) return "";
  const rounded = Math.round(lagSec);
  if (rounded === 0) return "同刻";
  if (rounded < 60) return `+${rounded}s`;
  const mins = Math.round(rounded / 60);
  return `+${mins}m`;
}

/** 格式化首发源 + 传播时滞 + 多源印证徽章（仅 ≥2 源印证时展示） */
export function formatCorroborationBadge(item: NewsItem): { label: string; title: string } | null {
  const sources = item.corroborating_sources ?? [];
  if (sources.length < 2) return null;
  const mover = (item.first_mover_source || "").trim();
  const shortMover = mover
    .replace(/电报$/, "")
    .replace(/数据$/, "")
    .replace(/7×24$/, "");
  const lagText = formatLagSeconds(item.corroboration_lag_sec);
  const parts: string[] = [];
  if (shortMover) parts.push(`${shortMover}首发`);
  if (lagText) parts.push(lagText);
  parts.push(`${sources.length}源印证`);
  const title = mover
    ? `首发：${mover}${lagText ? `（传播跨度 ${lagText}）` : ""} · 多源印证：${sources.join(" / ")}`
    : `多源印证：${sources.join(" / ")}`;
  return { label: parts.join(" · "), title };
}

/** 格式化个股芯片即时涨跌幅与连板身位，非当日行情显式保留基准日提示 */
export function formatStockChipMeta(
  hit: NewsStockHit,
  referenceDate?: string,
): {
  pctText: string | null;
  pctTone: "up" | "down" | "flat";
  streakLabel: string | null;
  staleDateLabel: string | null;
} {
  const pct = hit.pct_chg;
  let pctText: string | null = null;
  let pctTone: "up" | "down" | "flat" = "flat";
  if (typeof pct === "number" && Number.isFinite(pct)) {
    pctText = `${pct >= 0 ? "+" : ""}${pct.toFixed(1)}%`;
    pctTone = pct > 0 ? "up" : pct < 0 ? "down" : "flat";
  }
  const streakLabel = hit.streak_label
    || (hit.limit_streak && hit.limit_streak > 0 ? (hit.limit_streak === 1 ? "首板" : `${hit.limit_streak}连板`) : null);
  const qDate = hit.quote_date || "";
  const refDay = (referenceDate || "").slice(0, 10);
  const staleDateLabel = qDate && refDay && qDate !== refDay ? qDate.slice(5) : null;
  return { pctText, pctTone, streakLabel, staleDateLabel };
}

function normalizedTitleFingerprint(title: string): string {
  return (title || "")
    .replace(/^(?:(?:财联社|金十数据|华尔街见闻)\s*\d{1,2}月\d{1,2}日(?:电|讯)?[，,:：\s]*|\d+天\d+板\s*|\d+连板\s*)/, "")
    .replace(/[\s\p{P}\p{S}_]+/gu, "")
    .toLowerCase();
}

function stableMergeKey(item: NewsItem): string {
  const tier = item.source_tier || "T1";
  const fp = normalizedTitleFingerprint(item.title);
  if (fp) {
    const bucket = item.timestamp > 0 ? Math.floor(item.timestamp / (30 * 60 * 1000)) : 0;
    return `${tier}|t:${fp}|b:${bucket}`;
  }
  if (item.id) return `${tier}|id:${item.id}`;
  return `${tier}|${item.source}|${item.timestamp}|${item.title}`;
}

/** 增量游标（since_seq）无损合并：新事件置顶，已有事件（如新增印证源或新增 T0 公告）原地刷新不重复 */
export function mergeIncrementalNews(prev: NewsResponse | null, incoming: NewsResponse): NewsResponse {
  if (!prev || !incoming.incremental) {
    return incoming;
  }
  const mergedMeta = {
    sources: incoming.sources.length ? incoming.sources : prev.sources,
    total: incoming.total,
    pool_total: incoming.pool_total ?? prev.pool_total,
    range_total: incoming.range_total ?? prev.range_total,
    latest_seq: Math.max(incoming.latest_seq ?? 0, prev.latest_seq ?? 0) || undefined,
    incremental: true,
    poll_interval_sec: incoming.poll_interval_sec ?? prev.poll_interval_sec,
    market_quote_date: incoming.market_quote_date ?? prev.market_quote_date,
    streak_date: incoming.streak_date ?? prev.streak_date,
    filter_version: incoming.filter_version || prev.filter_version,
    errors: incoming.errors,
    updated_at: incoming.updated_at || prev.updated_at,
  };
  if (!incoming.items.length) {
    return { ...prev, ...mergedMeta };
  }

  const byId = new Map<number, number>();
  const byKey = new Map<string, number>();
  const nextItems = prev.items.map((it) => ({ ...it }));
  const indexItem = (it: NewsItem, idx: number) => {
    if (it.id) byId.set(it.id, idx);
    for (const mid of it.member_ids ?? []) {
      if (mid > 0) byId.set(mid, idx);
    }
    byKey.set(stableMergeKey(it), idx);
  };
  nextItems.forEach((it, idx) => indexItem(it, idx));

  for (const inc of incoming.items) {
    let idx: number | undefined;
    if (inc.id && byId.has(inc.id)) {
      idx = byId.get(inc.id);
    }
    if (idx === undefined && inc.member_ids?.length) {
      for (const mid of inc.member_ids) {
        if (byId.has(mid)) {
          idx = byId.get(mid);
          break;
        }
      }
    }
    const key = stableMergeKey(inc);
    if (idx === undefined && byKey.has(key)) {
      idx = byKey.get(key);
    }
    if (idx !== undefined) {
      nextItems[idx] = inc;
      indexItem(inc, idx);
    } else {
      const newIdx = nextItems.length;
      nextItems.push(inc);
      indexItem(inc, newIdx);
    }
  }

  nextItems.sort((a, b) => {
    if (a.timestamp !== b.timestamp) return (b.timestamp || 0) - (a.timestamp || 0);
    return a.pub_date < b.pub_date ? 1 : a.pub_date > b.pub_date ? -1 : 0;
  });

  return {
    ...mergedMeta,
    items: nextItems,
  };
}

export interface TickerFilterOptions {
  t0Only?: boolean;
  corroboratedOnly?: boolean;
  stocksOnly?: boolean;
}

/** 电报流列表：时间倒序（最新在顶）+ 源过滤（单选，null=全部）+ 实战快筛（红字/T0/多源/关联个股） */
export function buildTickerItems(
  items: NewsItem[],
  source: string | null = null,
  flashOnly = false,
  options?: TickerFilterOptions,
): NewsItem[] {
  const t0Only = Boolean(options?.t0Only);
  const corroboratedOnly = Boolean(options?.corroboratedOnly);
  const stocksOnly = Boolean(options?.stocksOnly);
  return items
    .filter((item) => {
      if (source && item.source !== source) return false;
      if (flashOnly && !isFlashItem(item)) return false;
      if (t0Only && item.source_tier !== "T0" && !(item.t0_filings?.length)) return false;
      if (corroboratedOnly && (item.corroborating_sources?.length ?? 0) < 2) return false;
      if (stocksOnly && !(item.stock_hits?.length)) return false;
      return true;
    })
    .sort((a, b) => (a.pub_date < b.pub_date ? 1 : a.pub_date > b.pub_date ? -1 : 0));
}
