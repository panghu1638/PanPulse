"use client";

// 状态注记（2026-12-11 方案 A 拍板）：本组件已从 /intraday 挂载下线——页面零 import，
// 锚点 9 → 8（「节奏带」chip/数字键退场，热力/情绪前移）。两项唯一资产已迁出：
// 09:25 竞价留档条 + 竞价三榜 → AuctionArchiveStrip（纪律卡之后常驻，与竞价预演同槽互斥）；
// rhythm_summary 一句话导读与板块下钻 → IntradaySectorHeatmap。文件保留供存量纯函数单测
// （bandDirectionSignals / intradayKplBoards / defaultView 等）与回退——重新挂载需后端
// /market/intraday-state 传 include_band_timeline=true，请勿新增引用（参照 SectorTable / RoundChangeDigest 先例）。

import { memo, useCallback, useRef, useState, type ReactNode } from "react";
import type { IntradayAuctionBoardRow, IntradayCampSubgroupFlow, IntradaySectorCue, IntradayStateMonitor, IntradayStatePoint } from "@/types";
import { dynamicFlowStatus, rankDynamicMembers } from "@/lib/intradayDynamicRank";
import { downloadPngBlob, renderNodeToPngBlob } from "@/lib/exportPng";

// ---- 四档资金结构/个股贡献文本（原 shared.ts 下沉，本组件是唯一消费者）----
type TierFlowSource = {
  super_large_net_yi?: number | null;
  large_net_yi?: number | null;
  mid_net_yi?: number | null;
  small_net_yi?: number | null;
  window_super_large_net_yi?: number | null;
  window_large_net_yi?: number | null;
  window_mid_net_yi?: number | null;
  window_small_net_yi?: number | null;
};

/**
 * 四档资金结构文本："超大+122.2 大单+16.8 · 中小单-138.7"。
 * 主力净额 = 超大单 + 大单；中小单合并为散户对手盘。无数据返回 null。
 */
export function tierStructureText(
  source: TierFlowSource | null | undefined,
  mode: "window" | "cumulative" = "cumulative",
) {
  if (!source) return null;
  const superLarge = mode === "window" ? source.window_super_large_net_yi : source.super_large_net_yi;
  const large = mode === "window" ? source.window_large_net_yi : source.large_net_yi;
  const mid = mode === "window" ? source.window_mid_net_yi : source.mid_net_yi;
  const small = mode === "window" ? source.window_small_net_yi : source.small_net_yi;
  const retail = mid != null || small != null ? (mid ?? 0) + (small ?? 0) : null;
  const parts: string[] = [];
  if (superLarge != null) parts.push(`超大${flow(superLarge)}`);
  if (large != null) parts.push(`大单${flow(large)}`);
  if (retail != null) parts.push(`中小单${flow(retail)}`);
  return parts.length ? parts.join(" ") : null;
}


type StockLevelSource = {
  flow_yi?: number | null;
  window_flow_yi?: number | null;
  stock_level_flow_yi?: number | null;
  window_stock_level_flow_yi?: number | null;
  stock_level_unique_stocks?: number | null;
  stock_level_coverage?: number | null;
};

/**
 * 阵营/子组显示口径：有个股级并集净值（覆盖率达门槛后端才发布）优先用，
 * 否则回退板块级折扣口径。
 */
export function preferredFlow(entry: StockLevelSource | null | undefined) {
  if (!entry) return { flow: null as number | null | undefined, window: null as number | null | undefined, exact: false };
  if (entry.stock_level_flow_yi != null) {
    return {
      flow: entry.stock_level_flow_yi,
      window: entry.window_stock_level_flow_yi ?? null,
      exact: true,
    };
  }
  return { flow: entry.flow_yi, window: entry.window_flow_yi ?? null, exact: false };
}

/** 板块个股贡献文本："亨通光电+31.2 新易盛+18.2"；无数据返回 null */
export function contributorsText(
  contributors: Array<{ name: string; net_yi: number | null }> | null | undefined,
  limit = 2,
) {
  if (!contributors?.length) return null;
  return contributors.slice(0, limit)
    .map((c) => `${c.name}${c.net_yi == null ? "" : flow(c.net_yi)}`)
    .join(" ");
}

import { flow, signed } from "@/lib/format";
import { intradayWindowLabel } from "@/lib/intradaySession";

// 色带格两字短标签（2026-08-29 从单字密文改可读词：单字在色块里像被截断）
const STATE_GLYPHS: Record<string, string> = {
  broad_advance: "普涨",
  broad_decline: "普跌",
  defense_rotation: "防守",
  technology_rotation: "科技",
  structured_divergence: "分歧",
  mixed: "平衡",
};

function amount(value: number | null | undefined) {
  return value == null || Number.isNaN(value) ? "--" : `${value.toFixed(1)}亿`;
}

function bandStateClass(point: IntradayStatePoint) {
  if (point.missing) return point.gap_kind === "pending" ? "state-pending" : "state-missing";
  return `state-${STATE_GLYPHS[point.market_state] ? point.market_state : "mixed"}`;
}

function bandGlyph(point: IntradayStatePoint) {
  if (point.missing) return point.gap_kind === "pending" ? "待采" : "缺失";
  return STATE_GLYPHS[point.market_state] || "平衡";
}

function bandTitle(point: IntradayStatePoint, mode: "checkpoints" | "legacy_windows") {
  const time = intradayWindowLabel(point.snapshot_at, mode);
  if (point.missing) {
    return point.gap_kind === "pending"
      ? `${time}：正在等待固定时点采样`
      : `${time}：该时点未采集（当时后端未运行或数据源不可用）`;
  }
  const captured = point.captured_at?.slice(11, 19);
  return `${time}：${point.market_state_label}${captured ? ` · ${point.backfilled ? "补采" : "实采"}${captured}` : ""}`;
}

function CampSparkline({
  series,
  maxAbs,
  labels,
}: {
  series: Array<number | null>;
  maxAbs: number;
  labels: string[];
}) {
  if (series.length < 2 || maxAbs <= 0) return null;
  const barWidth = 4;
  const gap = 2;
  const height = 22;
  const mid = height / 2;
  const width = series.length * (barWidth + gap) - gap;
  // 最新一段全亮高亮：历史段降透明度，避免「整排灰条=图坏了」的观感
  const lastValueIndex = (() => {
    for (let i = series.length - 1; i >= 0; i -= 1) {
      if (series[i] != null) return i;
    }
    return -1;
  })();
  return (
    <svg className="intraday-camp-sparkline" width={width} height={height} aria-hidden="true">
      <line x1={0} x2={width} y1={mid} y2={mid} className="spark-axis" />
      {series.map((value, index) => {
        const x = index * (barWidth + gap);
        if (value == null) {
          return <rect key={index} x={x} y={mid - 0.5} width={barWidth} height={1} className="spark-none" />;
        }
        const magnitude = Math.max(1.5, Math.abs(value) / maxAbs * (mid - 1.5));
        const tone = value >= 0 ? "spark-up" : "spark-down";
        const recency = index === lastValueIndex
          ? "is-latest"
          : index === lastValueIndex - 1 ? "is-recent" : "";
        return (
          <g key={index}>
            <rect
              x={x}
              y={value >= 0 ? mid - magnitude : mid}
              width={barWidth}
              height={magnitude}
              rx={1}
              className={`${tone} ${recency}`.trim()}
            />
            <title>{`${labels[index] ?? `${index + 1}`}：段内主力${flow(value)}`}</title>
          </g>
        );
      })}
    </svg>
  );
}

function AuctionBoardList({
  title,
  sub,
  rows,
}: {
  title: string;
  sub: string;
  rows: IntradayAuctionBoardRow[];
}) {
  return (
    <div className="intraday-auction-board">
      <div className="intraday-auction-board-head"><strong>{title}</strong><small>{sub}</small></div>
      {rows.length === 0 ? (
        <em className="intraday-auction-board-empty">暂无</em>
      ) : rows.map((row) => (
        <span
          key={row.code}
          className="intraday-auction-board-row"
          title={`${row.name} ${row.code} · ${row.industry} · 竞价额 ${row.amount_yi.toFixed(2)}亿 · ${signed(row.pct_chg, 2)}`}
        >
          <b>{row.name}</b>
          <i className={row.pct_chg >= 0 ? "is-up" : "is-down"}>{signed(row.pct_chg, 2)}</i>
          <em>{row.amount_yi.toFixed(2)}亿</em>
        </span>
      ))}
    </div>
  );
}

function SectorControl({
  onSelect,
  sector,
  className,
  title,
  children,
}: {
  onSelect?: (sector: string, family?: string) => void;
  sector: string;
  className: string;
  title: string;
  children: ReactNode;
}) {
  if (!onSelect) {
    return <span className={`${className} is-static`} title={title}>{children}</span>;
  }
  return (
    <button type="button" className={className} onClick={() => onSelect(sector)} title={title}>
      {children}
    </button>
  );
}

function IntradayStateBand({
  data,
  loading,
  onSelect,
  tradeDate,
}: {
  data: IntradayStateMonitor | null;
  loading: boolean;
  onSelect?: (sector: string, family?: string) => void;
  tradeDate: string;
}) {
  const captureRef = useRef<HTMLDivElement>(null);
  const [exporting, setExporting] = useState(false);
  // html-to-image 对复杂 SVG/偶发字体加载失败并非小概率：静默失败会让用户
  // 以为导出成功了——失败时给可见反馈（8/23 审计#2）
  const [exportFailed, setExportFailed] = useState(false);
  // 阵营成员明细默认收起（2026-12-09 瘦身主包）：原「默认全开、逐个收起」的收起集合
  // 反转为展开集合 expandedCamps——初始为空，点「成员N ▸」才展开单个阵营，压缩全览纵高
  const [expandedCamps, setExpandedCamps] = useState<Set<string>>(new Set());
  // 竞价异动三榜默认收起（2026-12-09 瘦身主包）：9:30 前由 AuctionPreviewPanel 专职
  // 展示竞价个股，开盘后节奏带不再默认铺开 30 只竞价股；需要时点「展开 ▸」
  const [boardsCollapsed, setBoardsCollapsed] = useState(true);
  const toggleCampMembers = useCallback((camp: string) => {
    setExpandedCamps((prev) => {
      const next = new Set(prev);
      if (next.has(camp)) next.delete(camp);
      else next.add(camp);
      return next;
    });
  }, []);

  const handleExport = useCallback(async () => {
    const node = captureRef.current;
    if (!node || exporting) return;
    setExporting(true);
    setExportFailed(false);
    try {
      const blob = await renderNodeToPngBlob(node, {
        filter: (n) => !n.classList?.contains("intraday-export-btn"),
      });
      const stamp = data?.trade_date || tradeDate || "latest";
      downloadPngBlob(blob, `盘中节奏带_${stamp}`);
    } catch (err) {
      console.error("导出盘中节奏带 PNG 失败", err);
      setExportFailed(true);
    } finally {
      setExporting(false);
    }
  }, [data, exporting, tradeDate]);

  // 节奏带吃 30 分钟锯（2026-10-14 联审）：band_timeline 优先（后端从密网格
  // 聚合 8 锯 30 分钟带），fallback 到 timeline（兼容旧响应无 band_timeline）。
  // 资金曲线继续吃密 timeline 互不影响。
  const timeline = data?.band_timeline || data?.timeline || [];
  const timelineMode = data?.timeline_mode || "checkpoints";
  const pointLabel = (snapshotAt: string) => intradayWindowLabel(snapshotAt, timelineMode);
  const realPoints = timeline.filter((point) => !point.missing);
  const firstSnapshotAt = realPoints[0]?.snapshot_at || data?.latest_snapshot_at;
  const firstWindowLabel = firstSnapshotAt ? pointLabel(firstSnapshotAt) : "";
  const latestWindowLabel = data?.latest_snapshot_at ? pointLabel(data.latest_snapshot_at) : "";
  const recordedSpan = firstWindowLabel && latestWindowLabel
    ? `${firstWindowLabel} → ${latestWindowLabel}`
    : "等待首个快照";
  const latestPoint = realPoints.at(-1);
  const latestMinutes = latestPoint?.trading_minutes ?? (timelineMode === "legacy_windows" ? 30 : null);
  const intervalSuffix = (minutes: number | null | undefined) => minutes ? `/${minutes}m` : "";
  const auction = data?.auction_snapshot;
  const campWindowSeries = new Map<string, Array<number | null>>();
  for (const campEntry of data?.camp_flows || []) {
    campWindowSeries.set(
      campEntry.camp,
      timeline.map((point) => (
        point.missing ? null : point.camp_flows.find((c) => c.camp === campEntry.camp)?.window_flow_yi ?? null
      )),
    );
  }
  const sparkLabels = timeline.map((point) => pointLabel(point.snapshot_at));
  const sparkMaxAbs = Math.max(
    0,
    ...Array.from(campWindowSeries.values(), (series) => Math.max(0, ...series.map((v) => Math.abs(v ?? 0)))),
  );

  // 变化方向信号（2026-10-14 联审 D 案）：相邻实锚做差
  // 阵营净流趋势：最后两实锚同 camp window_flow_yi 差值
  const realTimeline = timeline.filter((p) => !p.missing && p.camp_flows?.length);
  const latestReal = realTimeline.at(-1);
  const prevReal = realTimeline.at(-2);
  const campDirection = (camp: string): CampFlowDelta => {
    if (!latestReal || !prevReal) return null;
    const cur = latestReal.camp_flows?.find((c) => c.camp === camp)?.window_flow_yi ?? null;
    const prev = prevReal.camp_flows?.find((c) => c.camp === camp)?.window_flow_yi ?? null;
    return campFlowDirection(cur, prev);
  };
  // 板块轮动：最后两实锚排位对比
  const latestRank = latestReal ? sectorRankMap(latestReal.rising, latestReal.falling) : new Map();
  const prevRank = prevReal ? sectorRankMap(prevReal.rising, prevReal.falling) : null;
  const rotationOf = (sector: string): SectorRotationState => {
    if (!latestRank.has(sector)) return null;
    if (!prevRank) return null; // 上段无数据不标
    return sectorRotationState(sector, latestRank.get(sector)!, prevRank.get(sector) ?? null);
  };

  const cueSubtext = (item: IntradaySectorCue) => {
    if (item.window_net_yi != null) {
      return `Δ${flow(item.window_net_yi)}${item.window_pct_chg == null ? "" : ` · ${signed(item.window_pct_chg, 1)}`} · ${item.state_label}`;
    }
    return `${item.state_label}${item.pct_chg == null ? "" : ` · ${signed(item.pct_chg, 1)}`}`;
  };
  const cueTitle = (item: IntradaySectorCue) => {
    const tiers = [
      tierStructureText(item, "window") ? `本段结构：${tierStructureText(item, "window")}` : "",
      tierStructureText(item) ? `全天结构：${tierStructureText(item)}` : "",
      item.flow_rate_pct != null ? `资金强度：净额/成交额 ${item.flow_rate_pct.toFixed(1)}%` : "",
      contributorsText(item.top_contributors, 3) ? `领涨贡献：${contributorsText(item.top_contributors, 3)}${item.flow_concentration_cr3 != null ? `（CR3 ${(item.flow_concentration_cr3 * 100).toFixed(0)}%）` : ""}` : "",
    ].filter(Boolean).join("；");
    return item.window_net_yi != null
      ? `${item.sector_display || item.sector}：本段主力${flow(item.window_net_yi)}，全天${flow(item.today_net_yi)}，现涨跌${signed(item.pct_chg, 1)}${tiers ? `；${tiers}` : ""}`
      : `${item.sector_display || item.sector}：${item.state_label}${tiers ? `；${tiers}` : ""}`;
  };
  const renderCueList = (items: IntradaySectorCue[], emptyLabel: string, total?: number) => (
    items.length > 0 ? (
      <div className="intraday-rhythm-cues">
        {items.map((item) => (
          <SectorControl
            key={`${item.sector}-${item.state}`}
            className="intraday-rhythm-cue"
            onSelect={(sector) => onSelect?.(sector, item.family)}
            sector={item.sector}
            title={cueTitle(item)}
          >
            <strong>{item.sector_display || item.sector}{sectorRotationBadge(rotationOf(item.sector)) && <i className={`intraday-sector-rotation ${rotationOf(item.sector) === "new" ? "is-new" : "is-weaken"}`} title={rotationOf(item.sector) === "new" ? "新进榜（上段未入前N）" : "排位下滑（较上段）"}>{sectorRotationBadge(rotationOf(item.sector))}</i>}</strong>
            <small>{cueSubtext(item)}</small>
          </SectorControl>
        ))}
        {total != null && total > items.length && (
          <em className="intraday-rhythm-more" title={`共${total}个，仅展示前${items.length}个`}>+{total - items.length}</em>
        )}
      </div>
    ) : <em className="intraday-rhythm-none">{emptyLabel}</em>
  );

  const campFlowClass = (campEntry: { flow_yi: number | null }) => (
    campEntry.flow_yi == null ? "" : campEntry.flow_yi >= 0 ? "is-up" : "is-down"
  );

  const methodLabel = (entry: { stock_level_flow_yi?: number | null; stock_level_unique_stocks?: number | null }) => (
    entry.stock_level_flow_yi != null
      ? `个股级精确（唯一个股${entry.stock_level_unique_stocks ?? "--"}只，成分重叠已去重）`
      : "板块级折扣口径（按排名折扣压低重叠）"
  );
  const subgroupFlowStatus = (entry: IntradayCampSubgroupFlow) => {
    const pref = preferredFlow(entry);
    if (pref.flow == null) return null;
    const reflow = entry.reflow_count || 0;
    const retreat = entry.retreat_count || 0;
    const total = entry.item_count || 0;
    if (pref.flow > 0 && reflow > retreat) {
      return {
        label: `回流${reflow}/${total}`,
        className: "is-reflow",
        title: `${reflow}个板块主动回流/持续流入，退潮${retreat}个。`,
      };
    }
    if (pref.flow < 0 && retreat > reflow) {
      return {
        label: `退潮${retreat}/${total}`,
        className: "is-retreat",
        title: `${retreat}个板块主动撤退/持续流出，回流${reflow}个。`,
      };
    }
    return {
      label: pref.flow >= 0 ? "流入" : "流出",
      className: pref.flow >= 0 ? "is-up" : "is-down",
      title: pref.flow >= 0 ? "资金净流入，板块状态尚未形成一致性。" : "资金净流出，板块状态尚未形成一致性。",
    };
  };

  const panelHead = (
    <div className="market-heat-panel-head compact">
      <div><h2>盘中节奏</h2><p>{timelineMode === "checkpoints" ? "固定时点扫描 · 竞价与连续资金分口径" : "历史窗口口径 · 原始记录保留"}</p></div>
      <div className="intraday-head-actions">
        <div className={`intraday-state-status ${data?.status || "waiting"}`}><strong>{data?.status_label || (loading ? "等待首个扫描时点" : "盘中状态暂不可用")}</strong><small>{latestWindowLabel || "--"} · {data?.recorded_point_count ?? data?.snapshot_count ?? 0}/{data?.expected_point_count ?? 9}个时点</small></div>
        <button type="button" className="intraday-export-btn" data-export-ignore="true" onClick={handleExport} disabled={!data || exporting} title="把色带与时间线表格单独导出为 PNG 图片">{exporting ? "导出中…" : "导出 PNG"}</button>
        {exportFailed && <small className="intraday-export-error" data-export-ignore="true" role="alert">导出失败，请重试</small>}
      </div>
    </div>
  );
  const panelBody = loading && !data ? (
    <div className="intraday-state-empty">正在记录首个盘中快照...</div>
  ) : data ? (
    <>
      {data.overall_change && (
        <div className="intraday-state-alert" role="status">
          <strong>总状态切换</strong>
          <span>{data.overall_change.from_label} → {data.overall_change.to_label}</span>
          <small>{data.latest_snapshot_at?.slice(11) || "--"}</small>
        </div>
      )}
      <div className="intraday-state-summary">
        <div><span>当前盘中判词</span><strong>{data.market_state_label}</strong><small>{data.market_conclusion}</small></div>
        <div><span>已记录时点</span><strong>{recordedSpan}</strong><small>{data.recorded_point_count ?? data.snapshot_count}/{data.expected_point_count ?? 9} 个固定时点{data.missing_count ? ` · 缺${data.missing_count}个` : ""} · {data.overall_change ? `${data.overall_change.from_label} → ${data.overall_change.to_label}` : "暂未发生总状态切换"}</small></div>
        <div><span>数据源</span><strong>{data.current_snapshot.status_label}</strong><small>THSDK竞价 · 东方财富连续资金 · {data.capture_poll_seconds ?? 5}秒扫描</small></div>
      </div>
      {data.rhythm_summary && (
        <div className="intraday-rhythm-summary" role="status">
          <span>全天节奏</span>
          <strong>{data.rhythm_summary}</strong>
        </div>
      )}
      {auction && (
        <div className={`intraday-auction-strip is-${auction.status}`} aria-label="09:25竞价快照">
          <div className="intraday-auction-time">
            <span>竞价</span>
            <strong>09:25</strong>
            <small>{auction.captured_at ? `${auction.backfilled ? "补采" : "实采"} ${auction.captured_at.slice(11, 19)}` : auction.status_label}</small>
          </div>
          {auction.status === "ready" || auction.status === "partial" ? (
            <>
              <div className="intraday-auction-metric"><span>竞价总额</span><strong>{amount(auction.total_amount_yi)}</strong><small>{auction.valid_count ?? 0}只</small></div>
              <div className={`intraday-auction-metric ${(auction.balance_yi ?? 0) >= 0 ? "is-up" : "is-down"}`}><span>{auction.sentiment_label || "竞价多空"}</span><strong>{flow(auction.balance_yi ?? null)}</strong><small>上涨{auction.up_count ?? 0} · 下跌{auction.down_count ?? 0}</small></div>
              <div className="intraday-auction-industries is-strong"><span>强势行业</span><div>{(auction.strong_industries || []).slice(0, 4).map((item) => <em key={item.industry}>{item.industry} {flow(item.balance_yi)}</em>)}</div></div>
              <div className="intraday-auction-industries is-weak"><span>弱势行业</span><div>{(auction.weak_industries || []).slice(0, 4).map((item) => <em key={item.industry}>{item.industry} {flow(item.balance_yi)}</em>)}</div></div>
            </>
          ) : <div className="intraday-auction-empty">{auction.detail || auction.status_label}</div>}
        </div>
      )}
      {auction?.boards && (auction.status === "ready" || auction.status === "partial") && (
        <div className="intraday-auction-boards" aria-label="竞价异动个股三榜">
          <div className="intraday-auction-boards-head">
            <span>竞价异动 · 个股三榜</span>
            <small>09:25 全A竞价 · 每榜前10</small>
            <button
              type="button"
              className={`intraday-auction-boards-toggle${boardsCollapsed ? " is-collapsed" : ""}`}
              onClick={() => setBoardsCollapsed((prev) => !prev)}
              title={boardsCollapsed ? "展开竞价异动三榜" : "收起竞价异动三榜（数据保留在09:25快照里）"}
              aria-expanded={!boardsCollapsed}
            >
              {boardsCollapsed ? "展开 ▸" : "收起 ▾"}
            </button>
          </div>
          {!boardsCollapsed && (
            <div className="intraday-auction-boards-grid">
              <AuctionBoardList title="抢筹榜" sub="高开 × 竞价额" rows={auction.boards.grab} />
              <AuctionBoardList title="高开榜" sub="竞价涨幅前列" rows={auction.boards.gap_up} />
              <AuctionBoardList title="低开风险榜" sub="竞价跌幅前列" rows={auction.boards.gap_down} />
            </div>
          )}
        </div>
      )}
      {timeline.length > 0 && (
        <div className="intraday-rhythm-band" aria-label="全天盘中状态色带">
          {timeline.map((point) => (
            <div key={point.snapshot_at} className={`intraday-band-seg ${bandStateClass(point)}`} title={bandTitle(point, timelineMode)}>
              <strong>{bandGlyph(point)}</strong>
              <small>{pointLabel(point.snapshot_at)}</small>
            </div>
          ))}
        </div>
      )}
      {data.camp_flows?.length > 0 && (
        <div className="intraday-camp-flows" aria-label="各阵营当日主力资金">
          {data.camp_flows.map((campEntry) => {
            const subgroups = campEntry.subgroups || [];
            const members = campEntry.members || [];
            const dynamicRanking = campEntry.camp === "emerging" ? rankDynamicMembers(members) : null;
            const campPref = preferredFlow(campEntry);
            return (
              <div
                key={campEntry.camp}
                className={`intraday-camp-group ${subgroups.length || members.length ? "has-details" : ""}`}
              >
                <span
                  className={`intraday-camp-flow ${campFlowClass({ flow_yi: campPref.flow ?? null })}`}
                  title={`${campEntry.camp_label}：全天${flow(campPref.flow ?? null)}，本段${campPref.window == null ? "--" : flow(campPref.window)}；口径：${methodLabel(campEntry)}${tierStructureText(campEntry) ? `；全天结构 ${tierStructureText(campEntry)}` : ""}${tierStructureText(campEntry, "window") ? `；本段结构 ${tierStructureText(campEntry, "window")}` : ""}；回流${campEntry.reflow_count} 退潮${campEntry.retreat_count} · ${campEntry.item_count}个板块`}
                >
                  <span className="intraday-camp-flow-label">{campEntry.camp_label}{campPref.exact ? <i className="intraday-exact-mark" title="个股级精确口径">精</i> : null}</span>
                  <strong>{campPref.flow == null ? "--" : flow(campPref.flow)}</strong>
                  {campPref.window != null && (
                    <em className={`intraday-camp-window ${campPref.window >= 0 ? "is-up" : "is-down"}`}>{flow(campPref.window)}{intervalSuffix(latestMinutes)}{campFlowArrow(campDirection(campEntry.camp)) && <b className={`intraday-camp-dir ${campDirection(campEntry.camp) === "up" ? "text-up" : "text-down"}`} title={campDirection(campEntry.camp) === "up" ? "净流增强（较上段）" : "净流收窄（较上段）"}>{campFlowArrow(campDirection(campEntry.camp))}</b>}</em>
                  )}
                  <CampSparkline series={campWindowSeries.get(campEntry.camp) || []} maxAbs={sparkMaxAbs} labels={sparkLabels} />
                  {members.length > 0 && (
                    <button
                      type="button"
                      className={`intraday-camp-toggle${expandedCamps.has(campEntry.camp) ? "" : " is-collapsed"}`}
                      onClick={() => toggleCampMembers(campEntry.camp)}
                      aria-expanded={expandedCamps.has(campEntry.camp)}
                      title={expandedCamps.has(campEntry.camp) ? `收起${campEntry.camp_label}成员明细（${members.length}板）` : `展开${campEntry.camp_label}成员明细（${members.length}板）`}
                    >
                      成员{members.length}{expandedCamps.has(campEntry.camp) ? " ▾" : " ▸"}
                    </button>
                  )}
                </span>
                {subgroups.length > 0 && (
                  <div className="intraday-camp-subgroups" aria-label={`${campEntry.camp_label}细分`}>
                    {subgroups.map((subgroup) => {
                      const subPref = preferredFlow(subgroup);
                      const subStatus = subgroupFlowStatus(subgroup);
                      return (
                        <span
                          key={subgroup.subgroup}
                          className={`intraday-camp-subgroup ${campFlowClass({ flow_yi: subPref.flow ?? null })}`}
                          title={`${subgroup.subgroup_label}：全天${subPref.flow == null ? "--" : flow(subPref.flow)}，本段${subPref.window == null ? "--" : flow(subPref.window)}；口径：${methodLabel(subgroup)}${tierStructureText(subgroup) ? `；全天结构 ${tierStructureText(subgroup)}` : ""}${tierStructureText(subgroup, "window") ? `；本段结构 ${tierStructureText(subgroup, "window")}` : ""}；${subgroup.item_count}个板块`}
                        >
                          <span className="intraday-camp-subgroup-name">
                            <b>{subgroup.subgroup_label}</b>
                            {subPref.exact ? <i className="intraday-exact-mark" title="个股级精确口径">精</i> : null}
                            {subStatus ? <i className={`intraday-camp-subgroup-state ${subStatus.className}`} title={subStatus.title}>{subStatus.label}</i> : null}
                          </span>
                          <strong>{subPref.flow == null ? "--" : flow(subPref.flow)}</strong>
                          {subPref.window != null && (
                            <em className={`intraday-camp-window ${subPref.window >= 0 ? "is-up" : "is-down"}`}>{flow(subPref.window)}{intervalSuffix(latestMinutes)}</em>
                          )}
                        </span>
                      );
                    })}
                  </div>
                )}
                {dynamicRanking && (dynamicRanking.inflows.length > 0 || dynamicRanking.outflows.length > 0) && (
                  <div className="intraday-dynamic-ranking" aria-label="动态新方向资金排名">
                    <div className="intraday-dynamic-ranking-head">
                      <strong>动态资金排名</strong>
                      <small>{dynamicRanking.basis === "window" ? `最近${latestMinutes ?? 30}分钟优先` : "首个基准点按全天累计"}</small>
                    </div>
                    <div className="intraday-dynamic-ranking-list is-inflow">
                      <span>本段流入</span>
                      {dynamicRanking.inflows.map((member) => {
                        const status = dynamicFlowStatus(member);
                        const rankingFlow = dynamicRanking.basis === "window" ? member.window_flow_yi : member.flow_yi;
                        return (
                          <SectorControl
                            key={member.member_key}
                            className={`intraday-dynamic-ranking-item is-up is-${status.key}`}
                            onSelect={onSelect}
                            sector={member.sector}
                            title={`${member.sector_display || member.sector}：本段${flow(rankingFlow ?? null)}，全天${flow(member.flow_yi)}；${status.label}`}
                          >
                            <span><strong>{member.sector_display || member.sector}</strong><small>{status.label} · 全天{flow(member.flow_yi)}</small></span>
                            <em>{flow(rankingFlow ?? null)}{dynamicRanking.basis === "window" ? intervalSuffix(latestMinutes) : ""}</em>
                          </SectorControl>
                        );
                      })}
                    </div>
                    <div className="intraday-dynamic-ranking-list is-outflow">
                      <span>本段流出</span>
                      {dynamicRanking.outflows.map((member) => {
                        const status = dynamicFlowStatus(member);
                        const rankingFlow = dynamicRanking.basis === "window" ? member.window_flow_yi : member.flow_yi;
                        return (
                          <SectorControl
                            key={member.member_key}
                            className={`intraday-dynamic-ranking-item is-down is-${status.key}`}
                            onSelect={onSelect}
                            sector={member.sector}
                            title={`${member.sector_display || member.sector}：本段${flow(rankingFlow ?? null)}，全天${flow(member.flow_yi)}；${status.label}`}
                          >
                            <span><strong>{member.sector_display || member.sector}</strong><small>{status.label} · 全天{flow(member.flow_yi)}</small></span>
                            <em>{flow(rankingFlow ?? null)}{dynamicRanking.basis === "window" ? intervalSuffix(latestMinutes) : ""}</em>
                          </SectorControl>
                        );
                      })}
                    </div>
                  </div>
                )}
                {members.length > 0 && expandedCamps.has(campEntry.camp) && (
                  <div className="intraday-camp-members" aria-label={`${campEntry.camp_label}真实成员`}>
                    {members.map((member) => {
                      const memberTiers = tierStructureText(member, "window");
                      const memberLeaders = contributorsText(member.top_contributors, 2);
                      return (
                        <SectorControl
                          key={member.member_key}
                          className={`intraday-camp-member ${campFlowClass(member)}`}
                          onSelect={onSelect}
                          sector={member.sector}
                          title={`${member.sector_display || member.sector}：累计${flow(member.flow_yi)}，本段${member.window_flow_yi == null ? "--" : flow(member.window_flow_yi)}，涨跌${signed(member.pct_chg, 1)} · ${member.state_label}${memberTiers ? `；本段结构 ${memberTiers}` : ""}${tierStructureText(member) ? `；全天结构 ${tierStructureText(member)}` : ""}${member.flow_rate_pct != null ? `；资金强度 ${member.flow_rate_pct.toFixed(1)}%` : ""}${contributorsText(member.top_contributors, 3) ? `；领涨贡献 ${contributorsText(member.top_contributors, 3)}` : ""}${member.flow_concentration_cr3 != null ? `（CR3 ${(member.flow_concentration_cr3 * 100).toFixed(0)}%）` : ""}`}
                        >
                          <span><strong>{member.sector_display || member.sector}</strong><small>{member.state_label}</small></span>
                          <span><strong>{flow(member.flow_yi)}</strong><em>{member.new_in_window ? "新入选" : member.window_flow_yi == null ? "--" : `${flow(member.window_flow_yi)}${intervalSuffix(latestMinutes)}`}</em></span>
                          {memberTiers && <small className="intraday-camp-member-tiers">{memberTiers}</small>}
                          {memberLeaders && <small className="intraday-camp-member-leaders">{memberLeaders}</small>}
                        </SectorControl>
                      );
                    })}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}
      {timeline.length > 0 ? (
        <div className="intraday-rhythm-table" aria-label="盘中节奏时间线">
          <div className="intraday-rhythm-grid intraday-rhythm-head" aria-hidden="true">
            <span>时点</span><span>本段资金走强</span><span>本段资金走弱</span><span>相对上一时点</span>
          </div>
          {timeline.map((point, index) => {
            if (point.missing) {
              return (
                <div key={point.snapshot_at} className="intraday-rhythm-grid intraday-rhythm-row is-missing">
                  <div className="intraday-rhythm-time">
                    <strong>{pointLabel(point.snapshot_at)}</strong>
                    <small>{point.market_state_label}</small>
                  </div>
                  <div className="intraday-rhythm-missing-cell">
                    {point.gap_kind === "pending"
                      ? "固定时点正在扫描，等待完整数据。"
                      : "该时点未采集：当时后端未运行或数据源不可用，缺口不参与状态比较。"}
                  </div>
                </div>
              );
            }
            const gapCompared = point.previous_snapshot_at
              && timeline[index - 1]
              && timeline[index - 1].snapshot_at !== point.previous_snapshot_at;
            return (
              <div key={point.snapshot_at} className="intraday-rhythm-grid intraday-rhythm-row">
                <div className="intraday-rhythm-time">
                  <strong>{pointLabel(point.snapshot_at)}</strong>
                  <small>{point.market_state_label}</small>
                  {point.captured_at && <small className="intraday-rhythm-captured">{point.backfilled ? "补采" : "实采"} {point.captured_at.slice(11, 19)}</small>}
                  {point.window_complete === false && <small className="intraday-rhythm-gapnote">相邻时点缺失 · 不计算资金差值</small>}
                  {!point.previous_snapshot_at && !point.missing && point.window_complete !== false && <small className="intraday-rhythm-gapnote">开盘首段 · 开盘起累计</small>}
                  {point.cue_basis === "daily" && <small className="intraday-rhythm-gapnote">旧快照 · 全天口径</small>}
                  {gapCompared && <small className="intraday-rhythm-gapnote">跨缺口，较 {point.previous_snapshot_at?.slice(11)}</small>}
                </div>
                <div className="intraday-rhythm-cell rising">{renderCueList(point.rising || [], "暂无明确资金走强", point.rising_total)}</div>
                <div className="intraday-rhythm-cell falling">{renderCueList(point.falling || [], "暂无明确资金走弱", point.falling_total)}</div>
                <div className="intraday-rhythm-cell changes">
                  {point.state_changes?.length ? (
                    <div className="intraday-rhythm-changes">
                      {point.state_changes.map((change) => (
                        <SectorControl
                          key={`${change.sector}-${change.to_label}`}
                          className={change.confirmation === "reverted" ? "is-reverted" : ""}
                          onSelect={onSelect}
                          sector={change.sector}
                          title={`${change.sector_display || change.sector}：${change.from_label} → ${change.to_label}${change.confirmation_label ? `（${change.confirmation_label}）` : ""}`}
                        >
                          <strong>{change.sector_display || change.sector}</strong>
                          <small>
                            {change.from_label} → {change.to_label}
                            {change.confirmation && change.confirmation !== "confirmed" && (
                              <i className={`intraday-change-tag tag-${change.confirmation}`}>{change.confirmation_label}</i>
                            )}
                          </small>
                        </SectorControl>
                      ))}
                      {point.state_changes_total != null && point.state_changes_total > point.state_changes.length && (
                        <em className="intraday-rhythm-more" title={`共${point.state_changes_total}个切换，仅展示前${point.state_changes.length}个`}>+{point.state_changes_total - point.state_changes.length}</em>
                      )}
                    </div>
                  ) : <em className="intraday-rhythm-none">无明确状态切换</em>}
                </div>
              </div>
            );
          })}
        </div>
      ) : (
        <div className="intraday-state-empty">{data.status === "historical_unavailable" ? "该历史日期没有盘中快照存档（早于上线日或当日后端未运行）。" : data.snapshot_count < 2 ? "已记录当前时点，下一固定时点后开始比较。" : "当前没有可展示的盘中节奏。"}</div>
      )}
      <div className="intraday-state-footnote">
        当前已记录 {data.recorded_point_count ?? data.snapshot_count}/{data.expected_point_count ?? 9} 个固定时点（竞价快照单列，不计入）。
        {data.missing_count ? ` 其中 ${data.missing_count} 个时点缺失。` : ""}
        状态变化仅统计相邻时点快照之间发生的切换，缺口不参与比较。
      </div>
    </>
  ) : null;

  return (
    <section id="intraday-rhythm" className="market-heat-panel intraday-state-band" aria-label="盘中节奏">
      <div className="intraday-capture-wrap" ref={captureRef}>
        {panelHead}
        {panelBody}
      </div>
    </section>
  );
}

export default memo(IntradayStateBand);

// ---- 变化方向信号（2026-10-14 联审定稿 D 案）：纯前端相邻 band 锚做差 ----

export type CampFlowDelta = "up" | "down" | null;

/** 阵营净流趋势箭头：本段-上段同 camp 的 window_flow_yi 差值方向。
 *  首段/上段缺失/上段无该 camp → null（无箭头）。 */
export function campFlowDirection(
  current: number | null | undefined,
  previous: number | null | undefined,
): CampFlowDelta {
  if (current == null || previous == null) return null;
  const delta = current - previous;
  if (delta > 0.01) return "up";
  if (delta < -0.01) return "down";
  return null; // 差值≈0 不显箭头
}

export function campFlowArrow(direction: CampFlowDelta): string {
  return direction === "up" ? "↑" : direction === "down" ? "↓" : "";
}

export type SectorRotationState = "new" | "hold" | "weaken" | null;

/** 板块轮动三态：本段排位 vs 上段排位。
 *  上段未入榜 → "new"（新进榜高亮）；排位持平或上升 → "hold"；
 *  排位下滑 → "weaken"；上段无数据段 → null（整体不标）。 */
export function sectorRotationState(
  sector: string,
  currentRank: number,
  previousRank: number | null,
): SectorRotationState {
  if (previousRank == null) return "new";
  if (currentRank <= previousRank) return "hold";
  return "weaken";
}

export function sectorRotationBadge(state: SectorRotationState): string {
  return state === "new" ? "↑新进" : state === "hold" ? "" : state === "weaken" ? "↓弱化" : "";
}

/** 从段点提取板块排位表：按 |window_net_yi| 降序。 */
export function sectorRankMap(
  rising: IntradaySectorCue[] | undefined,
  falling: IntradaySectorCue[] | undefined,
): Map<string, number> {
  const cues = [...(rising || []), ...(falling || [])]
    .filter((c) => c.window_net_yi != null)
    .sort((a, b) => Math.abs(b.window_net_yi!) - Math.abs(a.window_net_yi!));
  const map = new Map<string, number>();
  cues.forEach((c, i) => map.set(c.sector, i + 1));
  return map;
}
