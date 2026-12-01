"use client";

import { useEffect, useRef, useState } from "react";
import type {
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
import DisciplineCard from "@/components/DisciplineCard";
import KlineChart from "@/components/KlineChart";
import IntradayChart from "@/components/IntradayChart";
import ReviewForm, { type ReviewFormHandle } from "@/components/ReviewForm";
import { sortActionItems } from "@/components/DailyDecisionBriefing";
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
}: StockWorkspaceProps) {
  // 左侧视窗交互：走势图切换与多维分析切换
  const [chartView, setChartView] = useState<"intraday" | "kline" | "both">("both");
  const [analysisTab, setAnalysisTab] = useState<"strength" | "news" | "health" | "dragon">("strength");

  // ReviewForm 外部写入入口（DisciplineCard 采用建议走 applyPatch，联审 M2）
  const reviewFormRef = useRef<ReviewFormHandle | null>(null);

  // 流转器顺序与池显示/保存后跳转同源（sortActionItems）：此前用原始
  // pool 序（SQL sort_order），按 ] 跳到的与列表里看到的「下一只」对不上
  // （2026-10-14 联审 C1）
  const orderedPool = sortActionItems(pool);
  const currentIndex = orderedPool.findIndex((item) => item.symbol === symbol);
  const totalCount = orderedPool.length;
  const prevStock = currentIndex > 0 ? orderedPool[currentIndex - 1] : null;
  const nextStock = currentIndex >= 0 && currentIndex < totalCount - 1 ? orderedPool[currentIndex + 1] : null;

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

  return (
    <div className="space-y-4 mt-4" id="stock-workspace">
      {/* 1. 现代清新情绪身份顶栏 (Short-term Ribbon) */}
      <div className="bg-white/90 dark:bg-slate-900/90 backdrop-blur-md rounded-2xl border border-slate-200/80 dark:border-slate-800 shadow-sm p-4 transition-all">
        <div className="flex flex-col md:flex-row md:items-center justify-between gap-4">
          {/* 左区：股票身份 + 情绪身位标签 */}
          <div className="flex flex-wrap items-center gap-3">
            <div className="flex items-baseline gap-2">
              {/* 页面唯一 h1 在 page.tsx（「复盘工作台」），标的名称用 h2 */}
              <h2 className="text-2xl font-extrabold tracking-tight text-slate-900 dark:text-white">
                {name || "--"}
              </h2>
              <span className="font-mono text-xs font-semibold px-2 py-0.5 rounded-md bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-300">
                {symbol}
              </span>
              {quote?.trade_date && (
                <span className="text-xs text-slate-400 font-mono">
                  {quote.trade_date}
                </span>
              )}
            </div>

            {/* 短线情绪特征胶囊 */}
            <div className="flex items-center gap-1.5 flex-wrap">
              {isLimitUp ? (
                <span className="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full text-xs font-bold bg-rose-50 dark:bg-rose-950/40 text-rose-600 dark:text-rose-400 border border-rose-200/60 dark:border-rose-900/60 animate-pulse">
                  <span className="w-1.5 h-1.5 rounded-full bg-rose-500"></span>
                  涨停封板
                </span>
              ) : isLimitDown ? (
                <span className="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full text-xs font-bold bg-emerald-50 dark:bg-emerald-950/40 text-emerald-600 dark:text-emerald-400 border border-emerald-200/60 dark:border-emerald-900/60">
                  跌停核按钮
                </span>
              ) : (
                <span className="inline-flex items-center px-2 py-0.5 rounded-full text-xs font-medium bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-300">
                  日内常态
                </span>
              )}

              {/* 换手与量比特征 */}
              {quote?.turnover_rate != null && (
                <span className={`px-2 py-0.5 rounded-md text-xs font-mono font-medium ${
                  quote.turnover_rate >= 15
                    ? "bg-amber-50 dark:bg-amber-950/40 text-amber-700 dark:text-amber-400 border border-amber-200/50"
                    : "bg-slate-50 dark:bg-slate-800/60 text-slate-600 dark:text-slate-400 border border-slate-200/50"
                }`}>
                  换手 {quote.turnover_rate.toFixed(2)}%
                </span>
              )}

              {/* 流通市值 */}
              {quote?.circ_mv != null && (
                <span className="px-2 py-0.5 rounded-md text-xs font-mono text-slate-500 dark:text-slate-400 bg-slate-50 dark:bg-slate-800/60 border border-slate-200/50">
                  流通 {amountWan(quote.circ_mv)}
                </span>
              )}

              {/* 所属核心行业/题材 */}
              {(sectorRank?.board_display || sectorRank?.industry) && (
                <span className="px-2.5 py-0.5 rounded-full text-xs font-medium bg-indigo-50 dark:bg-indigo-950/40 text-indigo-600 dark:text-indigo-400 border border-indigo-200/60 dark:border-indigo-900/60">
                  #{sectorRank.board_display || sectorRank.industry}
                </span>
              )}
            </div>
          </div>

          {/* 右区：现价、涨跌幅与快捷流转控制器 */}
          <div className="flex items-center justify-between md:justify-end gap-5">
            {quote ? (
              <div className="flex items-baseline gap-2 text-right">
                <span className={`text-3xl font-extrabold font-mono tracking-tight ${priceColor}`}>
                  {quote.close?.toFixed(2) ?? "--"}
                </span>
                <span className={`text-sm font-bold font-mono ${priceColor}`}>
                  {signed(quote.pct_chg)}
                </span>
              </div>
            ) : (
              <span className="text-xs text-slate-400">{loading ? "正在加载个股数据..." : "暂无行情"}</span>
            )}

            {/* 极速切股流转器 */}
            {totalCount > 0 && (
              <div className="flex items-center gap-1.5 pl-4 border-l border-slate-200 dark:border-slate-800">
                <div className="text-right mr-1 hidden sm:block">
                  <div className="text-[10px] text-slate-400 font-mono uppercase tracking-wider">Queue</div>
                  <div className="text-xs font-bold text-slate-700 dark:text-slate-300 font-mono">
                    {currentIndex >= 0 ? `${currentIndex + 1} / ${totalCount}` : totalCount}
                  </div>
                </div>

                <button
                  type="button"
                  disabled={!prevStock || !onSelectStock}
                  onClick={() => prevStock && onSelectStock?.(poolItemToStock(prevStock))}
                  title="上一只 (快捷键 [ )"
                  className="px-2.5 py-1.5 rounded-lg text-xs font-medium bg-slate-100 hover:bg-slate-200 dark:bg-slate-800 dark:hover:bg-slate-700 text-slate-700 dark:text-slate-200 disabled:opacity-30 disabled:cursor-not-allowed transition"
                >
                  ← <span className="hidden sm:inline font-mono">[</span>
                </button>

                <button
                  type="button"
                  disabled={!nextStock || !onSelectStock}
                  onClick={() => nextStock && onSelectStock?.(poolItemToStock(nextStock))}
                  title="下一只 (快捷键 ] )"
                  className="px-2.5 py-1.5 rounded-lg text-xs font-medium bg-slate-100 hover:bg-slate-200 dark:bg-slate-800 dark:hover:bg-slate-700 text-slate-700 dark:text-slate-200 disabled:opacity-30 disabled:cursor-not-allowed transition"
                >
                  <span className="hidden sm:inline font-mono">]</span> →
                </button>
              </div>
            )}
          </div>
        </div>

        {/* 辅助行情细项微胶囊排（开/高/低/量/额/振幅） */}
        {quote && (
          <div className="mt-3 pt-3 border-t border-slate-100 dark:border-slate-800/80 grid grid-cols-3 sm:grid-cols-6 gap-2 text-xs">
            <div className="flex flex-col">
              <span className="text-[11px] text-slate-400">成交额</span>
              <span className="font-mono font-semibold text-slate-800 dark:text-slate-200">
                {amountYuan(quote.amount_yuan)}
              </span>
            </div>
            <div className="flex flex-col">
              <span className="text-[11px] text-slate-400">振幅</span>
              <span className="font-mono font-semibold text-slate-800 dark:text-slate-200">
                {quote.pre_close && quote.high != null && quote.low != null
                  ? `${(((quote.high - quote.low) / quote.pre_close) * 100).toFixed(2)}%`
                  : "--"}
              </span>
            </div>
            <div className="flex flex-col">
              <span className="text-[11px] text-slate-400">今开 / 昨收</span>
              <span className="font-mono text-slate-700 dark:text-slate-300">
                {quote.open?.toFixed(2) ?? "--"} / {quote.pre_close?.toFixed(2) ?? "--"}
              </span>
            </div>
            <div className="flex flex-col">
              <span className="text-[11px] text-slate-400">最高 / 最低</span>
              <span className="font-mono text-slate-700 dark:text-slate-300">
                {quote.high?.toFixed(2) ?? "--"} / {quote.low?.toFixed(2) ?? "--"}
              </span>
            </div>
            <div className="flex flex-col">
              <span className="text-[11px] text-slate-400">总市值</span>
              <span className="font-mono text-slate-700 dark:text-slate-300">
                {quote.total_mv ? amountWan(quote.total_mv) : "--"}
              </span>
            </div>
            <div className="flex flex-col">
              <span className="text-[11px] text-slate-400">市盈率 (PE)</span>
              <span className="font-mono text-slate-700 dark:text-slate-300">
                {quote.pe ? quote.pe.toFixed(1) : "--"}
              </span>
            </div>
          </div>
        )}
      </div>

      {/* 2. 核心双栏复盘协同工作台
          无条件渲染：行情接口失败时 K 线/分时/复盘表单照常可用（原版行为，
          425d894 重构曾整块包进 quote 条件导致 quote null 工作台消失） */}
      <div className="grid grid-cols-1 xl:grid-cols-12 gap-5 items-start">
          {/* 左侧 7 列：走势图表与多维证据 */}
          <div className="xl:col-span-7 space-y-4 min-w-0">
            {/* 图表主视窗卡片 */}
            <div className="bg-white dark:bg-slate-900 rounded-2xl border border-slate-200/80 dark:border-slate-800 shadow-sm p-4 space-y-3">
              {/* 控制条 */}
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 dark:border-slate-800 pb-3">
                <div className="flex items-center gap-2">
                  <span className="text-xs font-bold text-slate-700 dark:text-slate-200">
                    量价还原:
                  </span>
                  <div className="inline-flex rounded-lg bg-slate-100 dark:bg-slate-800 p-0.5 text-xs font-medium">
                    <button
                      type="button"
                      className={`px-3 py-1 rounded-md transition ${
                        chartView === "intraday"
                          ? "bg-white dark:bg-slate-700 text-slate-900 dark:text-white shadow-xs font-semibold"
                          : "text-slate-600 dark:text-slate-400 hover:text-slate-900"
                      }`}
                      onClick={() => setChartView("intraday")}
                    >
                      分时走势
                    </button>
                    <button
                      type="button"
                      className={`px-3 py-1 rounded-md transition ${
                        chartView === "kline"
                          ? "bg-white dark:bg-slate-700 text-slate-900 dark:text-white shadow-xs font-semibold"
                          : "text-slate-600 dark:text-slate-400 hover:text-slate-900"
                      }`}
                      onClick={() => setChartView("kline")}
                    >
                      日K形态
                    </button>
                    <button
                      type="button"
                      className={`px-3 py-1 rounded-md transition ${
                        chartView === "both"
                          ? "bg-white dark:bg-slate-700 text-slate-900 dark:text-white shadow-xs font-semibold"
                          : "text-slate-600 dark:text-slate-400 hover:text-slate-900"
                      }`}
                      onClick={() => setChartView("both")}
                    >
                      分时 + 日K对照
                    </button>
                  </div>
                </div>

                <span className="text-[11px] text-slate-400 font-mono">
                  {chartView === "intraday"
                    ? "微观分时量价波形 & 均线承接"
                    : chartView === "kline"
                    ? "多日量价结构 · X_44主图通道"
                    : "宏观日K大局 + 微观分时博弈同屏"}
                </span>
              </div>

              {/* 图表渲染区 */}
              {chartView === "both" ? (
                <div className="space-y-4">
                  <div>
                    <div className="text-[11px] font-semibold text-slate-500 uppercase tracking-wider mb-1 flex items-center gap-1.5">
                      <span className="w-1.5 h-1.5 rounded-full bg-rose-500"></span>
                      当日分时博弈 (Intraday)
                    </div>
                    <IntradayChart intraday={stockIntraday} loading={stockIntradayLoading} />
                  </div>
                  <div>
                    <div className="text-[11px] font-semibold text-slate-500 uppercase tracking-wider mb-1 flex items-center gap-1.5">
                      <span className="w-1.5 h-1.5 rounded-full bg-indigo-500"></span>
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

            {/* 多维证据辅助卡片 */}
            <div className="bg-white dark:bg-slate-900 rounded-2xl border border-slate-200/80 dark:border-slate-800 shadow-sm p-4 space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 dark:border-slate-800 pb-3">
                <div className="flex items-center gap-2">
                  <span className="text-xs font-bold text-slate-700 dark:text-slate-200">
                    多维证据链:
                  </span>
                  <div className="inline-flex rounded-lg bg-slate-100 dark:bg-slate-800 p-0.5 text-xs font-medium">
                    <button
                      type="button"
                      className={`px-2.5 py-1 rounded-md transition ${
                        analysisTab === "strength"
                          ? "bg-white dark:bg-slate-700 text-slate-900 dark:text-white shadow-xs font-semibold"
                          : "text-slate-600 dark:text-slate-400 hover:text-slate-900"
                      }`}
                      onClick={() => setAnalysisTab("strength")}
                    >
                      板块与强度
                    </button>
                    <button
                      type="button"
                      className={`px-2.5 py-1 rounded-md transition ${
                        analysisTab === "news"
                          ? "bg-white dark:bg-slate-700 text-slate-900 dark:text-white shadow-xs font-semibold"
                          : "text-slate-600 dark:text-slate-400 hover:text-slate-900"
                      }`}
                      onClick={() => setAnalysisTab("news")}
                    >
                      个股资讯
                    </button>
                    <button
                      type="button"
                      className={`px-2.5 py-1 rounded-md transition ${
                        analysisTab === "health"
                          ? "bg-white dark:bg-slate-700 text-slate-900 dark:text-white shadow-xs font-semibold"
                          : "text-slate-600 dark:text-slate-400 hover:text-slate-900"
                      }`}
                      onClick={() => setAnalysisTab("health")}
                    >
                      持仓健康
                    </button>
                    <button
                      type="button"
                      className={`px-2.5 py-1 rounded-md transition ${
                        analysisTab === "dragon"
                          ? "bg-white dark:bg-slate-700 text-slate-900 dark:text-white shadow-xs font-semibold"
                          : "text-slate-600 dark:text-slate-400 hover:text-slate-900"
                      }`}
                      onClick={() => setAnalysisTab("dragon")}
                    >
                      龙虎榜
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

              {/* 选项卡内容 */}
              {analysisTab === "strength" && (
                <StockStrengthPanel strength={stockStrength} loading={stockStrengthLoading} sectorRank={sectorRank} />
              )}
              {analysisTab === "news" && (
                <StockNewsPanel symbol={symbol} name={name} />
              )}
              {analysisTab === "dragon" && (
                <StockDragonTigerPanel symbol={symbol} name={name} />
              )}
              {analysisTab === "health" && quote && positionHealth && (
                <PositionHealthCard quote={quote} review={review} health={positionHealth} />
              )}
            </div>
          </div>

          {/* 右侧 5 列：短线决策与推演工作台。
              2026-10-12 下拉式回改：拆掉双核时代的 sticky+max-h 内滚壳——
              整页自然滚动，滚轮滚的是页面。「回到顶部」由 page.tsx 的
              整页 BackToTop 统一接管（旧容器模式按钮在拆壳后 scrollTop
              恒 0 永不出现，2026-10-17 联审 A1 删除） */}
          <div className="xl:col-span-5 self-start">
            <div className="space-y-4 pr-1">
              {/* 顶置风控纪律拦截卡片：采用建议必须走 ReviewForm 的
                  applyPatch 入口（合并进本地草稿），不得直改父 review
                  state——那会在防抖窗口内丢掉用户刚输入的内容（联审 M2） */}
              <DisciplineCard
                assessment={disciplineAssessment}
                currentAction={review.next_action}
                onApplyRecommendation={(action) => reviewFormRef.current?.applyPatch({ next_action: action })}
              />

              {/* 短线打板复盘与次日预案表单 */}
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
              />
            </div>
          </div>
        </div>
    </div>
  );
}
