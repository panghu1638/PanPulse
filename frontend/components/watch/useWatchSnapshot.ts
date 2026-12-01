"use client";

/**
 * 自选快照单一数据源（03 作战一屏阶段 3，2026-10-02）：/watch 盯单台与
 * 驾驶舱右栏（WatchRail）共享同一份快照状态与同一条 10s 轮询——
 * PRD R4 验收「轮询不翻倍」。
 *
 * 共享语义（注释与测试双锁，tests/useWatchSnapshot.test.ts）：
 * - 模块级 store 单例：快照状态只有一份，所有消费方订阅同一快照，
 *   同屏多消费方渲染同一份数据（无各自拉取的视图漂移）；
 * - 轮询循环引用计数：第一个挂载的消费方启动**唯一**一条 10s interval +
 *   60s 时钟 ticker + visibilitychange 补拉，最后一个卸载才停。两消费方
 *   同时挂载（现实中 /intraday 与 /watch 路由互斥不会发生）也只有一条
 *   interval——请求频率不随消费方数量翻倍；
 * - 并发合并：进行中的请求被后续触发复用（写操作后的 refresh 与轮询 tick
 *   撞车、双消费方同刻触发，都只发一次网络请求）；
 * - 轮询闸门复用 useIntradayMinutePolling 的纯函数闸（三道闸：今天/
 *   交易日/交易窗口），不复制第二份口径；间隔 10s 对齐原 /watch 页
 *   （后端快照 5s TTL 兜底）。
 *
 * 零渲染期读钟（static-prerender-deploy 三禁）：today 只在 startPolling
 * （订阅 effect 内）落定，渲染路径不读钟——初始 state 两端一致
 * （loading=true / snapshot=null），水合安全。
 */
import { useCallback, useSyncExternalStore } from "react";
import dayjs from "dayjs";

import { getWatchlistSnapshot } from "@/lib/api";
import type { WatchlistSnapshot } from "@/types";
import { intradayPollingTickAllowed } from "../useIntradayMinutePolling";

/** 与原 /watch 页快照轮询同节拍（后端快照 5s TTL 兜底） */
export const WATCH_POLL_INTERVAL_MS = 10_000;

export interface WatchSnapshotState {
  snapshot: WatchlistSnapshot | null;
  loading: boolean;
  error: string;
}

// ---------------- 模块级 store（单例：状态/轮询/时钟全在此） ----------------

let state: WatchSnapshotState = { snapshot: null, loading: true, error: "" };
const listeners = new Set<() => void>();
let consumers = 0;
let pollTimer: number | null = null;
let clockTimer: number | null = null;
let visibilityHandler: (() => void) | null = null;
/** 挂载后才落定（渲染路径不读钟；只作轮询闸输入，非响应式） */
let today = "";
let inflight: Promise<void> | null = null;

function emit() {
  for (const listener of listeners) listener();
}

/** 拉一轮快照：成功清错、失败保旧数据只亮错（对齐原页面行为：东财抖动
 *  一分钟 ≠ 清屏）。并发触发合并为一次网络请求；force=true 绕过合并——
 *  写操作（移出/加自选）后的 refresh 必须发新请求：进行中的旧请求是
 *  删除前发出的，复用会让已删票「复活」到下一轮 tick（2026-10-08 审查
 *  P2-4）。版本号作废晚到的旧响应（不覆盖新响应）。 */
let loadVersion = 0;

function load(force = false): Promise<void> {
  if (inflight && !force) return inflight;
  const version = ++loadVersion;
  state = { ...state, loading: true };
  emit();
  inflight = (async () => {
    try {
      const result = await getWatchlistSnapshot();
      if (version === loadVersion) {
        state = { snapshot: result, loading: false, error: "" };
      }
    } catch (loadError) {
      if (version === loadVersion) {
        state = { ...state, loading: false, error: (loadError as Error).message || "自选快照暂时不可用" };
      }
    } finally {
      if (version === loadVersion) {
        inflight = null;
        emit();
      }
    }
  })();
  return inflight;
}

function tickNow() {
  if (!intradayPollingTickAllowed(today, state.snapshot?.is_trading_day ?? null)) return;
  void load();
}

function startPolling() {
  consumers += 1;
  if (consumers > 1) return; // 已有消费方在跑：共享现有轮询，不另起 interval
  today = dayjs().format("YYYY-MM-DD");
  clockTimer = window.setInterval(() => {
    today = dayjs().format("YYYY-MM-DD");
  }, 60_000);
  pollTimer = window.setInterval(tickNow, WATCH_POLL_INTERVAL_MS);
  // 对齐原 /watch 页 refreshOnVisible 语义：切回标签页立即补一轮
  if (typeof document !== "undefined") {
    visibilityHandler = () => {
      if (document.visibilityState === "visible") tickNow();
    };
    document.addEventListener("visibilitychange", visibilityHandler);
  }
  void load();
}

function stopPolling() {
  consumers -= 1;
  if (consumers > 0) return; // 还有消费方：轮询继续
  if (pollTimer != null) {
    window.clearInterval(pollTimer);
    pollTimer = null;
  }
  if (clockTimer != null) {
    window.clearInterval(clockTimer);
    clockTimer = null;
  }
  if (visibilityHandler && typeof document !== "undefined") {
    document.removeEventListener("visibilitychange", visibilityHandler);
    visibilityHandler = null;
  }
}

// ---------------- 对外 hook ----------------

/** 订阅共享自选快照（/watch 页与驾驶舱右栏共用；refresh 供写操作后重拉——
 *  force 语义绕过 inflight 合并，写后必见新状态）。 */
export function useWatchSnapshot(): WatchSnapshotState & { refresh: () => Promise<void> } {
  const subscribe = useCallback((onStoreChange: () => void) => {
    listeners.add(onStoreChange);
    startPolling();
    return () => {
      listeners.delete(onStoreChange);
      stopPolling();
    };
  }, []);
  const getSnapshot = useCallback(() => state, []);
  const value = useSyncExternalStore(subscribe, getSnapshot, getSnapshot);
  const refresh = useCallback(() => load(true), []);
  return { ...value, refresh };
}
