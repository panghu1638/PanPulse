import type { EtfShareHuijinPoint, EtfShareReviewResponse, EtfShareThemeRow } from "@/types";

/** ETF 份额复盘（2026-11-05 P1）纯函数：缺档一律显示「缺档」，绝不渲染成 0。 */
export function fmtFlow(value: number | null | undefined, unit = "亿"): string {
  if (value == null || Number.isNaN(value)) return "缺档";
  return `${value >= 0 ? "+" : "-"}${Math.abs(value).toFixed(1)}${unit}`;
}

export function fmtDate(compact: string | null | undefined): string {
  if (!compact || compact.length !== 8) return "--";
  return `${compact.slice(0, 4)}-${compact.slice(4, 6)}-${compact.slice(6)}`;
}

export interface ReviewBanner {
  tone: "warn" | "neutral";
  text: string;
}

export function reviewBanner(data: EtfShareReviewResponse): ReviewBanner | null {
  if (data.status === "unavailable") {
    return { tone: "warn", text: `ETF份额暂不可用：${data.detail || "无归档"}` };
  }
  if (data.stale) {
    return { tone: "warn", text: `当日缺档，显示最新完整日 ${fmtDate(data.trade_date)}` };
  }
  const gaps = data.gaps?.length ?? 0;
  if (data.status === "partial" || gaps > 0) {
    return { tone: "warn", text: `回填区间有 ${gaps} 个缺档日，跨缺档的窗口不计数` };
  }
  return null;
}

export function themeRowLabel(row: EtfShareThemeRow): { title: string; sector: string; mapped: boolean } {
  return {
    title: row.index_name || "未映射指数",
    sector: row.sector || "未归板块",
    mapped: row.index_code != null,
  };
}

/** 紧凑日期（YYYYMMDD）转 MM-DD；长度不符返回 null（绝不把残缺日期渲染成形似日期的串）。 */
export function fmtMonthDay(compact: string | null | undefined): string | null {
  if (!compact || compact.length !== 8) return null;
  return `${compact.slice(4, 6)}-${compact.slice(6, 8)}`;
}

export function huijinChart(series: EtfShareHuijinPoint[], lastN: number) {
  const points = series.slice(-lastN);
  return {
    dates: points.map((p) => `${p.trade_date.slice(4, 6)}-${p.trade_date.slice(6)}`),
    flows: points.map((p) => p.flow_share_yi),
    levels: points.map((p) => p.index_level),
  };
}

const hasPointValue = (point: EtfShareHuijinPoint) => point.flow_share_yi != null || point.index_level != null;

/**
 * 加仓指数 / 当日份额 / 当日金额 三个读数共用同一个「有效锚点」（2026-12-10 进化审 P0）。
 *
 * 此前 level 倒序取最后一个非空指数、份额/金额却固定读 series 末点：stale 回落时末点是
 * 请求日的空占位（全 null），于是横幅写「显示最新完整日 12-08」、指数显示 75.4、份额却
 * 显示「缺档」——三处各说各话。现在：
 * - 传入 tradeDate（如 data.trade_date "20261208"）时优先精确命中该日点；
 * - 命中点为空、或未传日期时，倒序取首个「份额或指数有值」的有效点；
 * - 指数若在锚点仍缺，保留倒序兜底（最后非空指数），其日期单独以 levelAsOfDate 披露；
 * - 整条序列全空才回退「缺档」空态，并返回 asOfDate 供芯片标注日期。
 */
export function huijinSummary(
  huijin: NonNullable<EtfShareReviewResponse["huijin"]>,
  tradeDate?: string | null,
) {
  const series = huijin.series;
  const wanted = tradeDate ? tradeDate.replace(/-/g, "") : "";
  const exact = wanted ? series.find((p) => p.trade_date === wanted) : undefined;
  const reversed = [...series].reverse();
  const anchor = exact && hasPointValue(exact)
    ? exact
    : reversed.find(hasPointValue) ?? null;
  const lastLevel = anchor?.index_level != null ? anchor : reversed.find((p) => p.index_level != null);
  return {
    level: lastLevel?.index_level != null ? lastLevel.index_level.toFixed(1) : "缺档",
    levelAsOfDate: fmtMonthDay(lastLevel?.trade_date),
    lastFlow: fmtFlow(anchor?.flow_share_yi, "亿份"),
    lastAmt: fmtFlow(anchor?.flow_amt_yi),
    asOfDate: fmtMonthDay(anchor?.trade_date),
  };
}
