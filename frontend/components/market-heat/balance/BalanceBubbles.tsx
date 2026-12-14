"use client";

import { memo, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Pause, Play } from "lucide-react";
import { getSectorBalanceTimeline } from "@/lib/api";
import type { SectorBalanceTimelineResponse, StyleIndexComparison } from "@/types";
import { flow, groupLabels, signed, type DecisionItem, type Group } from "../shared";
import { hitTestBubble, renderBalanceCanvas } from "./balanceCanvas";
import { BalanceForceEngine, type BubbleSimNode } from "./balanceForce";
import {
  BALANCE_COLOR_OPTIONS,
  BALANCE_LAYOUT_OPTIONS,
  BALANCE_SIZE_OPTIONS,
  buildBalanceBubbles,
  buildBalanceScaleSummary,
  buildCampClusters,
  buildStaticFallbackFrame,
  classifyBalanceRegime,
  resolveDefaultFrameIndex,
  type BalanceBubbleDatum,
  type BalanceColorMode,
  type BalanceLayoutMode,
  type BalanceScopeMode,
  type BalanceSizeMode,
} from "./balanceModel";

interface BalanceBubblesProps {
  decisionItems: DecisionItem[];
  visibleItems: DecisionItem[];
  selectedSector: string;
  group: Group;
  reviewDate?: string;
  marketAmountYi?: number | null;
  marketAmountChangePct?: number | null;
  styleIndexes?: StyleIndexComparison[];
  onSelect: (sector: string) => void;
  onSelectBubble?: (bubble: BalanceBubbleDatum | null) => void;
}

interface TooltipState {
  datum: BalanceBubbleDatum;
  x: number;
  y: number;
}

const CANVAS_HEIGHT = 460;

function BalanceBubbles({
  decisionItems,
  visibleItems,
  selectedSector,
  group,
  reviewDate,
  marketAmountYi = null,
  marketAmountChangePct = null,
  styleIndexes,
  onSelect,
  onSelectBubble,
}: BalanceBubblesProps) {
  const [layoutMode, setLayoutMode] = useState<BalanceLayoutMode>("tug");
  const [sizeMode, setSizeMode] = useState<BalanceSizeMode>("amount");
  const [colorMode, setColorMode] = useState<BalanceColorMode>("pct_chg");
  const [scopeMode, setScopeMode] = useState<BalanceScopeMode>("pure_industry");

  const [timeline, setTimeline] = useState<SectorBalanceTimelineResponse | null>(null);
  const [timelineLoading, setTimelineLoading] = useState<boolean>(false);
  const [timelineError, setTimelineError] = useState<string>("");

  const [frameIndex, setFrameIndex] = useState<number>(0);
  const [playing, setPlaying] = useState<boolean>(false);
  const [playSpeed, setPlaySpeed] = useState<1 | 2>(1);

  const [canvasWidth, setCanvasWidth] = useState<number>(740);
  const [hoveredSector, setHoveredSector] = useState<string>("");
  const [tooltip, setTooltip] = useState<TooltipState | null>(null);

  const containerRef = useRef<HTMLDivElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const engineRef = useRef<BalanceForceEngine | null>(null);
  const nodesRef = useRef<BubbleSimNode[]>([]);
  const rafRef = useRef<number | null>(null);
  const warmupRef = useRef<boolean>(true);

  // 拉取 26 档只读本地聚合时序（reviewDate 变化时立即清旧帧，防异步换日残留上一日画布）
  useEffect(() => {
    let cancelled = false;
    setTimeline(null);
    setTimelineLoading(true);
    setTimelineError("");
    setPlaying(false);
    setTooltip(null);
    setHoveredSector("");
    warmupRef.current = true;

    void getSectorBalanceTimeline(reviewDate || undefined)
      .then((res) => {
        if (cancelled) return;
        setTimeline(res);
        setFrameIndex(resolveDefaultFrameIndex(res));
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        setTimeline(null);
        setTimelineError((err as Error)?.message || "分时制衡快照暂不可用");
      })
      .finally(() => {
        if (!cancelled) setTimelineLoading(false);
      });

    return () => {
      cancelled = true;
    };
  }, [reviewDate]);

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

  const hasLiveTimeline = Boolean(timeline && timeline.available_frames > 0 && timeline.frames.length > 0);
  const defaultFrameIdx = useMemo(() => resolveDefaultFrameIndex(timeline), [timeline]);
  const maxPlayableIndex = useMemo(() => {
    if (!hasLiveTimeline || !timeline) return 0;
    for (let i = timeline.frames.length - 1; i >= 0; i -= 1) {
      if (!timeline.frames[i].future) return i;
    }
    return timeline.frames.length - 1;
  }, [hasLiveTimeline, timeline]);

  const safeFrameIndex = hasLiveTimeline
    ? Math.max(0, Math.min(frameIndex, maxPlayableIndex))
    : 0;

  const activeFrame = useMemo(() => {
    if (hasLiveTimeline && timeline) {
      return timeline.frames[safeFrameIndex];
    }
    return buildStaticFallbackFrame(decisionItems);
  }, [decisionItems, hasLiveTimeline, safeFrameIndex, timeline]);

  const isReplayMode = hasLiveTimeline && safeFrameIndex !== defaultFrameIdx;
  const isMissingFrame = hasLiveTimeline && Boolean(activeFrame?.missing);
  const isQuoteDegradedFrame = hasLiveTimeline && Boolean(activeFrame?.quote_degraded);

  const {
    bubbles,
    filteredBroadCount,
    filteredDynamicCount,
    filteredOverlapCount,
    unmatchedWorkbenchCount,
  } = useMemo(() => buildBalanceBubbles({
    frameItems: activeFrame?.missing || activeFrame?.future ? [] : (activeFrame?.items || []),
    decisionItems,
    visibleItems,
    group,
    scope: scopeMode,
    sizeMode,
    colorMode,
    quoteDegraded: isQuoteDegradedFrame,
  }), [activeFrame, colorMode, decisionItems, group, isQuoteDegradedFrame, scopeMode, sizeMode, visibleItems]);

  // 同步当前选中气泡给右侧 SelectedSector（子行业/动态板不在判词表时提供真实资金实况卡）
  useEffect(() => {
    if (!onSelectBubble) return;
    const hit = bubbles.find((b) => b.sector === selectedSector) || null;
    onSelectBubble(hit);
  }, [bubbles, onSelectBubble, selectedSector]);

  const matchedGroupCount = useMemo(
    () => bubbles.filter((b) => b.matchesGroup).length,
    [bubbles],
  );

  // 顶部天平条与右上角诊断始终基于全口径 bubbles（不受 group 透镜扭曲）
  const scaleSummary = useMemo(() => buildBalanceScaleSummary({
    bubbles,
    marketAmountYi,
    marketAmountChangePct,
    styleIndexes,
  }), [bubbles, marketAmountChangePct, marketAmountYi, styleIndexes]);

  const diagnosis = useMemo(() => classifyBalanceRegime({
    bubbles,
    marketAmountChangePct,
    styleIndexes,
    brokenCount: activeFrame?.broken_count ?? null,
    quoteDegraded: isQuoteDegradedFrame,
    // 2026-12-10 同族修复：回放时点帧不混用全日量能/剪刀差归类（传 null 会误命中增量共振分支）
    isReplayFrame: isReplayMode,
  }), [activeFrame?.broken_count, bubbles, isQuoteDegradedFrame, isReplayMode, marketAmountChangePct, styleIndexes]);

  const campClusters = useMemo(
    () => buildCampClusters(bubbles, canvasWidth, CANVAS_HEIGHT),
    [bubbles, canvasWidth],
  );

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
      colorMode,
      campClusters,
      selectedSector,
      hoveredSector,
      hasGroupFilter: group !== "all",
    });
  }, [campClusters, canvasWidth, colorMode, group, hoveredSector, layoutMode, selectedSector]);

  const scheduleDraw = useCallback(() => {
    if (rafRef.current != null) return;
    if (typeof window === "undefined") return;
    rafRef.current = window.requestAnimationFrame(() => {
      rafRef.current = null;
      drawNow();
    });
  }, [drawNow]);

  // 力场仿真更新（冷启动 warmup=true，切换布局/时间帧走平滑形变）
  useEffect(() => {
    if (!engineRef.current) {
      engineRef.current = new BalanceForceEngine();
    }
    const engine = engineRef.current;
    const useWarmup = warmupRef.current;
    warmupRef.current = false;

    engine.update({
      bubbles,
      mode: layoutMode,
      width: canvasWidth,
      height: CANVAS_HEIGHT,
      campClusters,
      warmup: useWarmup,
      onTick: (nextNodes) => {
        nodesRef.current = nextNodes;
        scheduleDraw();
      },
    });
  }, [bubbles, campClusters, canvasWidth, layoutMode, scheduleDraw]);

  // 选中/悬停/填色变化时立刻重绘（不重启仿真）
  useEffect(() => {
    scheduleDraw();
  }, [colorMode, group, hoveredSector, scheduleDraw, selectedSector]);

  // 卸载或页面隐藏时立即停止仿真、取消 rAF、暂停播放（防切 Tab 性能回归）
  useEffect(() => {
    const handleVisibility = () => {
      if (document.hidden) {
        engineRef.current?.stop();
        if (rafRef.current != null) {
          window.cancelAnimationFrame(rafRef.current);
          rafRef.current = null;
        }
        setPlaying(false);
      }
    };
    document.addEventListener("visibilitychange", handleVisibility);
    return () => {
      document.removeEventListener("visibilitychange", handleVisibility);
      engineRef.current?.stop();
      if (rafRef.current != null) {
        window.cancelAnimationFrame(rafRef.current);
        rafRef.current = null;
      }
    };
  }, []);

  // 26 档分时自动播放（遇缺档诚实定格显示水印，不静默跳过；止步于当前已过时点）
  useEffect(() => {
    if (!playing || !hasLiveTimeline || !timeline) return undefined;
    const intervalMs = playSpeed === 2 ? 600 : 1100;
    const timer = window.setInterval(() => {
      setFrameIndex((prev) => {
        if (prev >= maxPlayableIndex) {
          setPlaying(false);
          return prev;
        }
        return prev + 1;
      });
    }, intervalMs);
    return () => window.clearInterval(timer);
  }, [hasLiveTimeline, maxPlayableIndex, playSpeed, playing, timeline]);

  const handleTogglePlay = () => {
    if (!hasLiveTimeline || !timeline) return;
    if (!playing && safeFrameIndex >= maxPlayableIndex) {
      setFrameIndex(0);
    }
    setPlaying((p) => !p);
  };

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
    if (hit) onSelect(hit.sector);
  };

  const inflectionByTime = useMemo(() => {
    const map = new Map<string, { label: string; detail: string; kind: string }>();
    for (const inf of timeline?.inflections || []) {
      if (!map.has(inf.time)) map.set(inf.time, inf);
    }
    return map;
  }, [timeline?.inflections]);

  const totalBroadFiltered = Math.max(filteredBroadCount, timeline?.broad_concept_count ?? 0);

  return (
    <div className="balance-bubbles-wrap" aria-label="板块多空制衡力场">
      {/* 顶部制衡天平条 + 右上角只读诊断标签 */}
      <div className="balance-scale-bar">
        <div className="balance-scale-side is-left">
          <span className="balance-scale-eyebrow">压制 TOP3</span>
          <div className="balance-scale-chips">
            {scaleSummary.suppressTop3.length > 0 ? scaleSummary.suppressTop3.map((item) => (
              <button
                key={item.sector}
                type="button"
                className={`balance-chip is-down ${selectedSector === item.sector ? "selected" : ""}`}
                onClick={() => onSelect(item.sector)}
                title={`${item.sectorDisplay}：涨跌 ${signed(item.pctChg)} / 主力 ${flow(item.todayNetYi)} / 回吐 ${item.flowGivebackYi.toFixed(1)}亿`}
              >
                <span>{item.sectorDisplay}</span>
                <b>{flow(item.todayNetYi)}</b>
              </button>
            )) : <em className="balance-chip-empty">暂无明显压盘</em>}
          </div>
        </div>

        <div className="balance-scale-center">
          <div className="balance-scale-metrics">
            <span>
              {isReplayMode ? "全日量能" : "量能"} <b>{scaleSummary.amountYi != null ? `${Math.round(scaleSummary.amountYi).toLocaleString()}亿` : "--"}</b>
              {scaleSummary.amountChangePct != null && (
                <em className={scaleSummary.amountChangePct >= 0 ? "text-up" : "text-down"}>
                  {signed(scaleSummary.amountChangePct)}
                </em>
              )}
            </span>
            <span className="balance-scale-divider">·</span>
            {/* 回放时点：量能与剪刀差仍是全日口径，显式加注防跨时点错配 */}
            <span>{scaleSummary.scissorLabel}{isReplayMode ? " (全日)" : ""}</span>
          </div>
          <div className="balance-scale-meter" role="presentation" title={`压制侧净流出 ${scaleSummary.suppressNetYi.toFixed(1)}亿 vs 拉动侧净流入 +${scaleSummary.pullNetYi.toFixed(1)}亿`}>
            <div className="balance-scale-meter-left" style={{ width: `${scaleSummary.leftSharePct}%` }} />
            <div className="balance-scale-meter-right" style={{ width: `${100 - scaleSummary.leftSharePct}%` }} />
          </div>
        </div>

        <div className="balance-scale-side is-right">
          <div className="balance-scale-right-head">
            <span className="balance-scale-eyebrow">拉动 TOP3</span>
            <span
              className={`balance-diagnosis-badge tone-${diagnosis.tone}`}
              title={`${diagnosis.reason}（只读复盘诊断，不参与服务端仓位/情绪闸链放行）`}
            >
              {diagnosis.label}
            </span>
          </div>
          <div className="balance-scale-chips">
            {scaleSummary.pullTop3.length > 0 ? scaleSummary.pullTop3.map((item) => (
              <button
                key={item.sector}
                type="button"
                className={`balance-chip is-up ${selectedSector === item.sector ? "selected" : ""}`}
                onClick={() => onSelect(item.sector)}
                title={`${item.sectorDisplay}：涨跌 ${signed(item.pctChg)} / 主力 ${flow(item.todayNetYi)}`}
              >
                <span>{item.sectorDisplay}</span>
                <b>{flow(item.todayNetYi)}</b>
              </button>
            )) : <em className="balance-chip-empty">暂无明显拉动</em>}
          </div>
        </div>
      </div>

      {/* 控制条：4力场 + 3面积 + 3填色 + 口径去重 */}
      <div className="balance-controls">
        <div className="balance-control-group" role="tablist" aria-label="力场布局">
          {BALANCE_LAYOUT_OPTIONS.map((opt) => (
            <button
              key={opt.value}
              type="button"
              role="tab"
              aria-selected={layoutMode === opt.value}
              className={layoutMode === opt.value ? "active" : ""}
              onClick={() => setLayoutMode(opt.value)}
              title={opt.hint}
            >
              {opt.label}
            </button>
          ))}
        </div>

        <div className="balance-control-sub">
          <div className="balance-seg" role="group" aria-label="气泡面积编码">
            <span className="balance-seg-label">面积</span>
            {BALANCE_SIZE_OPTIONS.map((opt) => (
              <button
                key={opt.value}
                type="button"
                className={sizeMode === opt.value ? "active" : ""}
                onClick={() => setSizeMode(opt.value)}
              >
                {opt.label}
              </button>
            ))}
          </div>

          <div className="balance-seg" role="group" aria-label="气泡颜色编码">
            <span className="balance-seg-label">填色</span>
            {BALANCE_COLOR_OPTIONS.map((opt) => (
              <button
                key={opt.value}
                type="button"
                className={colorMode === opt.value ? "active" : ""}
                onClick={() => setColorMode(opt.value)}
              >
                {opt.label}
              </button>
            ))}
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

      {/* 状态提示条（降级、行情缺档、回放时点声明、分组透镜提示） */}
      {(timelineError || timeline?.degraded || isQuoteDegradedFrame || isReplayMode || group !== "all" || (!hasLiveTimeline && !timelineLoading)) && (
        <div className="balance-status-strip">
          {timelineError && (
            <span className="is-warn">分时接口降级（{timelineError}）：当前仅示收盘静态口径，无盘中峰值回落环。</span>
          )}
          {!timelineError && !timelineLoading && !hasLiveTimeline && (
            <span className="is-warn">当日 26 档板块分时快照缺档（fail-closed）：当前仅示收盘静态口径，无盘中峰值回落环。</span>
          )}
          {isQuoteDegradedFrame && (
            <span className="is-warn">
              {activeFrame.time} 板块行情字段缺档（fail-closed：仅主力资金流可用，涨跌与峰值回落环暂不渲染、不做 0% 伪造）。
            </span>
          )}
          {timeline?.degraded && hasLiveTimeline && timeline.missing_times.length > 0 && (
            <span className="is-warn">
              已过时点缺档 {timeline.missing_times.length}/{timeline.elapsed_frames ?? timeline.total_frames} 档，部分板块峰值可能被低估（fail-closed 不插值）。
            </span>
          )}
          {timeline?.degraded && hasLiveTimeline && (timeline.quote_degraded_frames ?? 0) > 0 && !isQuoteDegradedFrame && (
            <span className="is-warn">
              当日含 {timeline.quote_degraded_frames} 档行情降级帧（已自动跳过，不污染峰值统计）。
            </span>
          )}
          {isReplayMode && activeFrame && (
            <span className="is-replay">
              回放时点 <b>{activeFrame.time}</b>（峰值回落环为截至 {activeFrame.time} 前缀极值 · 右侧下钻仍为当日最新判词）
            </span>
          )}
          {group !== "all" && (
            <span>
              分组透镜「{groupLabels[group]}」高亮 {matchedGroupCount}/{bubbles.length} 板（顶部天平与诊断维持全市场口径）
            </span>
          )}
        </div>
      )}

      {/* HiDPI Canvas 2D 力场画布 */}
      <div ref={containerRef} className="balance-canvas-stage">
        <canvas
          ref={canvasRef}
          className="balance-canvas"
          style={{ width: `${canvasWidth}px`, height: `${CANVAS_HEIGHT}px`, cursor: hoveredSector ? "pointer" : "default" }}
          onMouseMove={handlePointerMove}
          onMouseLeave={handlePointerLeave}
          onClick={handleCanvasClick}
          aria-label="多空制衡力场画布"
        />

        {timelineLoading && bubbles.length === 0 && (
          <div className="balance-canvas-overlay">正在加载 26 档板块分时制衡快照...</div>
        )}

        {isMissingFrame && (
          <div className="balance-canvas-overlay is-missing" role="status">
            <strong>{activeFrame.time} 快照缺档（fail-closed）</strong>
            <span>该时点无有效板块资金快照，不做插值伪造；拖动游标可查看其余有效时点。</span>
          </div>
        )}

        {!isMissingFrame && !timelineLoading && bubbles.length === 0 && (
          <div className="balance-canvas-overlay">当前口径与时点暂无可绘板块数据。</div>
        )}

        {tooltip && !isMissingFrame && (
          <div
            className="balance-tooltip"
            style={{
              left: Math.min(canvasWidth - 245, Math.max(10, tooltip.x + 16)),
              top: Math.min(CANVAS_HEIGHT - 170, Math.max(10, tooltip.y - 12)),
            }}
          >
            <div className="balance-tooltip-head">
              <strong>{tooltip.datum.sectorDisplay}</strong>
              <span>{tooltip.datum.sideLabel} · {tooltip.datum.decisionLabel}</span>
            </div>
            <div className="balance-tooltip-grid">
              <span>当前涨跌</span>
              <b className={!tooltip.datum.hasQuote ? "" : tooltip.datum.pctChg >= 0 ? "text-up" : "text-down"}>
                {tooltip.datum.hasQuote ? signed(tooltip.datum.pctChg) : "缺档"}
              </b>
              <span>盘中峰值</span>
              <b>
                {tooltip.datum.hasQuote ? signed(tooltip.datum.peakPct) : "缺档"}
                {tooltip.datum.hasQuote && tooltip.datum.peakTime ? ` @${tooltip.datum.peakTime}` : ""}
              </b>
              <span>峰谷回落</span>
              <b className={tooltip.datum.hasQuote && tooltip.datum.pullbackPct >= 0.8 ? "text-down" : ""}>
                {!tooltip.datum.hasQuote ? "--" : tooltip.datum.pullbackPct > 0 ? `-${tooltip.datum.pullbackPct.toFixed(2)}%` : "0.00%"}
              </b>
              <span>板块主力</span>
              <b className={tooltip.datum.todayNetYi >= 0 ? "text-up" : "text-down"}>
                {flow(tooltip.datum.todayNetYi)}（{signed(tooltip.datum.flowRatePct)}）
              </b>
              <span>资金回吐</span>
              <b>{tooltip.datum.flowGivebackYi > 0 ? `-${tooltip.datum.flowGivebackYi.toFixed(1)}亿` : "0.0亿"}</b>
              <span>成交 / 广度</span>
              <b>
                {tooltip.datum.amountYi.toFixed(0)}亿 · {tooltip.datum.upRatio != null ? `${tooltip.datum.upRatio.toFixed(0)}%涨` : "--"}
              </b>
            </div>
            {tooltip.datum.isDivergent && (
              <div className="balance-tooltip-alert">⚠ 价涨钱出（冲高兑现背离）</div>
            )}
            {tooltip.datum.isAbsorbing && (
              <div className="balance-tooltip-absorb">◉ 跌中主动承接（价跌钱进）</div>
            )}
            {tooltip.datum.isHaven && (
              <div className="balance-tooltip-haven">◌ 避险信号板块（Risk-Off 对冲观测）</div>
            )}
            {!tooltip.datum.inWorkbench && (
              <div className="balance-tooltip-muted">动态板块 · 未入固定判词表</div>
            )}
          </div>
        )}
      </div>

      {/* 底部 26 档分时制衡回放条 */}
      {hasLiveTimeline && timeline && (
        <div className="balance-timeline-bar" aria-label="26档分时制衡回放条">
          <div className="balance-timeline-head">
            <div className="balance-timeline-controls">
              <button
                type="button"
                className="balance-play-btn"
                onClick={handleTogglePlay}
                aria-label={playing ? "暂停回放" : "播放26档分时回放"}
              >
                {playing ? <Pause size={13} aria-hidden="true" /> : <Play size={13} aria-hidden="true" />}
                <span>{playing ? "暂停" : "播放"}</span>
              </button>
              <button
                type="button"
                className={`balance-speed-btn ${playSpeed === 2 ? "active" : ""}`}
                onClick={() => setPlaySpeed((s) => (s === 1 ? 2 : 1))}
                title="切换回放倍速"
              >
                {playSpeed}x
              </button>
              <span className="balance-time-readout">
                <strong>{activeFrame.time}</strong>
                {safeFrameIndex === defaultFrameIdx ? <small>最新</small> : <small>回放</small>}
              </span>
              <span className="balance-frame-kpis">
                全市场主力{" "}
                <b className={(activeFrame.market_main_net_yi ?? 0) >= 0 ? "text-up" : "text-down"}>
                  {activeFrame.market_main_net_yi != null ? flow(activeFrame.market_main_net_yi) : "--"}
                </b>
                <i>·</i>
                炸板{" "}
                <b>{activeFrame.broken_count != null ? `${activeFrame.broken_count}家` : "--"}</b>
              </span>
            </div>

            {timeline.inflections.length > 0 && (
              <div className="balance-inflections" aria-label="盘中关键拐点">
                {timeline.inflections.map((inf) => {
                  const targetIdx = timeline.frames.findIndex((f) => f.time === inf.time);
                  return (
                    <button
                      key={`${inf.kind}-${inf.time}`}
                      type="button"
                      className={`balance-inflection-pill kind-${inf.kind} ${inf.provisional ? "is-provisional" : ""} ${activeFrame.time === inf.time ? "active" : ""}`}
                      onClick={() => {
                        if (targetIdx >= 0) {
                          setPlaying(false);
                          setFrameIndex(targetIdx);
                        }
                      }}
                      title={inf.provisional ? `${inf.detail}（盘中暂定峰：未收盘，可能被后续快照重绘，不作见顶依据）` : inf.detail}
                    >
                      <em>{inf.time}</em> {inf.label}
                    </button>
                  );
                })}
              </div>
            )}
          </div>

          <div className="balance-scrubber-wrap">
            <input
              type="range"
              min={0}
              max={Math.max(0, maxPlayableIndex)}
              step={1}
              value={safeFrameIndex}
              onChange={(e) => {
                setPlaying(false);
                setFrameIndex(Number(e.target.value));
              }}
              aria-label="分时回放时间游标"
            />
            <div className="balance-slot-ticks">
              {timeline.frames.map((f, idx) => {
                const inf = inflectionByTime.get(f.time);
                const showLabel = f.time === "09:30" || f.time === "10:10" || f.time === "11:30"
                  || f.time === "13:00" || f.time === "13:30" || f.time === "14:00" || f.time === "15:00";
                return (
                  <button
                    key={f.time}
                    type="button"
                    disabled={Boolean(f.future)}
                    className={[
                      "balance-slot-tick",
                      idx === safeFrameIndex ? "is-current" : "",
                      f.future ? "is-future" : "",
                      f.missing ? "is-missing" : "",
                      f.quote_degraded ? "is-quote-degraded" : "",
                      inf ? "has-inflection" : "",
                    ].filter(Boolean).join(" ")}
                    onClick={() => {
                      if (f.future) return;
                      setPlaying(false);
                      setFrameIndex(idx);
                    }}
                    title={
                      f.future
                        ? `${f.time} 未到时点`
                        : f.missing
                          ? `${f.time} 缺档`
                          : f.quote_degraded
                            ? `${f.time} 行情缺档（仅资金流）`
                            : inf
                              ? `${f.time} ${inf.label}：${inf.detail}`
                              : f.time
                    }
                  >
                    <i />
                    {showLabel && <span>{f.missing ? `${f.time}缺` : f.time}</span>}
                  </button>
                );
              })}
            </div>
          </div>
        </div>
      )}

      {/* 底部图例条（复用冷灰终端风格） */}
      <div className="market-heat-quadrant-legend balance-legend" aria-label="制衡力场图例">
        <span title="外围虚线环=当日盘中最高涨幅位置，环与实心圆差距越大=冲高回落越重；银行由红翻绿呈红环套绿芯">
          <i className="balance-legend-ghost" />虚线外环=盘中峰值(回落)
        </span>
        <span title="猩红双环+背角标=价涨钱出（涨幅为红但主力显著净流出）">
          <i className="balance-legend-div">背</i>价涨钱出
        </span>
        <span title="湛蓝双环+承角标=跌中主动承接（板块翻绿但主力显著净流入）">
          <i className="balance-legend-abs">承</i>跌中承接
        </span>
        <span title="橙实线圈=确认主线">● 主线</span>
        <span title="琥珀虚线圈=避险信号">◌ 避险</span>
        <b>
          {bubbles.length} 板入场
          {totalBroadFiltered > 0 ? ` · 已滤 ${totalBroadFiltered} 宽概念` : ""}
          {filteredOverlapCount > 0 ? ` · 折叠 ${filteredOverlapCount} 重叠板` : ""}
          {scopeMode === "pure_industry" && filteredDynamicCount > 0 ? ` · 折叠 ${filteredDynamicCount} 动态概念` : ""}
          {unmatchedWorkbenchCount > 0 ? ` · ${unmatchedWorkbenchCount} 细分/动态板` : ""}
        </b>
      </div>
    </div>
  );
}

export default memo(BalanceBubbles);
