"use client";

import { useSyncExternalStore } from "react";
import {
  BROADCAST_STORAGE_MODE,
  BROADCAST_STORAGE_RATE,
  BROADCAST_STORAGE_VOICE,
  formatClockLabel,
  getBroadcastSessionState,
  parseSavedBroadcastMode,
  setPreferredBroadcastVoice,
  speakBroadcast,
  type BroadcastEvent,
  type BroadcastMode,
  type BroadcastSessionState,
} from "./broadcastEngine";
import { unlockAudio } from "@/components/watch/alertSound";

const MAX_FEED_ITEMS = 60;
const RATES = [1.0, 1.2, 1.4] as const;

/** 当日战报持久化键（2026-12-10 拍板：刷新不清空战报；按本地日期 YYYY-MM-DD 隔离，跨日自动作废）。 */
export const BROADCAST_STORAGE_FEED = "gpgzt-broadcast-feed-v1";

type StoredFeed = { day: string; items: BroadcastEvent[] };

/** 本地当日日期（与 Dock 换日重置口径一致，不走 UTC）。 */
function localDayStamp(now: Date = new Date()): string {
  return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}-${String(now.getDate()).padStart(2, "0")}`;
}

/** 读取当日战报：非当日 / 解析失败 / 字段不合法一律返回 []（绝不抛错），供客户端水合时恢复。 */
function readTodayFeed(): BroadcastEvent[] {
  try {
    const raw = window.localStorage.getItem(BROADCAST_STORAGE_FEED);
    if (!raw) return [];
    const parsed = JSON.parse(raw) as Partial<StoredFeed> | null;
    if (!parsed || parsed.day !== localDayStamp() || !Array.isArray(parsed.items)) return [];
    return parsed.items
      .filter((it): it is BroadcastEvent => {
        if (!it || typeof it !== "object") return false;
        return (
          typeof it.id === "string"
          && typeof it.dedupeKey === "string"
          && typeof it.timeLabel === "string"
          && typeof it.title === "string"
          && typeof it.speech === "string"
          && (it.priority === "p0" || it.priority === "p1" || it.priority === "p2")
        );
      })
      .slice(0, MAX_FEED_ITEMS);
  } catch {
    return [];
  }
}

/** 写入当日战报（仅 appendBroadcastFeed 事件写入时调用；配额/隐私模式失败静默）。 */
function writeTodayFeed(items: BroadcastEvent[]): void {
  if (typeof window === "undefined") return;
  try {
    const payload: StoredFeed = { day: localDayStamp(), items: items.slice(0, MAX_FEED_ITEMS) };
    window.localStorage.setItem(BROADCAST_STORAGE_FEED, JSON.stringify(payload));
  } catch {
    /* ignore */
  }
}

export interface BroadcastStoreState {
  mode: BroadcastMode;
  lastActiveMode: Exclude<BroadcastMode, "off">;
  rate: number;
  audioUnlocked: boolean;
  /** 客户端时钟驱动的盘中发声窗态（收盘/午休/盘前自动静音；SSR 首帧固定为 true 防时钟水合错配） */
  sessionActive: boolean;
  sessionMuteLabel: BroadcastSessionState["muteLabel"];
  feed: BroadcastEvent[];
  unreadP0: number;
  hydrated: boolean;
  /** 2026-12-10 拍板：首选中文女声 key（"" = 自动优选高分女声；候选与打分见 broadcastEngine.listZhFemaleVoices） */
  voiceKey: string;
}

let state: BroadcastStoreState = {
  mode: "core",
  lastActiveMode: "core",
  rate: 1.2,
  audioUnlocked: false,
  sessionActive: true,
  sessionMuteLabel: null,
  feed: [],
  unreadP0: 0,
  hydrated: false,
  voiceKey: "",
};

const listeners = new Set<() => void>();

function emit() {
  for (const l of listeners) l();
}

export function refreshBroadcastSession(now?: Date) {
  const next = getBroadcastSessionState(now);
  if (
    state.sessionActive === next.active
    && state.sessionMuteLabel === next.muteLabel
  ) {
    return;
  }
  state = { ...state, sessionActive: next.active, sessionMuteLabel: next.muteLabel };
  // 跨过 15:00 收盘或进入午休时立刻掐断残余语音，确保真正收盘静音
  if (!next.active && typeof window !== "undefined" && window.speechSynthesis) {
    window.speechSynthesis.cancel();
  }
  emit();
}

export function hydrateBroadcastStore() {
  if (state.hydrated || typeof window === "undefined") return;
  let mode: BroadcastMode = "core";
  let rate = 1.2;
  let voiceKey = "";
  try {
    mode = parseSavedBroadcastMode(window.localStorage.getItem(BROADCAST_STORAGE_MODE));
    const savedRate = Number(window.localStorage.getItem(BROADCAST_STORAGE_RATE));
    if (Number.isFinite(savedRate) && savedRate >= 0.8 && savedRate <= 1.8) {
      rate = savedRate;
    }
    voiceKey = String(window.localStorage.getItem(BROADCAST_STORAGE_VOICE) ?? "").trim();
  } catch {
    /* ignore */
  }
  // 2026-12-10：首选女声 key 同步进引擎（纯内存赋值；读档失败/缺档一律回落「自动优选」）
  setPreferredBroadcastVoice(voiceKey);
  const sess = getBroadcastSessionState();
  // 2026-12-10：刷新后恢复当日战报（仅内存为空时读档；未读角标不随恢复回涨）
  const restoredFeed = state.feed.length === 0 ? readTodayFeed() : state.feed;
  state = {
    ...state,
    mode,
    lastActiveMode: mode === "off" ? "core" : mode,
    rate,
    sessionActive: sess.active,
    sessionMuteLabel: sess.muteLabel,
    feed: restoredFeed,
    voiceKey,
    hydrated: true,
  };
  emit();
}

export function setBroadcastMode(next: BroadcastMode) {
  const unlocked = next !== "off" ? true : state.audioUnlocked;
  const lastActiveMode = next === "off" ? state.lastActiveMode : next;
  const sess = getBroadcastSessionState();
  state = {
    ...state,
    mode: next,
    lastActiveMode,
    audioUnlocked: unlocked,
    sessionActive: sess.active,
    sessionMuteLabel: sess.muteLabel,
  };
  emit();
  try {
    window.localStorage.setItem(BROADCAST_STORAGE_MODE, next);
  } catch {
    /* ignore */
  }
  if (next !== "off") {
    void unlockAudio().then(() => {
      // 仅在盘中发声窗口内回响开启确认，收盘/午休切回档位保持安静不扰民
      if (getBroadcastSessionState().active) {
        speakBroadcast(
          {
            priority: "p1",
            tone: "light",
            speech: next === "core" ? "核心播报已开启" : "全市场播报已开启",
          },
          state.rate,
          { onBlocked: markSpeechBlocked },
        );
      }
    });
  } else if (typeof window !== "undefined" && window.speechSynthesis) {
    window.speechSynthesis.cancel();
  }
}

/** 一键点击静音 / 恢复播报（2026-12-08 用户拍板）。 */
export function toggleBroadcastMute() {
  if (state.mode === "off") {
    setBroadcastMode(state.lastActiveMode || "core");
  } else {
    setBroadcastMode("off");
  }
}

/** 首次任意点击/按键时静默解锁浏览器音频通道（免专门去点小黄钮）。 */
export function unlockAudioSilently() {
  if (state.audioUnlocked) return;
  state = { ...state, audioUnlocked: true };
  emit();
  void unlockAudio();
}

export function markAudioUnlocked() {
  if (state.audioUnlocked) return;
  state = { ...state, audioUnlocked: true };
  emit();
  void unlockAudio().then(() => {
    if (getBroadcastSessionState().active) {
      speakBroadcast({ priority: "p1", tone: "light", speech: "语音已就绪" }, state.rate, { onBlocked: markSpeechBlocked });
    }
  });
}

/** speechSynthesis 被浏览器拦音（not-allowed / audio-busy / synthesis-unavailable / language-unavailable）
 *  时的回退（2026-12-10 拍板）：撤销「已解锁」标记，让播报条重新显示「点此解锁语音」
 *  并重绑首次手势监听（pointerdown/keydown → unlockAudioSilently）；AudioContext 通了不代表 TTS 通。 */
export function markSpeechBlocked() {
  if (!state.audioUnlocked) return;
  state = { ...state, audioUnlocked: false };
  emit();
}

export function cycleBroadcastRate() {
  const idx = RATES.findIndex((r) => Math.abs(r - state.rate) < 0.05);
  const next = RATES[(idx + 1) % RATES.length];
  state = { ...state, rate: next };
  emit();
  try {
    window.localStorage.setItem(BROADCAST_STORAGE_RATE, String(next));
  } catch {
    /* ignore */
  }
}

/** 切换播报女声（2026-12-10 拍板：/intraday 顶部播报条下拉，选后立即试听）。
 *  voiceKey = "" 表示恢复「自动优选」并清除记忆；试听不受午休/收盘静音限制、不写入战报 feed，
 *  任何时段切换都能立刻听出效果。 */
export function setBroadcastVoice(voiceKey: string, options?: { preview?: boolean }) {
  const next = String(voiceKey ?? "").trim();
  state = { ...state, voiceKey: next };
  emit();
  setPreferredBroadcastVoice(next);
  try {
    if (next) window.localStorage.setItem(BROADCAST_STORAGE_VOICE, next);
    else window.localStorage.removeItem(BROADCAST_STORAGE_VOICE);
  } catch {
    /* ignore */
  }
  if (options?.preview !== false) {
    // 试听只念一遍、不进战报；AudioContext 解锁失败也不阻断 TTS 试听
    void unlockAudio()
      .catch(() => {})
      .then(() => {
        speakBroadcast(
          { priority: "p1", tone: "light", speech: "女声已切换，允许试错，五闸全通" },
          state.rate,
          { onBlocked: markSpeechBlocked },
        );
      });
  }
}

export function appendBroadcastFeed(accepted: BroadcastEvent[]) {
  if (accepted.length === 0) return;
  const p0Count = accepted.filter((e) => e.priority === "p0").length;
  const nextFeed = [...accepted, ...state.feed].slice(0, MAX_FEED_ITEMS);
  state = {
    ...state,
    feed: nextFeed,
    unreadP0: state.unreadP0 + p0Count,
  };
  writeTodayFeed(nextFeed);
  emit();
}

export function clearBroadcastUnread() {
  if (state.unreadP0 === 0) return;
  state = { ...state, unreadP0: 0 };
  emit();
}

export function clearBroadcastFeed() {
  state = { ...state, feed: [], unreadP0: 0 };
  emit();
  if (typeof window !== "undefined") {
    try {
      window.localStorage.removeItem(BROADCAST_STORAGE_FEED);
    } catch {
      /* ignore */
    }
  }
}

export function triggerTestBroadcast() {
  const nowMs = Date.now();
  const sample: BroadcastEvent = {
    id: `test-${nowMs}`,
    dedupeKey: `test:${nowMs}`,
    ts: nowMs,
    timeLabel: formatClockLabel(nowMs),
    priority: "p1",
    scope: "market",
    tone: "attack",
    title: "播报自检 · 红灯防守/绿灯机会/穿零前哨通道就绪",
    speech: "副屏语音就绪，红灯防守，绿灯机会",
  };
  state = {
    ...state,
    audioUnlocked: true,
    feed: [sample, ...state.feed].slice(0, MAX_FEED_ITEMS),
  };
  emit();
  void unlockAudio().then(() => speakBroadcast(sample, state.rate, { onBlocked: markSpeechBlocked }));
}

export function replayBroadcastEvent(ev: BroadcastEvent) {
  if (!state.audioUnlocked) {
    state = { ...state, audioUnlocked: true };
    emit();
  }
  // 手动重播只念一遍（speakBroadcast 内部 repeatGate=false）
  void unlockAudio().then(() => speakBroadcast(ev, state.rate, { onBlocked: markSpeechBlocked }));
}

/** 仅供单测：重置模块级 store（含 hydrated），用于模拟刷新后重新水合。生产代码禁止调用。 */
export function __resetBroadcastStoreForTest() {
  state = { ...state, audioUnlocked: false, feed: [], unreadP0: 0, hydrated: false, voiceKey: "" };
  setPreferredBroadcastVoice("");
  emit();
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

function getSnapshot() {
  return state;
}

export function useBroadcastStore(): BroadcastStoreState {
  return useSyncExternalStore(subscribe, getSnapshot, getSnapshot);
}
