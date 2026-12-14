import type { DisciplineAssessment } from "@/lib/discipline";
import { signed } from "@/lib/format";
import type { PositionHealth } from "@/lib/positionHealth";
import type { Quote, Review, ReviewPoolItem, StockStrength } from "@/types";

export interface StockDeltaChip {
  key: string;
  label: string;
  tone: "up" | "down" | "warn" | "neutral";
  title?: string;
}

export interface StockExecutionGuard {
  limitPct: number;
  limitState: "limit_up" | "limit_down" | "normal";
  limitWarning: string | null;
  referencePrice: number | null;
  maxBuyPct: number | null;
  maxBuyShares: number | null;
  hasAutoDraft: boolean;
  autoAction: string;
  autoActionLabel: string;
  autoSummary: string;
  autoStopPrice: number | null;
  autoTarget1r: number | null;
  autoTarget2r: number | null;
  autoResistancePrice: number | null;
  autoMaxShares: number | null;
  autoSector: string;
  autoSectorLabel: string;
  autoSectorGroup: string;
  autoStopTriggered: boolean;
}

export function resolveLimitPct(symbol: string, name = ""): number {
  if (/^[48]|^92/.test(symbol)) return 29.85;
  if (symbol.startsWith("688") || symbol.startsWith("689") || symbol.startsWith("30")) return 19.85;
  if (/ST/i.test(name || "")) return 4.85;
  return 9.85;
}

/**
 * 单票「较上日 / 关键状态变化」摘要（移植盘面总览 DayDelta 思路到个股维）：
 * 最多返回 4 条高信息密度微胶囊，避免人工比对前日记录。
 */
export function buildStockDayDelta({
  review,
  previousReview,
  quote,
  stockStrength,
  positionHealth,
  disciplineAssessment,
}: {
  review: Review;
  previousReview?: Review | null;
  quote: Quote | null;
  stockStrength: StockStrength | null;
  positionHealth: PositionHealth | null;
  disciplineAssessment: DisciplineAssessment;
}): StockDeltaChip[] {
  const chips: StockDeltaChip[] = [];
  const isHolding = review.position_status === "holding";

  // 1. 持仓防守价距离 & 较上日防守价变动
  const currentStop = (review.stop_price || 0) > 0
    ? review.stop_price!
    : (review.initial_stop_price || 0) > 0 ? review.initial_stop_price! : null;
  const prevStop = previousReview
    ? ((previousReview.stop_price || 0) > 0
        ? previousReview.stop_price!
        : (previousReview.initial_stop_price || 0) > 0 ? previousReview.initial_stop_price! : null)
    : null;

  if (isHolding && positionHealth?.stopDistancePct != null) {
    const dist = positionHealth.stopDistancePct;
    const stopDelta = currentStop != null && prevStop != null && Math.abs(currentStop - prevStop) > 0.001
      ? (currentStop > prevStop ? ` · 防守上移 ${prevStop.toFixed(2)}→${currentStop.toFixed(2)}` : ` · 防守下移 ${prevStop.toFixed(2)}→${currentStop.toFixed(2)}`)
      : "";
    chips.push({
      key: "stop-dist",
      label: dist <= 0 ? `已破防守 ${signed(dist)}${stopDelta}` : `距防守 ${signed(dist)}${stopDelta}`,
      tone: dist <= 0 ? "down" : dist <= 2.5 ? "warn" : "up",
      title: currentStop != null ? `当前防守价 ${currentStop.toFixed(2)}` : undefined,
    });
  } else if (isHolding && !currentStop) {
    chips.push({
      key: "stop-missing",
      label: "持仓缺防守价",
      tone: "down",
    });
  }

  // 2. 持有交易日与盈亏节奏（临近时间止损预警）
  if (isHolding && disciplineAssessment.holdingTradingDays != null) {
    const days = disciplineAssessment.holdingTradingDays;
    const maxDays = Math.max(review.max_holding_days || 2, 1);
    const unrealized = positionHealth?.unrealizedPct ?? null;
    const underCost = unrealized != null && unrealized <= 0;
    chips.push({
      key: "holding-days",
      label: `持有第${days}/${maxDays}日${unrealized != null ? ` · ${signed(unrealized)}` : ""}`,
      tone: days >= maxDays && underCost ? "down" : underCost ? "warn" : "up",
      title: `时间止损上限 ${maxDays} 个交易日`,
    });
  }

  // 3. 所属主题家族身位变化
  if (stockStrength?.family) {
    const fam = stockStrength.family;
    const famTone: StockDeltaChip["tone"] = fam.state === "mainline"
      ? "up"
      : fam.state === "retreat" || fam.state === "distribution"
        ? "down"
        : fam.direction === "bullish"
          ? "warn"
          : "neutral";
    chips.push({
      key: "family-state",
      label: `家族 ${fam.family}·${fam.state_label}`,
      tone: famTone,
      title: fam.five_day_net_yi != null ? `共振5日净额 ${fam.five_day_net_yi > 0 ? "+" : ""}${fam.five_day_net_yi.toFixed(1)}亿` : undefined,
    });
  }

  // 4. 主力资金近几日节奏
  const mf = stockStrength?.moneyflow;
  if (mf && mf.state !== "insufficient" && mf.today_net_yi != null) {
    const todayIn = mf.today_net_yi >= 0;
    const prevNet = mf.daily && mf.daily.length >= 2 ? (mf.daily[mf.daily.length - 2]?.net_yi ?? null) : null;
    let trendLabel = todayIn ? `主力净入 +${mf.today_net_yi.toFixed(2)}亿` : `主力净出 ${mf.today_net_yi.toFixed(2)}亿`;
    if (prevNet != null) {
      if (prevNet > 0 && mf.today_net_yi < 0) trendLabel = `主力转流出 ${mf.today_net_yi.toFixed(2)}亿`;
      else if (prevNet < 0 && mf.today_net_yi > 0) trendLabel = `主力转流入 +${mf.today_net_yi.toFixed(2)}亿`;
    }
    chips.push({
      key: "mf-delta",
      label: trendLabel,
      tone: todayIn ? "up" : "down",
      title: mf.inflow_days_5d != null ? `近5日流入 ${mf.inflow_days_5d}/5日` : undefined,
    });
  } else if (quote?.pct_chg != null && chips.length === 0) {
    chips.push({
      key: "quote-chg",
      label: `当日 ${signed(quote.pct_chg)}`,
      tone: quote.pct_chg > 0 ? "up" : quote.pct_chg < 0 ? "down" : "neutral",
    });
  }

  return chips.slice(0, 4);
}

/**
 * 个股交易可执行性显微镜（移植选股法庭 07d1ff3 思路）：
 * 聚焦涨跌停流动性风险、按风险预算反算可买最大股数、智能草稿硬参数直露。
 */
export function buildStockExecutionGuard({
  symbol,
  name,
  review,
  quote,
  poolItem,
  disciplineAssessment,
}: {
  symbol: string;
  name: string;
  review: Review;
  quote: Quote | null;
  poolItem?: ReviewPoolItem | null;
  disciplineAssessment: DisciplineAssessment;
}): StockExecutionGuard {
  const limitPct = resolveLimitPct(symbol, name);
  const pct = quote?.pct_chg ?? null;
  const limitState: StockExecutionGuard["limitState"] = pct == null
    ? "normal"
    : pct >= limitPct
      ? "limit_up"
      : pct <= -limitPct
        ? "limit_down"
        : "normal";

  let limitWarning: string | null = null;
  if (limitState === "limit_up") {
    const isOneWord = quote?.open != null && quote?.low != null && quote?.high != null && quote.open === quote.low && quote.low === quote.high;
    limitWarning = isOneWord
      ? "一字涨停封死：次日谨防继续一字买不到或高开兑现"
      : "当日涨停封板：次日核对竞价溢价与承接，严禁盲目扫板";
  } else if (limitState === "limit_down") {
    limitWarning = "当日跌停：谨防次日流动性枯竭与低开核按钮，严禁抄底补仓";
  }

  const referencePrice = (review.trigger_price && review.trigger_price > 0)
    ? review.trigger_price
    : (quote?.close && quote.close > 0 ? quote.close : null);
  const unitAmount = review.position_unit_amount && review.position_unit_amount > 0
    ? review.position_unit_amount
    : 100000;
  const maxBuyPct = disciplineAssessment.recommendedPositionPct != null
    ? Math.max(0, Number(disciplineAssessment.recommendedPositionPct.toFixed(1)))
    : null;
  const maxBuyShares = maxBuyPct != null && maxBuyPct > 0 && referencePrice != null && referencePrice > 0
    ? Math.floor(((unitAmount * maxBuyPct) / 100 / referencePrice) / 100) * 100
    : maxBuyPct === 0
      ? 0
      : null;

  const hasAutoDraft = Boolean(poolItem && poolItem.auto_review_status === "ready");
  return {
    limitPct,
    limitState,
    limitWarning,
    referencePrice,
    maxBuyPct,
    maxBuyShares,
    hasAutoDraft,
    autoAction: poolItem?.auto_action || "",
    autoActionLabel: poolItem?.auto_action_label || "",
    autoSummary: poolItem?.auto_summary || "",
    autoStopPrice: poolItem?.auto_stop_price ?? null,
    autoTarget1r: poolItem?.auto_target_1r ?? null,
    autoTarget2r: poolItem?.auto_target_2r ?? null,
    autoResistancePrice: poolItem?.auto_resistance_price ?? null,
    autoMaxShares: poolItem?.auto_max_shares ?? null,
    autoSector: poolItem?.auto_sector || "",
    autoSectorLabel: poolItem?.auto_sector_label || "",
    autoSectorGroup: poolItem?.auto_sector_group || "",
    autoStopTriggered: Boolean(poolItem?.auto_stop_triggered),
  };
}
