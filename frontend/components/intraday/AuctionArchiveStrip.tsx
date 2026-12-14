"use client";

// 09:25 竞价留档条（2026-12-11 方案 A：节奏带从 /intraday 挂载下线后保留的唯一资产 ①）。
// 节奏带原「竞价快照条 + 竞价异动三榜」原样迁出：承接 9:30 竞价预演窗收起后 / 历史日
// 回看时的 09:25 竞价定性——总额/有效家数、多空/涨跌家数、强势/弱势行业 Top3；三榜默认
// 折叠点开再看（每榜个股名可点直达个股复盘）。
// 与 AuctionPreviewPanel 同槽位互斥（纪律卡之后、MoodTimeline 之前；精简/全览均常驻，
// 不加 intraday-sec-* 锚点 id，不进数字键导航）。
// 纯展示 + 本地折叠态：不读时钟、不读写本地存储（/intraday 是静态预渲染页，零 SSR 水合风险）。
// 防串日 fail-closed：无快照不渲染；快照归属日 ≠ intraday-state 归属日直接不渲染；归属日 ≠
// 页面日（节假日/回退档拿到昨日 ready 档案）标「档案日 MM/DD 竞价 · 非本日环境」（与
// IntradayDisciplineCard.disciplineTone 同口径）；降级/不可用态只显后端原话，绝不伪造 0。
import { useState } from "react";
import { Timer } from "lucide-react";
import type { IntradayAuctionBoardRow, IntradayAuctionSnapshot } from "@/types";
import { flow, signed } from "@/lib/format";
import PickableStockName from "../market-heat/PickableStockName";

/** 竞价快照是否已出定性（可展示总额/多空/行业与三榜） */
export function auctionArchiveReady(auction: IntradayAuctionSnapshot): boolean {
  return auction.status === "ready" || auction.status === "partial";
}

/** 档案日标注（与 disciplineTone 的 summary 同口径）：MM/DD */
export function archiveDateLabel(tradeDate: string): string {
  return tradeDate.slice(5).replace("-", "/");
}

function amountText(value: number | null | undefined): string {
  return value == null || Number.isNaN(value) ? "--" : `${value.toFixed(1)}亿`;
}

/** 家数等计数：缺值显 --，不拿 0 冒充「一家都没有」 */
function countText(value: number | null | undefined): string {
  return value == null ? "--" : String(value);
}

/** 实采/补采时刻：captured_at 缺失退回 status_label */
export function captureLabel(auction: IntradayAuctionSnapshot): string {
  if (!auction.captured_at) return auction.status_label;
  return `${auction.backfilled ? "补采" : "实采"} ${auction.captured_at.slice(11, 19)}`;
}

const LABEL_CLASS = "text-[10px] font-bold text-slate-500 dark:text-slate-400";
const SUB_CLASS = "text-[10px] text-slate-400 dark:text-slate-500";

function Metric({ label, value, sub, colored }: { label: string; value: string; sub: string; colored?: boolean }) {
  const tone = !colored ? "" : value.startsWith("+") ? "text-up" : value.startsWith("-") ? "text-down" : "";
  return (
    <div className="min-w-0">
      <span className={`block ${LABEL_CLASS}`}>{label}</span>
      <strong className={`block font-mono text-sm tabular-nums ${tone || "text-slate-800 dark:text-slate-100"}`}>{value}</strong>
      <small className={`block ${SUB_CLASS}`}>{sub}</small>
    </div>
  );
}

function IndustryTop({ label, items }: { label: string; items: NonNullable<IntradayAuctionSnapshot["strong_industries"]> }) {
  return (
    <div className="min-w-0">
      <span className={`block ${LABEL_CLASS}`}>{label}</span>
      <div className="flex flex-wrap gap-x-2 gap-y-0.5 text-[11px] leading-5">
        {items.length === 0 && <em className="not-italic text-slate-400 dark:text-slate-500">暂无</em>}
        {items.slice(0, 3).map((item) => (
          <em
            key={item.industry}
            className={`not-italic font-mono tabular-nums whitespace-nowrap ${item.balance_yi >= 0 ? "text-up" : "text-down"}`}
            title={`${item.industry}：高开竞价额 ${amountText(item.strong_amount_yi)} · 低开竞价额 ${amountText(item.weak_amount_yi)} · 高开${item.up_count}家 / 低开${item.down_count}家`}
          >
            {item.industry} {flow(item.balance_yi)}
          </em>
        ))}
      </div>
    </div>
  );
}

function BoardList({
  title,
  sub,
  rows,
  valueLabel,
  onPickStock,
}: {
  title: string;
  sub: string;
  rows: IntradayAuctionBoardRow[];
  valueLabel: (row: IntradayAuctionBoardRow) => string;
  onPickStock?: (symbol: string, name: string) => void;
}) {
  return (
    <div className="min-w-0 rounded-lg border border-slate-200/80 dark:border-slate-800 overflow-hidden">
      <div className="flex items-baseline gap-1.5 px-2.5 py-1.5 text-[11px] font-bold text-slate-700 dark:text-slate-200 bg-slate-50 dark:bg-slate-900/60">
        <span>{title}</span>
        <small className="font-normal text-slate-400 dark:text-slate-500">{sub}</small>
        <span className="ml-auto font-mono text-[10px] font-normal text-slate-400">{rows.length} 只</span>
      </div>
      <div className="divide-y divide-slate-100 dark:divide-slate-800">
        {rows.length === 0 && <div className="px-2.5 py-2 text-[11px] text-slate-400">暂无数据</div>}
        {rows.map((row) => (
          <div
            key={row.code}
            className="flex items-center gap-2 px-2.5 py-1 text-xs tabular-nums"
            title={`${row.name} ${row.code} · ${row.industry} · 竞价额 ${row.amount_yi.toFixed(2)}亿 · ${signed(row.pct_chg, 2)}`}
          >
            <span className="font-mono text-[10px] text-slate-400">{row.code}</span>
            <PickableStockName
              className="font-semibold text-slate-800 dark:text-slate-100 truncate"
              name={row.name}
              tsCode={row.code}
              onPickStock={onPickStock}
            />
            <span className="text-[10px] text-slate-400 truncate hidden sm:inline">{row.industry}</span>
            <i className={`ml-auto font-mono text-[11px] not-italic whitespace-nowrap ${row.pct_chg >= 0 ? "text-up" : "text-down"}`}>
              {signed(row.pct_chg, 2)}
            </i>
            <em className="font-mono text-[10px] not-italic text-slate-500 dark:text-slate-400 whitespace-nowrap">{valueLabel(row)}</em>
          </div>
        ))}
      </div>
    </div>
  );
}

export default function AuctionArchiveStrip({
  auction,
  stateTradeDate,
  pageDate,
  onPickStock,
}: {
  auction?: IntradayAuctionSnapshot | null;
  /** intraday-state 的归属交易日：快照归属日与之不符（串日）即不渲染 */
  stateTradeDate?: string | null;
  /** 页面当前日期 YYYY-MM-DD：档案日校验（节假日/回退档拿到的昨日档案不冒充今日环境） */
  pageDate?: string;
  /** 三榜个股名点击直达个股复盘（未传退化纯文本） */
  onPickStock?: (symbol: string, name: string) => void;
}) {
  // 三榜默认折叠（2026-12-09 瘦身主包沿用）：本地折叠态，不读时钟/本地存储
  const [expanded, setExpanded] = useState(false);
  if (!auction) return null;
  if (auction.trade_date && stateTradeDate && auction.trade_date !== stateTradeDate) return null;
  const staleArchive = Boolean(pageDate && auction.trade_date && auction.trade_date !== pageDate);
  const boards = auction.boards;

  if (!auctionArchiveReady(auction)) {
    // 降级/不可用/等待：只显后端原话，不铺 0 值指标
    return (
      <div
        className="ird-card !py-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-slate-400 dark:text-slate-500"
        aria-label="09:25竞价快照"
        data-auction-status={auction.status}
      >
        <span className="inline-flex items-center gap-1.5 font-bold text-slate-500 dark:text-slate-400">
          <Timer className="w-3.5 h-3.5 text-amber-500" aria-hidden="true" />
          09:25 竞价留档
        </span>
        {staleArchive && <span>档案日 {archiveDateLabel(auction.trade_date!)} 竞价 · 非本日环境</span>}
        <span>{auction.detail || auction.status_label}</span>
      </div>
    );
  }

  return (
    <div
      className="ird-card !py-2"
      aria-label="09:25竞价快照"
      data-auction-status={auction.status}
      data-auction-expanded={expanded ? "true" : "false"}
      title="09:25 竞价快照留档：开盘后与历史日回看竞价定性（总额 / 多空 / 强弱行业 / 个股三榜）"
    >
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1.5">
        <div className="min-w-0">
          <span className="inline-flex items-center gap-1.5 text-sm font-black tracking-tight text-slate-900 dark:text-slate-100">
            <Timer className="w-4 h-4 text-amber-500" aria-hidden="true" />
            09:25 竞价留档
          </span>
          <small className={`block ${SUB_CLASS}`}>{captureLabel(auction)}</small>
          {staleArchive && (
            <small className="block text-[11px] font-mono text-amber-600 dark:text-amber-400">
              档案日 {archiveDateLabel(auction.trade_date!)} 竞价 · 非本日环境
            </small>
          )}
        </div>
        <Metric label="竞价总额" value={amountText(auction.total_amount_yi)} sub={`${countText(auction.valid_count)}只有效`} />
        <Metric
          label={auction.sentiment_label || "竞价多空"}
          value={flow(auction.balance_yi ?? null)}
          sub={`上涨${countText(auction.up_count)} · 下跌${countText(auction.down_count)}`}
          colored
        />
        <IndustryTop label="强势行业" items={auction.strong_industries || []} />
        <IndustryTop label="弱势行业" items={auction.weak_industries || []} />
        {boards && (
          <button
            type="button"
            onClick={() => setExpanded((open) => !open)}
            aria-expanded={expanded}
            title={expanded ? "收起竞价异动三榜（数据保留在 09:25 快照里）" : "展开竞价异动三榜（个股名可点直达个股复盘）"}
            className="ml-auto rounded-full border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-900 px-2.5 py-0.5 text-[11px] font-semibold text-slate-600 dark:text-slate-300 hover:border-indigo-400 transition whitespace-nowrap"
          >
            {expanded ? "收起三榜 ▴" : "展开三榜 ▾"}
          </button>
        )}
      </div>
      {expanded && boards && (
        <div className="mt-2 grid grid-cols-1 gap-2 md:grid-cols-3" aria-label="竞价异动个股三榜">
          <BoardList
            title="抢筹榜"
            sub="高开 × 竞价额"
            rows={boards.grab}
            valueLabel={(row) => `${row.amount_yi.toFixed(2)}亿`}
            onPickStock={onPickStock}
          />
          <BoardList
            title="高开榜"
            sub="竞价涨幅前列"
            rows={boards.gap_up}
            valueLabel={(row) => signed(row.pct_chg, 2)}
            onPickStock={onPickStock}
          />
          <BoardList
            title="低开风险榜"
            sub="竞价跌幅前列"
            rows={boards.gap_down}
            valueLabel={(row) => signed(row.pct_chg, 2)}
            onPickStock={onPickStock}
          />
        </div>
      )}
    </div>
  );
}
