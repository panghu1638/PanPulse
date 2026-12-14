import type { NewsItem } from "@/types";

/**
 * 电报流（Ticker）纯函数：盘中高密度扫读形态。
 *
 * 与故事章节流（newsChapters）的分工：章节流按关键字线索讲故事（复盘梳理），
 * 电报流按时间倒序铺电报（盘中盯盘）——最新在顶、秒级时间、强信号词红字。
 *
 * 红字依据（降级说明）：财联社编辑加红标记（level=B）在聚合源 newsnow 构造
 * DataItem 时即被上游丢弃（server/sources/cls/index.ts 无 level 映射），直连
 * 财联社官方接口又被 Cloudflare 拦截，故降级为「强信号词」判定：命中盘中瞬时
 * 高影响词即标红。窄集是关键——重点池每条都命中后端 117 词信号层，全集高亮
 * 等于没有高亮。
 */

/** 强信号词（盘中瞬时高影响，红字依据）：刻意保持窄，红字须是少数派 */
export const FLASH_SIGNALS = [
  "降息", "加息", "降准",
  "关税", "制裁", "禁令", "出口管制",
  "超预期", "不及预期",
  "停火",
  "涨停", "跌停", "停牌", "复牌", "要约收购",
] as const;

/** 命中强信号词=红字电报（兜底排除 ETF 溢价例行停牌，防存量旧池条目标红） */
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
  const text = `${item.title} ${item.detail}`;
  return FLASH_SIGNALS.some((signal) => text.includes(signal));
}

/** 电报行时间：精确到秒（HH:MM:SS），后端 pub_date 本就是秒级、旧形态刻意只显到分 */
export function tickerTime(pubDate: string): string {
  return pubDate.slice(11, 19);
}

/** 电报流列表：时间倒序（最新在顶）+ 源过滤（单选，null=全部） */
export function buildTickerItems(
  items: NewsItem[],
  source: string | null = null,
  flashOnly = false,
): NewsItem[] {
  return items
    .filter((item) => (!source || item.source === source) && (!flashOnly || isFlashItem(item)))
    .sort((a, b) => (a.pub_date < b.pub_date ? 1 : a.pub_date > b.pub_date ? -1 : 0));
}
