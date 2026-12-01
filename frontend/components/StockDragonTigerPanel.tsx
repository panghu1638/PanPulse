"use client";

import { memo, useEffect, useState } from "react";
import { getStockDragonTiger } from "@/lib/api";
import type { DragonTigerDay, DragonTigerSeat, StockDragonTiger } from "@/types";

/** 展示辅助（导出供单测锁口径） */

export function pctText(value: number | null | undefined): string {
  if (value == null) return "--";
  return `${value > 0 ? "+" : ""}${value.toFixed(2)}%`;
}

export function pctTone(value: number | null | undefined): string {
  if (value == null) return "text-slate-400";
  if (value > 0) return "text-rose-600 dark:text-rose-400";
  if (value < 0) return "text-emerald-600 dark:text-emerald-400";
  return "text-slate-500";
}

export function yiText(value: number | null | undefined): string {
  if (value == null) return "--";
  return `${value > 0 ? "+" : ""}${value.toFixed(2)}亿`;
}

/** 席位主名：有档案用归因名号，否则用席位原名（原文放 title 供悬停） */
export function seatDisplayName(seat: DragonTigerSeat): string {
  return seat.profile?.name || seat.seat;
}

const VISIBLE_DAYS = 8;
const VISIBLE_SEATS = 12;

function DayRow({ day }: { day: DragonTigerDay }) {
  return (
    <li className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5 text-xs border border-slate-100 dark:border-slate-800 rounded-lg px-2.5 py-1.5">
      <span className="font-mono font-semibold text-slate-700 dark:text-slate-200">
        {day.trade_date}
      </span>
      <span className={`font-mono font-semibold ${pctTone(day.pct_chg)}`}>{pctText(day.pct_chg)}</span>
      <span className={`font-mono ${pctTone(day.net_amount_yi)}`} title="前五席位净买">
        净买 {yiText(day.net_amount_yi)}
      </span>
      <span
        className="text-slate-500 font-mono"
        title={`T+1 ${pctText(day.t1_pct)} / T+3 ${pctText(day.t3_pct)}`}
      >
        T+1 <b className={pctTone(day.t1_pct)}>{pctText(day.t1_pct)}</b>
        {"　"}T+3 <b className={pctTone(day.t3_pct)}>{pctText(day.t3_pct)}</b>
      </span>
      <span className="basis-full text-[11px] text-slate-500 truncate" title={day.reason}>
        {day.reason}
      </span>
    </li>
  );
}

/**
 * 个股龙虎榜档案：近一年上榜日明细 + 参与席位画像。
 * 数据来自每日盘后自动落库的 Tushare top_list/top_inst（席位归因与
 * T+1/T+3 已回填），未上榜≠没有游资动作，空态即信息。
 */
function StockDragonTigerPanelInner({ symbol, name }: { symbol: string; name: string }) {
  const [data, setData] = useState<StockDragonTiger | null>(null);
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    if (!symbol) return undefined;
    let alive = true;
    setLoading(true);
    getStockDragonTiger(symbol)
      .then((result) => {
        if (alive) setData(result);
      })
      .catch(() => {
        if (alive) setData(null);
      })
      .finally(() => {
        if (alive) setLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [symbol]);

  const summary = data?.summary;
  const days = data?.list_days ?? [];
  const seats = data?.seats ?? [];
  const shownDays = days.slice(0, VISIBLE_DAYS);
  const restDays = days.length - shownDays.length;
  const shownSeats = seats.slice(0, VISIBLE_SEATS);
  const restSeats = seats.length - shownSeats.length;

  return (
    <section className="space-y-3" data-testid="stock-dragon-tiger">
      <div className="flex flex-wrap items-end justify-between gap-2">
        <h3 className="section-title">龙虎榜档案 · {name || symbol}</h3>
        <span className="stat-label">
          {loading
            ? "查询中…"
            : summary && summary.list_count > 0
              ? `近一年上榜 ${summary.list_count} 次`
              : "近一年未上榜"}
        </span>
      </div>

      {!loading && (!data || !data.available) && (
        <p className="text-sm text-slate-600 dark:text-slate-400">
          近一年未上过龙虎榜——席位未上榜不代表没有游资动作，只是未触发披露条件。
        </p>
      )}

      {data?.available && summary && (
        <>
          {/* 摘要：最近上榜 / 榜单净买合计 / 上榜次日均值 */}
          <div className="grid grid-cols-3 gap-2 text-center">
            <div className="rounded-lg bg-slate-50 dark:bg-slate-800/60 px-2 py-1.5">
              <div className="text-[11px] text-slate-500">最近上榜</div>
              <div className="text-sm font-semibold font-mono text-slate-800 dark:text-slate-200">
                {summary.latest_date || "--"}
              </div>
            </div>
            <div className="rounded-lg bg-slate-50 dark:bg-slate-800/60 px-2 py-1.5">
              <div className="text-[11px] text-slate-500">榜单净买合计</div>
              <div className={`text-sm font-semibold font-mono ${pctTone(summary.net_total_yi)}`}>
                {yiText(summary.net_total_yi)}
              </div>
            </div>
            <div className="rounded-lg bg-slate-50 dark:bg-slate-800/60 px-2 py-1.5">
              <div className="text-[11px] text-slate-500">上榜次日均值</div>
              <div className={`text-sm font-semibold font-mono ${pctTone(summary.avg_t1_pct)}`}>
                {summary.avg_t1_pct == null
                  ? "--"
                  : `${pctText(summary.avg_t1_pct)}（${summary.t1_sample}次）`}
              </div>
            </div>
          </div>

          {/* 上榜日明细 */}
          <div>
            <h4 className="text-xs font-bold text-slate-700 dark:text-slate-300 mb-1.5">上榜记录</h4>
            <ul className="space-y-1.5">
              {shownDays.map((day) => (
                <DayRow key={day.trade_date} day={day} />
              ))}
            </ul>
            {restDays > 0 && (
              <details className="mt-1.5">
                <summary className="cursor-pointer text-[11px] text-slate-500 hover:text-slate-700">
                  展开更早 {restDays} 次上榜
                </summary>
                <ul className="space-y-1.5 mt-1.5">
                  {days.slice(VISIBLE_DAYS).map((day) => (
                    <DayRow key={day.trade_date} day={day} />
                  ))}
                </ul>
              </details>
            )}
          </div>

          {/* 参与席位画像 */}
          <div>
            <h4 className="text-xs font-bold text-slate-700 dark:text-slate-300 mb-1.5">
              参与席位（按出现次数与净额排序）
            </h4>
            <ul className="space-y-1.5">
              {shownSeats.map((seat: DragonTigerSeat) => (
                <li
                  key={seat.seat}
                  className="border border-slate-100 dark:border-slate-800 rounded-lg px-2.5 py-1.5"
                  title={seat.seat}
                >
                  <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5 text-xs">
                    <span className="font-semibold text-slate-700 dark:text-slate-200 max-w-[16rem] truncate">
                      {seatDisplayName(seat)}
                    </span>
                    {seat.profile && (
                      <span className="px-1.5 py-0.5 rounded bg-amber-50 border border-amber-200 text-amber-700 text-[10px] font-semibold">
                        {seat.profile.tier}
                      </span>
                    )}
                    <span className="text-slate-500">上榜 {seat.appearances} 次</span>
                    {seat.latest_behavior && (
                      <span className="text-slate-500">最近{seat.latest_behavior}</span>
                    )}
                    <span className={`font-mono ml-auto ${pctTone(seat.total_net_yi)}`}>
                      累计净买 {yiText(seat.total_net_yi)}
                    </span>
                  </div>
                  {seat.profile?.note && (
                    <p className="text-[11px] text-slate-500 mt-0.5">{seat.profile.note}</p>
                  )}
                </li>
              ))}
            </ul>
            {restSeats > 0 && (
              <details className="mt-1.5">
                <summary className="cursor-pointer text-[11px] text-slate-500 hover:text-slate-700">
                  展开其余 {restSeats} 个席位
                </summary>
                <ul className="space-y-1.5 mt-1.5">
                  {seats.slice(VISIBLE_SEATS).map((seat: DragonTigerSeat) => (
                    <li
                      key={seat.seat}
                      className="flex flex-wrap items-baseline gap-x-2 text-xs border border-slate-100 dark:border-slate-800 rounded-lg px-2.5 py-1.5"
                      title={seat.seat}
                    >
                      <span className="font-semibold text-slate-700 dark:text-slate-200 max-w-[16rem] truncate">
                        {seatDisplayName(seat)}
                      </span>
                      {seat.profile && (
                        <span className="px-1.5 py-0.5 rounded bg-amber-50 border border-amber-200 text-amber-700 text-[10px] font-semibold">
                          {seat.profile.tier}
                        </span>
                      )}
                      <span className="text-slate-500">上榜 {seat.appearances} 次</span>
                      <span className={`font-mono ml-auto ${pctTone(seat.total_net_yi)}`}>
                        累计净买 {yiText(seat.total_net_yi)}
                      </span>
                    </li>
                  ))}
                </ul>
              </details>
            )}
          </div>

          <p className="text-[11px] text-slate-400">
            席位名号为公开市场常用归因，不代表账户身份得到官方确认；龙虎榜只覆盖触发披露条件的个股。
          </p>
        </>
      )}
    </section>
  );
}

const StockDragonTigerPanel = memo(StockDragonTigerPanelInner);
export default StockDragonTigerPanel;
