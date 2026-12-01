import type { BreadthSwitchResponse, BreadthSwitchStat } from "@/lib/api";

/** 预注册样本线：按交易日数计（与后端 VERDICT_MIN_DAYS 同值），不足只给数字不作判断 */
export const BREADTH_SAMPLE_FLOOR_DAYS = 30;

const signed = (x: number) => `${x > 0 ? "+" : ""}${x.toFixed(2)}%`;

export function breadthStatLine(stat?: BreadthSwitchStat | null): string {
  if (!stat || !stat.n) return "零样本";
  const base = `${stat.n}只/${stat.days}天·胜${stat.win.toFixed(0)}%`;
  if (stat.days < BREADTH_SAMPLE_FLOOR_DAYS) return `${base}·中位${signed(stat.med)}·样本不足`;
  return `${base}·均${signed(stat.avg)}·中位${signed(stat.med)}`;
}

export function breadthTodayBadge(today?: BreadthSwitchResponse["today"] | null): string {
  if (!today || !today.state) return `宽度开关：未知${today?.reason ? `（${today.reason}）` : ""}`;
  const ratio = today.avg_ratio != null ? ` · 10日均上涨占比 ${(today.avg_ratio * 100).toFixed(1)}%` : "";
  return `宽度开关：${today.state}${ratio}`;
}
