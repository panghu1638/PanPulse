"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import type {
  HoldingSectorAlert,
  NextAction,
  Stock,
  Quote,
  KlineItem,
  StockIndicators,
  StockIntraday,
  Review,
  ReviewPoolItem,
  SectorRankResponse,
  StockStrength,
} from "@/types";
import type { PositionHealth } from "@/lib/positionHealth";
import type { DisciplineAssessment } from "@/lib/discipline";

import StockStrengthPanel from "@/components/StockStrengthPanel";
import StockNewsPanel from "@/components/StockNewsPanel";
import StockDragonTigerPanel from "@/components/StockDragonTigerPanel";
import PositionHealthCard from "@/components/PositionHealthCard";
import DisciplineCard, { type DisciplineHealthStripData } from "@/components/DisciplineCard";
import KlineChart from "@/components/KlineChart";
import IntradayChart from "@/components/IntradayChart";
import ReviewForm, { type ReviewFormHandle } from "@/components/ReviewForm";
import { sortActionItems } from "@/components/DailyDecisionBriefing";
import { buildStockDayDelta, buildStockExecutionGuard } from "@/components/review/stockReviewModel";
import { amountWan, amountYuan, signed } from "@/lib/format";

interface StockWorkspaceProps {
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
  pool: ReviewPoolItem[];
  onSelectStock?: (stock: Stock) => void;
  /** 2026-12-09 Wave 1 增量接线（全部可选以保持向后兼容） */
  activePoolItem?: ReviewPoolItem | null;
  previousReview?: Review | null;
  holdingSectorAlert?: HoldingSectorAlert | null;
  onRequestIntraday?: () => void;
  onStopOrderConfirm?: (item: ReviewPoolItem, confirmed: boolean) => void;
}

export default function StockWorkspace({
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
  pool,
  onSelectStock,
  activePoolItem,
  previousReview,
  holdingSectorAlert,
  onRequestIntraday,
  onStopOrderConfirm,
}: StockWorkspaceProps) {
  // 2026-12-09 Wave 1：默认单图日K（一屏同时看图+下方证据链），切分时/对照时真懒加载分时
  const [chartView, setChartView] = useState<"intraday" | "kline" | "both">("kline");
  const [analysisTab, setAnalysisTab] = useState<"strength" | "news" | "health" | "dragon">("strength");

  // ReviewForm 外部写入入口（DisciplineCard 采用建议/吸取草稿均走 applyPatch，联审 M2）
  const reviewFormRef = useRef<ReviewFormHandle | null>(null);

  // 流转器顺序与池显示/保存后跳转同源（sortActionItems）：此前用原始
  // pool 序（SQL sort_order），按 ] 跳到的与列表里看到的「下一只」对不上
  // （2026-10-14 联审 C1）
  const orderedPool = sortActionItems(pool);
  const currentIndex = orderedPool.findIndex((item) => item.symbol === symbol);
  const totalCount = orderedPool.length;
  const prevStock = currentIndex > 0 ? orderedPool[currentIndex - 1] : null;
  const nextStock = currentIndex >= 0 && currentIndex < totalCount - 1 ? orderedPool[currentIndex + 1] : null;

  // 当视图需要分时数据且标的/日期变化时按需拉取
  useEffect(() => {
    if (!symbol) return;
    if (chartView === "intraday" || chartView === "both") {
      onRequestIntraday?.();
    }
  }, [chartView, symbol, quote?.trade_date, onRequestIntraday]);

  // onSelectStock（page.tsx）只消费 symbol/name；ts_code 不硬编码市场后缀
  // ——旧写法 startsWith("6")?.SH:.SZ 对北交所票拼错，且根本没人读
  const poolItemToStock = (item: ReviewPoolItem): Stock => ({
    ts_code: "",
    symbol: item.symbol,
    name: item.name || "",
  });

  // 快捷键支持：[ (上一只), ] (下一只)
  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      // 如果焦点在输入框/文本域内，不触发切股快捷键
      const activeTag = document.activeElement?.tagName.toLowerCase();
      if (activeTag === "input" || activeTag === "textarea" || activeTag === "select") {
        return;
      }
      // 修饰键组合不接管（Cmd+[ 是浏览器返回等，联审 C4）
      if (e.metaKey || e.ctrlKey || e.altKey) return;
      if (e.key === "[" && prevStock && onSelectStock) {
        e.preventDefault();
        onSelectStock(poolItemToStock(prevStock));
      } else if (e.key === "]" && nextStock && onSelectStock) {
        e.preventDefault();
        onSelectStock(poolItemToStock(nextStock));
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [prevStock, nextStock, onSelectStock]);

  // 短线情绪属性推导。涨停判定按品种分档：688/30 开头 20cm、北交所 30cm、
  // ST 5cm、其余主板 10cm——固定 9.85 会对 20cm 票 10%~19.9% 误标涨停、ST 漏标
  const pct = quote?.pct_chg ?? 0;
  const limitPct = /^[48]|^92/.test(symbol)
    ? 29.85
    : symbol.startsWith("688") || symbol.startsWith("689") || symbol.startsWith("30")
    ? 19.85
    : /ST/i.test(name || "")
    ? 4.85
    : 9.85;
  const isLimitUp = pct >= limitPct;
  const isLimitDown = pct <= -limitPct;
  const isUp = pct > 0;
  const priceColor = isLimitUp ? "text-rose-600 font-bold" : isUp ? "text-red-500" : pct < 0 ? "text-emerald-600" : "text-slate-700";

  const dayDeltaChips = useMemo(
    () => buildStockDayDelta({
      review,
      previousReview,
      quote,
      stockStrength,
      positionHealth,
      disciplineAssessment,
    }),
    [review, previousReview, quote, stockStrength, positionHealth, disciplineAssessment],
  );

  const execGuard = useMemo(
    () => buildStockExecutionGuard({
      symbol,
      name,
      review,
      quote,
      poolItem: activePoolItem,
      disciplineAssessment,
    }),
    [symbol, name, review, quote, activePoolItem, disciplineAssessment],
  );

  const healthStrip: DisciplineHealthStripData | null = useMemo(() => {
    if (review.position_status === "exited" || !quote || !positionHealth) return null;
    if (review.holding_cost == null || review.holding_cost <= 0 || quote.close == null) return null;
    return {
      holdingCost: review.holding_cost,
      unrealizedPct: positionHealth.unrealizedPct,
      stopDistancePct: positionHealth.stopDistancePct,
      drawdownFromPeakPct: positionHealth.drawdownFromPeakPct,
      riskScore: positionHealth.riskScore,
    };
  }, [positionHealth, quote, review.holding_cost, review.position_status]);

  const handleApplySmartDraft = () => {
    if (!activePoolItem || activePoolItem.auto_review_status !== "ready") return;
    const unitAmount = review.position_unit_amount && review.position_unit_amount > 0
      ? review.position_unit_amount
      : 100000;
    const plannedPosition = activePoolItem.latest_position_status === "holding"
      ? review.current_position
      : activePoolItem.auto_max_shares != null && activePoolItem.auto_current_price != null
        ? Math.min(Number(((activePoolItem.auto_max_shares * activePoolItem.auto_current_price) / unitAmount * 100).toFixed(1)), 100)
        : review.planned_position;
    const candidateAction = (activePoolItem.auto_action || "observe") as NextAction;
    const safeAction = disciplineAssessment.blockedActions.includes(candidateAction)
      ? review.next_action
      : candidateAction;
    reviewFormRef.current?.applyPatch({
      stop_price: activePoolItem.auto_stop_price ?? review.stop_price,
      target_price: activePoolItem.auto_action === "sell"
        ? review.target_price
        : activePoolItem.auto_target_1r ?? review.target_price,
      planned_position: plannedPosition,
      sector_name: activePoolItem.auto_sector || review.sector_name || "",
      next_action: safeAction,
      quick_summary: activePoolItem.auto_summary || review.quick_summary || "",
      trigger_condition: activePoolItem.auto_trigger_condition || review.trigger_condition || "",
      execution_plan: activePoolItem.auto_execution_plan || review.execution_plan || "",
    });
  };

  const canRenderHealthCard = Boolean(
    quote
    && positionHealth
    && review.position_status !== "exited"
    && review.holding_cost != null
    && review.holding_cost > 0
    && quote.close != null,
  );

  return (
    <div className="rv-workspace" id="stock-workspace">
      {/* 1. 紧凑终端个股身份条 + 身位/变化微带 */}
      <div className="rv-stock-ribbon">
        <div className="rv-stock-ribbon-top">
          {/* 左区：股票身份 + 情绪身位标签 */}
          <div className="flex flex-wrap items-center gap-2.5 min-w-0">
            <div className="flex items-baseline gap-2">
              {/* 页面唯一 h1 在 page.tsx（「复盘工作台」），标的名称用 h2 */}
              <h2 className="text-xl font-extrabold tracking-tight text-slate-900 dark:text-white m-0">
                {name || "--"}
              </h2>
              <span className="font-mono text-xs font-semibold px-1.5 py-0.5 rounded bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-300">
                {symbol}
              </span>
              {quote?.trade_date && (
                <span className="text-xs text-slate-400 font-mono">
                  {quote.trade_date}
                </span>
              )}
            </div>

            <div className="flex items-center gap-1.5 flex-wrap">
              {isLimitUp ? (
                <span className="rv-tag is-limit-up">涨停封板</span>
              ) : isLimitDown ? (
                <span className="rv-tag is-limit-down">跌停核按钮</span>
              ) : null}

              {quote?.turnover_rate != null && (
                <span className={`rv-tag font-mono ${quote.turnover_rate >= 15 ? "is-warn" : ""}`}>
                  换手 {quote.turnover_rate.toFixed(2)}%
                </span>
              )}

              {quote?.circ_mv != null && (
                <span className="rv-tag font-mono">
                  流通 {amountWan(quote.circ_mv)}
                </span>
              )}

              {(sectorRank?.board_display || sectorRank?.industry) && (
                <span className="rv-tag is-sector">
                  #{sectorRank.board_display || sectorRank.industry}
                </span>
              )}

              {holdingSectorAlert && (
                <span
                  className={`rv-tag ${holdingSectorAlert.validation_group === "avoid" || holdingSectorAlert.etf_net_inflow_yi < 0 ? "is-limit-down" : "is-sector"}`}
                  title={`持仓板块资金验证：${holdingSectorAlert.sector} · ${holdingSectorAlert.signal_label}`}
                >
                  板块资金:{holdingSectorAlert.signal_label}
                </span>
              )}
            </div>
          </div>

          {/* 右区：现价、涨跌幅与快捷流转控制器 */}
          <div className="flex items-center justify-between md:justify-end gap-4 shrink-0">
            {quote ? (
              <div className="flex items-baseline gap-2 text-right">
                <span className={`text-2xl font-extrabold font-mono tracking-tight ${priceColor}`}>
                  {quote.close?.toFixed(2) ?? "--"}
                </span>
                <span className={`text-sm font-bold font-mono ${priceColor}`}>
                  {signed(quote.pct_chg)}
                </span>
              </div>
            ) : (
              <span className="text-xs text-slate-400">{loading ? "正在加载个股数据..." : "暂无行情"}</span>
            )}

            {totalCount > 0 && (
              <div className="flex items-center gap-1.5 pl-3 border-l border-slate-200 dark:border-slate-800">
                <span className="text-xs font-bold text-slate-600 dark:text-slate-300 font-mono mr-1">
                  {currentIndex >= 0 ? `${currentIndex + 1}/${totalCount}` : totalCount}
                </span>
                <button
                  type="button"
                  disabled={!prevStock || !onSelectStock}
                  onClick={() => prevStock && onSelectStock?.(poolItemToStock(prevStock))}
                  title="上一只 (快捷键 [ )"
                  className="rv-nav-btn"
                >
                  ← <span className="hidden sm:inline font-mono">[</span>
                </button>
                <button
                  type="button"
                  disabled={!nextStock || !onSelectStock}
                  onClick={() => nextStock && onSelectStock?.(poolItemToStock(nextStock))}
                  title="下一只 (快捷键 ] )"
                  className="rv-nav-btn"
                >
                  <span className="hidden sm:inline font-mono">]</span> →
                </button>
              </div>
            )}
          </div>
        </div>

        {/* 较上日/关键状态变化摘要 + 紧凑行情底数一行 */}
        <div className="rv-stock-ribbon-meta">
          {dayDeltaChips.length > 0 && (
            <div className="rv-delta-strip" aria-label="个股关键变化摘要">
              <span className="rv-delta-label">变化</span>
              {dayDeltaChips.map((chip) => (
                <span key={chip.key} className={`rv-delta-chip tone-${chip.tone}`} title={chip.title}>
                  {chip.label}
                </span>
              ))}
            </div>
          )}

          {quote && (
            <div className="rv-quote-inline font-mono">
              <span>额 <b>{amountYuan(quote.amount_yuan)}</b></span>
              <span>
                振 <b>
                  {quote.pre_close && quote.high != null && quote.low != null
                    ? `${(((quote.high - quote.low) / quote.pre_close) * 100).toFixed(1)}%`
                    : "--"}
                </b>
              </span>
              <span>开/昨 <b>{quote.open?.toFixed(2) ?? "--"}/{quote.pre_close?.toFixed(2) ?? "--"}</b></span>
              <span>高/低 <b>{quote.high?.toFixed(2) ?? "--"}/{quote.low?.toFixed(2) ?? "--"}</b></span>
              <span>总值 <b>{quote.total_mv ? amountWan(quote.total_mv) : "--"}</b></span>
              <span>PE <b>{quote.pe ? quote.pe.toFixed(1) : "--"}</b></span>
            </div>
          )}
        </div>
      </div>

      {/* 2. 核心双栏协同工作台（无条件渲染；右栏整页自然滚动，无内滚壳） */}
      <div className="grid grid-cols-1 xl:grid-cols-12 gap-4 items-start">
        {/* 中栏 7 列：走势图表与多维证据 */}
        <div className="xl:col-span-7 space-y-3 min-w-0">
          {/* 图表主视窗 */}
          <div className="rv-card">
            <div className="rv-card-bar">
              <div className="flex items-center gap-2">
                <span className="text-xs font-bold text-slate-700 dark:text-slate-200">量价还原</span>
                <div className="ov-terminal-tablist" role="tablist" aria-label="图表视图切换">
                  <button
                    type="button"
                    role="tab"
                    aria-selected={chartView === "kline"}
                    className={`ov-terminal-tab${chartView === "kline" ? " is-active" : ""}`}
                    onClick={() => setChartView("kline")}
                  >
                    日K形态
                  </button>
                  <button
                    type="button"
                    role="tab"
                    aria-selected={chartView === "intraday"}
                    className={`ov-terminal-tab${chartView === "intraday" ? " is-active" : ""}`}
                    onClick={() => setChartView("intraday")}
                  >
                    分时走势
                  </button>
                  <button
                    type="button"
                    role="tab"
                    aria-selected={chartView === "both"}
                    className={`ov-terminal-tab${chartView === "both" ? " is-active" : ""}`}
                    onClick={() => setChartView("both")}
                  >
                    分时 + 日K
                  </button>
                </div>
              </div>
              <span className="text-[11px] text-slate-400 font-mono">
                {chartView === "intraday"
                  ? "按需加载分时波形 & 均价承接"
                  : chartView === "kline"
                    ? "日K通道 · X_44主图 · 默认单图省屏"
                    : "日K大局 + 分时博弈对照"}
              </span>
            </div>

            <div className="p-3">
              {chartView === "both" ? (
                <div className="space-y-3">
                  <div>
                    <div className="text-[11px] font-semibold text-slate-500 uppercase tracking-wider mb-1">
                      当日分时博弈 (Intraday)
                    </div>
                    <IntradayChart intraday={stockIntraday} loading={stockIntradayLoading} />
                  </div>
                  <div>
                    <div className="text-[11px] font-semibold text-slate-500 uppercase tracking-wider mb-1">
                      日K大周期通道 (Daily Kline)
                    </div>
                    <KlineChart data={kline} review={review} indicators={stockIndicators} />
                  </div>
                </div>
              ) : chartView === "intraday" ? (
                <IntradayChart intraday={stockIntraday} loading={stockIntradayLoading} />
              ) : (
                <KlineChart data={kline} review={review} indicators={stockIndicators} />
              )}
            </div>
          </div>

          {/* 多维证据链卡片 */}
          <div className="rv-card">
            <div className="rv-card-bar">
              <div className="flex items-center gap-2">
                <span className="text-xs font-bold text-slate-700 dark:text-slate-200">多维证据链</span>
                <div className="ov-terminal-tablist" role="tablist" aria-label="多维证据切换">
                  <button
                    type="button"
                    role="tab"
                    aria-selected={analysisTab === "strength"}
                    className={`ov-terminal-tab${analysisTab === "strength" ? " is-active" : ""}`}
                    onClick={() => setAnalysisTab("strength")}
                  >
                    板块与强度
                  </button>
                  <button
                    type="button"
                    role="tab"
                    aria-selected={analysisTab === "dragon"}
                    className={`ov-terminal-tab${analysisTab === "dragon" ? " is-active" : ""}`}
                    onClick={() => setAnalysisTab("dragon")}
                  >
                    龙虎榜
                  </button>
                  <button
                    type="button"
                    role="tab"
                    aria-selected={analysisTab === "news"}
                    className={`ov-terminal-tab${analysisTab === "news" ? " is-active" : ""}`}
                    onClick={() => setAnalysisTab("news")}
                  >
                    个股资讯
                  </button>
                  <button
                    type="button"
                    role="tab"
                    aria-selected={analysisTab === "health"}
                    className={`ov-terminal-tab${analysisTab === "health" ? " is-active" : ""}`}
                    onClick={() => setAnalysisTab("health")}
                  >
                    持仓健康
                  </button>
                </div>
              </div>
              <span className="text-[11px] text-slate-400">
                {analysisTab === "strength"
                  ? "行业身位与多日资金流"
                  : analysisTab === "news"
                    ? "公告、互动易与突发新闻"
                    : analysisTab === "health"
                      ? "仓位体检"
                      : "上榜历史与席位动向"}
              </span>
            </div>

            <div className="p-3">
              {analysisTab === "strength" && (
                <StockStrengthPanel strength={stockStrength} loading={stockStrengthLoading} sectorRank={sectorRank} />
              )}
              {analysisTab === "news" && (
                <StockNewsPanel symbol={symbol} name={name} />
              )}
              {analysisTab === "dragon" && (
                <StockDragonTigerPanel symbol={symbol} name={name} />
              )}
              {analysisTab === "health" && (
                canRenderHealthCard && quote && positionHealth ? (
                  <PositionHealthCard quote={quote} review={review} health={positionHealth} />
                ) : (
                  <div className="rv-empty-tab" data-testid="position-health-empty">
                    <strong>当前无持仓体检数据</strong>
                    <span>仅「持仓」状态且填写有效平均成本后生成持仓健康体检；有持仓时核心指标也会直接常驻在右栏纪律卡顶部。</span>
                  </div>
                )
              )}
            </div>
          </div>
        </div>

        {/* 右栏 5 列：纪律外骨骼 + 交易可执行性显微镜 + 分层极速表单（整页自然滚动，无内滚壳） */}
        <div className="xl:col-span-5 self-start">
          <div className="space-y-3">
            {/* 顶置风控纪律拦截卡片：采用建议走 ReviewForm.applyPatch（联审 M2） */}
            <DisciplineCard
              assessment={disciplineAssessment}
              currentAction={review.next_action}
              positionHealthStrip={healthStrip}
              onApplyRecommendation={(action) => reviewFormRef.current?.applyPatch({ next_action: action })}
            />

            {/* 交易可执行性 & 智能草稿条（2026-12-09 Wave 1：从复盘池行底迁入决策区就地对照） */}
            {(execGuard.hasAutoDraft || execGuard.limitWarning || execGuard.maxBuyShares != null) && (
              <section className="rv-exec-card" aria-label="交易可执行性与智能草稿">
                <div className="rv-exec-head">
                  <div className="flex items-center gap-2 flex-wrap">
                    <strong>可执行性 · 智能草稿</strong>
                    {execGuard.hasAutoDraft && (
                      <span className={`pool-suggestion ${execGuard.autoAction || "observe"}`}>
                        {execGuard.autoActionLabel || "草稿就绪"}
                      </span>
                    )}
                    {execGuard.autoSector && (
                      <span className="text-[11px] text-slate-500">
                        {execGuard.autoSector}{execGuard.autoSectorLabel ? ` · ${execGuard.autoSectorLabel}` : ""}
                      </span>
                    )}
                  </div>
                  {execGuard.hasAutoDraft && (
                    <button
                      type="button"
                      className="rv-exec-apply"
                      onClick={handleApplySmartDraft}
                      title="把智能草稿的防守价/1R目标/仓位与摘要一键合并到下方表单（保留已有修改）"
                    >
                      套用草稿
                    </button>
                  )}
                </div>

                {execGuard.limitWarning && (
                  <div className="rv-exec-warning" role="alert">
                    {execGuard.limitWarning}
                  </div>
                )}

                <div className="rv-exec-metrics font-mono">
                  <span>
                    <small>建议防守价</small>
                    <b>{execGuard.autoStopPrice != null ? execGuard.autoStopPrice.toFixed(2) : "--"}</b>
                  </span>
                  <span>
                    <small>1R / 2R</small>
                    <b>{execGuard.autoTarget1r != null ? `${execGuard.autoTarget1r} / ${execGuard.autoTarget2r ?? "--"}` : "--"}</b>
                  </span>
                  <span>
                    <small>压力位</small>
                    <b>{execGuard.autoResistancePrice != null ? execGuard.autoResistancePrice : "--"}</b>
                  </span>
                  <span>
                    <small>预算最大可买</small>
                    <b>
                      {execGuard.maxBuyShares != null
                        ? `${execGuard.maxBuyShares}股${execGuard.maxBuyPct != null ? ` (${execGuard.maxBuyPct}%)` : ""}`
                        : execGuard.autoMaxShares != null
                          ? `${execGuard.autoMaxShares}股`
                          : "--"}
                    </b>
                  </span>
                </div>

                {execGuard.autoSummary && (
                  <p className="rv-exec-summary">{execGuard.autoSummary}</p>
                )}
              </section>
            )}

            {/* 分层极速复盘表单 */}
            <ReviewForm
              ref={reviewFormRef}
              review={review}
              onChange={setReview}
              onSave={onSave}
              saving={saving}
              loading={loading}
              versionRevision={versionRevision}
              msg={msg}
              hasNext={pool.some((item) => item.symbol !== symbol && item.status !== "done")}
              blockedActions={disciplineAssessment.blockedActions}
              stopOrderConfirmed={activePoolItem?.stop_order_confirmed}
              onToggleStopOrderConfirm={
                activePoolItem && onStopOrderConfirm
                  ? () => onStopOrderConfirm(activePoolItem, !activePoolItem.stop_order_confirmed)
                  : undefined
              }
            />
          </div>
        </div>
      </div>
    </div>
  );
}
