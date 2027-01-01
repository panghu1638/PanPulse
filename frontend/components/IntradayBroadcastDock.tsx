"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import dayjs from "dayjs";
import { usePathname } from "next/navigation";
import { ChevronDown, ChevronUp, Radio, RotateCcw, Trash2, Volume2, VolumeX } from "lucide-react";
import {
  buildWatchBroadcastEvents,
  claimBroadcastAudioLeader,
  filterAndDedupeEvents,
  getBroadcastSessionState,
  normalizeCode6,
  releaseBroadcastAudioLeader,
  speakBroadcastBatch,
  subscribeBroadcastEvents,
  type BroadcastEvent,
  type BroadcastMode,
} from "@/lib/broadcastEngine";
import {
  appendBroadcastFeed,
  clearBroadcastFeed,
  clearBroadcastUnread,
  cycleBroadcastRate,
  hydrateBroadcastStore,
  markAudioUnlocked,
  markSpeechBlocked,
  refreshBroadcastSession,
  replayBroadcastEvent,
  setBroadcastMode,
  toggleBroadcastMute,
  triggerTestBroadcast,
  unlockAudioSilently,
  useBroadcastStore,
} from "@/lib/broadcastStore";
import { useWatchSnapshot } from "./watch/useWatchSnapshot";
import {
  advanceAlertTracker,
  alertSignalsOf,
  emptyAlertTracker,
  newFiredRuleEvents,
  type AlertTracker,
} from "./watch/watchAlerts";
import { useNavigateToReviewStock } from "./useReviewStockNavigation";
import type { WatchRow } from "@/types";

const MODE_LABELS: Record<BroadcastMode, string> = {
  off: "静音",
  core: "仅核心",
  all: "全市场",
};

/** 仅在开启播报（core / all）时挂载：复用共享单例 useWatchSnapshot，零翻倍轮询。 */
function BroadcastActiveRunner({
  mode,
  rate,
}: {
  mode: Exclude<BroadcastMode, "off">;
  rate: number;
}) {
  const { snapshot } = useWatchSnapshot();
  const preferAudioLeader = isIntradayRoute(usePathname());

  // 用 ref 持有最新 mode / rate，避免切换语速重建副作用或触发额外请求
  const modeRef = useRef(mode);
  const rateRef = useRef(rate);
  const preferLeaderRef = useRef(preferAudioLeader);
  useEffect(() => {
    modeRef.current = mode;
    rateRef.current = rate;
    preferLeaderRef.current = preferAudioLeader;
  }, [mode, rate, preferAudioLeader]);

  // 跨标签页唯一发声主控锁心跳：同一浏览器开多标签时仅 1 个标签页出声（/intraday 优先）
  useEffect(() => {
    claimBroadcastAudioLeader(preferLeaderRef.current);
    const timer = window.setInterval(() => {
      claimBroadcastAudioLeader(preferLeaderRef.current);
    }, 2000);
    const onUnload = () => releaseBroadcastAudioLeader();
    window.addEventListener("pagehide", onUnload);
    window.addEventListener("beforeunload", onUnload);
    return () => {
      window.clearInterval(timer);
      window.removeEventListener("pagehide", onUnload);
      window.removeEventListener("beforeunload", onUnload);
      releaseBroadcastAudioLeader();
    };
  }, [preferAudioLeader]);

  const cooldownRef = useRef<Map<string, number>>(new Map());
  const watchTrackerRef = useRef<Map<string, AlertTracker>>(new Map());
  const watchPrimedRef = useRef(false);
  const rulePrimedRef = useRef(false);
  const lastRuleEventIdRef = useRef<number>(0);
  const activeDayRef = useRef<string>("");

  const resetIfNewDay = useCallback(() => {
    const today = dayjs().format("YYYY-MM-DD");
    if (activeDayRef.current && activeDayRef.current !== today) {
      cooldownRef.current.clear();
      watchTrackerRef.current.clear();
      watchPrimedRef.current = false;
      rulePrimedRef.current = false;
      lastRuleEventIdRef.current = 0;
    }
    activeDayRef.current = today;
  }, []);

  const emitBatch = useCallback(
    (incoming: BroadcastEvent[]) => {
      resetIfNewDay();
      const nowMs = Date.now();
      const accepted = filterAndDedupeEvents(incoming, cooldownRef.current, nowMs, modeRef.current);
      if (accepted.length === 0) return;
      appendBroadcastFeed(accepted);
      // 收盘静音硬守卫：仅工作日 09:15-11:30 / 13:00-15:00 自动发声，收盘后/午休/周末只留战报记录不出声
      // 2026-12-15 跨标签页唯一发声主控锁：抢锁成功的标签页才出声，防双标签同时念同一条播报
      // 2026-12-10：拦音（not-allowed 等）回退 markSpeechBlocked → 重新显示「点此解锁语音」并重绑手势监听
      if (
        getBroadcastSessionState(new Date(nowMs)).active
        && claimBroadcastAudioLeader(preferLeaderRef.current, nowMs)
      ) {
        speakBroadcastBatch(accepted, rateRef.current, { onBlocked: markSpeechBlocked });
      }
    },
    [resetIfNewDay],
  );

  // 订阅 /intraday 页面发布的全部盘中增量事件（板块起爆、高标炸板、主线切换、开盘转防守；
  // 2026-12-09 拍板：全市场封单骤降已下线播报，自选/持仓封单衰减仍走下方 scope="mine" 边沿通道）
  useEffect(() => subscribeBroadcastEvents(emitBatch), [emitBatch]);

  // 消费共享自选快照：仅在真盘中 in_session 触发自选信号边沿与规则提醒（绝不盘后误播）
  useEffect(() => {
    resetIfNewDay();
    const rows = snapshot?.stocks ?? null;
    if (!rows) return;
    const nowMs = Date.now();
    const byCode = new Map<string, WatchRow>();
    for (const r of rows) {
      byCode.set(normalizeCode6(r.code), r);
    }

    if (!watchPrimedRef.current) {
      watchTrackerRef.current = alertSignalsOf(rows);
      watchPrimedRef.current = true;
    }

    const freshSignals: string[] = [];
    const nextTracker = new Map<string, AlertTracker>();
    for (const row of rows) {
      const step = advanceAlertTracker(
        watchTrackerRef.current.get(row.code) ?? emptyAlertTracker(),
        row,
        nowMs,
      );
      nextTracker.set(row.code, step.tracker);
      // 2026-12-08 Wave B 修复：补齐 `${row.code}:` 前缀，对齐 buildWatchBroadcastEvents 契约
      for (const sigKey of step.fresh) {
        freshSignals.push(`${row.code}:${sigKey}`);
      }
    }
    watchTrackerRef.current = nextTracker;

    // 2026-12-08 Wave B 修复：首帧规则为空时基线设 0（非 null），绝不吞掉当日第 1 条规则
    const ruleEvents = snapshot?.rule_events ?? [];
    let freshRules = [] as typeof ruleEvents;
    if (!rulePrimedRef.current) {
      lastRuleEventIdRef.current =
        ruleEvents.length > 0 ? Math.max(...ruleEvents.map((e) => e.id)) : 0;
      rulePrimedRef.current = true;
    } else {
      freshRules = newFiredRuleEvents(lastRuleEventIdRef.current, ruleEvents);
      if (ruleEvents.length > 0) {
        lastRuleEventIdRef.current = Math.max(
          lastRuleEventIdRef.current,
          ...ruleEvents.map((e) => e.id),
        );
      }
    }

    if (!snapshot?.in_session) return;
    const watchEvents = buildWatchBroadcastEvents(freshSignals, freshRules, byCode, nowMs);
    if (watchEvents.length > 0) emitBatch(watchEvents);
  }, [emitBatch, resetIfNewDay, snapshot]);

  return null;
}

/** /intraday 路由判定（纯函数供单测）：该页顶部总令条已完整承接播报开关 + 战报抽屉，
 *  左下角悬浮控制条不再渲染（消灭双控制条与遮挡正文）；尾斜杠归一，查询串不影响 pathname。 */
export function isIntradayRoute(pathname: string | null | undefined): boolean {
  return Boolean(pathname) && /^\/intraday\/?$/.test(pathname!);
}

/** 战报列表（2026-12-09 瘦身主包抽成共用件）：/intraday 外由左下角悬浮条承载，
 *  /intraday 由顶部总令条内嵌同一份——重播 / 清空 / 点击跳个股复盘的行为单源不漂移。 */
export function BroadcastFeedReport({
  feed,
  className = "",
  onPickStock,
}: {
  feed: BroadcastEvent[];
  /** 容器宽度由使用方决定（悬浮条定宽 / 总令条铺满） */
  className?: string;
  onPickStock: (symbol: string, name: string) => void;
}) {
  return (
    <div
      aria-label="盘中事件战报列表"
      className={`${className} rounded-xl border border-slate-200/90 dark:border-slate-700 bg-white/95 dark:bg-slate-900/95 backdrop-blur-md shadow-xl overflow-hidden text-xs`}
    >
      <div className="flex items-center justify-between px-3 py-2 border-b border-slate-200/80 dark:border-slate-800 bg-slate-50/80 dark:bg-slate-800/60">
        <span className="font-bold text-slate-800 dark:text-slate-100 flex items-center gap-1.5">
          <Radio className="w-3.5 h-3.5 text-rose-500" />
          盘中事件战报（{feed.length}）
        </span>
        <div className="flex items-center gap-1.5">
          <button
            type="button"
            onClick={triggerTestBroadcast}
            className="px-2 py-0.5 rounded bg-slate-200/80 dark:bg-slate-700 text-slate-700 dark:text-slate-200 hover:bg-slate-300 dark:hover:bg-slate-600 transition"
          >
            试播
          </button>
          {feed.length > 0 && (
            <button
              type="button"
              onClick={clearBroadcastFeed}
              title="清空战报"
              aria-label="清空战报"
              className="p-1 rounded text-slate-500 hover:text-rose-600 transition"
            >
              <Trash2 className="w-3.5 h-3.5" />
            </button>
          )}
        </div>
      </div>
      <div className="max-h-72 overflow-y-auto divide-y divide-slate-100 dark:divide-slate-800">
        {feed.length === 0 ? (
          <div className="px-3 py-5 text-center text-slate-400">
            暂无增量播报 · 开启「仅核心」或「全市场」后实时播报板块起爆、高标炸板与自选预警
          </div>
        ) : (
          feed.map((ev) => (
            <div
              key={ev.id}
              className="px-3 py-2 flex items-start justify-between gap-2 hover:bg-slate-50 dark:hover:bg-slate-800/50"
            >
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-1.5">
                  <span
                    className={`px-1.5 py-0.5 rounded text-[10px] font-bold ${
                      ev.priority === "p0"
                        ? "bg-rose-100 text-rose-700 dark:bg-rose-950 dark:text-rose-300"
                        : "bg-indigo-100 text-indigo-700 dark:bg-indigo-950 dark:text-indigo-300"
                    }`}
                  >
                    {ev.priority === "p0" ? "P0急报" : "P1拐点"}
                  </span>
                  <span className="font-mono text-[10px] text-slate-400">{ev.timeLabel}</span>
                  {ev.symbol && (
                    <button
                      type="button"
                      onClick={() => onPickStock(ev.symbol!, ev.name || ev.symbol!)}
                      className="text-[11px] font-semibold text-teal-600 dark:text-teal-400 hover:underline truncate"
                    >
                      {ev.name || ev.symbol}
                    </button>
                  )}
                </div>
                <p className="mt-0.5 text-slate-700 dark:text-slate-200 leading-snug">
                  {ev.title}
                </p>
              </div>
              <button
                type="button"
                onClick={() => replayBroadcastEvent(ev)}
                title="重播此条"
                aria-label={`重播 ${ev.title}`}
                className="shrink-0 p-1 rounded text-slate-400 hover:text-indigo-600 dark:hover:text-indigo-400 transition"
              >
                <RotateCcw className="w-3.5 h-3.5" />
              </button>
            </div>
          ))
        )}
      </div>
    </div>
  );
}

/** 全局常驻盘中事件播报条（挂载于 layout.tsx，切页不断播、零 SSR 时钟读）。
 *  2026-12-09 瘦身主包：/intraday 路由下不渲染左下角悬浮控制条（顶部总令条已承接
 *  播报开关 + 战报抽屉），但 BroadcastActiveRunner 与路由无关、照常挂载——绝不断播。 */
export default function IntradayBroadcastDock() {
  const { mode, rate, audioUnlocked, sessionActive, sessionMuteLabel, feed, unreadP0 } = useBroadcastStore();
  const [open, setOpen] = useState(false);
  const navigateToReview = useNavigateToReviewStock();
  // 客户端安全 hook（静态预渲染两端同值），不走 window.location（static-prerender-deploy 三禁）
  const hideFloatingBar = isIntradayRoute(usePathname());

  useEffect(() => {
    hydrateBroadcastStore();
    refreshBroadcastSession();
    const timer = window.setInterval(() => refreshBroadcastSession(), 30_000);
    return () => window.clearInterval(timer);
  }, []);

  // 默认开启语音：用户首次在页面任意位置点击/按键即静默解锁浏览器音频通道
  useEffect(() => {
    if (audioUnlocked) return;
    const onGesture = () => unlockAudioSilently();
    window.addEventListener("pointerdown", onGesture, { once: true, passive: true });
    window.addEventListener("keydown", onGesture, { once: true, passive: true });
    return () => {
      window.removeEventListener("pointerdown", onGesture);
      window.removeEventListener("keydown", onGesture);
    };
  }, [audioUnlocked]);

  const latest = useMemo(() => feed[0] ?? null, [feed]);
  const effectivelyMuted = mode === "off" || !sessionActive;

  return (
    <>
      {/* Runner 与路由无关：/intraday 上方总令条接管的是「控件」不是「播报」，切页/同页常驻都不断播 */}
      {mode !== "off" && <BroadcastActiveRunner mode={mode} rate={rate} />}
      {/* /intraday：悬浮控制条不渲染（总令条已承接开关 + 战报抽屉，消灭双控制条与左下角遮挡正文） */}
      {!hideFloatingBar && (
        <aside
          aria-label="盘中事件语音播报条"
          className="fixed bottom-2.5 left-3 z-40 max-w-[calc(100vw-130px)] flex flex-col items-start gap-1.5"
        >
          {open && (
            <BroadcastFeedReport
              feed={feed}
              className="w-[460px] max-w-[calc(100vw-24px)]"
              onPickStock={navigateToReview}
            />
          )}
  
          <div className="flex items-center gap-1.5 px-2.5 py-1.5 rounded-full border border-slate-300/90 dark:border-slate-700 bg-white/95 dark:bg-slate-900/95 backdrop-blur-md shadow-lg text-xs">
            <button
              type="button"
              onClick={toggleBroadcastMute}
              title={mode === "off" ? "点击开启语音播报" : "点击立即静音"}
              className={`inline-flex items-center gap-1 font-bold hover:opacity-80 transition ${
                effectivelyMuted ? "text-slate-500" : "text-rose-600 dark:text-rose-400"
              }`}
            >
              {effectivelyMuted ? <VolumeX className="w-3.5 h-3.5" /> : <Volume2 className="w-3.5 h-3.5" />}
              <span>{mode === "off" ? "已静音" : sessionMuteLabel ? sessionMuteLabel : "播报中"}</span>
            </button>
  
            <div className="inline-flex rounded-full bg-slate-100 dark:bg-slate-800 p-0.5">
              {(["off", "core", "all"] as const).map((m) => (
                <button
                  key={m}
                  type="button"
                  aria-pressed={mode === m}
                  onClick={() => setBroadcastMode(m)}
                  className={`px-2 py-0.5 rounded-full text-[11px] font-semibold transition ${
                    mode === m
                      ? m === "off"
                        ? "bg-slate-700 text-white"
                        : "bg-rose-600 text-white"
                      : "text-slate-600 dark:text-slate-300 hover:text-slate-900 dark:hover:text-white"
                  }`}
                >
                  {MODE_LABELS[m]}
                </button>
              ))}
            </div>
  
            {mode !== "off" && sessionActive && !audioUnlocked && (
              <button
                type="button"
                onClick={markAudioUnlocked}
                className="px-2 py-0.5 rounded-full bg-amber-500 text-white text-[11px] font-bold animate-pulse hover:bg-amber-600"
              >
                点此解锁语音
              </button>
            )}
  
            {mode !== "off" && (
              <button
                type="button"
                onClick={cycleBroadcastRate}
                title="切换播报语速"
                className="px-1.5 py-0.5 rounded font-mono text-[11px] text-slate-600 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-800"
              >
                {rate.toFixed(1)}x
              </button>
            )}
  
            {latest && (
              <span className="hidden sm:inline-block max-w-[260px] truncate text-[11px] text-slate-600 dark:text-slate-300 border-l border-slate-200 dark:border-slate-700 pl-2">
                <b className="font-mono mr-1">{latest.timeLabel.slice(0, 5)}</b>
                {latest.title}
              </span>
            )}
  
            <button
              type="button"
              onClick={() => {
                setOpen((v) => !v);
                clearBroadcastUnread();
              }}
              aria-expanded={open}
              className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-slate-100 dark:bg-slate-800 text-slate-700 dark:text-slate-200 hover:bg-slate-200 dark:hover:bg-slate-700 text-[11px] font-semibold transition"
            >
              <span>战报{feed.length > 0 ? `(${feed.length})` : ""}</span>
              {unreadP0 > 0 && (
                <span className="px-1 rounded-full bg-rose-600 text-white text-[10px] font-mono">
                  {unreadP0}
                </span>
              )}
              {open ? <ChevronDown className="w-3 h-3" /> : <ChevronUp className="w-3 h-3" />}
            </button>
          </div>
        </aside>
      )}
    </>
  );
}
