import type { NewsItem } from "@/types";

/**
 * 财经快讯滚动叙事（Scrollytelling）分章纯函数。
 *
 * 设计约定：
 * - 章节轴=关键字线索（用户拍板「章节换成关键字汇总」）：滚动叙事从今天最强
 *   线索讲起，线索按归属条数降序排；时间不丢——线索内按时间升序推进，
 *   每张场景卡仍带 HH:MM，线索头给时间跨度；
 * - 归属规则（一条快讯命中多个词时只归一章，单区块单口径）：
 *   实体∩信号重叠 > 纯实体 > 纯信号，同层取全局频次更高者（小线索让大线索）；
 * - ≥3 条才成「线」（对齐板块效应阈值 STRONG_LINE_MIN=3）：1-2 条的长尾
 *   归「其他」兜底章排在最后，不稀释导航；
 * - 后端乱序回传先按 pub_date 排好（格式统一 "YYYY-MM-DD HH:MM:SS"，
 *   字符串序=时间序，避开 timestamp 秒/毫秒单位坑）。
 */

/** 成线阈值：线索归属条数达到该值才独立成章 */
export const MIN_THEME_ITEMS = 3;

export const OTHER_THEME = "其他";

export interface NewsChapter {
  /** 稳定 key：theme|<关键字>（「其他」用 theme|__other__） */
  id: string;
  /** 线索名（关键字），兜底章为「其他」 */
  keyword: string;
  /** 章节内首末条时间；跨天时带日期，如 "08-21 09:30 – 08-25 15:00" */
  timeRange: string;
  /** 线索是否跨天（跨天时场景卡时间带日期） */
  spanDays: boolean;
  items: NewsItem[];
}

const WEEKDAYS = ["周日", "周一", "周二", "周三", "周四", "周五", "周六"];

/** 日期标签："8月25日 周二"（手工解析避免时区漂移） */
export function dayLabelOf(date: string): string {
  const [y, m, d] = date.split("-").map(Number);
  if (!y || !m || !d) return date;
  return `${m}月${d}日 ${WEEKDAYS[new Date(y, m - 1, d).getDay()] ?? ""}`.trim();
}

/** 覆盖日期标签：单日 "8月25日 周二"，多日 "8月21日 周五 — 8月25日 周二" */
export function rangeLabelOf(items: NewsItem[]): string {
  const dates = items.map((item) => item.pub_date.slice(0, 10)).filter(Boolean);
  if (dates.length === 0) return "";
  const first = dates.reduce((min, d) => (d < min ? d : min));
  const last = dates.reduce((max, d) => (d > max ? d : max));
  return first === last ? dayLabelOf(first) : `${dayLabelOf(first)} — ${dayLabelOf(last)}`;
}

function sortByPubDate(items: NewsItem[]): NewsItem[] {
  return [...items].sort((a, b) => {
    if (!a.pub_date) return 1;
    if (!b.pub_date) return -1;
    return a.pub_date < b.pub_date ? -1 : a.pub_date > b.pub_date ? 1 : 0;
  });
}

function entitiesOf(item: NewsItem): string[] {
  return item.canonical_entities && item.canonical_entities.length > 0
    ? item.canonical_entities
    : item.matched_entities;
}

/** 关键字全局频次：实体 +1，信号 +1，重叠再加 1（重叠是更强线索） */
function keywordFrequency(items: NewsItem[]): Map<string, number> {
  const freq = new Map<string, number>();
  const bump = (keyword: string, delta = 1) => freq.set(keyword, (freq.get(keyword) ?? 0) + delta);
  for (const item of items) {
    const entities = entitiesOf(item);
    const entitySet = new Set(entities);
    for (const keyword of entities) bump(keyword);
    for (const keyword of item.matched_signals) {
      bump(keyword, entitySet.has(keyword) ? 2 : 1);
    }
  }
  return freq;
}

/** 主归属：重叠层 > 实体层 > 信号层，同层取全局频次更高者 */
function primaryKeywordOf(item: NewsItem, freq: Map<string, number>): string | null {
  const entities = entitiesOf(item);
  const overlap = entities.filter((keyword) => item.matched_signals.includes(keyword));
  const tier = overlap.length > 0
    ? overlap
    : entities.length > 0
      ? entities
      : item.matched_signals;
  if (tier.length === 0) return null;
  return tier.reduce((best, keyword) => ((freq.get(keyword) ?? 0) > (freq.get(best) ?? 0) ? keyword : best));
}

function chapterTimeRange(items: NewsItem[]): { timeRange: string; spanDays: boolean } {
  const first = items[0];
  const last = items[items.length - 1];
  const firstDate = first.pub_date.slice(0, 10);
  const lastDate = last.pub_date.slice(0, 10);
  const firstTime = first.pub_date.slice(11, 16);
  const lastTime = last.pub_date.slice(11, 16);
  if (firstDate === lastDate) {
    return { timeRange: firstTime === lastTime ? firstTime : `${firstTime} – ${lastTime}`, spanDays: false };
  }
  return {
    timeRange: `${firstDate.slice(5)} ${firstTime} – ${lastDate.slice(5)} ${lastTime}`,
    spanDays: true,
  };
}

/** 排好序的快讯切成「关键字线索」章节：≥3 条成线按条数降序，长尾归「其他」压轴 */
export function buildNewsChapters(items: NewsItem[]): NewsChapter[] {
  const sorted = sortByPubDate(items);
  const freq = keywordFrequency(sorted);
  const assignment = new Map<string, NewsItem[]>();
  for (const item of sorted) {
    const keyword = primaryKeywordOf(item, freq) ?? OTHER_THEME;
    const bucket = assignment.get(keyword);
    if (bucket) bucket.push(item);
    else assignment.set(keyword, [item]);
  }
  const themes = [...assignment.entries()]
    .filter(([keyword, bucket]) => keyword !== OTHER_THEME && bucket.length >= MIN_THEME_ITEMS)
    .sort((a, b) => b[1].length - a[1].length || a[0].localeCompare(b[0], "zh"));
  const chapters: NewsChapter[] = themes.map(([keyword, bucket]) => ({
    id: `theme|${keyword}`,
    keyword,
    ...chapterTimeRange(bucket),
    items: bucket,
  }));
  // 长尾兜底：主归属为空、或所属线索不足成线门槛的，全部归「其他」压轴
  const themeSet = new Set(themes.map(([keyword]) => keyword));
  const otherItems = sorted.filter((item) => {
    const keyword = primaryKeywordOf(item, freq);
    return keyword === null || !themeSet.has(keyword);
  });
  if (otherItems.length > 0) {
    chapters.push({
      id: "theme|__other__",
      keyword: OTHER_THEME,
      ...chapterTimeRange(otherItems),
      items: otherItems,
    });
  }
  return chapters;
}

export interface NewsDigest {
  total: number;
  sourceCount: number;
}

/** 开场速览的信源数（线索 chips 直接取章节列表，单区块单口径不分叉） */
export function newsDigest(items: NewsItem[]): NewsDigest {
  const sources = new Set<string>();
  for (const item of items) {
    if (item.source) sources.add(item.source);
  }
  return { total: items.length, sourceCount: sources.size };
}
