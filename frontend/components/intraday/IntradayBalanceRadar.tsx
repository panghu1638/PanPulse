"use client";

import { memo, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { RefreshCw } from "lucide-react";
import { getIntradayBalanceDelta } from "@/lib/api";
import type { IntradayBalanceDeltaResponse, IntradayBalanceEvent } from "@/types";
import { flow, signed } from "@/lib/format";
import { hitTestBubble, renderBalanceCanvas } from "@/components/market-heat/balance/balanceCanvas";
import { BalanceForceEngine, type BubbleSimNode } from "@/components/market-heat/balance/balanceForce";
import {
  buildBalanceBubbles,
  buildBalanceScaleSummary,
  computeDeltaAxisScore,
  type BalanceBubbleDatum,
  type BalanceLayoutMode,
  type BalanceScopeMode,
  type BalanceSizeMode,
  type CampClusterSummary,
} from "@/components/market-heat/balance/balanceModel";

/**
 * 多空制衡 · 盘中特别版（IntradayBalanceRadar，2026-12-10）：
 * - 只读防守透镜：数据来自 /market/sector-balance-timeline?mode=intraday_delta（单次 JSON < 60KB），
 *   零新增外部请求；不渲染 classifyBalanceRegime 徽章（服从页首唯一总令），不触碰任何服务端闸链；
 * - 反诱多：右侧「脉冲/拉动 TOP3」固定标注「禁盲追」；tech_peak（盘中重绘率 58.3%）彻底不出事件条；
 * - 防打架：缓存键与主页原版 sector-balance-timeline:* 隔离，按快照版本分代，仅随 tradeDate /
 *   latestSnapshotAt 变化重拉（另附手动刷新）；
 * - fail-closed：行情降级帧诚实标注，Δ 一律不抹零；隐藏/卸载立即停仿真与 rAF。
 */

export type IntradayRadarView = "intraday_delta" | "pullback";

export const INTRADAY_RADAR_VIEW_OPTIONS: Array<{ value: IntradayRadarView; label: string; hint: string }> = [
  { value: "intraday_delta", label: "边际拉锯(近20m)", hint: "横轴=近 20 分钟净边际：左急撤压盘 / 右脉冲回流；尾迹=20 分钟净位移" },
  { value: "pullback", label: "峰值回落(防守)", hint: "按截至当前的峰谷回落与资金回吐纵向分层（盘中暂定，收盘前可能重绘）" },
];

const CANVAS_HEIGHT = 400;
/** 实时态下快照超过 2 个采集间隔未更新即视为滞后（10 分钟档 → 20 分钟） */
const STALE_AFTER_MIN = 20;
const NO_CLUSTERS: CampClusterSummary[] = [];

/**
 * 边际拉锯视图标签：已加载且有真实对比窗时反映实际窗口（10m/20m/30m，跨午休按交易槽位计），
 * 已加载但无对比帧时诚实标注「无对比窗」，未加载前用默认 20m 口径。
 */
export function resolveDeltaViewLabel(compareWindowMinutes: number | null): string {
  if (compareWindowMinutes == null) return "边际拉锯(近20m)";
  return compareWindowMinutes > 0 ? `边际拉锯(近${compareWindowMinutes}m)` : "边际拉锯(无对比窗)";
}

export interface IntradayBalanceRadarProps {
  tradeDate?: string | null;
  latestSnapshotAt?: string | null;
  isLive?: boolean;
}

export interface SnapshotFreshness {
  /** 截至 HH:MM · 对比前Xm · 实采/补采 */
  headline: string;
  elapsedText: string;
  elapsedMin: number | null;
  stale: boolean;
}

/** 把快照时点（+08:00 墙钟）解析为绝对时刻；非法返回 null。 */
export function parseSnapshotInstant(tradeDate: string | null | undefined, asOf: string): number | null {
  if (!tradeDate) return null;
  const ms = Date.parse(`${tradeDate}T${asOf}:00+08:00`);
  return Number.isFinite(ms) ? ms : null;
}

/**
 * 10 分钟快照时效条（纯函数）：nowMs 由 useEffect 计时器供给，首帧/SSR 恒为 null →
 * 渲染期不读时钟，不破 SSR 水合；非盘中（isLive=false）显示「收盘归档」而非距今分钟数。
 */
export function buildSnapshotFreshness(params: {
  tradeDate: string | null | undefined;
  asOf: string | null | undefined;
  compareWindowMinutes: number;
  backfilled: boolean;
  isLive: boolean;
  nowMs: number | null;
}): SnapshotFreshness {
  const { tradeDate, asOf, compareWindowMinutes, backfilled, isLive, nowMs } = params;
  const idle = { headline: "暂无有效板块快照", elapsedText: isLive ? "--" : "收盘归档", elapsedMin: null, stale: false };
  if (!asOf) return idle;
  const compareText = compareWindowMinutes > 0 ? `对比前${compareWindowMinutes}m` : "无对比帧";
  const headline = `截至 ${asOf} · ${compareText} · ${backfilled ? "补采" : "实采"}`;
  const pending = { headline, elapsedText: "--", elapsedMin: null, stale: false };
  if (!isLive) return { headline, elapsedText: "收盘归档", elapsedMin: null, stale: false };
  if (nowMs == null) return pending;
  const snapMs = parseSnapshotInstant(tradeDate, asOf);
  if (snapMs == null) return pending;
  const elapsedMin = Math.max(0, Math.floor((nowMs - snapMs) / 60_000));
  const elapsedText = elapsedMin < 60
    ? `距今 ${elapsedMin} 分`
    : `距今 ${Math.floor(elapsedMin / 60)} 小时 ${elapsedMin % 60} 分`;
  return { headline, elapsedText, elapsedMin, stale: elapsedMin > STALE_AFTER_MIN };
}

export interface IntradayScaleSummary {
  suppressTop3: BalanceBubbleDatum[];
  pullTop3: BalanceBubbleDatum[];
  suppressNetYi: number;
  pullNetYi: number;
  /** true=近 N 分钟边际口径；false=当日累计口径（峰值回落视图） */
  marginal: boolean;
}

/**
 * 顶部天平 TOP3（纯函数）：边际拉锯视图按近 20 分钟边际得分排（左=最急撤、右=最脉冲），
 * 峰值回落视图沿用主页 buildBalanceScaleSummary 的当日累计口径。无边际数据的板块不进榜。
 */
export function buildIntradayScaleSummary(bubbles: BalanceBubbleDatum[], view: IntradayRadarView): IntradayScaleSummary {
  if (view !== "intraday_delta") {
    const full = buildBalanceScaleSummary({ bubbles });
    return {
      suppressTop3: full.suppressTop3,
      pullTop3: full.pullTop3,
      suppressNetYi: full.suppressNetYi,
      pullNetYi: full.pullNetYi,
      marginal: false,
    };
  }
  const scored = bubbles
    .map((b) => ({ b, score: computeDeltaAxisScore(b) }))
    .filter((x): x is { b: BalanceBubbleDatum; score: number } => x.score != null);
  const suppress = scored.filter((x) => x.score < 0).sort((a, b) => a.score - b.score).map((x) => x.b);
  const pull = scored.filter((x) => x.score > 0).sort((a, b) => b.score - a.score).map((x) => x.b);
  const sum = (pick: (net: number) => boolean) => scored.reduce((acc, x) => {
    const net = x.b.deltaNetYi;
    return net != null && pick(net) ? acc + net : acc;
  }, 0);
  return {
    suppressTop3: suppress.slice(0, 3),
    pullTop3: pull.slice(0, 3),
    suppressNetYi: Number(sum((net) => net < 0).toFixed(1)),
    pullNetYi: Number(sum((net) => net > 0).toFixed(1)),
    marginal: true,
  };
}

/** Shadow 观测条文案：20m 全市场同步普吐（预注册 H-2026-12-10-a）。 */
export function describeSyncFade(metric: IntradayBalanceDeltaResponse["shadow_metrics"]["market_sync_fade_20m"]): string {
  if (metric.avg_delta_pct == null || metric.delta_market_net_yi == null || metric.sample_sectors == null) {
    return "样本不足（需 20m 对比窗且两帧公共纯行业板块 ≥10）";
  }
  return `${metric.triggered ? "触发" : "未触发"}（均Δ ${signed(metric.avg_delta_pct)} · 主力Δ ${flow(metric.delta_market_net_yi)} · 样本 ${metric.sample_sectors} 板）`;
}

/** Shadow 观测条文案：权重-成长撕裂度（预注册 H-2026-12-10-b）。 */
export function describeWeightTear(metric: IntradayBalanceDeltaResponse["shadow_metrics"]["weight_growth_tear"]): string {
  if (metric.tear_pct == null) return "缺档（行情降级 / 权重组或成长组为空）";
  const weightNet = metric.weight_net_yi != null ? ` · 权重主力 ${flow(metric.weight_net_yi)}` : "";
  return `${signed(metric.tear_pct)}（权重 ${signed(metric.weight_avg_pct)} / 成长 ${signed(metric.growth_avg_pct)}${weightNet}）`;
}

function deltaFlow(value: number | null | undefined): string {
  if (value == null || Number.isNaN(value)) return "Δ--";
  return `Δ${value > 0 ? "+" : ""}${value.toFixed(1)}亿`;
}

interface TooltipState {
  datum: BalanceBubbleDatum;
  x: number;
  y: number;
}

function IntradayBalanceRadar({ tradeDate = null, latestSnapshotAt = null, isLive = false }: IntradayBalanceRadarProps) {
  const [data, setData] = useState<IntradayBalanceDeltaResponse | null>(null);
  const [loading, setLoading] = useState<boolean>(false);
  const [error, setError] = useState<string>("");
  const [view, setView] = useState<IntradayRadarView>("intraday_delta");
  const [sizeMode, setSizeMode] = useState<BalanceSizeMode>("amount");
  const [scopeMode, setScopeMode] = useState<BalanceScopeMode>("pure_industry");
  const [canvasWidth, setCanvasWidth] = useState<number>(740);
  const [hoveredSector, setHoveredSector] = useState<string>("");
  const [tooltip, setTooltip] = useState<TooltipState | null>(null);
  const [nowMs, setNowMs] = useState<number | null>(null);

  const containerRef = useRef<HTMLDivElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const engineRef = useRef<BalanceForceEngine | null>(null);
  const nodesRef = useRef<BubbleSimNode[]>([]);
  const rafRef = useRef<number | null>(null);
  const warmupRef = useRef<boolean>(true);
  const loadSeqRef = useRef<number>(0);

  // 板块下钻深链与节奏带同形（/?sector=…#decision-workbench）：客户端导航零整页刷新，
  // 主页挂载 effect 读参选中判词板块并滚到工作台锚点
  const router = useRouter();
  const jumpToWorkbench = useCallback((sector: string) => {
    const params = new URLSearchParams({ sector });
    router.push(`/?${params.toString()}#decision-workbench`);
  }, [router]);

  const load = useCallback((force: boolean) => {
    const seq = loadSeqRef.current + 1;
    loadSeqRef.current = seq;
    setLoading(true);
    void getIntradayBalanceDelta(tradeDate || undefined, latestSnapshotAt || null, force)
      .then((res) => {
        if (seq !== loadSeqRef.current) return;
        setData(res);
        setError("");
      })
      .catch((err: unknown) => {
        if (seq !== loadSeqRef.current) return;
        setError((err as Error)?.message || "盘中制衡快照暂不可用");
      })
      .finally(() => {
        if (seq === loadSeqRef.current) setLoading(false);
      });
  }, [tradeDate, latestSnapshotAt]);

  // 仅随 tradeDate / latestSnapshotAt（经 load 依赖）重拉；换日立即清旧帧，同日换快照版本平滑过渡。
  // 手动刷新不走本 effect：按钮直接 load(true) 绕过 api 层 30s 内存缓存（此前经 refreshSeq 触发
  // 仍调 load(false)，30 秒内点刷新只会命中缓存——2026-12-10 终审返修）。
  useEffect(() => {
    warmupRef.current = true;
    setTooltip(null);
    setHoveredSector("");
    setData((prev) => (prev && tradeDate && prev.trade_date !== tradeDate ? null : prev));
    load(false);
    return () => {
      loadSeqRef.current += 1; // 作废在途响应，防异步换日残留
    };
  }, [load, tradeDate]);

  // 「距今 X 分」计时：只在 effect 里读时钟（30s 粒度），SSR 与首帧一致不破水合
  useEffect(() => {
    const tick = () => setNowMs(Date.now());
    tick();
    const timer = window.setInterval(tick, 30_000);
    return () => window.clearInterval(timer);
  }, []);

  // 容器宽度自适应
  useEffect(() => {
    const el = containerRef.current;
    if (!el) return undefined;
    const syncWidth = () => {
      const next = Math.max(320, Math.floor(el.clientWidth));
      setCanvasWidth((prev) => (Math.abs(prev - next) >= 4 ? next : prev));
    };
    syncWidth();
    if (typeof ResizeObserver === "undefined") return undefined;
    const observer = new ResizeObserver(syncWidth);
    observer.observe(el);
    return () => observer.disconnect();
  }, []);

  const latestFrame = data?.latest_frame ?? null;
  const isUnavailable = Boolean(data) && data?.status === "unavailable";
  const isQuoteDegraded = Boolean(latestFrame?.quote_degraded);
  const dataLoaded = data != null;
  const compareWindow = data?.compare_window_minutes ?? 0;
  const deltaViewLabel = resolveDeltaViewLabel(dataLoaded ? compareWindow : null);
  const layoutMode: BalanceLayoutMode = view === "intraday_delta" ? "intraday_delta" : "pullback";

  const { bubbles, filteredBroadCount, filteredDynamicCount, filteredOverlapCount } = useMemo(() => buildBalanceBubbles({
    frameItems: latestFrame?.items || [],
    decisionItems: [],
    visibleItems: [],
    group: "all",
    scope: scopeMode,
    sizeMode,
    colorMode: "pct_chg",
    quoteDegraded: isQuoteDegraded,
  }), [isQuoteDegraded, latestFrame, scopeMode, sizeMode]);

  const scale = useMemo(() => buildIntradayScaleSummary(bubbles, view), [bubbles, view]);
  const freshness = useMemo(() => buildSnapshotFreshness({
    tradeDate: data?.trade_date ?? tradeDate,
    asOf: data?.as_of ?? null,
    compareWindowMinutes: compareWindow,
    backfilled: Boolean(data?.backfilled),
    isLive,
    nowMs,
  }), [compareWindow, data?.as_of, data?.backfilled, data?.trade_date, isLive, nowMs, tradeDate]);

  const drawNow = useCallback(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    const dpr = typeof window !== "undefined" ? Math.min(window.devicePixelRatio || 1, 2) : 1;
    const targetW = Math.round(canvasWidth * dpr);
    const targetH = Math.round(CANVAS_HEIGHT * dpr);
    if (canvas.width !== targetW || canvas.height !== targetH) {
      canvas.width = targetW;
      canvas.height = targetH;
    }
    renderBalanceCanvas({
      ctx,
      width: canvasWidth,
      height: CANVAS_HEIGHT,
      dpr,
      nodes: nodesRef.current,
      mode: layoutMode,
      colorMode: "pct_chg",
      campClusters: NO_CLUSTERS,
      selectedSector: "",
      hoveredSector,
      hasGroupFilter: false,
      hideAbsorbingBadge: true,
      intradayCopy: true,
      showTrails: view === "intraday_delta",
      // 中轴标语按真实对比窗标注；未加载前沿用默认 20m，避免先闪「无对比窗」
      compareWindowMinutes: dataLoaded ? compareWindow : 20,
    });
  }, [canvasWidth, compareWindow, dataLoaded, hoveredSector, layoutMode, view]);

  const scheduleDraw = useCallback(() => {
    if (rafRef.current != null) return;
    if (typeof window === "undefined") return;
    rafRef.current = window.requestAnimationFrame(() => {
      rafRef.current = null;
      drawNow();
    });
  }, [drawNow]);

  // 力场仿真更新（冷启动 warmup，切换视图/快照帧平滑形变）
  useEffect(() => {
    if (!engineRef.current) engineRef.current = new BalanceForceEngine();
    const engine = engineRef.current;
    const useWarmup = warmupRef.current;
    warmupRef.current = false;
    engine.update({
      bubbles,
      mode: layoutMode,
      width: canvasWidth,
      height: CANVAS_HEIGHT,
      campClusters: NO_CLUSTERS,
      warmup: useWarmup,
      onTick: (nextNodes) => {
        nodesRef.current = nextNodes;
        scheduleDraw();
      },
    });
  }, [bubbles, canvasWidth, layoutMode, scheduleDraw]);

  useEffect(() => {
    scheduleDraw();
  }, [scheduleDraw]);

  // 页面隐藏 / 卸载：立即停仿真、取消 rAF（防切 Tab 性能回归）
  useEffect(() => {
    const cancel = () => {
      engineRef.current?.stop();
      if (rafRef.current != null) {
        window.cancelAnimationFrame(rafRef.current);
        rafRef.current = null;
      }
    };
    const handleVisibility = () => {
      if (document.hidden) cancel();
      else scheduleDraw();
    };
    document.addEventListener("visibilitychange", handleVisibility);
    return () => {
      document.removeEventListener("visibilitychange", handleVisibility);
      cancel();
    };
  }, [scheduleDraw]);

  const handlePointerMove = (event: React.MouseEvent<HTMLCanvasElement>) => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const rect = canvas.getBoundingClientRect();
    const x = event.clientX - rect.left;
    const y = event.clientY - rect.top;
    const hit = hitTestBubble(nodesRef.current, x, y);
    if (hit) {
      if (hoveredSector !== hit.sector) setHoveredSector(hit.sector);
      setTooltip({ datum: hit.datum, x, y });
    } else {
      if (hoveredSector) setHoveredSector("");
      setTooltip(null);
    }
  };

  const handlePointerLeave = () => {
    setHoveredSector("");
    setTooltip(null);
  };

  const handleCanvasClick = (event: React.MouseEvent<HTMLCanvasElement>) => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const rect = canvas.getBoundingClientRect();
    const hit = hitTestBubble(nodesRef.current, event.clientX - rect.left, event.clientY - rect.top);
    if (hit) jumpToWorkbench(hit.sector);
  };

  const totalBroadFiltered = Math.max(filteredBroadCount, data?.broad_concept_count ?? 0);
  const marginalWindowLabel = compareWindow > 0 ? `近${compareWindow}m` : "边际";
  const chipValue = scale.marginal
    ? (b: BalanceBubbleDatum) => deltaFlow(b.deltaNetYi)
    : (b: BalanceBubbleDatum) => flow(b.todayNetYi);
  const chipTitle = scale.marginal
    ? (b: BalanceBubbleDatum) => `${b.sectorDisplay}：Δ涨跌 ${signed(b.deltaPctChg)} / Δ主力 ${deltaFlow(b.deltaNetYi)}（对比 ${data?.compare_time ?? "--"}）`
    : (b: BalanceBubbleDatum) => `${b.sectorDisplay}：涨跌 ${b.hasQuote ? signed(b.pctChg) : "缺档"} / 累计主力 ${flow(b.todayNetYi)} / 回吐 ${b.flowGivebackYi.toFixed(1)}亿`;

  return (
    <div className="ibr-wrap" aria-label="盘中多空制衡雷达">
      {/* 顶部：急撤/压制 TOP3 · 10 分钟快照时效条 · 脉冲/拉动 TOP3（禁盲追）。不渲染总令徽章 */}
      <div className="ibr-scale-bar">
        <div className="balance-scale-side is-left">
          <span className="balance-scale-eyebrow">
            {scale.marginal ? `急撤/压制 TOP3（${marginalWindowLabel}）` : "压制 TOP3（当日累计）"}
          </span>
          <div className="balance-scale-chips">
            {scale.suppressTop3.length > 0 ? scale.suppressTop3.map((item) => (
              <button
                key={item.sector}
                type="button"
                className="balance-chip is-down"
                onClick={() => jumpToWorkbench(item.sector)}
                title={chipTitle(item)}
              >
                <span>{item.sectorDisplay}</span>
                <b>{chipValue(item)}</b>
              </button>
            )) : <em className="balance-chip-empty">暂无明显急撤</em>}
          </div>
        </div>

        <div className="ibr-freshness" role="status">
          <div className="ibr-freshness-head">
            <strong>{freshness.headline}</strong>
            <span className={freshness.stale ? "is-stale" : ""}>{freshness.elapsedText}</span>
          </div>
          <button
            type="button"
            className="ibr-refresh-btn"
            onClick={() => load(true)}
            disabled={loading}
            title="手动刷新盘中制衡增量"
          >
            <RefreshCw size={12} aria-hidden="true" className={loading ? "is-spinning" : ""} />
            <span>{loading ? "读取中" : "刷新"}</span>
          </button>
        </div>

        <div className="balance-scale-side is-right">
          <span className="balance-scale-eyebrow">
            {scale.marginal ? `脉冲/拉动 TOP3（${marginalWindowLabel}）· 禁盲追` : "拉动 TOP3（当日累计）· 禁盲追"}
          </span>
          <div className="balance-scale-chips">
            {scale.pullTop3.length > 0 ? scale.pullTop3.map((item) => (
              <button
                key={item.sector}
                type="button"
                className="balance-chip is-up"
                onClick={() => jumpToWorkbench(item.sector)}
                title={chipTitle(item)}
              >
                <span>{item.sectorDisplay}</span>
                <b>{chipValue(item)}</b>
              </button>
            )) : <em className="balance-chip-empty">暂无明显脉冲</em>}
          </div>
        </div>
      </div>

      {/* 精简控制条：2 视图 + 2 面积 + 2 口径 */}
      <div className="balance-controls ibr-controls">
        <div className="balance-control-group" role="tablist" aria-label="盘中制衡视图">
          {INTRADAY_RADAR_VIEW_OPTIONS.map((opt) => (
            <button
              key={opt.value}
              type="button"
              role="tab"
              aria-selected={view === opt.value}
              className={view === opt.value ? "active" : ""}
              onClick={() => setView(opt.value)}
              title={opt.hint}
            >
              {opt.value === "intraday_delta" ? deltaViewLabel : opt.label}
            </button>
          ))}
        </div>

        <div className="balance-control-sub">
          <div className="balance-seg" role="group" aria-label="气泡面积编码">
            <span className="balance-seg-label">面积</span>
            <button type="button" className={sizeMode === "amount" ? "active" : ""} onClick={() => setSizeMode("amount")}>
              成交额
            </button>
            <button type="button" className={sizeMode === "index_weight" ? "active" : ""} onClick={() => setSizeMode("index_weight")}>
              权重代理
            </button>
          </div>

          <div className="balance-seg" role="group" aria-label="板块口径">
            <button
              type="button"
              className={scopeMode === "pure_industry" ? "active" : ""}
              onClick={() => setScopeMode("pure_industry")}
              title="过滤宽概念与重叠动态概念，仅留核心行业与固定跟踪板块"
            >
              纯行业去重
            </button>
            <button
              type="button"
              className={scopeMode === "with_concepts" ? "active" : ""}
              onClick={() => setScopeMode("with_concepts")}
              title="纳入互联网金融、商业航天等核心主题概念，仍自动过滤回购计划/央国企改革等宽概念"
            >
              含核心概念
            </button>
          </div>
        </div>
      </div>

      {/* 低调只读 Shadow 观测条：只攒样本，不参与任何买卖/仓位/情绪判断 */}
      <div className="ibr-shadow-bar" aria-label="Shadow 观测（仅攒样本）">
        <b>Shadow观测 · 仅攒样本</b>
        {data ? (
          <>
            <span title="预注册 H-2026-12-10-a：两有效帧纯行业均涨跌边际 ≤ -0.6% 且全市场主力边际 ≤ -80 亿（仅 20m 对比窗）">
              20m全市场同步变动 {describeSyncFade(data.shadow_metrics.market_sync_fade_20m)}
            </span>
            <span title="预注册 H-2026-12-10-b：最新帧纯行业口径 权重基准板块均涨 − 非权重非避险板块均涨">
              权重-成长撕裂度 {describeWeightTear(data.shadow_metrics.weight_growth_tear)}
            </span>
          </>
        ) : <span>等待快照</span>}
      </div>

      {/* 诚实状态条（fail-closed：降级/缺档/补采一律显式标注，不插值不抹零） */}
      {(error || loading || isUnavailable || isQuoteDegraded || (data && compareWindow === 0 && !isUnavailable)
        || Boolean(data?.backfilled) || (data?.missing_times.length ?? 0) > 0) && (
        <div className="balance-status-strip ibr-status">
          {error && <span className="is-warn">盘中制衡接口降级（{error}）：不插值、不伪造边际。</span>}
          {!error && loading && <span>正在读取盘中制衡增量...</span>}
          {isUnavailable && <span className="is-warn">当日暂无有效板块快照（fail-closed：不插值、不伪造）。</span>}
          {isQuoteDegraded && latestFrame && (
            <span className="is-warn">
              {latestFrame.time} 板块行情字段缺档（fail-closed：涨跌与 Δ涨跌不渲染、不伪造 0%，仅资金边际可用）。
            </span>
          )}
          {data && compareWindow === 0 && !isUnavailable && !isQuoteDegraded && (
            <span className="is-warn">无可用对比帧：近 N 分钟边际缺档（不抹零、不画尾迹），仅示当日累计。</span>
          )}
          {Boolean(data?.backfilled) && <span className="is-warn">最新帧为补采快照（非实时采集，时点值以后补数据为准）。</span>}
          {(data?.missing_times.length ?? 0) > 0 && (
            <span className="is-warn">
              已过时点缺档 {data?.missing_times.length}/{data?.elapsed_frames ?? data?.total_frames} 档（fail-closed 不插值）。
            </span>
          )}
        </div>
      )}

      {/* 400px HiDPI Canvas 2D 力场画布 */}
      <div ref={containerRef} className="balance-canvas-stage ibr-stage">
        <canvas
          ref={canvasRef}
          className="balance-canvas"
          style={{ width: `${canvasWidth}px`, height: `${CANVAS_HEIGHT}px`, cursor: hoveredSector ? "pointer" : "default" }}
          onMouseMove={handlePointerMove}
          onMouseLeave={handlePointerLeave}
          onClick={handleCanvasClick}
          aria-label="盘中多空制衡力场画布"
        />

        {loading && bubbles.length === 0 && (
          <div className="balance-canvas-overlay">正在加载盘中制衡增量...</div>
        )}
        {isUnavailable && (
          <div className="balance-canvas-overlay is-missing" role="status">
            <strong>当日暂无有效板块快照（fail-closed）</strong>
            <span>10 分钟档板块资金快照尚未落库，不做插值伪造；可点「刷新」重试。</span>
          </div>
        )}
        {!isUnavailable && !loading && error && bubbles.length === 0 && (
          <div className="balance-canvas-overlay is-missing" role="status">
            <strong>盘中制衡接口暂不可用</strong>
            <span>{error}</span>
          </div>
        )}
        {!isUnavailable && !error && !loading && data && bubbles.length === 0 && (
          <div className="balance-canvas-overlay">当前口径下暂无可绘板块数据。</div>
        )}

        {tooltip && (
          <div
            className="balance-tooltip ibr-tooltip"
            style={{
              left: Math.min(canvasWidth - 250, Math.max(10, tooltip.x + 16)),
              top: Math.min(CANVAS_HEIGHT - 200, Math.max(10, tooltip.y - 12)),
            }}
          >
            <div className="balance-tooltip-head">
              <strong>{tooltip.datum.sectorDisplay}</strong>
              <span>{tooltip.datum.sideLabel}</span>
            </div>
            {/* 近 N 分钟边际：Δ涨跌 / Δ主力（无对比数据诚实「缺档」） */}
            <div className="ibr-tooltip-section">{marginalWindowLabel}边际（Δ涨跌 / Δ主力）</div>
            <div className="balance-tooltip-grid">
              <span>Δ涨跌</span>
              <b className={tooltip.datum.deltaPctChg == null ? "" : tooltip.datum.deltaPctChg >= 0 ? "text-up" : "text-down"}>
                {tooltip.datum.deltaPctChg != null ? signed(tooltip.datum.deltaPctChg) : "缺档"}
              </b>
              <span>Δ主力</span>
              <b className={(tooltip.datum.deltaNetYi ?? 0) >= 0 ? "text-up" : "text-down"}>{deltaFlow(tooltip.datum.deltaNetYi)}</b>
              <span>对比 {data?.compare_time ?? "--"}</span>
              <b>
                {tooltip.datum.prevPctChg != null ? signed(tooltip.datum.prevPctChg) : "--"}
                {" / "}
                {tooltip.datum.prevTodayNetYi != null ? flow(tooltip.datum.prevTodayNetYi) : "--"}
              </b>
            </div>
            {/* 当日累计：涨跌 / 峰值回落 / 累计主力 */}
            <div className="ibr-tooltip-section">当日累计（涨跌 / 峰值回落 / 累计主力）</div>
            <div className="balance-tooltip-grid">
              <span>涨跌</span>
              <b className={!tooltip.datum.hasQuote ? "" : tooltip.datum.pctChg >= 0 ? "text-up" : "text-down"}>
                {tooltip.datum.hasQuote ? signed(tooltip.datum.pctChg) : "缺档"}
              </b>
              <span>峰值回落</span>
              <b className={tooltip.datum.hasQuote && tooltip.datum.pullbackPct >= 0.8 ? "text-down" : ""}>
                {!tooltip.datum.hasQuote ? "--" : tooltip.datum.pullbackPct > 0 ? `-${tooltip.datum.pullbackPct.toFixed(2)}%` : "0.00%"}
                {tooltip.datum.hasQuote && tooltip.datum.peakTime ? ` @${tooltip.datum.peakTime}` : ""}
              </b>
              <span>累计主力</span>
              <b className={tooltip.datum.todayNetYi >= 0 ? "text-up" : "text-down"}>
                {flow(tooltip.datum.todayNetYi)}（{signed(tooltip.datum.flowRatePct)}）
              </b>
              <span>成交 / 广度</span>
              <b>
                {tooltip.datum.amountYi.toFixed(0)}亿 · {tooltip.datum.upRatio != null ? `${tooltip.datum.upRatio.toFixed(0)}%涨` : "--"}
              </b>
            </div>
            {tooltip.datum.isDivergent && <div className="balance-tooltip-alert">⚠ 价涨钱出（冲高兑现背离）</div>}
            {tooltip.datum.isHaven && <div className="balance-tooltip-haven">◌ 避险信号板块（Risk-Off 对冲观测）</div>}
            <div className="balance-tooltip-muted">点击气泡 → 判词工作台下钻（只读，不构成买点）</div>
          </div>
        )}
      </div>

      {/* 底部：因果事件 pills（仅主力穿零 / 炸板飙升）+ 图例（无「承」图例） */}
      <div className="ibr-footer">
        <div className="ibr-events" aria-label="盘中因果事件">
          <span className="balance-scale-eyebrow">因果事件</span>
          {(data?.events.length ?? 0) > 0 ? data?.events.map((ev: IntradayBalanceEvent) => (
            <span
              key={`${ev.kind}-${ev.time}`}
              className={`balance-inflection-pill ibr-event-pill kind-${ev.kind} ${ev.backfilled ? "is-backfilled" : ""}`}
              title={ev.detail}
            >
              <em>{ev.time}</em> {ev.label}
              {ev.backfilled ? <i>补采</i> : null}
            </span>
          )) : <em className="balance-chip-empty">{data ? "暂无主力穿零 / 炸板飙升事件" : "--"}</em>}
        </div>

        <div className="market-heat-quadrant-legend balance-legend ibr-legend" aria-label="盘中制衡力场图例">
          {view === "intraday_delta" && (
            <span title="尾迹从边际零轴（20 分钟前的基准位置）指向气泡当前位置：向左=近 20 分钟净撤压盘，向右=脉冲回流；长度与边际得分成正比">
              <i className="ibr-legend-trail" />尾迹=近20m净位移(左撤/右流)
            </span>
          )}
          <span title="外围虚线环=截至当前的盘中最高涨幅位置（盘中暂定，收盘前可能重绘）">
            <i className="balance-legend-ghost" />虚线外环=盘中峰值(回落)
          </span>
          <span title="猩红双环+背角标=价涨钱出（涨幅为红但主力显著净流出）">
            <i className="balance-legend-div">背</i>价涨钱出
          </span>
          <span title="琥珀虚线圈=避险信号板块">◌ 避险</span>
          <b>
            {bubbles.length} 板入场
            {totalBroadFiltered > 0 ? ` · 已滤 ${totalBroadFiltered} 宽概念` : ""}
            {filteredOverlapCount > 0 ? ` · 折叠 ${filteredOverlapCount} 重叠板` : ""}
            {scopeMode === "pure_industry" && filteredDynamicCount > 0 ? ` · 折叠 ${filteredDynamicCount} 动态概念` : ""}
          </b>
        </div>
      </div>
    </div>
  );
}

export default memo(IntradayBalanceRadar);
