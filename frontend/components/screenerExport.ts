import type { TodayOverviewItem } from "@/lib/api";
import type { ScreenerPick } from "@/types";

function text(value: string | number | null | undefined): string {
  return String(value ?? "--").replace(/[\r\n]+/g, " ").trim() || "--";
}

function percent(value: number | null | undefined): string {
  return value == null ? "--" : `${value > 0 ? "+" : ""}${value.toFixed(2)}%`;
}

export function sanitizeExportFileName(value: string): string {
  return value.replace(/[<>:"/\\|?*\u0000-\u001f]/g, "_").trim() || "选股方案";
}

/** 最新批次（picks[0].pick_date，后端按日期降序返回）的全部六位代码，每行一个。
 * 用于「复制当日代码」：直接粘贴进行情软件自选/批量查询。 */
export function buildDayCodesText(picks: ScreenerPick[]): { date: string; codes: string; count: number } {
  if (picks.length === 0) return { date: "", codes: "", count: 0 };
  const date = picks[0].pick_date;
  const list = picks.filter((p) => p.pick_date === date).map((p) => p.symbol.slice(0, 6));
  return { date, codes: list.join("\n"), count: list.length };
}

/** 今日候选总览全部候选的六位代码，每行一个（后端已跨器按股票合并去重）。
 * 用于总览块头的「复制代码」：与「复制当日代码」同格式，粘贴进行情软件即可。 */
export function buildOverviewCodesText(items: TodayOverviewItem[]): { codes: string; count: number } {
  if (items.length === 0) return { codes: "", count: 0 };
  const list = items.map((it) => it.symbol.slice(0, 6));
  return { codes: list.join("\n"), count: list.length };
}

export function buildScreenerText(picks: ScreenerPick[]): string {
  if (picks.length === 0) return "暂无股票数据\r\n";

  return picks.map((pick, index) => [
    `第${index + 1}只`,
    `股票代码：${text(pick.symbol)}`,
    `名称：${text(pick.name || pick.symbol)}`,
    `行业：${text(pick.sector || "未分类")}`,
    `策略标签：${text(pick.risk_level || "未标注")}`,
    `入选日期：${text(pick.pick_date)}`,
    `基准价格：${pick.entry_close == null ? "--" : pick.entry_close.toFixed(2)}（录入=信号日收盘，评估后=T+1开盘买入价）`,
    `已跟踪：${pick.available_days}个交易日`,
    `次日涨幅：${percent(pick.next_day_return_pct)}`,
    `累计涨幅：${percent(pick.end_return_pct)}`,
    `最大涨幅：${percent(pick.max_return_pct)}`,
    `次日超额：${percent(pick.next_day_excess_pct)}`,
    `累计超额：${percent(pick.end_excess_pct)}`,
    `最大超额：${percent(pick.max_excess_pct)}`,
    `状态：${pick.unbuyable ? "一字未买（不计战绩）" : pick.settled ? "已结算" : "进行中"}`,
    `备注：${text(pick.note)}`,
    "----------------------------------------",
  ].join("\r\n")).join("\r\n");
}
