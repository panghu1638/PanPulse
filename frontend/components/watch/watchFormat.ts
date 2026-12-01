/** 盘中盯单/推送共用的格式化纯函数（单位换算与红绿口径单源）。 */
import type { WatchRow } from "@/types";

/** 6 位代码 → 复盘工作区的 ts_code（60/68/90 沪，4/8/92 京，其余深） */
export function toTsCode(code: string) {
  if (code.startsWith("6") || code.startsWith("90")) return `${code}.SH`;
  if (/^(4|8|92)/.test(code)) return `${code}.BJ`;
  return `${code}.SZ`;
}

export function fmtPct(value?: number | null, digits = 2) {
  if (value == null) return "--";
  return `${value > 0 ? "+" : ""}${value.toFixed(digits)}`;
}

export function fmtYi(value?: number | null, digits = 2) {
  if (value == null) return "--";
  return `${value > 0 ? "+" : ""}${(value / 1e8).toFixed(digits)}亿`;
}

export function fmtHand(value?: number | null) {
  if (value == null) return "--";
  return value >= 10000 ? `${(value / 10000).toFixed(1)}万` : `${Math.round(value)}`;
}

export function tone(value?: number | null) {
  if (value == null || value === 0) return "wt-flat";
  return value > 0 ? "wt-up" : "wt-down";
}

export function mainNetTitle(row: WatchRow) {
  const parts: string[] = [];
  if (row.main_net_pct != null) parts.push(`主力净占比 ${fmtPct(row.main_net_pct, 1)}%`);
  if (row.avg_price != null) parts.push(`分时均价 ${row.avg_price.toFixed(2)}`);
  if (row.commit_ratio != null) parts.push(`五档委比 ${fmtPct(row.commit_ratio, 0)}%`);
  if (row.amount != null) parts.push(`成交额 ${fmtYi(row.amount, 1)}`);
  if (row.seal_shrink_pct != null && row.seal_peak_yi != null) {
    parts.push(`封单峰值 ${row.seal_peak_yi}亿 · 现缩 ${row.seal_shrink_pct.toFixed(0)}%`);
  }
  if (row.main_net_source === "ths_dde") {
    parts.push("THS DDE 口径（东财断供兜底，与东财成交口径差约5%）");
  }
  return parts.join(" · ");
}

/** 主线徽标文案（2026-09-17）：同频档/强度档两态，纯函数供单测 */
export function mainlineTagText(mainline: { resonance?: boolean; limit_count?: number | null }) {
  return mainline.resonance ? "主线·同频" : `主线·${mainline.limit_count ?? "-"}板`;
}

/** 板块断线判因 → 红/绿/灰（断板=线的空头面，失同频=中性偏弱） */
export const SECTOR_GONE_TONE: Record<string, string> = {
  断板: "r-down",
  失同频: "r-flat",
};

/** 环境条炸板率分档（百分数口径）：≤20 健康 / 20~35 变质 / >35 退潮
 * （阈值与盘中情绪面板同款，那边吃 0~1 小数这里吃百分数；红=多头强） */
export function brokenRateClass(ratePct: number | null): string {
  if (ratePct == null) return "";
  if (ratePct <= 20) return "is-ok";
  if (ratePct <= 35) return "is-warn";
  return "is-rot";
}

/** 接力判词 → 色调（2026-09-17 第二批）：接力日=红（主线延续）、半切换=琥珀、切换/退潮=灰 */
export function relayToneClass(verdict: string): string {
  if (verdict === "接力日") return "is-relay";
  if (verdict === "半切换") return "is-half";
  return "is-switch";
}

/** 主状态条时段标签（2026-09-17 复审 P3）：**有时钟时时钟窗口优先于快照
 * in_session**——午休/收盘后轮询停了，最后一份快照的 in_session 是构建时刻
 * 的旧值，光靠它整午休挂着「盘中·10秒轮询」。minuteOfDay/weekday 由页面
 * 分钟 ticker 供给（挂载后落定，静态预渲染安全）；时钟未落定时退回快照
 * in_session 兜底（与 clockReady 门同款语义）。 */
export function watchStatusLabel(args: {
  inSession?: boolean | null;
  isTradingDay?: boolean | null;
  clockReady: boolean;
  minuteOfDay: number | null;
  weekday: number | null;
  pollSeconds: number;
}): { label: string; live: boolean } {
  if (args.isTradingDay === false) return { label: "非交易日 · 定格", live: false };
  if (!args.clockReady || args.minuteOfDay == null || args.weekday == null) {
    return args.inSession
      ? { label: `盘中 · 行情${args.pollSeconds}秒轮询`, live: true }
      : { label: "—", live: false };
  }
  const workday = args.weekday >= 1 && args.weekday <= 5;
  const live = { label: `盘中 · 行情${args.pollSeconds}秒轮询`, live: true };
  if (!workday || args.minuteOfDay < 9 * 60 + 30) return { label: "待开盘 · 9:30 起跑", live: false };
  if (args.minuteOfDay <= 11 * 60 + 30) return live;
  if (args.minuteOfDay < 13 * 60) return { label: "午休 · 13:00 续盘", live: false };
  if (args.minuteOfDay <= 15 * 60) return live;
  return { label: "已收盘 · 定格", live: false };
}
