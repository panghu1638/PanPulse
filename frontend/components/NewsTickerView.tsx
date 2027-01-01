"use client";

import { memo, useMemo, useRef, useState } from "react";
import type { MouseEvent as ReactMouseEvent } from "react";
import { getStockIntraday } from "@/lib/api";
import {
  buildTickerItems,
  formatCorroborationBadge,
  formatStockChipMeta,
  isBreakingItem,
  isFlashItem,
  sourceColorOf,
  tickerTime,
} from "@/lib/newsTicker";
import type { NewsItem, NewsStockHit, NewsBoardHit, NewsT0Filing, StockIntraday } from "@/types";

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
  referenceDate,
  onPickStock,
}: {
  hit: NewsStockHit;
  referenceDate?: string;
  onPickStock?: (tsCode: string, name: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const [trend, setTrend] = useState<StockIntraday | null>(null);
  const [loadError, setLoadError] = useState(false);
  const hoverTimer = useRef<number | null>(null);

  const meta = formatStockChipMeta(hit, referenceDate);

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

  const chipTitle = [
    `${hit.name}（${hit.ts_code}）`,
    meta.pctText ? `涨跌 ${meta.pctText}${meta.staleDateLabel ? `（${meta.staleDateLabel}收盘）` : ""}` : "",
    meta.streakLabel ? `身位 ${meta.streakLabel}` : "",
    "点击进个股复盘 · 悬停看分时",
  ].filter(Boolean).join(" · ");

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
        title={chipTitle}
      >
        <span>{hit.name}</span>
        {meta.pctText && (
          <span className={`news-stock-pct is-${meta.pctTone}`}>{meta.pctText}</span>
        )}
        {meta.streakLabel && (
          <span className="news-stock-streak">{meta.streakLabel}</span>
        )}
        <span>↗</span>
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

function TickerT0Filings({ filings }: { filings: NewsT0Filing[] }) {
  return (
    <div className="news-t0-filings news-t0-filings-ticker" aria-label="关联巨潮法定公告">
      {filings.map((filing) => (
        <div key={filing.id} className="news-t0-row">
          <span className="news-t0-badge">T0公告实锤</span>
          <span className="news-t0-time">{filing.pub_date ? filing.pub_date.slice(5, 16) : ""}</span>
          {(filing.risk_tags?.length ?? 0) > 0 && (
            <span className="news-t0-risk">{filing.risk_tags![0]}</span>
          )}
          <span className="news-t0-title" title={filing.detail || filing.title}>{filing.title}</span>
          {filing.url && (
            <a
              href={filing.url}
              target="_blank"
              rel="noopener noreferrer"
              className="news-t0-link"
              onClick={(e) => e.stopPropagation()}
            >
              公告 PDF ↗
            </a>
          )}
        </div>
      ))}
    </div>
  );
}

function NewsTickerViewInner({
  items,
  sources,
  referenceDate,
  onPickStock,
  onPickSector,
}: {
  items: NewsItem[];
  sources: string[];
  referenceDate?: string;
  onPickStock?: (tsCode: string, name: string) => void;
  /** 板块片点击：主页同页直达判词工作台（选中板块并滚到 #decision-workbench） */
  onPickSector?: (sector: string, family?: string | null) => void;
}) {
  const [sourceFilter, setSourceFilter] = useState<string | null>(null);
  const [flashOnly, setFlashOnly] = useState(false);
  const [t0Only, setT0Only] = useState(false);
  const [corroboratedOnly, setCorroboratedOnly] = useState(false);
  const [stocksOnly, setStocksOnly] = useState(false);
  const [visibleLimit, setVisibleLimit] = useState(250);
  const [expandedRows, setExpandedRows] = useState<Record<string, boolean>>({});

  const rows = useMemo(
    () => buildTickerItems(items, sourceFilter, flashOnly, { t0Only, corroboratedOnly, stocksOnly }),
    [items, sourceFilter, flashOnly, t0Only, corroboratedOnly, stocksOnly],
  );
  const visibleRows = useMemo(
    () => rows.slice(0, visibleLimit),
    [rows, visibleLimit],
  );
  const hiddenCount = rows.length - visibleRows.length;
  const hasAnyQuickFilter = Boolean(sourceFilter || flashOnly || t0Only || corroboratedOnly || stocksOnly);

  const toggleRow = (rowKey: string) => {
    setExpandedRows((prev) => ({ ...prev, [rowKey]: !prev[rowKey] }));
  };

  return (
    <div className="news-ticker">
      <div className="news-ticker-toolbar">
        <span className="news-ticker-quick" role="group" aria-label="实战快筛">
          <button
            type="button"
            className={`news-ticker-chip ${flashOnly ? "active" : ""}`}
            aria-pressed={flashOnly}
            onClick={() => setFlashOnly((v) => !v)}
            title="只看原生红标重要快讯或命中强信号词的电报"
          >
            只看红字
          </button>
          <button
            type="button"
            className={`news-ticker-chip ${t0Only ? "active" : ""}`}
            aria-pressed={t0Only}
            onClick={() => setT0Only((v) => !v)}
            title="只看巨潮法定公告及已挂载 T0 实锤的快讯"
          >
            仅看T0公告
          </button>
          <button
            type="button"
            className={`news-ticker-chip ${corroboratedOnly ? "active" : ""}`}
            aria-pressed={corroboratedOnly}
            onClick={() => setCorroboratedOnly((v) => !v)}
            title="只看 2 家及以上独立信源交叉印证的事件"
          >
            仅看多源印证
          </button>
          <button
            type="button"
            className={`news-ticker-chip ${stocksOnly ? "active" : ""}`}
            aria-pressed={stocksOnly}
            onClick={() => setStocksOnly((v) => !v)}
            title="只看直接点名 A 股标的的快讯"
          >
            仅看关联个股
          </button>
        </span>
        <span className="news-ticker-divider" aria-hidden="true" />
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
        {hasAnyQuickFilter && (
          <span className="news-ticker-match-count">
            {rows.length} / {items.length} 条
          </span>
        )}
      </div>
      <div className="news-ticker-list">
        {visibleRows.length === 0 && (
          <div className="news-empty">当前筛选条件下暂无电报</div>
        )}
        {visibleRows.map((item) => {
          const rowKey = `${item.id ?? ""}-${item.source}-${item.timestamp}-${item.title}`;
          const flash = isFlashItem(item);
          const breaking = isBreakingItem(item);
          const color = sourceColorOf(item.source);
          const corr = formatCorroborationBadge(item);
          const displayDetail = item.detail || item.provenance || "";
          const canExpand = Boolean(displayDetail || item.url || (item.corroborating_sources?.length ?? 0) >= 2);
          const isExpanded = Boolean(expandedRows[rowKey]);
          const riskTag = item.risk_tags?.[0];
          return (
            <article
              key={rowKey}
              className={`news-ticker-row ${flash ? "is-flash" : ""} ${canExpand ? "is-expandable" : ""} ${isExpanded ? "is-expanded" : ""}`}
              onClick={() => canExpand && toggleRow(rowKey)}
            >
              <time className="news-ticker-time">{tickerTime(item.pub_date)}</time>
              <span className="news-ticker-source">
                <i className="news-dot" style={{ background: color }} />
                {item.source}
              </span>
              {item.source_tier === "T0" && (
                <span className="news-t0-badge">T0实锤</span>
              )}
              {breaking && (
                <span className="news-breaking-badge">特级突发</span>
              )}
              {riskTag && (
                <span className="news-t0-risk" title={`风险标签：${item.risk_tags!.join(" / ")}`}>
                  {riskTag}
                </span>
              )}
              {corr && (
                <span className="news-corroborate-badge" title={corr.title}>
                  {corr.label}
                </span>
              )}
              <p className={`news-ticker-title ${flash ? "is-flash" : ""}`}>
                {item.title}
                {displayDetail && !isExpanded && (
                  <span className="news-ticker-more-hint" aria-hidden="true"> · 详情</span>
                )}
                {item.source_tier === "T0" && item.url && (
                  <a
                    href={item.url}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="news-t0-link news-t0-inline-link"
                    onClick={(e) => e.stopPropagation()}
                  >
                    公告 PDF ↗
                  </a>
                )}
              </p>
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
                    <TickerStockTag key={hit.ts_code} hit={hit} referenceDate={referenceDate} onPickStock={onPickStock} />
                  ))}
                </span>
              )}
              {isExpanded && (
                <div className="news-ticker-expand" onClick={(e) => e.stopPropagation()}>
                  {displayDetail && <p className="news-ticker-expand-body">{displayDetail}</p>}
                  <div className="news-ticker-expand-meta">
                    <span className="news-category-tag">{item.category}</span>
                    {(item.corroborating_sources?.length ?? 0) >= 2 && (
                      <span className="news-ticker-expand-sources">
                        印证信源：{item.corroborating_sources!.join(" / ")}
                      </span>
                    )}
                    {item.url && (
                      <a
                        href={item.url}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="news-t0-link"
                      >
                        {item.source_tier === "T0" ? "打开公告 PDF ↗" : "查看原文 ↗"}
                      </a>
                    )}
                  </div>
                </div>
              )}
              {(item.t0_filings?.length ?? 0) > 0 && (
                <TickerT0Filings filings={item.t0_filings!} />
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
