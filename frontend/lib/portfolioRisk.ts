import type { MarketOverview, Quote, Review, ReviewPoolItem, RiskSettings } from "@/types";

// 情绪期仓位上限表：总仓位闸门与单票仓位纪律共用同一张表（单一事实来源，
// 改阈值只动这里；lib/discipline.ts 从本模块引用）
export const EXPOSURE_LIMITS: Record<string, number> = {
  "退潮期": 20,
  "混沌期": 40,
  "修复期": 60,
  "主升期": 80,
};

export function exposureLimitFor(emotion?: string | null): number {
  return EXPOSURE_LIMITS[emotion || ""] ?? 40;
}

export interface PortfolioHoldingRef {
  symbol: string;
  name?: string;
  sector: string;
}

export interface PortfolioRiskSummary {
  holdingCount: number;
  holdings: PortfolioHoldingRef[];
  investedCapitalYuan: number;
  exposurePct: number | null;
  exposureLimitPct: number;
  breachedStopCount: number;
  missingStopCount: number;
  unconfirmedStopOrderCount: number;
  blockNewPositions: boolean;
  blockers: string[];
  warnings: string[];
}

function latestReviews(items: Review[], current: Review, asOfDate?: string): Review[] {
  // 复盘历史日期时只统计该日之前（含当日）的记录：混入"未来"的持仓会把
  // 仓位/投入/破位计数整体算到过去的市场数据上
  const cutoff = asOfDate || "";
  const eligible = cutoff ? items.filter((item) => (item.review_date || "") <= cutoff) : items;
  const bySymbol = new Map<string, Review>();
  [...eligible]
    .sort((a, b) => `${a.review_date}|${a.id || 0}`.localeCompare(`${b.review_date}|${b.id || 0}`))
    .forEach((item) => bySymbol.set(item.symbol, item));
  if (current.symbol && (!cutoff || (current.review_date || "") <= cutoff)) bySymbol.set(current.symbol, current);
  return [...bySymbol.values()];
}

export function investedCapitalYuan(holdings: Review[]): number {
  return holdings.reduce((sum, item) => {
    const unitAmount = item.position_unit_amount && item.position_unit_amount > 0
      ? item.position_unit_amount
      : 100000;
    return sum + unitAmount * Math.max(item.current_position || 0, 0) / 100;
  }, 0);
}

export function calculatePortfolioRisk({
  reviews,
  current,
  pool,
  market,
  quote,
  date,
}: {
  reviews: Review[];
  current: Review;
  pool: ReviewPoolItem[];
  settings: RiskSettings;
  market: MarketOverview | null;
  date: string;
  quote: Quote | null;
}): PortfolioRiskSummary {
  const holdings = latestReviews(reviews, current, date).filter((item) => item.position_status === "holding");
  const poolBySymbol = new Map(pool.map((item) => [item.symbol, item]));
  let breachedStopCount = 0;

  holdings.forEach((item) => {
    const poolItem = poolBySymbol.get(item.symbol);
    // 现价兜底链：当前票用行情 → 池行的当日收盘（后端为持仓行注入）→ 智能复盘价。
    // 此前只认 auto_current_price，没跑过智能复盘的持仓破了位也不计数、闸门漏关
    const currentPrice = item.symbol === current.symbol && quote?.close != null
      ? quote.close
      : poolItem?.latest_close != null && poolItem.latest_close > 0
        ? poolItem.latest_close
        : poolItem?.auto_current_price != null && poolItem.auto_current_price > 0
          ? poolItem.auto_current_price
          : null;
    const stop = (item.stop_price || 0) > 0 ? item.stop_price! : item.initial_stop_price || 0;
    if (stop > 0 && currentPrice != null && currentPrice <= stop) {
      breachedStopCount += 1;
    }
  });

  const holdingPool = pool.filter((item) => item.latest_position_status === "holding");
  const missingStopCount = holdingPool.filter((item) => item.active_stop_price <= 0).length;
  const unconfirmedStopOrderCount = holdingPool.filter(
    (item) => item.active_stop_price > 0 && !item.stop_order_confirmed,
  ).length;

  const investedCapital = investedCapitalYuan(holdings);

  const exposurePct = holdings.length > 0
    ? holdings.reduce((sum, item) => sum + Math.max(item.current_position || 0, 0), 0)
    : null;
  const exposureLimitPct = exposureLimitFor(market?.suggested_emotion);

  const blockers: string[] = [];
  const warnings: string[] = [];

  if (missingStopCount > 0) blockers.push(`${missingStopCount}只持仓缺少有效防守价`);
  if (unconfirmedStopOrderCount > 0) blockers.push(`${unconfirmedStopOrderCount}只持仓未确认止损条件单`);
  if (breachedStopCount > 0) blockers.push(`${breachedStopCount}只持仓已跌破防守价，必须优先退出`);
  if (exposurePct != null && exposurePct > exposureLimitPct + 0.01) {
    blockers.push(`总仓位${exposurePct.toFixed(1)}%，超过${market?.suggested_emotion || "当前环境"}${exposureLimitPct}%上限`);
  }

  return {
    holdingCount: holdings.length,
    holdings: holdings.map((item) => ({
      symbol: item.symbol,
      name: item.name,
      sector: item.sector_name || "",
    })),
    investedCapitalYuan: investedCapital,
    exposurePct,
    exposureLimitPct,
    breachedStopCount,
    missingStopCount,
    unconfirmedStopOrderCount,
    blockNewPositions: blockers.length > 0,
    blockers,
    warnings,
  };
}