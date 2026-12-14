"use client";

import { memo, useMemo, useRef, useState } from "react";
import type { MouseEvent as ReactMouseEvent } from "react";
import { getStockIntraday } from "@/lib/api";
import { buildTickerItems, isFlashItem, tickerTime } from "@/lib/newsTicker";
import type { NewsItem, NewsStockHit, NewsBoardHit, StockIntraday } from "@/types";

const SOURCE_COLORS: Record<string, string> = {
  "财联社电报": "#c0392b",
  "金十数据": "#d4a017",
  "华尔街见闻": "#2980b9",
  "东方财富": "#7d3c98",
};

/** 悬浮分时微图：250ms 防抖懒加载，数据按标的缓存一次（微图只看形状，不追秒级新鲜度） */
const trendCache = new Map<string, StockIntraday>();

function trendSummary(trend: StockIntraday): { pct: number | null; up: boolean } {
  const last = trend.minutes[trend.minutes.length - 1]?.price ?? null;
  if (last === null || !trend.prev_close) return { pct: null, up: true };
  const pct = (last / trend.prev_close - 1) * 100;
  return { pct, up: pct >= 0 };
}

function TickerStockTag({
  hit,
  onPickStock,
}: {
  hit: NewsStockHit;
  onPickStock?: (tsCode: string, name: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const [trend, setTrend] = useState<StockIntraday | null>(null);
  const [loadError, setLoadError] = useState(false);
  const hoverTimer = useRef<number | null>(null);

  const onEnter = () => {
    if (hoverTimer.current) window.clearTimeout(hoverTimer.current);
    hoverTimer.current = window.setTimeout(async () => {
      setOpen(true);
      const cached = trendCache.get(hit.ts_code);
      if (cached) {
        setTrend(cached);
        return;
      }
      try {
        const result = await getStockIntraday(hit.ts_code);
        trendCache.set(hit.ts_code, result);
        setTrend(result);
      } catch {
        setLoadError(true);
      }
    }, 250);
  };
  const onLeave = () => {
    if (hoverTimer.current) window.clearTimeout(hoverTimer.current);
    setOpen(false);
  };

  const summary = trend ? trendSummary(trend) : null;
  const up = summary?.up ?? true;
  const lineColor = up ? "#d84a4a" : "#168c7c";

  const W = 176;
  const H = 52;
  let linePath = "";
  let baselineY: number | null = null;
  if (trend && trend.minutes.length >= 2) {
    const prices = trend.minutes.map((m) => m.price);
    const lo = Math.min(...prices, trend.prev_close ?? Infinity);
    const hi = Math.max(...prices, trend.prev_close ?? -Infinity);
    const span = hi - lo || 1;
    baselineY = trend.prev_close != null ? H - 4 - ((trend.prev_close - lo) / span) * (H - 8) : null;
    linePath = prices
      .map((p, i) => {
        const x = (i / (prices.length - 1)) * (W - 8) + 4;
        const y = H - 4 - ((p - lo) / span) * (H - 8);
        return `${i === 0 ? "M" : "L"}${x.toFixed(1)},${y.toFixed(1)}`;
      })
      .join(" ");
  }

  return (
    <span className="ticker-stock-wrap">
      <button
        type="button"
        className="news-stock-tag"
        onMouseEnter={onEnter}
        onMouseLeave={onLeave}
        onClick={(event: ReactMouseEvent<HTMLButtonElement>) => {
          event.stopPropagation();
          onPickStock?.(hit.ts_code, hit.name);
        }}
        title={`${hit.name}（${hit.ts_code}）· 点击进个股复盘 · 悬停看分时`}
      >
        {hit.name} ↗
      </button>
      {open && (
        <span className="news-trend-pop" role="tooltip">
          <span className="news-trend-head">
            <b>{hit.name}</b>
            {summary?.pct != null && (
              <i style={{ color: lineColor }}>
                {summary.pct >= 0 ? "+" : ""}
                {summary.pct.toFixed(2)}%
              </i>
            )}
          </span>
          {trend && linePath ? (
            <svg width={W} height={H} viewBox={`0 0 ${W} ${H}`} aria-hidden="true">
              {baselineY != null && (
                <line x1="4" y1={baselineY} x2={W - 4} y2={baselineY} stroke="#c3ccd3" strokeDasharray="3 3" strokeWidth="1" />
              )}
              <path d={linePath} fill="none" stroke={lineColor} strokeWidth="1.4" strokeLinejoin="round" />
            </svg>
          ) : (
            <span className="news-trend-fallback">
              {loadError ? "分时获取失败" : trend ? "该日无分时数据" : "分时加载中…"}
            </span>
          )}
        </span>
      )}
    </span>
  );
}

function NewsTickerViewInner({
  items,
  sources,
  onPickStock,
  onPickSector,
}: {
  items: NewsItem[];
  sources: string[];
  onPickStock?: (tsCode: string, name: string) => void;
  /** 板块片点击：主页同页直达判词工作台（选中板块并滚到 #decision-workbench） */
  onPickSector?: (sector: string, family?: string | null) => void;
}) {
  const [sourceFilter, setSourceFilter] = useState<string | null>(null);
  const [flashOnly, setFlashOnly] = useState(false);
  const [visibleLimit, setVisibleLimit] = useState(250);

  const rows = useMemo(
    () => buildTickerItems(items, sourceFilter, flashOnly),
    [items, sourceFilter, flashOnly],
  );
  const visibleRows = useMemo(
    () => rows.slice(0, visibleLimit),
    [rows, visibleLimit],
  );
  const hiddenCount = rows.length - visibleRows.length;

  return (
    <div className="news-ticker">
      <div className="news-ticker-toolbar">
        <button
          type="button"
          className={`news-ticker-chip ${flashOnly ? "active" : ""}`}
          aria-pressed={flashOnly}
          onClick={() => setFlashOnly((v) => !v)}
          title="只看命中强信号词（降息/关税/涨停等）的红字电报"
        >
          只看红字
        </button>
        <span className="news-ticker-sources" role="group" aria-label="按来源筛选">
          <button
            type="button"
            className={`news-ticker-chip ${sourceFilter === null ? "active" : ""}`}
            onClick={() => setSourceFilter(null)}
          >
            全部来源
          </button>
          {sources.map((source) => (
            <button
              type="button"
              key={source}
              className={`news-ticker-chip ${sourceFilter === source ? "active" : ""}`}
              onClick={() => setSourceFilter((prev) => (prev === source ? null : source))}
            >
              {source}
            </button>
          ))}
        </span>
      </div>
      <div className="news-ticker-list">
        {visibleRows.map((item) => {
          const flash = isFlashItem(item);
          const color = SOURCE_COLORS[item.source] || "#666";
          return (
            <article key={`${item.source}-${item.timestamp}-${item.title}`} className={`news-ticker-row ${flash ? "is-flash" : ""}`}>
              <time className="news-ticker-time">{tickerTime(item.pub_date)}</time>
              <span className="news-ticker-source">
                <i className="news-dot" style={{ background: color }} />
                {item.source}
              </span>
              {(item.corroborating_sources?.length ?? 0) >= 2 && (
                <span
                  className="news-corroborate-badge"
                  title={`多源印证：${item.corroborating_sources!.join(" / ")}`}
                >
                  {item.corroborating_sources!.length}源印证
                </span>
              )}
              <p className={`news-ticker-title ${flash ? "is-flash" : ""}`}>{item.title}</p>
              {(item.board_hits?.length ?? 0) > 0 && (
                <span className="news-ticker-hits">
                  {(item.board_hits ?? []).map((hit: NewsBoardHit) => (
                    <button
                      type="button"
                      key={hit.board_code}
                      className="news-board-tag"
                      onClick={(event: ReactMouseEvent<HTMLButtonElement>) => {
                        event.stopPropagation();
                        // 与故事流同款动线：板块片 → 主页判词工作台选中该板块
                        // （本组件只挂在主页，同页 state 直达，2026-10-02 阶段 1
                        // 去整页刷新）
                        onPickSector?.(hit.sector, hit.family);
                      }}
                      title={`${hit.sector}（${hit.board_code}）· 东财编辑标注 · 点击进主线决策`}
                    >
                      {hit.sector} ↗
                    </button>
                  ))}
                </span>
              )}
              {(item.stock_hits?.length ?? 0) > 0 && (
                <span className="news-ticker-hits">
                  {(item.stock_hits ?? []).map((hit: NewsStockHit) => (
                    <TickerStockTag key={hit.ts_code} hit={hit} onPickStock={onPickStock} />
                  ))}
                </span>
              )}
            </article>
          );
        })}
        {hiddenCount > 0 && (
          <button
            type="button"
            className="news-load-more"
            onClick={() => setVisibleLimit((prev) => prev + 250)}
          >
            显示更早 {hiddenCount} 条电报
          </button>
        )}
      </div>
    </div>
  );
}

export default memo(NewsTickerViewInner);
