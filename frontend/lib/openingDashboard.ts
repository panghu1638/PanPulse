/** 开盘决策仪表盘纯逻辑：情绪周期图 option、轮动标签文案、指数 regime 文案。
 *
 * 后端只出数（sentiment_cycle.py 纯规则），展示层文案/图表拼装收在这里，
 * 便于单测锁口径（tests/openingDashboard.test.ts）。
 * 2026-08-29 追加盘中节奏版（live）：断板阈值/实时高危/今日点叠加/聚集接力对照。
 */
import type {
  MarketLimitStock,
  OpeningSentimentDay,
  StyleIndexComparison,
} from "@/types";

export const ROTATION_TAG_LABEL: Record<string, string> = {
  sustained: "连续聚集",
  emerging: "新起",
  fading: "消散",
};

export function rotationTagLabel(tag: string): string {
  return ROTATION_TAG_LABEL[tag] || "";
}

/** 断板高危理由合并成一句竞价提示（「换手25%>20% · 开板14次」）。 */
export function highRiskReasonText(reasons: string[]): string {
  return reasons.join(" · ");
}

/** 情绪周期趋势图：池量柱 + 最高板/连板数双线（高度右轴）。
 *  日期旧→新，炸板率有档才画（东财池只回看约两周）。 */
export function buildSentimentChartOption(days: OpeningSentimentDay[]) {
  const dates = days.map((d) => d.date.slice(5).replace("-", "/"));
  return {
    grid: { left: 42, right: 38, top: 30, bottom: 22 },
    tooltip: {
      trigger: "axis" as const,
      axisPointer: { type: "shadow" as const },
    },
    legend: {
      top: 0,
      right: 0,
      itemWidth: 14,
      itemHeight: 8,
      textStyle: { fontSize: 11, color: "#525c66" },
      data: ["涨停池", "最高板", "连板数"],
    },
    xAxis: {
      type: "category" as const,
      data: dates,
      axisLabel: { fontSize: 10, color: "#525c66" },
      axisTick: { show: false },
    },
    yAxis: [
      {
        type: "value" as const,
        name: "家",
        nameTextStyle: { fontSize: 10, color: "#525c66" },
        axisLabel: { fontSize: 10, color: "#525c66" },
        splitLine: { lineStyle: { color: "#eef1f3" } },
      },
      {
        type: "value" as const,
        name: "板",
        minInterval: 1,
        nameTextStyle: { fontSize: 10, color: "#525c66" },
        axisLabel: { fontSize: 10, color: "#525c66" },
        splitLine: { show: false },
      },
    ],
    series: [
      {
        name: "涨停池",
        type: "bar" as const,
        data: days.map((d) => d.pool),
        barMaxWidth: 18,
        itemStyle: { color: "rgba(15,118,110,.18)", borderRadius: [3, 3, 0, 0] },
      },
      {
        name: "最高板",
        type: "line" as const,
        yAxisIndex: 1,
        data: days.map((d) => d.top_streak),
        symbol: "circle",
        symbolSize: 6,
        lineStyle: { width: 2, color: "#0f766e" },
        itemStyle: { color: "#0f766e" },
      },
      {
        name: "连板数",
        type: "line" as const,
        yAxisIndex: 1,
        data: days.map((d) => d.lianban),
        symbol: "none",
        lineStyle: { width: 1.5, type: "dashed", color: "#b0433a" },
        itemStyle: { color: "#b0433a" },
      },
    ],
  };
}

/** 指数 MA20 regime 徽章文案：「MA20 上 +0.9%」/「MA20 下 -2.7%」/数据缺「—」。 */
export function indexRegimeBadge(item: StyleIndexComparison): string {
  if (item.pct_vs_ma20 == null || item.above_ma20 == null) return "MA20 —";
  const sign = item.pct_vs_ma20 >= 0 ? "+" : "";
  return `MA20 ${item.above_ma20 ? "上" : "下"} ${sign}${item.pct_vs_ma20.toFixed(1)}%`;
}

/** 高度趋势一句话：连续抬升=修复上行段，连续回落=衰减段，供四卡副注。 */
export function streakTrendNote(days: OpeningSentimentDay[]): string {
  if (days.length < 3) return "";
  const recent = days.slice(-4).map((d) => d.top_streak);
  let rising = true;
  let falling = true;
  for (let i = 1; i < recent.length; i++) {
    if (recent[i] <= recent[i - 1]) rising = false;
    if (recent[i] >= recent[i - 1]) falling = false;
  }
  if (rising) return "高度连续抬升 · 修复上行段";
  if (falling) return "高度连续回落 · 衰减段";
  return "高度震荡";
}

/* ============ 盘中节奏 live 版（2026-08-29） ============
 * 阈值口径与 backend/sentiment_cycle.py 完全同源（断板信号经验规律）：
 * <60亿盘 换手>20%、60亿+盘 >15%、开板≥5 次。改阈值两端一起改。
 */

export const LIVE_TURNOVER_SMALL = 20;
export const LIVE_TURNOVER_LARGE = 15;
export const LIVE_SMALL_MV_YI = 60;
export const LIVE_OPEN_COUNT = 5;

export function turnoverThresholdLive(circMvYi: number | null | undefined): number {
  if (circMvYi != null && circMvYi >= LIVE_SMALL_MV_YI) return LIVE_TURNOVER_LARGE;
  return LIVE_TURNOVER_SMALL;
}

export interface LiveHighRiskStock {
  ts_code: string;
  name: string;
  industry: string;
  streak: number;
  turnover_rate: number | null;
  circ_mv_yi: number | null;
  open_count: number | null;
  first_limit_time: string | null;
  reasons: string[];
}

/** 东财 live 池 → 盘中断板高危名单（build_high_risk 的 live 镜像）。 */
export function buildLiveHighRisk(stocks: MarketLimitStock[]): LiveHighRiskStock[] {
  const out: LiveHighRiskStock[] = [];
  for (const s of stocks) {
    if ((s.streak || 0) < 2) continue;
    const threshold = turnoverThresholdLive(s.float_mv_yi);
    const turnover = s.turnover_pct ?? null;
    const openCount = s.open_count ?? null;
    const reasons: string[] = [];
    if (turnover != null && turnover > threshold) {
      reasons.push(`换手${turnover.toFixed(0)}%>${threshold}`);
    }
    if (openCount != null && openCount >= LIVE_OPEN_COUNT) {
      reasons.push(`开板${openCount}次`);
    }
    if (reasons.length === 0) continue;
    out.push({
      ts_code: s.ts_code || s.symbol,
      name: s.name,
      industry: s.board_display || s.industry || "",
      streak: s.streak,
      turnover_rate: turnover,
      circ_mv_yi: s.float_mv_yi ?? null,
      open_count: openCount,
      first_limit_time: s.first_limit_time ?? null,
      reasons,
    });
  }
  out.sort((a, b) =>
    b.streak - a.streak || (b.turnover_rate ?? 0) - (a.turnover_rate ?? 0));
  return out;
}

export interface LiveSentimentNumbers {
  pool: number;
  top_streak: number;
  lianban: number;
  broken: number;
  broken_rate: number | null;
}

/** live 三池 → 情绪四数（炸板率=broken/(up+broken)，东财口径）。 */
export function liveSentimentNumbers(
  upStocks: MarketLimitStock[],
  brokenStocks: MarketLimitStock[],
): LiveSentimentNumbers {
  const pool = upStocks.length;
  const top = upStocks.reduce((m, s) => Math.max(m, s.streak || 0), 0);
  const lianban = upStocks.filter((s) => (s.streak || 0) >= 2).length;
  const broken = brokenStocks.length;
  const rate = pool + broken > 0
    ? Math.round((broken / (pool + broken)) * 1000) / 10
    : null;
  return { pool, top_streak: top, lianban, broken, broken_rate: rate };
}

/** 情绪门（单一口径，2026-10-02 抽出）：涨停池≥40 或 最高板≥4。
 *  盘中情绪面板与驾驶舱常驻条（ConsoleHeaderStrip）共用——门的开闭是
 *  跟风票可信度的市场级滤网，两处判定不许各自漂移。 */
export function sentimentGateOpen(live: LiveSentimentNumbers): boolean {
  return live.pool >= 40 || live.top_streak >= 4;
}

/** 近12日序列 + 今日 live 点 → 带今日的序列（同日则替换末日，否则追加"今日"）。 */
export function mergeLiveDay(
  days: OpeningSentimentDay[],
  live: LiveSentimentNumbers,
  liveDate: string,
): OpeningSentimentDay[] {
  const liveDay: OpeningSentimentDay = {
    date: liveDate,
    pool: live.pool,
    top_streak: live.top_streak,
    lianban: live.lianban,
    broken: live.broken,
    broken_rate: live.broken_rate,
  };
  if (days.length === 0) return [liveDay];
  const last = days[days.length - 1];
  if (last.date === liveDate) return [...days.slice(0, -1), liveDay];
  return [...days, liveDay];
}

/** 盘中版图：在收盘版上加 池量40情绪门 虚线 + 末日高亮（今日 live 点）。 */
export function buildLiveCycleChartOption(days: OpeningSentimentDay[]) {
  const option = buildSentimentChartOption(days) as {
    series: Array<Record<string, unknown>>;
  };
  option.series[0] = {
    ...option.series[0],
    markLine: {
      silent: true,
      symbol: "none",
      lineStyle: { type: "dashed", color: "#0f766e", opacity: 0.45 },
      label: { formatter: "情绪门 40", fontSize: 10, color: "#0f766e" },
      data: [{ yAxis: 40 }],
    },
  };
  const n = days.length;
  option.series[1] = {
    ...option.series[1],
    data: days.map((d, i) =>
      i === n - 1
        ? {
            value: d.top_streak,
            itemStyle: { color: "#b45309", borderColor: "#b45309" },
            symbolSize: 9,
          }
        : d.top_streak,
    ),
  };
  return option;
}

export interface RotationCompareRow {
  industry: string;
  today: number;
  prev: number;
  arrow: "up" | "flat" | "down";
}

/** 今日 live 聚集 vs 上一归档日聚集 → 接力对照（≥2 家才入列，与后端口径同）。 */
export function compareRotation(
  todayCounts: Record<string, number>,
  prevCounts: Record<string, number>,
): RotationCompareRow[] {
  const industries = new Set([
    ...Object.keys(todayCounts),
    ...Object.keys(prevCounts),
  ]);
  const rows: RotationCompareRow[] = [];
  for (const industry of industries) {
    const today = todayCounts[industry] || 0;
    const prev = prevCounts[industry] || 0;
    if (today < 2 && prev < 2) continue;
    rows.push({
      industry,
      today,
      prev,
      arrow: today > prev ? "up" : today === prev ? "flat" : "down",
    });
  }
  rows.sort((a, b) => b.today - a.today || b.prev - a.prev || a.industry.localeCompare(b.industry));
  return rows.slice(0, 12);
}

/** live up 池按板块聚集计数（概念修正：壳行业票用 board_display，与 SectorLimitDigest 同规则）。 */
export function liveIndustryCounts(upStocks: MarketLimitStock[]): Record<string, number> {
  const counts: Record<string, number> = {};
  for (const s of upStocks) {
    const key = s.board_display || s.industry || "未知";
    counts[key] = (counts[key] || 0) + 1;
  }
  return counts;
}

/** rotation 序列里「严格早于查看日」的最后一列计数（对照基准日）。 */
export function rotationPrevCounts(
  rotation: { dates: string[]; rows: { industry: string; counts: (number | null)[] }[] } | null,
  viewingDate: string,
): Record<string, number> {
  if (!rotation) return {};
  let idx = -1;
  for (let i = rotation.dates.length - 1; i >= 0; i -= 1) {
    if (rotation.dates[i] < viewingDate) { idx = i; break; }
  }
  if (idx < 0) return {};
  const counts: Record<string, number> = {};
  for (const row of rotation.rows) {
    const c = row.counts[idx];
    if (c != null && c > 0) counts[row.industry] = c;
  }
  return counts;
}

/** rotation 序列里「严格早于查看日」的最后一列日期（对照基准日）。 */
export function rotationPrevDate(
  rotation: { dates: string[] } | null,
  viewingDate: string,
): string | null {
  if (!rotation) return null;
  for (let i = rotation.dates.length - 1; i >= 0; i -= 1) {
    if (rotation.dates[i] < viewingDate) return rotation.dates[i];
  }
  return null;
}
