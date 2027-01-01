import { isBreakingItem, isFlashItem } from "@/lib/newsTicker";
import type { NewsItem } from "@/types";

export type WatchStock = { symbol: string; name: string; status: string };

/** 2026-12-20 P1：盯盘防疲劳播报触发级别 */
export type VoiceTriggerLevel =
  | "holding_or_flash"
  | "holding_or_breaking"
  | "watch_only"
  | "all_focus";

export interface NewsAlertSettings {
  triggerLevel: VoiceTriggerLevel;
  rate: 1 | 1.2 | 1.4;
  /** 同主线新颖度静音冷却时长（小时），0 表示关闭；持仓预警无条件豁免 */
  noveltyMuteHours: number;
  desktopNotify: boolean;
}

export const NEWS_ALERT_SETTINGS_KEY = "gpgzt.news.alertSettings.v1";

export const DEFAULT_NEWS_ALERT_SETTINGS: NewsAlertSettings = {
  triggerLevel: "holding_or_flash",
  rate: 1.2,
  noveltyMuteHours: 2,
  desktopNotify: false,
};

export function loadNewsAlertSettings(): NewsAlertSettings {
  try {
    const raw = localStorage.getItem(NEWS_ALERT_SETTINGS_KEY);
    if (!raw) return { ...DEFAULT_NEWS_ALERT_SETTINGS };
    const parsed = JSON.parse(raw) as Partial<NewsAlertSettings>;
    const triggerLevel: VoiceTriggerLevel = (
      parsed.triggerLevel === "holding_or_flash"
      || parsed.triggerLevel === "holding_or_breaking"
      || parsed.triggerLevel === "watch_only"
      || parsed.triggerLevel === "all_focus"
    ) ? parsed.triggerLevel : DEFAULT_NEWS_ALERT_SETTINGS.triggerLevel;
    const rate: 1 | 1.2 | 1.4 = (parsed.rate === 1 || parsed.rate === 1.2 || parsed.rate === 1.4)
      ? parsed.rate
      : DEFAULT_NEWS_ALERT_SETTINGS.rate;
    const noveltyMuteHours = typeof parsed.noveltyMuteHours === "number" && parsed.noveltyMuteHours >= 0 && parsed.noveltyMuteHours <= 24
      ? parsed.noveltyMuteHours
      : DEFAULT_NEWS_ALERT_SETTINGS.noveltyMuteHours;
    return {
      triggerLevel,
      rate,
      noveltyMuteHours,
      desktopNotify: Boolean(parsed.desktopNotify),
    };
  } catch {
    return { ...DEFAULT_NEWS_ALERT_SETTINGS };
  }
}

export function saveNewsAlertSettings(settings: NewsAlertSettings): void {
  try {
    localStorage.setItem(NEWS_ALERT_SETTINGS_KEY, JSON.stringify(settings));
  } catch {
    /* 浏览器禁用存储时静默降级 */
  }
}

const bareCode = (value: string) => value.trim().toUpperCase().replace(/^(SH|SZ|BJ)/, "").split(".")[0];

export function matchNewsWatch(item: NewsItem, stocks: WatchStock[]) {
  const text = `${item.title} ${item.detail || ""}`;
  const codes = new Set(text.match(/\d+/g)?.filter((value) => value.length === 6));
  const names = new Set<string>();
  for (const hit of item.stock_hits ?? []) {
    codes.add(bareCode(hit.ts_code || ""));
    names.add(hit.name?.trim());
  }
  let match: WatchStock | undefined;
  for (const stock of stocks) {
    const name = stock.name.trim();
    const code = bareCode(stock.symbol);
    if ((code && codes.has(code)) || (name && (names.has(name) || text.includes(name)))) {
      if (stock.status === "holding") return stock;
      match ??= stock;
    }
  }
  return match;
}

export function watchLabel(stock: WatchStock) {
  return stock.status === "holding" ? "持仓预警" : "池内命中";
}

/** 提取主线新颖度冷却键：优先主实体 / 命中标的 / 规范标题前缀 */
export function topicKeyOf(item: NewsItem): string {
  const canon = item.canonical_entities?.[0]?.trim();
  if (canon) return `ent:${canon}`;
  const entity = item.matched_entities?.[0]?.trim();
  if (entity) return `ent:${entity}`;
  const stock = item.stock_hits?.[0]?.ts_code?.trim();
  if (stock) return `stk:${bareCode(stock)}`;
  const prefix = (item.title || "").replace(/[\s\p{P}\p{S}]+/gu, "").slice(0, 12).toLowerCase();
  return `ttl:${prefix || item.source}`;
}

export interface SmartAnnouncement {
  text: string;
  title: string;
  isHolding: boolean;
  item: NewsItem;
}

export interface SmartAnnounceResult {
  announcements: SmartAnnouncement[];
  suppressedCount: number;
}

function matchesTriggerLevel(
  item: NewsItem,
  stock: WatchStock | undefined,
  level: VoiceTriggerLevel,
): boolean {
  if (stock?.status === "holding") return true;
  if (level === "watch_only") return Boolean(stock);
  if (level === "holding_or_breaking") return isBreakingItem(item);
  if (level === "holding_or_flash") return Boolean(stock) || isFlashItem(item);
  return true; // all_focus
}

/**
 * 2026-12-20 P1 智能盯盘播报器：
 * - 首批建基线，绝不把存量历史快讯当新消息连珠炮播报；
 * - 支持 4 档分级触发（持仓预警永远最高优先）；
 * - 2h 新颖度静音：同主线冷却窗内重复复述自动静音，持仓预警无条件豁免；
 * - 单轮最多播报 maxPerBatch（默认 3 条），防高峰并发刷屏。
 */
export function createSmartAnnouncer(options?: { maxPerBatch?: number }) {
  const maxPerBatch = options?.maxPerBatch ?? 3;
  const seen = new Set<string>();
  const topicSpokenAt = new Map<string, number>();
  let initialized = false;

  return (
    items: NewsItem[],
    hits: Map<NewsItem, WatchStock>,
    enabledAt: number | null,
    settings: NewsAlertSettings = DEFAULT_NEWS_ALERT_SETTINGS,
    nowMs = Date.now(),
  ): SmartAnnounceResult => {
    const candidates: SmartAnnouncement[] = [];
    let suppressedCount = 0;
    const muteMs = Math.max(0, settings.noveltyMuteHours) * 60 * 60 * 1000;

    // 按时间升序处理，确保首条先播、后续同主线重复进入冷却
    const ordered = [...items].sort((a, b) => (a.timestamp || 0) - (b.timestamp || 0));

    for (const item of ordered) {
      const key = `${item.id ? `id:${item.id}` : `${item.timestamp}|${item.title.trim()}`}`;
      if (seen.has(key)) continue;
      seen.add(key);

      if (!initialized || enabledAt === null) continue;
      const itemTime = item.timestamp || nowMs;
      if (itemTime < enabledAt) continue;

      const stock = hits.get(item);
      if (!matchesTriggerLevel(item, stock, settings.triggerLevel)) continue;

      const isHolding = stock?.status === "holding";
      const tKey = topicKeyOf(item);
      if (!isHolding && muteMs > 0) {
        const prevSpoken = topicSpokenAt.get(tKey);
        if (prevSpoken !== undefined && (nowMs - prevSpoken) < muteMs) {
          suppressedCount += 1;
          continue;
        }
      }

      if (!isHolding && candidates.length >= maxPerBatch) {
        suppressedCount += 1;
        continue;
      }

      topicSpokenAt.set(tKey, nowMs);
      const prefix = stock
        ? `${watchLabel(stock)}，${stock.name || stock.symbol}。`
        : isBreakingItem(item)
          ? "特级突发。"
          : item.source_tier === "T0"
            ? "法定公告。"
            : "";
      candidates.push({
        text: `${prefix}${item.title}`,
        title: item.title,
        isHolding,
        item,
      });
    }

    initialized = true;
    return { announcements: candidates, suppressedCount };
  };
}

// 兼容既有单测与调用方：首批只建基线，仅播报复盘池命中
export function createWatchAnnouncer() {
  const seen = new Set<string>();
  let initialized = false;
  return (items: NewsItem[], hits: Map<NewsItem, WatchStock>, enabledAt: number | null) => {
    const messages: string[] = [];
    for (const item of items) {
      const key = `${item.timestamp}|${item.title.trim()}`;
      if (seen.has(key)) continue;
      seen.add(key);
      const stock = hits.get(item);
      if (initialized && enabledAt !== null && item.timestamp >= enabledAt && stock) {
        messages.push(`${watchLabel(stock)}，${stock.name || stock.symbol}。${item.title}`);
      }
    }
    initialized = true;
    return messages.reverse();
  };
}
