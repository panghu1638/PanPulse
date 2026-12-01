/** 股票身份键归一：ts_code（带 .SZ/.SH/.BJ 后缀）或六位 symbol → 六位代码。
 *
 * 盘中节奏审查（2026-09-10 方案4）：涨停池的 symbol 是六位、桶快照
 * new_up_symbols 是带后缀 ts_code，两口径直接互查会恒不命中
 * （MoodTimeline 桶钻取只显示裸代码的根因）。全站 Map/Set 的股票键
 * 统一走本函数，消除口径切换类隐患。
 */
export function stockCode6(value: string | null | undefined): string {
  return String(value || "").slice(0, 6);
}
