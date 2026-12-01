import type { KlineItem, MoneyflowItem, Quote, Review } from "@/types";
import { countHoldingTradingDays } from "@/lib/discipline";

export interface PositionHealth {
  unrealizedPct: number | null;
  unrealizedAmount: number | null;
  holdingDays: number | null;
  peakReturnPct: number | null;
  drawdownFromPeakPct: number | null;
  stopDistancePct: number | null;
  ma10DistancePct: number | null;
  mainFlow5Wan: number | null;
  riskScore: number;
  summary: string;
}

function pct(value: number) {
  return `${value > 0 ? "+" : ""}${value.toFixed(2)}%`;
}

function flowText(value: number) {
  if (Math.abs(value) >= 10000) return `${value > 0 ? "+" : ""}${(value / 10000).toFixed(2)}亿`;
  return `${value > 0 ? "+" : ""}${value.toFixed(0)}万`;
}

export function buildPositionHealth(
  quote: Quote | null,
  kline: KlineItem[],
  moneyflow: MoneyflowItem[],
  review: Review,
): PositionHealth {
  // 与 K 线同一复权基准的"现价"：quote.close 是不复权官方价，除权除息后与
  // qfq K 线的峰值/均线直接相比会失真；K 线末根收盘与 quote 同日时优先用它
  const klineClose = kline.length ? kline[kline.length - 1].close : null;
  const close = klineClose != null && quote?.trade_date && kline[kline.length - 1].date === quote.trade_date
    ? klineClose
    : quote?.close ?? klineClose ?? null;
  const cost = review.holding_cost ?? null;
  const shares = review.holding_shares ?? null;
  const stop = review.stop_price ?? review.initial_stop_price ?? null;
  const validCost = cost != null && cost > 0 && close != null;

  const unrealizedPct = validCost ? ((close - cost) / cost) * 100 : null;
  const unrealizedAmount = validCost && shares != null ? (close - cost) * shares : null;
  const holdingDays = countHoldingTradingDays(kline, review.entry_date, quote?.trade_date);

  const positionKline = review.entry_date
    ? kline.filter((item) => item.date >= review.entry_date!)
    : [];
  const highs = positionKline.map((item) => item.high).filter((value): value is number => value != null);
  const peakHigh = highs.length ? Math.max(...highs) : null;
  const peakReturnPct = validCost && peakHigh != null ? ((peakHigh - cost) / cost) * 100 : null;
  const drawdownFromPeakPct = close != null && peakHigh != null && peakHigh > 0
    ? ((close - peakHigh) / peakHigh) * 100
    : null;
  // 距防守价百分比以现价为分母：用户直觉是「现价距防守价还有多少空间」，
  // 以防守价为分母会显著放大数值（防守价 5 元现价 10 元显示 +100%）
  const stopDistancePct = close != null && stop != null && stop > 0 && close > 0
    ? ((close - stop) / close) * 100
    : null;

  const closes = kline.map((item) => item.close).filter((value): value is number => value != null);
  const ma10Values = closes.slice(-10);
  const ma10 = ma10Values.length ? ma10Values.reduce((sum, value) => sum + value, 0) / ma10Values.length : null;
  const ma10DistancePct = close != null && ma10 != null && ma10 > 0 ? ((close - ma10) / ma10) * 100 : null;

  const recentFlows = moneyflow.slice(-5).map((item) => item.net_mf_amount).filter((value): value is number => value != null);
  const mainFlow5Wan = recentFlows.length ? recentFlows.reduce((sum, value) => sum + value, 0) : null;

  let riskScore = 0;
  if (review.logic_status === "invalid") riskScore += 55;
  else if (review.logic_status === "weakened") riskScore += 25;
  if (stopDistancePct != null) {
    if (stopDistancePct <= 0) riskScore += 45;
    else if (stopDistancePct <= 3) riskScore += 20;
  }
  if (drawdownFromPeakPct != null) {
    if (drawdownFromPeakPct <= -10) riskScore += 20;
    else if (drawdownFromPeakPct <= -5) riskScore += 10;
  }
  if (unrealizedPct != null && unrealizedPct <= -10) riskScore += 15;
  if ((review.current_position ?? 0) >= 50) riskScore += 15;
  else if ((review.current_position ?? 0) >= 30) riskScore += 8;
  if (ma10DistancePct != null && ma10DistancePct < 0) riskScore += 8;
  if (mainFlow5Wan != null && mainFlow5Wan < 0) riskScore += 5;
  riskScore = Math.min(100, riskScore);

  const clauses: string[] = [];
  const logicLabel = review.logic_status === "invalid" ? "失效" : review.logic_status === "weakened" ? "弱化" : "有效";
  clauses.push(`持仓逻辑${logicLabel}`);
  if (unrealizedPct != null) clauses.push(`当前${unrealizedPct >= 0 ? "浮盈" : "浮亏"}${Math.abs(unrealizedPct).toFixed(2)}%`);
  if (peakReturnPct != null && drawdownFromPeakPct != null) {
    clauses.push(`持仓后最高收益${pct(peakReturnPct)}，高点回撤${pct(drawdownFromPeakPct)}`);
  }
  if (stopDistancePct != null) {
    clauses.push(stopDistancePct <= 0 ? `已跌破止损${pct(stopDistancePct)}` : `距离止损${pct(stopDistancePct)}`);
  }
  if (ma10DistancePct != null) clauses.push(`收盘位于10日均线${ma10DistancePct >= 0 ? "上方" : "下方"}${Math.abs(ma10DistancePct).toFixed(2)}%`);
  if (mainFlow5Wan != null) clauses.push(`近5日主力净额${flowText(mainFlow5Wan)}`);

  return {
    unrealizedPct,
    unrealizedAmount,
    holdingDays,
    peakReturnPct,
    drawdownFromPeakPct,
    stopDistancePct,
    ma10DistancePct,
    mainFlow5Wan,
    riskScore,
    summary: clauses.join("；") + "。",
  };
}
