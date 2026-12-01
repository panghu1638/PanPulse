"use client";

// 竞价预演窗（9/4 创新A，用户拍板）：9:15-9:30 竞价时段自动顶到 C 位上方——
// 抢筹榜/高开榜/低开风险榜三榜 + 昨日断板高危票名单（盘前 pools 是昨日终态池，
// buildLiveHighRisk 此时即「昨日断板高危」），服务盯盘框架「竞价盯断板高危票」。
// 9:30 一到条件渲染自然收起，不占盘中任何空间（新增式落地，零旧形态改动）。
import { Zap, TrendingUp, TrendingDown, ShieldAlert, Timer } from "lucide-react";
import type { IntradayAuctionSnapshot, MarketLimitStock } from "@/types";
import { buildLiveHighRisk } from "@/lib/openingDashboard";
import PickableStockName from "../market-heat/PickableStockName";

function BoardColumn({
  title,
  icon,
  tone,
  rows,
  valueLabel,
  onPickStock,
}: {
  title: string;
  icon: React.ReactNode;
  tone: string;
  rows: Array<{ code: string; name: string; industry: string; amount_yi: number; pct_chg: number }>;
  valueLabel: (row: { amount_yi: number; pct_chg: number }) => string;
  /** 行内 ↗ 直达个股复盘（未传不渲染） */
  onPickStock?: (symbol: string, name: string) => void;
}) {
  return (
    <div className="rounded-lg border border-slate-200/80 dark:border-slate-800 overflow-hidden">
      <div className={`flex items-center gap-1.5 px-2.5 py-1.5 text-xs font-bold ${tone}`}>
        {icon}
        <span>{title}</span>
        <span className="ml-auto font-mono text-[10px] font-normal opacity-70">{rows.length} 只</span>
      </div>
      <div className="divide-y divide-slate-100 dark:divide-slate-800">
        {rows.length === 0 && (
          <div className="px-2.5 py-3 text-[11px] text-slate-400">暂无数据</div>
        )}
        {rows.slice(0, 8).map((row) => (
          <div key={row.code} className="flex items-center gap-2 px-2.5 py-1.5 text-xs">
            <span className="font-mono text-[10px] text-slate-400">{row.code}</span>
            <PickableStockName className="font-semibold text-slate-800 dark:text-slate-100 truncate" name={row.name} tsCode={row.code} onPickStock={onPickStock} />
            <span className="text-[10px] text-slate-400 truncate hidden sm:inline">{row.industry}</span>
            <span className="ml-auto font-mono font-bold whitespace-nowrap">{valueLabel(row)}</span>
          </div>
        ))}
      </div>
    </div>
  );
}

export default function AuctionPreviewPanel({
  auction,
  yesterdayPools,
  minutesToOpen,
  onDismiss,
  onPickStock,
}: {
  auction?: IntradayAuctionSnapshot | null;
  /** 盘前时段 = 昨日终态池（live 池 9:25 前回退语义），据此推昨日断板高危 */
  yesterdayPools: MarketLimitStock[];
  minutesToOpen: number;
  onDismiss?: () => void;
  /** 行内 ↗ 直达个股复盘（盘中页跨页通道，未传不渲染） */
  onPickStock?: (symbol: string, name: string) => void;
}) {
  const boards = auction?.boards;
  // 竞价快照不可用时仍展示高危名单（不同数据源，别一损俱损）
  const auctionReady = auction && auction.status !== "unavailable" && boards;
  const highRisk = buildLiveHighRisk(yesterdayPools);

  return (
    <div className="bg-white/95 dark:bg-slate-900/95 backdrop-blur-md rounded-xl border border-amber-300/70 dark:border-amber-700/60 px-4 py-3 shadow-xs">
      <div className="flex flex-wrap items-center justify-between gap-2 pb-2.5 mb-2.5 border-b border-slate-100 dark:border-slate-800">
        <div className="flex items-center gap-2">
          <Timer className="w-4 h-4 text-amber-500" />
          <span className="text-sm font-black tracking-tight">竞价预演</span>
          <span className="text-[11px] text-slate-400">
            距开盘 {minutesToOpen > 0 ? `${minutesToOpen} 分` : "即将开盘"} · 9:30 自动收起
          </span>
          {auction?.status_label && (
            <span className="text-[11px] px-1.5 py-0.5 rounded bg-slate-100 dark:bg-slate-800 text-slate-500">
              {auction.status_label}
            </span>
          )}
        </div>
        {onDismiss && (
          <button
            type="button"
            onClick={onDismiss}
            className="px-2 py-1 rounded-md bg-slate-100 dark:bg-slate-800 text-xs text-slate-600 dark:text-slate-300 hover:bg-slate-200 dark:hover:bg-slate-700 transition"
          >
            先收起
          </button>
        )}
      </div>

      <div className="grid grid-cols-1 md:grid-cols-4 gap-2.5">
        {auctionReady ? (
          <>
            <BoardColumn
              title="抢筹榜（竞价额）"
              icon={<Zap className="w-3.5 h-3.5 text-rose-500" />}
              tone="bg-rose-50 dark:bg-rose-950/40 text-rose-700 dark:text-rose-300"
              rows={boards!.grab}
              valueLabel={(r) => `${r.amount_yi.toFixed(2)}亿`}
          onPickStock={onPickStock}
            />
            <BoardColumn
              title="高开榜"
              icon={<TrendingUp className="w-3.5 h-3.5 text-rose-500" />}
              tone="bg-rose-50/60 dark:bg-rose-950/30 text-rose-700 dark:text-rose-300"
              rows={boards!.gap_up}
              valueLabel={(r) => `+${r.pct_chg.toFixed(2)}%`}
          onPickStock={onPickStock}
            />
            <BoardColumn
              title="低开风险榜"
              icon={<TrendingDown className="w-3.5 h-3.5 text-emerald-600" />}
              tone="bg-emerald-50/70 dark:bg-emerald-950/30 text-emerald-700 dark:text-emerald-300"
              rows={boards!.gap_down}
              valueLabel={(r) => `${r.pct_chg.toFixed(2)}%`}
          onPickStock={onPickStock}
            />
          </>
        ) : (
          <div className="md:col-span-3 flex items-center justify-center rounded-lg border border-dashed border-slate-200 dark:border-slate-800 text-[11px] text-slate-400 py-6">
            竞价快照尚未就绪（{auction?.detail || "9:20 后逐步生成"}）
          </div>
        )}

        <div className="rounded-lg border border-amber-300/70 dark:border-amber-800/60 overflow-hidden">
          <div className="flex items-center gap-1.5 px-2.5 py-1.5 text-xs font-bold bg-amber-50 dark:bg-amber-950/40 text-amber-700 dark:text-amber-300">
            <ShieldAlert className="w-3.5 h-3.5" />
            <span>昨日断板高危</span>
            <span className="ml-auto font-mono text-[10px] font-normal opacity-70">{highRisk.length} 只</span>
          </div>
          <div className="divide-y divide-slate-100 dark:divide-slate-800">
            {highRisk.length === 0 && (
              <div className="px-2.5 py-3 text-[11px] text-slate-400">昨日无断板高危票</div>
            )}
            {highRisk.slice(0, 8).map((stock) => (
              <div key={stock.ts_code} className="px-2.5 py-1.5 text-xs" title={stock.reasons.join("；")}>
                <div className="flex items-center gap-2">
                  <PickableStockName className="font-semibold text-slate-800 dark:text-slate-100 truncate" name={stock.name} tsCode={stock.ts_code} onPickStock={onPickStock} />
                  <span className="font-mono text-[10px] text-indigo-500">{stock.streak}板</span>
                  <span className="ml-auto font-mono text-[10px] text-amber-600 whitespace-nowrap">
                    {stock.turnover_rate != null ? `换手${stock.turnover_rate.toFixed(0)}%` : ""}
                    {stock.open_count != null ? ` 炸${stock.open_count}` : ""}
                  </span>
                </div>
                <div className="text-[10px] text-slate-400 truncate">{stock.industry}</div>
              </div>
            ))}
          </div>
        </div>
      </div>
    </div>
  );
}
