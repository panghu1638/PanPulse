"use client";

import { useMemo } from "react";
import { LayoutGrid } from "lucide-react";
import type { EntryGateResponse } from "@/lib/api";
import type { PortfolioRiskSummary } from "@/lib/portfolioRisk";
import type {
  MarketOverview,
  MarketVerdictResponse,
  ReviewPoolItem,
  MacroEventSummary,
  DailyMemo,
  HoldingSectorAlert,
  RiskSettings,
  Stock,
  Quote,
  KlineItem,
  StockStrength,
  SectorRankResponse,
  StockIndicators,
  StockIntraday,
  Review,
} from "@/types";
import type { PositionHealth } from "@/lib/positionHealth";
import type { DisciplineAssessment } from "@/lib/discipline";

import ReviewDisciplineHud from "@/components/review/ReviewDisciplineHud";
import ReviewPool from "@/components/ReviewPool";
import StockWorkspace from "@/components/StockWorkspace";
import { sortActionItems } from "@/components/DailyDecisionBriefing";

interface DualWorkbenchProps {
  date: string;
  market: MarketOverview | null;
  marketVerdict: MarketVerdictResponse | null;
  entryGate: EntryGateResponse | null;
  entryGateLoading: boolean;
  entryGateError: string;
  holdingSectorAlerts: HoldingSectorAlert[];
  macroEvents: MacroEventSummary | null;
  riskSettings?: RiskSettings | null;
  dailyMemo: DailyMemo;
  onDailyMemoChange: (memo: DailyMemo) => void;
  onDailyMemoSave: () => Promise<void>;
  dailyMemoSaving: boolean;
  dailyMemoMsg: string;
  portfolioRisk: PortfolioRiskSummary;
  pool: ReviewPoolItem[];
  poolAdding: boolean;
  latestTradeDate: string;
  history: Review[];
  onAddPoolCodes: (codes: string[]) => Promise<void>;
  onAutoReviewAll: () => Promise<void>;
  onApplyAutoDraft: (item: ReviewPoolItem) => Promise<void>;
  onPickPool: (item: ReviewPoolItem) => void;
  onPoolPriorityChange: (item: ReviewPoolItem, priority: ReviewPoolItem["priority"]) => void;
  onStopOrderConfirm: (item: ReviewPoolItem, confirmed: boolean) => void;
  onRemovePoolItem: (item: ReviewPoolItem) => void;
  // 个股复盘数据
  symbol: string;
  name: string;
  quote: Quote | null;
  loading: boolean;
  stockStrength: StockStrength | null;
  stockStrengthLoading: boolean;
  sectorRank: SectorRankResponse | null;
  positionHealth: PositionHealth | null;
  disciplineAssessment: DisciplineAssessment;
  kline: KlineItem[];
  stockIndicators: StockIndicators | null;
  stockIntraday: StockIntraday | null;
  stockIntradayLoading: boolean;
  onRequestIntraday: () => void;
  review: Review;
  setReview: React.Dispatch<React.SetStateAction<Review>>;
  onSave: (versionReason?: string, draft?: Review) => void;
  saving: boolean;
  versionRevision: number;
  msg: string;
  onSelectStock: (stock: Stock) => void;
}

/**
 * 个股复盘三段流水线终端（2026-12-09 拍板 Wave 1）：
 * - 顶部：单行紧凑 ReviewDisciplineHud（复用服务端 entryGate 真源 + Fail-Closed 红线 + 备忘/自检轻抽屉），
 *   彻底撤除重复挂载的旧版大盘总览、重复候选池与冲突自造闸门；
 * - 主体：左常驻待审队列（ReviewPool sidebar）+ 右流式 StockWorkspace（中图表证据 + 右纪律外骨骼与分层极速表单，整页自然滚动无内滚壳）。
 */
export default function DualReviewWorkbench(props: DualWorkbenchProps) {
  const {
    date,
    market,
    marketVerdict,
    entryGate,
    entryGateLoading,
    entryGateError,
    holdingSectorAlerts,
    riskSettings,
    dailyMemo,
    onDailyMemoChange,
    onDailyMemoSave,
    dailyMemoSaving,
    dailyMemoMsg,
    portfolioRisk,
    pool,
    poolAdding,
    latestTradeDate,
    history,
    onAddPoolCodes,
    onAutoReviewAll,
    onApplyAutoDraft,
    onPickPool,
    onPoolPriorityChange,
    onStopOrderConfirm,
    onRemovePoolItem,
    symbol,
    name,
    quote,
    loading,
    stockStrength,
    stockStrengthLoading,
    sectorRank,
    positionHealth,
    disciplineAssessment,
    kline,
    stockIndicators,
    stockIntraday,
    stockIntradayLoading,
    onRequestIntraday,
    review,
    setReview,
    onSave,
    saving,
    versionRevision,
    msg,
    onSelectStock,
  } = props;

  const frozen = Boolean(latestTradeDate) && date !== latestTradeDate;
  const mainlineSectors = useMemo(
    () => (market?.confirmed_mainlines || []).flatMap((m) => [
      ...(m.members?.length ? m.members : []),
      m.name,
    ]),
    [market?.confirmed_mainlines],
  );
  const activePoolItem = useMemo(
    () => (symbol ? pool.find((item) => item.symbol === symbol) || null : null),
    [pool, symbol],
  );
  const previousReview = useMemo(() => {
    if (!symbol || !date) return null;
    return history
      .filter((item) => item.symbol === symbol && item.review_date < date)
      .sort((a, b) => `${b.review_date}|${b.id || 0}`.localeCompare(`${a.review_date}|${a.id || 0}`))[0] || null;
  }, [history, symbol, date]);
  const currentHoldingSectorAlert = useMemo(
    () => (symbol ? holdingSectorAlerts.find((alert) => alert.symbol === symbol) || null : null),
    [holdingSectorAlerts, symbol],
  );
  const orderedQuickPool = useMemo(() => sortActionItems(pool).slice(0, 6), [pool]);

  return (
    <div className="rv-terminal-page">
      {/* 1. 顶部单行紧凑纪律 HUD（sticky 贴主导航之下，z-40 低于 header z-50） */}
      <ReviewDisciplineHud
        date={date}
        market={market}
        marketVerdict={marketVerdict}
        entryGate={entryGate}
        entryGateLoading={entryGateLoading}
        entryGateError={entryGateError}
        portfolioRisk={portfolioRisk}
        holdingSectorAlerts={holdingSectorAlerts}
        pool={pool}
        poolAdding={poolAdding}
        frozen={frozen}
        riskSettings={riskSettings}
        dailyMemo={dailyMemo}
        onDailyMemoChange={onDailyMemoChange}
        onDailyMemoSave={onDailyMemoSave}
        dailyMemoSaving={dailyMemoSaving}
        dailyMemoMsg={dailyMemoMsg}
        onAutoReviewAll={onAutoReviewAll}
      />

      {/* 2. 三段流水线主体：左侧常驻待审队列 + 右侧个股工作台 */}
      <div className="rv-terminal-shell">
        <ReviewPool
          variant="sidebar"
          items={pool}
          date={date}
          currentSymbol={symbol}
          adding={poolAdding}
          frozen={Boolean(latestTradeDate) && date !== latestTradeDate}
          mainlineSectors={mainlineSectors}
          onAddCodes={onAddPoolCodes}
          onAutoReviewAll={onAutoReviewAll}
          onApplyAutoDraft={onApplyAutoDraft}
          onPick={onPickPool}
          onPriorityChange={onPoolPriorityChange}
          onStopOrderConfirm={onStopOrderConfirm}
          onRemove={onRemovePoolItem}
        />

        <div className="rv-terminal-main">
          {!symbol ? (
            <section
              id="stock-workspace"
              className="rv-empty-workspace"
            >
              <div className="w-12 h-12 rounded-xl bg-teal-50 dark:bg-teal-950/40 text-teal-600 dark:text-teal-400 flex items-center justify-center mb-3">
                <LayoutGrid className="w-6 h-6" />
              </div>
              <h3 className="text-base font-bold text-slate-800 dark:text-white">
                从左侧待审队列选择标的，或在顶部搜索股票开启复盘
              </h3>
              <p className="text-xs text-slate-500 max-w-md mt-1.5 leading-relaxed">
                支持 <code className="font-mono">[</code> / <code className="font-mono">]</code> 快捷切股、<code className="font-mono">⌘/Ctrl+Enter</code> 保存并自动跳下一只。
              </p>
              {orderedQuickPool.length > 0 && (
                <div className="mt-4 flex flex-wrap gap-2 justify-center">
                  {orderedQuickPool.map((item) => (
                    <button
                      key={item.id}
                      type="button"
                      onClick={() => onPickPool(item)}
                      className="px-3 py-1.5 rounded text-xs font-semibold bg-slate-100 dark:bg-slate-800 hover:bg-teal-50 hover:text-teal-700 text-slate-700 dark:text-slate-300 border border-slate-200 dark:border-slate-700 transition-colors"
                    >
                      {item.name || item.symbol} ({item.symbol})
                    </button>
                  ))}
                </div>
              )}
            </section>
          ) : (
            <StockWorkspace
              symbol={symbol}
              name={name}
              quote={quote}
              loading={loading}
              stockStrength={stockStrength}
              stockStrengthLoading={stockStrengthLoading}
              sectorRank={sectorRank}
              positionHealth={positionHealth}
              disciplineAssessment={disciplineAssessment}
              kline={kline}
              stockIndicators={stockIndicators}
              stockIntraday={stockIntraday}
              stockIntradayLoading={stockIntradayLoading}
              onRequestIntraday={onRequestIntraday}
              activePoolItem={activePoolItem}
              previousReview={previousReview}
              holdingSectorAlert={currentHoldingSectorAlert}
              onStopOrderConfirm={onStopOrderConfirm}
              review={review}
              setReview={setReview}
              onSave={onSave}
              saving={saving}
              versionRevision={versionRevision}
              msg={msg}
              pool={pool}
              onSelectStock={onSelectStock}
            />
          )}
        </div>
      </div>
    </div>
  );
}
