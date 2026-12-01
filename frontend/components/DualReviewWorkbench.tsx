"use client";

import {
  ShieldAlert,
  LayoutGrid,
} from "lucide-react";
import type {
  MarketOverview,
  MarketVerdictResponse,
  ReviewPoolItem,
  MacroEventSummary,
  DailyMemo,
  HoldingSectorAlert,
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

import { DataFreshnessBar, MarketCommandPanel, StrongWeakIndustries } from "@/components/MarketOverviewPanel";
import StyleIndexesStrip from "@/components/market-heat/StyleIndexesStrip";
import DailyDecisionBriefing from "@/components/DailyDecisionBriefing";
import ReviewPool from "@/components/ReviewPool";
import StockWorkspace from "@/components/StockWorkspace";

interface DualWorkbenchProps {
  date: string;
  market: MarketOverview | null;
  marketVerdict: MarketVerdictResponse | null;
  holdingSectorAlerts: HoldingSectorAlert[];
  macroEvents: MacroEventSummary | null;
  dailyMemo: DailyMemo;
  onDailyMemoChange: (memo: DailyMemo) => void;
  onDailyMemoSave: () => Promise<void>;
  dailyMemoSaving: boolean;
  dailyMemoMsg: string;
  portfolioRisk: {
    holdingCount: number;
    missingStopCount: number;
    unconfirmedStopOrderCount: number;
  };
  pool: ReviewPoolItem[];
  poolAdding: boolean;
  latestTradeDate: string;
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
  review: Review;
  setReview: React.Dispatch<React.SetStateAction<Review>>;
  onSave: (versionReason?: string, draft?: Review) => void;
  saving: boolean;
  versionRevision: number;
  msg: string;
  onSelectStock: (stock: Stock) => void;
}

export default function DualReviewWorkbench(props: DualWorkbenchProps) {
  const {
    date,
    market,
    marketVerdict,
    holdingSectorAlerts,
    macroEvents,
    dailyMemo,
    onDailyMemoChange,
    onDailyMemoSave,
    dailyMemoSaving,
    dailyMemoMsg,
    portfolioRisk,
    pool,
    poolAdding,
    latestTradeDate,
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
    review,
    setReview,
    onSave,
    saving,
    versionRevision,
    msg,
    onSelectStock,
  } = props;

  // 下拉式全览（2026-10-12 拍板回改 9/4 双核分栏，复刻 2895488 前的下拉式）：
  // 市场/决策/候选/个股四段全宽纵向平铺整页滚动，锚点导航直达；视图切换
  // （全景/简报/候选池/门禁）与布局模式（双核/个股/决策）随之退场——四段
  // 常驻可见，不再有互斥选择。
  // 候选池中高危未设止损数量（吸顶导航右侧常驻速览）
  const missingStopCount = portfolioRisk.missingStopCount;
  const holdingCount = portfolioRisk.holdingCount;

  return (
    <div className="w-full flex flex-col space-y-4">
      {/* 下拉式锚点导航：sticky 贴主导航 header(65px) 之下逐级堆叠（手机断点
          header 为 static 故回 top-0；z-40 低于 header 的 z-50——9/6 三级堆叠
          教训沿用，绝不让区块导航盖住主导航） */}
      <nav className="review-anchor-nav" aria-label="复盘区块导航">
        <a href="#market-gate">市场</a>
        <a href="#decision-brief">决策</a>
        <a href="#review-pool">候选</a>
        <a href="#stock-workspace">个股</a>
        <span className="flex-1" />
        <span className="hidden sm:flex items-center gap-2 text-xs text-slate-500 dark:text-slate-400">
          <span>
            持仓: <b className="font-mono text-slate-800 dark:text-slate-200">{holdingCount}</b> 只
          </span>
          {missingStopCount > 0 ? (
            <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md bg-rose-50 border border-rose-200 text-rose-700 font-medium">
              <ShieldAlert className="w-3 h-3 text-rose-500" />
              {missingStopCount} 只未设防守价
            </span>
          ) : (
            <span className="px-2 py-0.5 rounded-md bg-emerald-50 border border-emerald-200 text-emerald-700 font-medium">
              防守位已全确认
            </span>
          )}
        </span>
      </nav>

      {/* 1. 市场门禁栈（常驻展开，复刻 review-decision-stack；market-gate-scope
          容器查询在窄容器时收两列） */}
      {market && (
        <div className="review-decision-stack market-gate-scope scroll-mt-32" id="market-gate">
          <DataFreshnessBar data={market} />
          <MarketCommandPanel
            data={market}
            verdict={marketVerdict}
            holdingSectorAlerts={holdingSectorAlerts}
            macroEvents={macroEvents}
            dailyMemo={dailyMemo}
            onDailyMemoChange={onDailyMemoChange}
            onDailyMemoSave={onDailyMemoSave}
            dailyMemoSaving={dailyMemoSaving}
            dailyMemoMsg={dailyMemoMsg}
            holdingRiskSummary={{
              holdingCount: portfolioRisk.holdingCount,
              missingStopCount: portfolioRisk.missingStopCount,
              unconfirmedOrderCount: portfolioRisk.unconfirmedStopOrderCount,
            }}
          />
          <div className="review-sector-strip">
            <StyleIndexesStrip indexes={market?.style_indexes || []} />
            <StrongWeakIndustries data={market} />
          </div>
        </div>
      )}

      {/* 2. 决策简报 */}
      <div id="decision-brief" className="w-full scroll-mt-32">
        <DailyDecisionBriefing
          market={market}
          pool={pool}
          date={date}
          onPickPool={onPickPool}
        />
      </div>

      {/* 3. 今日复盘候选池 */}
      <div id="review-pool" className="w-full scroll-mt-32">
        <ReviewPool
          items={pool}
          date={date}
          currentSymbol={symbol}
          adding={poolAdding}
          frozen={Boolean(latestTradeDate) && date !== latestTradeDate}
          mainlineSectors={(market?.confirmed_mainlines || []).flatMap((m) => [
            ...(m.members?.length ? m.members : []),
            m.name,
          ])}
          onAddCodes={onAddPoolCodes}
          onAutoReviewAll={onAutoReviewAll}
          onApplyAutoDraft={onApplyAutoDraft}
          onPick={onPickPool}
          onPriorityChange={onPoolPriorityChange}
          onStopOrderConfirm={onStopOrderConfirm}
          onRemove={onRemovePoolItem}
        />
      </div>

      {/* 4. 沉浸式个股复盘工作台（全宽，整页滚动无内滚壳） */}
      {!symbol ? (
        <section
          id="stock-workspace"
          className="scroll-mt-32 bg-white dark:bg-slate-900 rounded-2xl border border-dashed border-slate-300 dark:border-slate-800 p-12 text-center flex flex-col items-center justify-center min-h-[360px] shadow-sm"
        >
          <div className="w-14 h-14 rounded-2xl bg-teal-50 dark:bg-teal-950/40 text-teal-600 dark:text-teal-400 flex items-center justify-center mb-4">
            <LayoutGrid className="w-7 h-7" />
          </div>
          <h3 className="text-lg font-bold text-slate-800 dark:text-white">
            从上方候选池选择股票，即刻开启复盘
          </h3>
          <p className="text-sm text-slate-500 max-w-md mt-2 leading-relaxed">
            点击上方「决策简报」或「复盘候选池」中的任意标的，将无缝载入 K 线走势、短线情绪属性与智能复盘草稿。
          </p>
          <div className="mt-6 flex flex-wrap gap-2 justify-center">
            {pool.slice(0, 5).map((item) => (
              <button
                key={item.id}
                type="button"
                onClick={() => onPickPool(item)}
                className="px-3 py-1.5 rounded-lg text-xs font-semibold bg-slate-100 dark:bg-slate-800 hover:bg-teal-50 hover:text-teal-700 text-slate-700 dark:text-slate-300 border border-slate-200 dark:border-slate-700 transition-colors"
              >
                {item.name || item.symbol} ({item.symbol})
              </button>
            ))}
          </div>
        </section>
      ) : (
        <div id="stock-workspace" className="w-full scroll-mt-32">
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
            review={review}
            setReview={setReview}
            onSave={onSave}
            saving={saving}
            versionRevision={versionRevision}
            msg={msg}
            pool={pool}
            onSelectStock={onSelectStock}
          />
        </div>
      )}
    </div>
  );
}
