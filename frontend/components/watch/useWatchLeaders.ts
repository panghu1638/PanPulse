"use client";

/**
 * 板块龙头区 + 判词战绩数据源（2026-11-03）：照 useWatchSnapshot 同款模块级
 * 单例 + 引用计数轮询（watch-snapshot-store 契约：多消费方只有一条 interval，
 * 渲染路径不读钟）。龙头 30s 一轮（后端 30s TTL），战绩随同一轮拉取，战绩
 * 失败不影响龙头表（只置空战绩行）。
 */
import { useSyncExternalStore } from "react";
import dayjs from "dayjs";

import { getVerdictStats, getWatchlistLeaders } from "@/lib/api";
import type { VerdictStatsResponse, WatchLeadersResponse } from "@/types";
import { intradayPollingTickAllowed } from "../useIntradayMinutePolling";

export const LEADERS_POLL_INTERVAL_MS = 30_000;

export interface WatchLeadersState {
  leaders: WatchLeadersResponse | null;
  stats: VerdictStatsResponse | null;
  loading: boolean;
  error: string;
}

let state: WatchLeadersState = { leaders: null, stats: null, loading: true, error: "" };
const listeners = new Set<() => void>();
let consumers = 0;
let pollTimer: number | null = null;
let today = "";
let inflight: Promise<void> | null = null;

function emit() {
  for (const listener of listeners) listener();
}

function load(): Promise<void> {
  if (inflight) return inflight;
  inflight = (async () => {
    const [leaders, stats] = await Promise.allSettled([getWatchlistLeaders(), getVerdictStats()]);
    state = {
      leaders: leaders.status === "fulfilled" ? leaders.value : state.leaders,
      stats: stats.status === "fulfilled" ? stats.value : null,
      loading: false,
      error: leaders.status === "rejected" ? (leaders.reason as Error)?.message || "板块龙头暂不可用" : "",
    };
    inflight = null;
    emit();
  })();
  return inflight;
}

function tick() {
  today = dayjs().format("YYYY-MM-DD");
  if (!intradayPollingTickAllowed(today, state.leaders?.is_trading_day ?? null)) return;
  void load();
}

function subscribe(onStoreChange: () => void) {
  listeners.add(onStoreChange);
  consumers += 1;
  if (consumers === 1) {
    today = dayjs().format("YYYY-MM-DD");
    pollTimer = window.setInterval(tick, LEADERS_POLL_INTERVAL_MS);
    void load();
  }
  return () => {
    listeners.delete(onStoreChange);
    consumers -= 1;
    if (consumers === 0 && pollTimer != null) {
      window.clearInterval(pollTimer);
      pollTimer = null;
    }
  };
}

const getSnapshot = () => state;

export function useWatchLeaders(): WatchLeadersState {
  return useSyncExternalStore(subscribe, getSnapshot, getSnapshot);
}
