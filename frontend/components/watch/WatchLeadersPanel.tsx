"use client";

/**
 * 板块龙头区（2026-11-03）：成线板块各一只龙头，行体复用 WatchTable 纯渲染
 * （watch-shared-components 契约：不给共享组件加 props，宿主在外面包一层）。
 * 判词 chip 由后端塞进 signals[0]，此处只额外给出龙头标签与判词战绩一行。
 */
import type { ReactNode } from "react";

import type { WatchRow } from "@/types";
import WatchTable from "./WatchTable";
import { useWatchLeaders } from "./useWatchLeaders";
import { formatLeaderTag, formatVerdictStats } from "./watchVerdict";

export default function WatchLeadersPanel({
  header,
  boardSourceDown,
  onGoReview,
}: {
  header: ReactNode;
  boardSourceDown?: boolean;
  onGoReview: (row: WatchRow) => void;
}) {
  const { leaders, stats, loading, error } = useWatchLeaders();
  const rows = leaders?.stocks ?? [];
  return (
    <section className="watch-leaders" aria-label="板块龙头区">
      <header className="watch-leaders-head">
        <h2>板块龙头</h2>
        <span title="判词为观察信号，阈值未经回测；T+1 开盘买入、当日收盘卖出口径">
          {loading && !leaders ? "判词战绩加载中…" : formatVerdictStats(stats)}
        </span>
      </header>
      {rows.length > 0 && (
        <div className="watch-leaders-tags">
          {rows.map((row) => row.leader && (
            <span key={row.code} className={row.leader.state === "broken" ? "is-broken" : undefined}>
              {row.name} · {formatLeaderTag(row.leader)}
            </span>
          ))}
        </div>
      )}
      <WatchTable
        header={header}
        rows={rows}
        loading={loading && !leaders}
        isTradingDay={leaders?.is_trading_day}
        boardSourceDown={boardSourceDown}
        emptyText={leaders?.reason || (error ? "板块龙头暂不可用，请稍后重试" : "暂无成线板块")}
        onGoReview={onGoReview}
        renderActions={(row) => (
          <button
            type="button"
            onClick={(event) => { event.stopPropagation(); onGoReview(row); }}
            title="进个股复盘工作区"
          >复盘</button>
        )}
      />
    </section>
  );
}
