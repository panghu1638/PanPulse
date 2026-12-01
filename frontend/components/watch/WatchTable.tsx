"use client";

/**
 * 13 列自选监控表共享组件（03 作战一屏阶段 3，2026-10-02 抽取）：
 * /watch 盯单台与驾驶舱右栏（WatchRail「展开全表」）共用同一份表头、
 * 行渲染与排序口径——此前整表只活在 WatchlistMonitorPage 里，驾驶舱
 * 右栏要用就得整页跳转或复制一份。
 *
 * 分工（props 化，行为零变化）：
 * - WatchGridHead：13 列表头单源（列序/列名/悬停口径只此一份）。sortable
 *   时由宿主注入排序按钮渲染器（/watch 页持有排序状态与 aria-pressed 形态；
 *   驾驶舱右栏只看不排序，传 sortable=false 出静态表头）；
 * - sortWatchRows：排序纯函数（次键恒按涨跌幅降序，与原页面 useMemo 同款）；
 * - WatchTable：表体（加载/空态/行渲染 + 操作列 renderActions 注入——
 *   复盘/移出按钮由宿主提供，写闸语义归调用方，本组件不持有写状态）。
 */
import type { ReactNode } from "react";

import WatchStockRow from "./WatchStockRow";
import type { WatchRow } from "@/types";

export type SortKey =
  | "signals" | "pct_chg" | "speed_5m" | "avg_dev_pct" | "volume_ratio"
  | "commit_ratio" | "main_net" | "net_to_float_pct" | "flow_5d_total" | "excess";

export const SORT_LABELS: Record<SortKey, string> = {
  signals: "信号", pct_chg: "涨幅", speed_5m: "涨速5m", avg_dev_pct: "均差",
  volume_ratio: "量比", commit_ratio: "委比", main_net: "主力今",
  net_to_float_pct: "占盘", flow_5d_total: "5日净流", excess: "超额",
};

/** 排序（纯函数）：空值沉底；次键恒按涨跌幅降序——空值/并列时红盘靠前，
 *  盯单动线稳定（原 WatchlistMonitorPage 的 sorted useMemo 原样搬入）。 */
export function sortWatchRows(
  rows: WatchRow[],
  sortKey: SortKey,
  sortDir: "desc" | "asc",
): WatchRow[] {
  const valueOf = (row: WatchRow): number | null => {
    if (sortKey === "signals") return row.signals.length;
    const value = row[sortKey];
    return typeof value === "number" ? value : null;
  };
  return [...rows].sort((a, b) => {
    const va = valueOf(a);
    const vb = valueOf(b);
    const na = va == null ? Number.NEGATIVE_INFINITY : va;
    const nb = vb == null ? Number.NEGATIVE_INFINITY : vb;
    const primary = sortDir === "desc" ? nb - na : na - nb;
    if (primary !== 0) return primary;
    return (b.pct_chg ?? -Infinity) - (a.pct_chg ?? -Infinity);
  });
}

/** 13 列表头（单源）：sortable 时 sortButton 渲染可点排序钮（宿主持有
 *  排序状态与按钮形态），否则渲染纯文字标签（驾驶舱右栏/推送表头）。
 *  suffix=钮后固定文字（「涨幅」钮+「现价」、「强度」钮+「净入」、「信号」
 *  钮+「灯」——与原 WatchlistMonitorPage.gridHead 逐字一致）。 */
export function WatchGridHead({
  sortable,
  sortButton,
}: {
  sortable?: boolean;
  sortButton?: (key: SortKey) => ReactNode;
}) {
  const cell = (key: SortKey, fallback: string, suffix = "", title?: string) => (
    <span title={title}>
      {sortable && sortButton ? sortButton(key) : fallback}{suffix}
    </span>
  );
  return (
    <div className="watch-grid watch-grid-head">
      <span>名称 / 代码 · 板块</span>
      {cell("pct_chg", "涨幅", "现价")}
      {cell("speed_5m", "涨速5m")}
      {cell("avg_dev_pct", "均差")}
      {cell("volume_ratio", "量比")}
      {cell("commit_ratio", "委比", "", "五档委比：买一~买五对卖一~卖五的挂单失衡度")}
      <span>外盘 / 内盘</span>
      {cell("main_net", "主力今", "", "今日主力净额（超大单+大单），二行为分钟级增量")}
      {cell("net_to_float_pct", "强度", "净入", "占盘=主力净额÷流通市值（大小票唯一可比）；占额=÷当日成交额")}
      {cell("flow_5d_total", "5日净流", "", "近5个交易日主力净流入合计（不含今日），迷你柱含今日实时")}
      {cell("excess", "超额", "", "板块涨幅 · 超额（板块名在名称行）")}
      {cell("signals", "信号", "灯")}
      <span>操作</span>
    </div>
  );
}

/** 13 列自选表表体：加载/空态/行渲染。header 由宿主注入（/watch 传可排序
 *  表头，右栏传静态表头）；操作列按钮经 renderActions 注入——复盘/移出的
 *  忙态与写闸语义归宿主（写走后端本地防护，本组件零写状态）。 */
export default function WatchTable({
  header,
  rows,
  loading,
  emptyText,
  isTradingDay,
  boardSourceDown,
  onGoReview,
  renderActions,
}: {
  header: ReactNode;
  rows: WatchRow[];
  /** 首次加载（尚无快照）显加载态；翻页/轮询刷新不闪空表 */
  loading: boolean;
  emptyText: string;
  /** 交易日旗透传（2026-10-02 休市实报）：宿主从快照 is_trading_day 传入，
   *  显式 false 时行级板块对照缺失显示「休市」提示 */
  isTradingDay?: boolean | null;
  /** 板块源断供旗透传（2026-10-03 复查）：source_gaps 含 board_index 时传 true */
  boardSourceDown?: boolean;
  onGoReview: (row: WatchRow) => void;
  renderActions: (row: WatchRow) => ReactNode;
}) {
  return (
    <section className="watch-panel" aria-label="自选个股监控表">
      {header}
      {loading ? (
        <div className="watch-empty">自选快照加载中…</div>
      ) : rows.length === 0 ? (
        <div className="watch-empty">{emptyText}</div>
      ) : (
        rows.map((row) => (
          <WatchStockRow
            key={row.code}
            row={row}
            isTradingDay={isTradingDay}
            boardSourceDown={boardSourceDown}
            onGoReview={onGoReview}
            actions={renderActions(row)}
          />
        ))
      )}
    </section>
  );
}
