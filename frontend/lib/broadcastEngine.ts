"use client";

import type {
  IntradayFundShift,
  OpeningSignalsResponse,
  ReviewPoolItem,
  SkyeyeEvent,
  WatchRow,
  WatchRuleFiredEvent,
} from "@/types";
import type { RhythmAlertEvent } from "@/components/intraday/rhythmAlerts";
import { playAlert } from "@/components/watch/alertSound";

export type BroadcastMode = "off" | "core" | "all";
export type BroadcastPriority = "p0" | "p1" | "p2";
export type BroadcastScope = "mine" | "market";
export type BroadcastTone = "attack" | "defense" | "light";

export interface BroadcastEvent {
  id: string;
  dedupeKey: string;
  ts: number;
  timeLabel: string;
  priority: BroadcastPriority;
  scope: BroadcastScope;
  /** 三色声纹提示音：defense 防守双降调 / attack 机会双升调 / light 节奏单轻叮 */
  tone?: BroadcastTone;
  title: string;
  speech: string;
  symbol?: string;
  name?: string;
  /** # 2026-12-10 拍板：仅反转与防守大盘闸门重复播报两遍+强提示音，个股与板块绝不重复
   *  reversal=反转解锁闸门（attack 号角）/ defense=防守·证伪闸门（下行警示） */
  gate?: "reversal" | "defense";
}

/** 价格口语化：整数去 .00（69.00 → 69），小数最多保留 2 位去尾零。 */
function compactPrice(v: number): string {
  return Number.isFinite(v) ? String(Number(v.toFixed(2))) : "";
}

/** 证伪长因压缩为 4~6 字口语核心词，保证语音 ≤3 秒说完。 */
function shortRevokeCause(reason: string): string {
  if (reason.includes("主力回吐")) return "主力回吐";
  if (reason.includes("炸板率")) return "炸板飙升";
  if (reason.includes("上证50")) return "上证50走弱";
  if (reason.includes("上证指数")) return "上证翻绿";
  if (reason.includes("补跌")) return "触发补跌潮";
  if (reason.includes("跌停")) return "跌停激增";
  return "条件破坏";
}

export const BROADCAST_STORAGE_MODE = "gpgzt-broadcast-mode";
export const BROADCAST_STORAGE_RATE = "gpgzt-broadcast-rate";
/** 2026-12-10 拍板：首选中文女声 key 持久化键（缺省/空串 = 自动优选最高分女声）。 */
export const BROADCAST_STORAGE_VOICE = "gpgzt-broadcast-voice";
export const BROADCAST_CUSTOM_EVENT = "gpgzt:broadcast-events";

const P0_COOLDOWN_MS = 3 * 60_000;
const P1_COOLDOWN_MS = 5 * 60_000;
/** 大盘闸门极短冷却（2026-12-10 拍板）：真翻转 unlock→revoked→re-unlock 不能被 3 分钟 P0 冷却吞掉。 */
const GATE_COOLDOWN_MS = 15_000;
/** 分类止盈同票同级当日去重冷却（6h 覆盖全天交易时段，跨日自动清 Map）：绝不复读轰炸。 */
const TP_DAILY_COOLDOWN_MS = 6 * 60 * 60_000;
/** 盘中资金动向拐点同格局 15 分钟冷却，避免 10 分钟快照边界抖动连响。 */
const FUND_SHIFT_COOLDOWN_MS = 15 * 60_000;

/** 闸门语音防掐断保护窗：期间普通 P0 批次不得 cancel 正在重复两遍的闸门播报。 */
const GATE_PROTECT_MS = 10_000;
let gateProtectUntilMs = 0;

/** 2026-12-10 拍板：首选中文女声 key（"" = 自动优选最高分女声），由 broadcastStore 水合/切换时同步。 */
let preferredVoiceKey = "";

export function setPreferredBroadcastVoice(voiceKey: string): void {
  preferredVoiceKey = String(voiceKey ?? "").trim();
}

export function getPreferredBroadcastVoice(): string {
  return preferredVoiceKey;
}

/** 仅供单测清理模块级保护窗状态与首选音色（避免用例间 10s 窗口/音色串扰）。 */
export function resetBroadcastSpeechState() {
  gateProtectUntilMs = 0;
  preferredVoiceKey = "";
  releaseBroadcastAudioLeader();
}

/** 2026-12-15 防双语音同时说话：跨标签页唯一发声主控锁（/intraday 标签页优先拿锁，切走/关闭后 4.5s 自动接管）。 */
export const AUDIO_LEADER_STORAGE_KEY = "gpgzt-broadcast-audio-leader-v1";
const AUDIO_LEADER_TTL_MS = 4500;
let tabInstanceId = "";

function getTabInstanceId(): string {
  if (!tabInstanceId) {
    tabInstanceId = `tab-${Math.random().toString(36).slice(2, 10)}`;
  }
  return tabInstanceId;
}

export function claimBroadcastAudioLeader(preferLeader = false, nowMs = Date.now()): boolean {
  if (typeof window === "undefined") return true;
  try {
    const storage = window.localStorage;
    if (!storage) return true;
    const myId = getTabInstanceId();
    const myPrio = preferLeader ? 1 : 0;
    const raw = storage.getItem(AUDIO_LEADER_STORAGE_KEY);
    if (raw) {
      const parsed = JSON.parse(raw) as { tabId?: string; priority?: number; expiresAt?: number } | null;
      const alive = parsed && typeof parsed.expiresAt === "number" && parsed.expiresAt > nowMs;
      if (alive && parsed.tabId && parsed.tabId !== myId) {
        const holderPrio = typeof parsed.priority === "number" ? parsed.priority : 0;
        if (holderPrio >= myPrio) {
          return false;
        }
      }
    }
    storage.setItem(
      AUDIO_LEADER_STORAGE_KEY,
      JSON.stringify({ tabId: myId, priority: myPrio, expiresAt: nowMs + AUDIO_LEADER_TTL_MS }),
    );
    return true;
  } catch {
    return true;
  }
}

export function releaseBroadcastAudioLeader(): void {
  if (typeof window === "undefined" || !tabInstanceId) return;
  try {
    const storage = window.localStorage;
    if (!storage) return;
    const raw = storage.getItem(AUDIO_LEADER_STORAGE_KEY);
    if (!raw) return;
    const parsed = JSON.parse(raw) as { tabId?: string } | null;
    if (parsed?.tabId === tabInstanceId) {
      storage.removeItem(AUDIO_LEADER_STORAGE_KEY);
    }
  } catch {
    /* ignore */
  }
}

export function parseSavedBroadcastMode(raw: string | null): BroadcastMode {
  // 2026-12-08 用户拍板：默认开启语音（core=仅核心突发），仅用户显式点击静音时保持 off
  if (raw === "off") return "off";
  if (raw === "all") return "all";
  if (raw === "core" || raw === "mine") return "core";
  return "core";
}

export interface BroadcastSessionState {
  /** 是否处于 A 股盘中可发声窗口（工作日 09:15-11:30 / 13:00-15:00） */
  active: boolean;
  /** 非发声窗口时的静默标签；发声窗口内为 null */
  muteLabel: "已收盘静音" | "午休静音" | "盘前静音" | null;
}

/** 盘中语音时段守卫（2026-12-08 用户拍板：收盘自动静音，15:00 后/午休/盘前/周末绝不扰民）。 */
export function getBroadcastSessionState(now: Date = new Date()): BroadcastSessionState {
  const day = now.getDay();
  if (day === 0 || day === 6) {
    return { active: false, muteLabel: "已收盘静音" };
  }
  const minutes = now.getHours() * 60 + now.getMinutes();
  if (minutes >= 9 * 60 + 15 && minutes <= 11 * 60 + 30) {
    return { active: true, muteLabel: null };
  }
  if (minutes >= 13 * 60 && minutes <= 15 * 60) {
    return { active: true, muteLabel: null };
  }
  if (minutes > 11 * 60 + 30 && minutes < 13 * 60) {
    return { active: false, muteLabel: "午休静音" };
  }
  if (minutes < 9 * 60 + 15) {
    return { active: false, muteLabel: "盘前静音" };
  }
  return { active: false, muteLabel: "已收盘静音" };
}

export function formatClockLabel(ts: number): string {
  const d = new Date(ts);
  const hh = String(d.getHours()).padStart(2, "0");
  const mm = String(d.getMinutes()).padStart(2, "0");
  const ss = String(d.getSeconds()).padStart(2, "0");
  return `${hh}:${mm}:${ss}`;
}

export function normalizeCode6(raw: string | undefined | null): string {
  const digits = String(raw || "").replace(/\D/g, "");
  return digits.length >= 6 ? digits.slice(-6) : String(raw || "").trim();
}

/** 突发炸板并发压缩：同一批 ≥3 条个股炸板合并成一句播报，防止队列拥堵。 */
export function compressBurstEvents(events: BroadcastEvent[]): BroadcastEvent[] {
  const brokenEvents: BroadcastEvent[] = [];
  const rest: BroadcastEvent[] = [];
  for (const ev of events) {
    if (ev.dedupeKey.startsWith("rhythm:broken:")) {
      brokenEvents.push(ev);
    } else {
      rest.push(ev);
    }
  }
  if (brokenEvents.length < 3) return events;
  const first = brokenEvents[0];
  const names = brokenEvents
    .map((e) => e.name)
    .filter(Boolean)
    .slice(0, 3)
    .join("、");
  const merged: BroadcastEvent = {
    id: `burst-broken-${first.ts}`,
    dedupeKey: "rhythm:broken:burst",
    ts: first.ts,
    timeLabel: first.timeLabel,
    priority: "p0",
    scope: "market",
    tone: "defense",
    title: `突发炸板潮 · ${brokenEvents.length}只核心股炸板${names ? `（含${names}）` : ""}`,
    speech: `炸板潮，${brokenEvents.length}只炸板，警惕`,
  };
  return [merged, ...rest];
}

/** 按播报档位过滤 + 同源冷却去重（会原地更新 cooldownMap）。
 *  - off: 不播
 *  - core: 仅核心突发（全部 P0 急报：板块接力起爆/高标炸板/大盘转防守/自选预警）
 *    （2026-12-09 拍板：全市场「封单骤降」已下线语音与「刚发生」推送；自选/持仓个股的封单衰减
 *      仍由 buildWatchBroadcastEvents 的 scope:"mine" 边沿通道独立播报）
 *  - all: 全市场播报（P0 + P1 全部增量拐点）
 */
export function filterAndDedupeEvents(
  incoming: BroadcastEvent[],
  cooldownMap: Map<string, number>,
  nowMs: number,
  mode: BroadcastMode,
): BroadcastEvent[] {
  if (mode === "off" || incoming.length === 0) return [];
  const compressed = compressBurstEvents(incoming);
  const accepted: BroadcastEvent[] = [];
  for (const ev of compressed) {
    if (mode === "core" && ev.priority !== "p0") continue;
    // 闸门走极短冷却；分类止盈同票同级当日仅播 1 次；资金动向切换 15 分钟冷却
    const cooldown = ev.gate
      ? GATE_COOLDOWN_MS
      : ev.dedupeKey.startsWith("watch:tp:")
        ? TP_DAILY_COOLDOWN_MS
        : ev.dedupeKey.startsWith("market:fund-shift:")
          ? FUND_SHIFT_COOLDOWN_MS
          : ev.priority === "p0"
            ? P0_COOLDOWN_MS
            : P1_COOLDOWN_MS;
    const prevTs = cooldownMap.get(ev.dedupeKey);
    if (prevTs != null && nowMs - prevTs < cooldown) continue;
    cooldownMap.set(ev.dedupeKey, nowMs);
    accepted.push(ev);
  }
  return accepted;
}

/** 持仓防守价红线检测：仅限盘中实时价（严禁盘后用收盘价反复误播）。 */
export function buildHoldingStopEvents(
  poolItems: ReviewPoolItem[],
  watchByCode: Map<string, WatchRow>,
  nowMs: number,
): BroadcastEvent[] {
  const out: BroadcastEvent[] = [];
  const timeLabel = formatClockLabel(nowMs);
  for (const item of poolItems) {
    if (item.priority !== "holding" && item.latest_position_status !== "holding") continue;
    const stop = Number(item.active_stop_price || 0);
    if (!(stop > 0)) continue;
    const code = normalizeCode6(item.symbol);
    const liveRow = watchByCode.get(code);
    const price = liveRow?.price && liveRow.price > 0 ? liveRow.price : null;
    if (price == null) continue;
    const distPct = ((price - stop) / stop) * 100;
    if (price <= stop) {
      out.push({
        id: `stop-breach-${code}-${nowMs}`,
        dedupeKey: `stop:breach:${code}`,
        ts: nowMs,
        timeLabel,
        priority: "p0",
        scope: "mine",
        tone: "defense",
        symbol: code,
        name: item.name || code,
        title: `持仓破防守价 · ${item.name} (${price.toFixed(2)} ≤ ${stop.toFixed(2)})`,
        speech: `破位，${item.name || code}破${compactPrice(stop)}，止损`,
      });
    } else if (distPct <= 1.5) {
      out.push({
        id: `stop-near-${code}-${nowMs}`,
        dedupeKey: `stop:near:${code}`,
        ts: nowMs,
        timeLabel,
        priority: "p0",
        scope: "mine",
        tone: "defense",
        symbol: code,
        name: item.name || code,
        title: `逼近防守价 · ${item.name} (距防守位 ${distPct.toFixed(1)}%)`,
        speech: `预警，${item.name || code}逼近防守价`,
      });
    }
  }
  return out;
}

/** 对齐 backend/watch_rules.py & watchAlerts.ts 真实信号键。 */
const DEFENSE_SIGNAL_LABELS: Record<string, string> = {
  dive: "急跳水",
  seal_down: "封跌停",
  limit_down: "触及跌停",
  zha_ban: "涨停炸板",
  broken_limit: "涨停炸板",
  seal_decay: "封单骤降",
  outflow: "主力出逃",
  "verdict:trap": "拉高疑似诱多",
  "verdict:dump": "疑似主力出货",
  "holding:clear": "持仓触发清仓红线",
  "holding:reduce": "持仓触发减仓提示",
};

const ATTACK_SIGNAL_LABELS: Record<string, string> = {
  seal_up: "强势封板",
  limit_up: "强势封板",
  surge: "盘中急拉",
};

/** 分时T0（v3.1 实验，2026-12-09 拍板）：三信号一律 P0 + scope:mine，默认 core 档长挂
 *  /intraday 副屏即可自动口播；口语 ≤3 秒（动作词 + 名字 + 口语化价），明细留屏幕。
 *  价格优先取信号点成交价（高抛价/回补价），缺档回落行现价。 */
const T0_SIGNAL_SPECS: Record<string, {
  tone: BroadcastTone;
  title: string;
  speech: string;
  priceOf: (row: WatchRow | undefined) => number | null;
}> = {
  t0_sell: {
    tone: "defense",
    title: "分时高抛",
    speech: "高抛",
    priceOf: (row) => row?.t0?.sell?.price ?? row?.price ?? null,
  },
  t0_cover: {
    tone: "attack",
    title: "均价回补",
    speech: "回补",
    priceOf: (row) => row?.t0?.cover?.price ?? row?.price ?? null,
  },
  t0_deep_cover: {
    tone: "attack",
    title: "弱单深补",
    speech: "深补",
    priceOf: (row) => row?.t0?.cover?.price ?? row?.price ?? null,
  },
};

const TRADE_CAT_SHORT: Record<string, string> = {
  offense: "科技",
  consumer: "消费",
  cyclical: "周期",
  defense: "防御",
};

/** 2026-12-10 全天按分类止盈播报（≤3.5 秒极简动作口令，挂 /intraday 副屏自动口播；同票同级全天最多 1 次）。 */
const TAKEPROFIT_SIGNAL_SPECS: Record<string, {
  priority: BroadcastPriority;
  tone: BroadcastTone;
  title: (name: string, row: WatchRow | undefined, detail: string) => string;
  speech: (name: string, row: WatchRow | undefined) => string;
}> = {
  tp_zha_ban: {
    priority: "p0",
    tone: "defense",
    title: (name, row, detail) => `[${row?.trade_category_label || "分类"}] 先止盈 · ${name} 炸板破均${detail ? `（${detail}）` : ""}`,
    speech: (name, row) => `先止盈，${name}，${TRADE_CAT_SHORT[row?.trade_category || ""] || ""}炸板破均`,
  },
  tp_verdict_risk: {
    priority: "p0",
    tone: "defense",
    title: (name, row, detail) => `[${row?.trade_category_label || "分类"}] 先止盈 · ${name} ${row?.verdict?.verdict === "dump" ? "疑似出货" : "疑似诱多"}${detail ? `（${detail}）` : ""}`,
    speech: (name, row) => `先止盈，${name}，${row?.verdict?.verdict === "dump" ? "疑似出货" : "疑似诱多"}`,
  },
  tp_spike_diverge: {
    priority: "p0",
    tone: "defense",
    title: (name, row, detail) => `[${row?.trade_category_label || "进攻"}] 高抛止盈 · ${name} 逆板冲高${detail ? `（${detail}）` : ""}`,
    speech: (name) => `高抛止盈，${name}，逆板块冲高`,
  },
  tp_flow_giveback: {
    priority: "p0",
    tone: "defense",
    title: (name, row, detail) => `[${row?.trade_category_label || "分类"}] 减仓止盈 · ${name} 主力连撤${detail ? `（${detail}）` : ""}`,
    speech: (name) => `减仓止盈，${name}，主力连撤`,
  },
  tp_defense_pulse: {
    priority: "p1",
    tone: "light",
    title: (name, _row, detail) => `[防御红利] 护盘脉冲 · ${name} 逢高不追${detail ? `（${detail}）` : ""}`,
    speech: (name) => `护盘拉升，${name}，逢高不追`,
  },
  tp_lag_sector: {
    priority: "p1",
    tone: "light",
    title: (name, _row, detail) => `[内需消费] 弱于主线 · ${name} 先降档${detail ? `（${detail}）` : ""}`,
    speech: (name) => `弱于板块，${name}，先降档`,
  },
};

/** 资金流断供提醒（auto:outflow:gap:*）：数据源状态通知不是交易指令，绝不语音播报
 *  （2026-12-09 拍板；前端 attachRuleSignals 同步不挂行）。 */
const OUTFLOW_GAP_RULE_PREFIX = "auto:outflow:gap:";

/** 自选信号边沿 + 盯单规则触发 → 播报事件。
 *  freshSignalKeys 元素格式必须为 `${code}:${sigKey}`（支持 sigKey 自身含冒号如 `verdict:trap`）。 */
export function buildWatchBroadcastEvents(
  freshSignalKeys: string[],
  freshRuleEvents: WatchRuleFiredEvent[],
  watchByCode: Map<string, WatchRow>,
  nowMs: number,
): BroadcastEvent[] {
  const out: BroadcastEvent[] = [];
  const timeLabel = formatClockLabel(nowMs);

  for (const ev of freshRuleEvents) {
    if (ev.severity === "info") continue;
    if (ev.rule_id.startsWith(OUTFLOW_GAP_RULE_PREFIX)) continue;
    const code = normalizeCode6(ev.code);
    // 2026-12-21 进化审 Shape A：机械拦截不在当前自选池内的陈旧规则事件，移出自选即刻静音
    if (!watchByCode.has(code)) continue;
    const isP0 = ev.severity === "urgent";
    out.push({
      id: `rule-${ev.id}`,
      dedupeKey: `rule:${code}:${ev.rule_id}`,
      ts: nowMs,
      timeLabel,
      priority: isP0 ? "p0" : "p1",
      scope: "mine",
      tone: isP0 ? "defense" : "light",
      symbol: code,
      name: ev.name || code,
      title: `盯单规则 · ${ev.name} ${ev.rule_name}`,
      speech: `${ev.name || code}${ev.rule_name}`,
    });
  }

  for (const rawKey of freshSignalKeys) {
    const colonIdx = rawKey.indexOf(":");
    if (colonIdx <= 0) continue;
    const code = normalizeCode6(rawKey.slice(0, colonIdx));
    const sigKey = rawKey.slice(colonIdx + 1);
    const row = watchByCode.get(code);
    const name = row?.name || code;
    const sigObj = row?.signals?.find((s) => s.key === sigKey);
    const t0Spec = T0_SIGNAL_SPECS[sigKey];
    const tpSpec = TAKEPROFIT_SIGNAL_SPECS[sigKey];
    if (tpSpec) {
      const detail = sigObj?.detail || "";
      out.push({
        id: `watch-tp-${code}-${sigKey}-${nowMs}`,
        dedupeKey: `watch:tp:${code}:${sigKey}`,
        ts: nowMs,
        timeLabel,
        priority: tpSpec.priority,
        scope: "mine",
        tone: tpSpec.tone,
        symbol: code,
        name,
        title: tpSpec.title(name, row, detail),
        speech: tpSpec.speech(name, row),
      });
    } else if (t0Spec) {
      const rawPrice = t0Spec.priceOf(row);
      const price = rawPrice != null && Number.isFinite(rawPrice) && rawPrice > 0 ? rawPrice : null;
      out.push({
        id: `watch-sig-${code}-${sigKey}-${nowMs}`,
        dedupeKey: `watch:sig:${code}:${sigKey}`,
        ts: nowMs,
        timeLabel,
        priority: "p0",
        scope: "mine",
        tone: t0Spec.tone,
        symbol: code,
        name,
        title: `${t0Spec.title} · ${name}${price != null ? ` (${price.toFixed(2)})` : ""}`,
        speech: `${t0Spec.speech}，${name}${price != null ? compactPrice(price) : ""}`,
      });
    } else if (DEFENSE_SIGNAL_LABELS[sigKey]) {
      const label = DEFENSE_SIGNAL_LABELS[sigKey];
      // 2026-12-15 拍板：战报标题透传后端实数明细（价/回撤/封单峰值→现值），口播保持极简
      const detail = (sigObj?.detail || "").trim();
      out.push({
        id: `watch-sig-${code}-${sigKey}-${nowMs}`,
        dedupeKey: `watch:sig:${code}:${sigKey}`,
        ts: nowMs,
        timeLabel,
        priority: "p0",
        scope: "mine",
        tone: "defense",
        symbol: code,
        name,
        title: `自选预警 · ${name} ${label}${detail ? `（${detail}）` : ""}`,
        speech: `警惕，${name}${label}`,
      });
    } else if (ATTACK_SIGNAL_LABELS[sigKey]) {
      const label = ATTACK_SIGNAL_LABELS[sigKey];
      const detail = (sigObj?.detail || "").trim();
      out.push({
        id: `watch-sig-${code}-${sigKey}-${nowMs}`,
        dedupeKey: `watch:sig:${code}:${sigKey}`,
        ts: nowMs,
        timeLabel,
        priority: "p1",
        scope: "mine",
        tone: "attack",
        symbol: code,
        name,
        title: `自选异动 · ${name} ${label}${detail ? `（${detail}）` : ""}`,
        speech: `${name}${label}`,
      });
    }
  }
  return out;
}

export interface OpeningTransitionState {
  primed: boolean;
  verdict: string | null;
  severeWave: boolean;
  reversalStage: string | null;
  momentumStage: string | null;
  reversalUnlockStage?: string | null;
  crossZeroBucket?: string | null;
}

export function diffOpeningSignalEvents(
  prev: OpeningTransitionState,
  opening: OpeningSignalsResponse | null,
  nowMs: number,
): { next: OpeningTransitionState; events: BroadcastEvent[] } {
  if (!opening || opening.status !== "ok" || !opening.is_today_live) {
    return { next: prev, events: [] };
  }
  const verdict = opening.verdict ?? null;
  const severeWave = Boolean(opening.selloff_wave?.severe);
  const reversalStage = opening.reversal_warning?.stage ?? null;
  const momentumStage = opening.fund_momentum?.stage ?? null;
  const reversalUnlockStage = opening.intraday_reversal_unlock?.stage ?? null;
  const crossZeroBucket = opening.intraday_reversal_unlock?.curve_markers?.cross_zero_bucket ?? null;
  const next: OpeningTransitionState = {
    primed: true,
    verdict,
    severeWave,
    reversalStage,
    momentumStage,
    reversalUnlockStage,
    crossZeroBucket,
  };
  if (!prev.primed) {
    return { next, events: [] };
  }
  const events: BroadcastEvent[] = [];
  const timeLabel = formatClockLabel(nowMs);

  // 2026-12-08 拍板 + 3秒极简指令改版：耳朵只听结论动作，屏幕给明细数据
  if (reversalUnlockStage === "unlocked" && prev.reversalUnlockStage !== "unlocked") {
    const u = opening.intraday_reversal_unlock;
    const mainYi = u?.metrics?.main_net_yi;
    events.push({
      id: `reversal-unlock-${nowMs}`,
      dedupeKey: "market:reversal-unlock:unlocked",
      ts: nowMs,
      timeLabel,
      priority: "p0",
      scope: "market",
      tone: "attack",
      title: `退潮反转五闸全通 · 解锁 1/6 轻仓试错（${mainYi != null ? `+${Math.round(mainYi)}亿` : "共振确认"}）`,
      speech: "允许试错，五闸全通，限六分之一仓",
      gate: "reversal",
    });
  } else if (reversalUnlockStage === "revoked" && prev.reversalUnlockStage !== "revoked") {
    const reason = opening.intraday_reversal_unlock?.revoke_reason || "关键条件破坏";
    events.push({
      id: `reversal-revoke-${nowMs}`,
      dedupeKey: "market:reversal-unlock:revoked",
      ts: nowMs,
      timeLabel,
      priority: "p0",
      scope: "market",
      tone: "defense",
      title: `反转证伪 · 已收回买进指示（${reason}）`,
      speech: `证伪，停止加仓，${shortRevokeCause(reason)}`,
      gate: "defense",
    });
  } else if (
    crossZeroBucket
    && !prev.crossZeroBucket
    && opening.intraday_reversal_unlock?.in_retreat_context
  ) {
    // 🟡 节奏前哨（全市场播报档）：主力穿零翻红第一拐点轻提醒
    events.push({
      id: `cross-zero-${nowMs}`,
      dedupeKey: "market:reversal-unlock:cross-zero",
      ts: nowMs,
      timeLabel,
      priority: "p1",
      scope: "market",
      tone: "light",
      title: `主力穿零翻红 (${crossZeroBucket}) · 关注反转蓄势`,
      speech: "主力穿零翻红，关注反转",
    });
  }

  if (verdict === "defend" && prev.verdict !== "defend") {
    events.push({
      id: `open-defend-${nowMs}`,
      dedupeKey: "market:opening:defend",
      ts: nowMs,
      timeLabel,
      priority: "p0",
      scope: "market",
      tone: "defense",
      title: "开盘三信号转入防守",
      speech: "防守，开盘转弱，停开新仓",
      gate: "defense",
    });
  }
  if (severeWave && !prev.severeWave) {
    const cnt = opening.selloff_wave?.wave_count ?? 0;
    events.push({
      id: `open-wave-${nowMs}`,
      dedupeKey: "market:opening:selloff-wave",
      ts: nowMs,
      timeLabel,
      priority: "p0",
      scope: "market",
      tone: "defense",
      title: `辨识度补跌潮 · ${cnt}只昨涨停跌停`,
      speech: `补跌潮，${cnt}只昨板跌停`,
      gate: "defense",
    });
  }
  const isHighRev = reversalStage === "warn" || reversalStage === "confirm";
  const wasHighRev = prev.reversalStage === "warn" || prev.reversalStage === "confirm";
  if (isHighRev && !wasHighRev) {
    events.push({
      id: `open-rev-${nowMs}`,
      dedupeKey: "market:opening:reversal-high",
      ts: nowMs,
      timeLabel,
      priority: "p0",
      scope: "market",
      tone: "defense",
      title: `冲高回落反转预警（${opening.reversal_warning?.stage_label || reversalStage}）`,
      speech: "警惕，冲高回落，停追",
    });
  }
  const isMomBad = momentumStage === "outflow" || momentumStage === "decay";
  const wasMomBad = prev.momentumStage === "outflow" || prev.momentumStage === "decay";
  if (isMomBad && !wasMomBad) {
    const label = opening.fund_momentum?.stage_label || (momentumStage === "outflow" ? "资金转流出" : "资金动能衰减");
    events.push({
      id: `open-mom-${nowMs}`,
      dedupeKey: `market:momentum:${momentumStage}`,
      ts: nowMs,
      timeLabel,
      priority: "p0",
      scope: "market",
      tone: "defense",
      title: `主力资金拐点 · ${label}`,
      speech: momentumStage === "outflow" ? "主力转流出，停追" : "主力衰减，停追",
    });
  }
  return { next, events };
}

/** 天眼流新增高价值事件 → 语音播报（板块接力起爆 P0、高位回封 P1）。 */
export function buildSkyeyeBroadcastEvents(
  events: SkyeyeEvent[],
  seenKeys: Set<string>,
  nowMs: number,
): BroadcastEvent[] {
  const out: BroadcastEvent[] = [];
  const timeLabel = formatClockLabel(nowMs);
  for (const ev of events) {
    const key = `${ev.ts}|${ev.kind}|${ev.code || ev.sector}|${ev.summary}`;
    if (seenKeys.has(key)) continue;
    seenKeys.add(key);

    if (ev.kind === "sector") {
      const sector = ev.sector || "新主线";
      const countMatch = ev.summary.match(/(\d+)\s*[只家]/);
      const speech = countMatch ? `${sector}起爆，${countMatch[1]}只封板` : `${sector}起爆`;
      out.push({
        id: `sky-sector-${sector}-${nowMs}-${out.length}`,
        dedupeKey: `skyeye:sector:${sector}:${ev.time}`,
        ts: nowMs,
        timeLabel: ev.time ? `${ev.time}:00` : timeLabel,
        priority: "p0",
        scope: "market",
        tone: "attack",
        title: `板块起爆 · ${ev.summary}`,
        speech,
      });
    } else if (ev.kind === "reseal") {
      const streak = Number((ev.detail as { streak?: number } | undefined)?.streak ?? 1);
      if (streak >= 2) {
        const code = normalizeCode6(ev.code);
        out.push({
          id: `sky-reseal-${code}-${nowMs}-${out.length}`,
          dedupeKey: `skyeye:reseal:${code}:${ev.time}`,
          ts: nowMs,
          timeLabel: ev.time ? `${ev.time}:00` : timeLabel,
          priority: "p1",
          scope: "market",
          tone: "attack",
          symbol: code,
          name: ev.name || code,
          title: `核心回封 · ${ev.name} ${streak}连板回封`,
          speech: `${ev.name || code}${streak}板回封`,
        });
      }
    }
  }
  return out;
}

/** 高标炸板口播名提取（2026-12-09 修复）：标题格式为「高标炸板：甲股、乙股」，
 *  优先取中/英文冒号后的股票名；无冒号时兼容旧空格格式「甲股 炸板」；最后剥掉尾部冗余「炸板」，
 *  由调用方统一拼 `${name}炸板`。旧实现按空格切分取到整句标题，导致口播成「高标炸板：甲股、乙股炸板」。 */
function extractBrokenStockName(title: string): string {
  const colonMatch = title.match(/[：:](.+)$/);
  const raw = colonMatch ? colonMatch[1] : title.split(" ")[0];
  return raw.replace(/炸板$/, "").trim();
}

/** 将盘中节奏页的 RhythmAlertEvent 转为统一播报事件（极简口语清洗）。 */
export function fromRhythmAlerts(alerts: RhythmAlertEvent[], nowMs: number): BroadcastEvent[] {
  const timeLabel = formatClockLabel(nowMs);
  return alerts.map((a, idx) => {
    const isBroken = a.kind === "high-board-broken";
    const isSurge = a.kind === "break-surge";
    const isP0 = isSurge || isBroken;
    const keySuffix = a.symbols.length > 0 ? a.symbols.join(",") : a.title;
    const stockName = isBroken ? extractBrokenStockName(a.title) : undefined;
    const speech = isSurge
      ? "炸板激增，警惕风险"
      : isBroken && stockName
        ? `${stockName}炸板`
        : a.title.split(/[·|（(]/)[0].trim().slice(0, 14);
    return {
      id: `rhythm-${a.kind}-${idx}-${nowMs}`,
      dedupeKey: isBroken ? `rhythm:broken:${keySuffix}` : `rhythm:${a.kind}:${keySuffix}`,
      ts: nowMs,
      timeLabel,
      priority: isP0 ? "p0" : "p1",
      scope: "market",
      tone: isP0 ? "defense" : "light",
      title: a.title,
      speech,
      symbol: a.symbols[0],
      name: stockName,
    };
  });
}

export interface UnifiedEnvironmentSummary {
  level: "defend" | "caution" | "attack" | "neutral";
  label: string;
  reason: string;
  brokenTone: "healthy" | "warn" | "danger" | "unknown";
}

/** 统一作战环境总令（fail-closed 取最严档，消灭 4 套判词与 3 套炸板率打架）。 */
export function computeUnifiedEnvironment(params: {
  opening?: OpeningSignalsResponse | null;
  gateOpen: boolean | null;
  brokenRatePct: number | null;
  downTotal: number;
  marketStateLabel?: string | null;
}): UnifiedEnvironmentSummary {
  const { opening, gateOpen, brokenRatePct, downTotal, marketStateLabel } = params;
  const brokenTone: UnifiedEnvironmentSummary["brokenTone"] =
    brokenRatePct == null
      ? "unknown"
      : brokenRatePct > 30
        ? "danger"
        : brokenRatePct >= 20
          ? "warn"
          : "healthy";

  const reasons: string[] = [];
  const openVerdict = opening?.verdict;
  const severeWave = Boolean(opening?.selloff_wave?.severe);
  const revStage = opening?.reversal_warning?.stage;
  const momStage = opening?.fund_momentum?.stage;
  const unlock = opening?.intraday_reversal_unlock;

  if (unlock?.stage === "revoked") {
    reasons.push(`反转证伪收回(${unlock.revoke_reason || "条件破坏"})`);
  }
  if (openVerdict === "defend" && unlock?.stage !== "unlocked") reasons.push("开盘信号防守");
  if (severeWave) reasons.push("补跌潮触发");
  if (revStage === "confirm") reasons.push("冲高回落确认");
  if (momStage === "outflow") reasons.push("主力转流出");
  if (downTotal >= 15) reasons.push(`跌停${downTotal}家`);

  if (reasons.length > 0) {
    return {
      level: "defend",
      label: unlock?.stage === "revoked" ? "反转证伪 · 停止加仓" : "防守控仓 · 慎追高",
      reason: reasons.slice(0, 2).join(" · "),
      brokenTone,
    };
  }

  // 2026-12-08 拍板：退潮日盘中 5 闸全通 → 独立试错解禁窗（严格锁 1/6 轻仓）
  if (unlock?.stage === "unlocked" && unlock.unlocked) {
    const mainYi = unlock.metrics?.main_net_yi;
    return {
      level: "attack",
      label: "反转试错窗 · 限 1/6 轻仓",
      reason: `五闸全通 · 上证翻红/50止跌${mainYi != null ? ` · 主力+${Math.round(mainYi)}亿` : ""}`,
      brokenTone,
    };
  }

  const cautions: string[] = [];
  if (revStage === "warn") cautions.push("反转预警");
  if (momStage === "decay") cautions.push("资金衰减");
  if (brokenTone === "danger") cautions.push(`炸板率${brokenRatePct?.toFixed(0)}%偏高`);
  if (gateOpen === false) cautions.push("情绪门未开");

  if (cautions.length > 0) {
    return {
      level: "caution",
      label: "结构博弈 · 只看主线核心",
      reason: cautions.slice(0, 2).join(" · "),
      brokenTone,
    };
  }

  if (openVerdict === "attack" && gateOpen === true && brokenTone !== "danger") {
    return {
      level: "attack",
      label: "进攻窗口 · 围绕主线做强",
      reason: marketStateLabel || "情绪门开 · 开盘偏强",
      brokenTone,
    };
  }

  return {
    level: "neutral",
    label: "常态轮动 · 按节奏跟随",
    reason: marketStateLabel || "无极端防守触发",
    brokenTone,
  };
}

/** 统一作战总令「非红 → 红灯（defend）」兜底 P0 语音急报（2026-12-08 补盲区）：
 *  若其他细分信号未播过（例如常规非退潮日仅因跌停扩至 ≥15 家把顶栏顶红），
 *  立即播报极简 P0 防守双降调指令，确保所有绿/黄转红 100% 无静音盲区。 */
export function diffUnifiedEnvDefendEvent(
  prevLevel: UnifiedEnvironmentSummary["level"] | null,
  nextEnv: UnifiedEnvironmentSummary,
  nowMs: number,
  options?: { suppressDueToSpecificAlert?: boolean },
): BroadcastEvent | null {
  if (prevLevel == null || prevLevel === "defend" || nextEnv.level !== "defend") {
    return null;
  }
  if (options?.suppressDueToSpecificAlert) {
    return null;
  }
  const primaryReason = (nextEnv.reason || "风险升温").split("·")[0].trim();
  const shortReason = primaryReason.replace(/[（(][^）)]*[）)]/g, "").slice(0, 8) || "风险升温";
  return {
    id: `unified-defend-${nowMs}`,
    dedupeKey: "market:unified-env:defend",
    ts: nowMs,
    timeLabel: formatClockLabel(nowMs),
    priority: "p0",
    scope: "market",
    tone: "defense",
    title: `总令转防守 · ${nextEnv.reason || "风险升温"}`,
    speech: `转防守，${shortReason}，停追`,
    gate: "defense",
  };
}

/** 2026-12-10 盘中资金动向切换拐点播报：仅在格局从上一有效态跃迁至有意义信号时发声。 */
export function diffFundShiftBroadcastEvent(
  prevRegime: IntradayFundShift["regime"] | null,
  fundShift: IntradayFundShift | null | undefined,
  nowMs: number,
): BroadcastEvent | null {
  if (!fundShift || fundShift.status !== "ready" || fundShift.priority === "none" || !fundShift.speech) {
    return null;
  }
  if (prevRegime == null || prevRegime === fundShift.regime) {
    return null;
  }
  const tone: BroadcastTone =
    fundShift.regime === "shift_to_defense" || fundShift.regime === "market_giveback"
      ? "defense"
      : fundShift.regime === "shift_risk_on"
        ? "attack"
        : "light";
  return {
    id: `fund-shift-${fundShift.regime}-${nowMs}`,
    dedupeKey: `market:fund-shift:${fundShift.regime}`,
    ts: nowMs,
    timeLabel: formatClockLabel(nowMs),
    priority: fundShift.priority,
    scope: "market",
    tone,
    title: `资金动向 · ${fundShift.headline || fundShift.speech}`,
    speech: fundShift.speech,
  };
}

export function publishBroadcastEvents(events: BroadcastEvent[]): void {
  if (typeof window === "undefined" || events.length === 0) return;
  window.dispatchEvent(new CustomEvent<BroadcastEvent[]>(BROADCAST_CUSTOM_EVENT, { detail: events }));
}

export function subscribeBroadcastEvents(
  handler: (events: BroadcastEvent[]) => void,
): () => void {
  if (typeof window === "undefined") return () => {};
  const listener = (ev: Event) => {
    const detail = (ev as CustomEvent<BroadcastEvent[]>).detail;
    if (Array.isArray(detail) && detail.length > 0) handler(detail);
  };
  window.addEventListener(BROADCAST_CUSTOM_EVENT, listener);
  return () => window.removeEventListener(BROADCAST_CUSTOM_EVENT, listener);
}

// =====================================================================
// 2026-12-10 拍板：中文女声自动优选（修复 macOS 选声 Bug）
// 旧正则把 tingting|meijia 与 zh-cn 混写，且按系统返回顺序取首个命中：macOS 语音按名称字母序
// 返回，Eloquence 机械电子男声「Eddy (Chinese (China mainland))」lang=zh-CN 排第一即被截胡。
// 现改为：先屏蔽机械电子音与男声，再按音质分级打分取最高分女声（大陆自然女声优先）；
// 用户可在 /intraday 顶部播报条手动切换，选定 key 持久化记忆。
// =====================================================================

type ZhVoiceLike = Pick<SpeechSynthesisVoice, "name" | "lang" | "voiceURI">;

/** 下拉选项：key = voiceURI || name（持久化的唯一标识），label 为展示用中文名，score 为音质分。 */
export type ZhVoiceOption = { key: string; name: string; label: string; lang: string; score: number };

/** macOS Eloquence 8 个机械电子音（名称按词边界匹配，或 voiceURI 含 eloquence）。 */
const ROBOTIC_VOICE_RE = /\b(?:Eddy|Flo|Grandma|Grandpa|Reed|Rocko|Sandy|Shelley)\b/i;

/** 常见中文男声：微软 Yun* 全系（含未逐一枚举的 Yunfeng/Yunhao/Yunye/Yunjhe）与粤语男声 Wanlung、
 *  macOS Li-mu / Lin-mu / Sin-ji-male / 声音1 / 声音3 / Voice 1 / Voice 3、讯飞 Kangkang / Zhiwei，
 *  以及名称含「男」或 male 的语音。注意：male 前排除字母（Female 不误杀）；
 *  声音2 / 声音4 是 macOS 实测已装的神经女声，绝不入列。 */
const MALE_VOICE_RE = new RegExp(
  [
    "\\b(?:yunjian|yunxi|yunxia|yunyang|yunze|yunfeng|yunhao|yunye|yunjhe|kangkang|zhiwei|wanlung|li-?mu|lin-?mu|sin-?ji-?male)\\b",
    "\\bmicrosoft\\b.*\\byun",
    "男",
    "(?:^|[^a-z])male",
    "声音\\s*[13](?!\\d)",
    "voice\\s*[13](?!\\d)",
  ].join("|"),
  "i",
);

/** 微软中文神经女声名单（未入名单但标 Natural 的微软语音同样按神经档计，男声已被上方名单先拦）。 */
const MS_FEMALE_RE = /\b(?:xiaoxiao|xiaoyi|xiaohan|xiaochen|xiaomeng|xiaomo|xiaoqiu|xiaorui|xiaoshuang|xiaoxuan|xiaoyan|xiaoyou|xiaozhen|hsiaochen|hsiaoyu|hiumaan|hiugaai)\b/i;

/** macOS 高级/神经女声特征：downloaded 高清嗓（premium/enhanced）、Siri 个人嗓（声音2/声音4）与内部代号。
 *  注意 voiceURI 常用下划线分隔（如 `_zh-CN_premium`），用 `(?:^|[^a-z])` 替代 `\b` 防止下划线吞词界。 */
const MAC_ADVANCED_RE = /(?:^|[^a-z])(?:premium|enhanced|siri|natural|neural|linfei|gryphon|lili|yu-?shu|shanshan)(?:$|[^a-z])|声音\s*[24](?!\d)/i;
const MAC_ADVANCED_PREMIUM_RE = /(?:^|[^a-z])(?:premium|gryphon)(?:$|[^a-z])|声音\s*4(?!\d)/i;
const MAC_ADVANCED_SIRI_RE = /(?:^|[^a-z])linfei(?:$|[^a-z])|声音\s*2(?!\d)/i;

function isZhVoiceLang(lang: string, name: string): boolean {
  return (
    /^(?:zh|cmn)(?:$|[-_])/i.test(lang)
    || /中文|普通话|普通話|國語|国语|華語|华语|chinese|mandarin|cantonese/i.test(name)
  );
}

/** 大陆普通话口径（lang=zh-CN/zh_CN/zh-Hans-CN/cmn-Hans-CN，或名称标明中国大陆/简体）。 */
function isMainlandZh(lang: string, name: string): boolean {
  return (
    /\b(?:zh|cmn)[-_](?:hans[-_])?cn\b/i.test(lang)
    || /中国大陆|内地|简体|普通话|mainland|simplified/i.test(name)
  );
}

function isCantoneseZh(lang: string, name: string): boolean {
  return (
    /\bzh[-_](?:hant[-_])?hk\b/i.test(lang)
    || /粤语|粵語|香港|hong kong/i.test(name)
  );
}

function isTaiwanZh(lang: string, name: string): boolean {
  return (
    /\bzh[-_](?:hant[-_])?tw\b|\bzh[-_]hant\b/i.test(lang)
    || /国语|國語|台灣|台湾|taiwan/i.test(name)
  );
}

export function isRoboticOrMaleZhVoice(v: ZhVoiceLike): boolean {
  if (!v || typeof v !== "object") return false;
  const name = String(v.name ?? "");
  const uri = String(v.voiceURI ?? "");
  return ROBOTIC_VOICE_RE.test(`${name} ${uri}`) || /eloquence/i.test(uri) || MALE_VOICE_RE.test(`${name} ${uri}`);
}

/** 音质分 + 档位（同分时档位靠前者胜：微软 > Google > macOS 高级 > 婷婷 > 美佳 > 善怡 > 其他）。 */
function scoreZhVoice(v: ZhVoiceLike | null | undefined): { score: number; tier: number } {
  const none = { score: -1, tier: 99 };
  if (!v || typeof v !== "object") return none;
  const name = String(v.name ?? "");
  const uri = String(v.voiceURI ?? "");
  const lang = String(v.lang ?? "").trim().toLowerCase();
  const text = `${name} ${uri}`;
  if (!isZhVoiceLang(lang, name)) return none;
  if (isRoboticOrMaleZhVoice(v)) return none;
  const cn = isMainlandZh(lang, name);

  // 1) 微软神经女声（Edge）：晓晓 +5 > 晓伊 +3，大陆 +2
  if (/\bmicrosoft\b/i.test(text) && (MS_FEMALE_RE.test(text) || /\bnatural\b/i.test(text))) {
    let score = 100;
    if (/\bxiaoxiao\b/i.test(text)) score += 5;
    if (/\bxiaoyi\b/i.test(text)) score += 3;
    if (cn) score += 2;
    return { score, tier: 0 };
  }
  // 2) Chrome 内置 Google 自然女声：普通话 92 > 台湾国语 84 > 粤语 76
  if (/\bgoogle\b/i.test(text)) {
    if (isCantoneseZh(lang, name)) return { score: 76, tier: 1 };
    if (isTaiwanZh(lang, name)) return { score: 84, tier: 1 };
    return { score: 92, tier: 1 };
  }
  // 3) macOS 高级/神经女声（Siri 个人嗓 声音4/声音2、gryphon、Linfei、高清嗓 Lili/Yu-shu/Shanshan）：
  //    86 基础，premium/gryphon/声音4 +4（90），Linfei/声音2 +2（88），大陆 +2（均排在 Google 普通话 tier 1 之后）
  if (MAC_ADVANCED_RE.test(text)) {
    let score = 86;
    if (MAC_ADVANCED_PREMIUM_RE.test(text)) score += 4;
    else if (MAC_ADVANCED_SIRI_RE.test(text)) score += 2;
    if (cn) score += 2;
    return { score, tier: 2 };
  }
  // 4) 婷婷：compact 72 优先于 super-compact 68
  if (/\bting-?ting\b|婷婷/i.test(text)) {
    return { score: /super-?compact/i.test(text) ? 68 : 72, tier: 3 };
  }
  if (/\bmeijia\b|美佳|美嘉/i.test(text)) return { score: 66, tier: 4 };
  if (/\bsin-?ji\b|善怡/i.test(text)) return { score: 56, tier: 5 };
  // 5) 其余未命中黑名单的中文语音：大陆 48，其他 42
  return cn ? { score: 48, tier: 6 } : { score: 42, tier: 7 };
}

/** 中文女声音质分：≤0 表示非中文 / 机械音 / 男声，不进候选。 */
export function rankZhFemaleVoice(v: ZhVoiceLike): number {
  return scoreZhVoice(v).score;
}

/** 剥掉尾部一层括号组（支持嵌套，如「Lilian (Chinese (China mainland))」）及其前的空白/破折号。 */
function stripTrailingBracketGroup(s: string): string {
  const t = s.replace(/\s+$/, "");
  if (!/[）)]$/.test(t)) return s;
  let depth = 0;
  for (let i = t.length - 1; i >= 0; i -= 1) {
    const ch = t[i];
    if (ch === ")" || ch === "）") depth += 1;
    else if (ch === "(" || ch === "（") {
      depth -= 1;
      if (depth === 0) return t.slice(0, i).replace(/[\s\-–—]+$/, "").trim();
    }
  }
  return s;
}

/** 兜底标签：清洗尾部括号组、语种后缀与品质词后截取前 12 字。 */
function cleanVoiceName(name: string): string {
  const raw = String(name ?? "").trim();
  let s = raw;
  for (let i = 0; i < 4; i += 1) {
    const next = stripTrailingBracketGroup(s)
      // 仅剥「名称 - 语种」子句（破折号前必须有空白，Yu-shu / Ting-Ting 等连字符名不误伤）
      .replace(/\s+[-–—]\s*[A-Za-z][^-–—]*$/, "")
      .replace(/\s+(?:Online|Natural|Neural|Premium|Enhanced|Compact|Desktop)\s*$/i, "");
    if (next === s) break;
    s = next;
  }
  s = s.trim() || raw;
  if (s.length > 12) {
    // 截断落在单词中间时回退到最后一个空白（「Chinese Female」→「Chinese」，不出半截词）
    const head = s.slice(0, 12);
    const lastSpace = head.search(/\S+$/);
    s = lastSpace >= 4 ? head.slice(0, lastSpace).trim() : head;
  }
  return s;
}

/** 展示用简洁中文名（微软晓晓 / Google 普通话 / Siri 清晰女声 / 婷婷（大陆）…）。 */
export function formatZhVoiceLabel(v: ZhVoiceLike): string {
  const name = String(v?.name ?? "");
  const uri = String(v?.voiceURI ?? "");
  const lang = String(v?.lang ?? "").toLowerCase();
  const text = `${name} ${uri}`;
  if (/\bgoogle\b/i.test(text)) {
    if (isCantoneseZh(lang, name)) return "Google 粤语";
    if (isTaiwanZh(lang, name)) return "Google 台湾国语";
    return "Google 普通话";
  }
  if (/\bmicrosoft\b/i.test(text)) {
    if (/\bxiaoxiao\b/i.test(text)) return "微软晓晓";
    if (/\bxiaoyi\b/i.test(text)) return "微软晓伊";
    const token = name.match(/\bmicrosoft\s+([A-Za-z][A-Za-z-]*)/i);
    const region = isTaiwanZh(lang, name) ? "（台）" : isCantoneseZh(lang, name) ? "（港）" : "";
    return `微软${token ? token[1].slice(0, 16) : cleanVoiceName(name)}${region}`;
  }
  if (/声音\s*2|\blinfei\b/i.test(text)) return "Siri 柔和女声";
  if (/声音\s*4|\bgryphon\b/i.test(text)) return "Siri 清晰女声";
  if (/\blili\b/i.test(text)) return "莉莉（高清）";
  if (/\bting-?ting\b|婷婷/i.test(text)) {
    return /(?:^|[^a-z])(?:premium|enhanced|natural|neural)(?:$|[^a-z])|高清/i.test(text) ? "婷婷（高清）" : "婷婷（大陆）";
  }
  if (/\bmeijia\b|美佳|美嘉/i.test(text)) return "美佳（温柔）";
  if (/\bsin-?ji\b|善怡/i.test(text)) return "善怡（粤语）";
  if (/(?:^|[^a-z])(?:premium|enhanced|natural|neural)(?:$|[^a-z])|高清/i.test(text)) return `${cleanVoiceName(name)}（高清）`;
  return cleanVoiceName(name);
}

/** 女声候选列表：仅保留音质分 > 0 的语音，按分数降序（同分按档位），同 label 只保留最高分一条
 *  （如 macOS 上 compact 与 super-compact 两个 Tingting 合并，避免下拉重复）。 */
export function listZhFemaleVoices(voices: ReadonlyArray<ZhVoiceLike> | null | undefined): ZhVoiceOption[] {
  const scored: Array<ZhVoiceOption & { tier: number }> = [];
  for (const v of Array.isArray(voices) ? voices : []) {
    const { score, tier } = scoreZhVoice(v);
    if (score <= 0) continue;
    const key = String(v.voiceURI || v.name || "");
    if (!key) continue;
    scored.push({
      key,
      name: String(v.name ?? ""),
      label: formatZhVoiceLabel(v),
      lang: String(v.lang ?? ""),
      score,
      tier,
    });
  }
  scored.sort((a, b) => b.score - a.score || a.tier - b.tier);
  const seen = new Set<string>();
  const seenKeys = new Set<string>();
  const out: ZhVoiceOption[] = [];
  for (const opt of scored) {
    if (seen.has(opt.label) || seenKeys.has(opt.key)) continue;
    seen.add(opt.label);
    seenKeys.add(opt.key);
    out.push({ key: opt.key, name: opt.name, label: opt.label, lang: opt.lang, score: opt.score });
  }
  return out;
}

/** 选声：优先精确命中用户指定 key（voiceURI 或 name），否则取音质分最高的中文女声；
 *  系统实在没有任何合格中文女声时才兜底 zh-CN → zh 任选一条（尽量避开 Eloquence 机械音）。 */
export function pickZhVoice(
  synth: SpeechSynthesis,
  preferredKey?: string,
): SpeechSynthesisVoice | undefined {
  let voices: SpeechSynthesisVoice[] = [];
  try {
    voices = synth?.getVoices?.() ?? [];
  } catch {
    voices = [];
  }
  if (!Array.isArray(voices)) return undefined;
  const list = voices.filter((v): v is SpeechSynthesisVoice => Boolean(v));
  if (list.length === 0) return undefined;

  const want = String(preferredKey ?? preferredVoiceKey ?? "").trim();
  if (want) {
    const hit = list.find((v) => v.voiceURI === want || v.name === want);
    if (hit) return hit;
  }

  let best: SpeechSynthesisVoice | undefined;
  let bestScore = 0;
  let bestTier = Number.POSITIVE_INFINITY;
  for (const v of list) {
    const { score, tier } = scoreZhVoice(v);
    if (score <= 0) continue;
    if (score > bestScore || (score === bestScore && tier < bestTier)) {
      best = v;
      bestScore = score;
      bestTier = tier;
    }
  }
  if (best) return best;

  const zh = list.filter((v) => isZhVoiceLang(String(v.lang ?? "").trim().toLowerCase(), String(v.name ?? "")));
  if (zh.length === 0) return undefined;
  const nonEloquence = (v: SpeechSynthesisVoice) =>
    !ROBOTIC_VOICE_RE.test(`${v.name ?? ""} ${v.voiceURI ?? ""}`)
    && !/eloquence/i.test(String(v.voiceURI ?? ""));
  const cn = zh.filter((v) => isMainlandZh(String(v.lang ?? ""), String(v.name ?? "")));
  return cn.find(nonEloquence) ?? zh.find(nonEloquence) ?? cn[0] ?? zh[0];
}

/** 浏览器拦音错误码（仅这些才回退「点此解锁语音」；canceled/interrupted 是我们自己 cancel 掐队列的正常副产物，显式忽略）。 */
const SPEECH_BLOCKED_CODES: ReadonlySet<string> = new Set([
  "not-allowed",
  "audio-busy",
  "synthesis-unavailable",
  "language-unavailable",
]);

/** 批量播报：三色声纹提示音（防守双降调 > 机会双升调 > 节奏单轻叮）；
 *  同批含 P0 时只 cancel 一次旧队列，同批内多条 P0 顺序排队绝不互相掐断！
 *  2026-12-10 拍板：含大盘闸门（gate）的批次——强提示音 + 闸门语音重复两遍（「再说一遍，…」）
 *  + 10s 防掐断保护窗（窗内后续普通 P0 批次不得 cancel）；个股/板块/前哨永远只念一遍。 */
export function speakBroadcastBatch(
  events: Array<Pick<BroadcastEvent, "priority" | "speech" | "tone" | "gate">>,
  rate = 1.15,
  options?: { onBlocked?: (reason: string) => void; repeatGate?: boolean },
): boolean {
  if (typeof window === "undefined" || events.length === 0) return false;
  const repeatGate = options?.repeatGate !== false;
  const hasGate = events.some((e) => Boolean(e.gate));
  const hasP0 = events.some((e) => e.priority === "p0");
  // 防守声纹优先级最高（先救命），其次机会双升调，最后轻提示；含闸门时闸门说了算
  const alertLevel: BroadcastTone = hasGate
    ? events.some((e) => e.gate === "defense")
      ? "defense"
      : "attack"
    : events.some((e) => e.tone === "defense")
      ? "defense"
      : events.some((e) => e.tone === "attack")
        ? "attack"
        : hasP0
          ? "defense"
          : "light";
  if (hasGate) {
    playAlert(alertLevel, { prominent: true });
  } else {
    playAlert(alertLevel);
  }

  const synth = window.speechSynthesis;
  if (!synth || typeof SpeechSynthesisUtterance === "undefined") return false;
  try {
    // 仅打断之前残留的旧播报一次，同批内的多条 P0 依次排队念完
    if (hasGate) {
      // 闸门最高优先级：立即清掉旧队列，并开启保护窗（窗内普通 P0 不得掐断两遍闸门语音）
      synth.cancel();
      gateProtectUntilMs = Date.now() + GATE_PROTECT_MS;
    } else if (hasP0 && Date.now() >= gateProtectUntilMs) {
      synth.cancel();
    }
    const voice = pickZhVoice(synth);
    const clampedRate = Math.min(1.8, Math.max(0.8, rate));
    const enqueue = (text: string) => {
      const utter = new SpeechSynthesisUtterance(text);
      // lang 与所选音色保持同口径（用户可切台湾/粤语女声；无音色时回落大陆普通话）
      utter.lang = voice?.lang || "zh-CN";
      utter.rate = clampedRate;
      if (voice) utter.voice = voice;
      try {
        utter.onerror = (event) => {
          const code = (event as { error?: unknown } | null | undefined)?.error;
          if (typeof code === "string" && SPEECH_BLOCKED_CODES.has(code)) {
            options?.onBlocked?.(code);
          }
        };
      } catch {
        /* 极端环境 onerror 只读：不影响发声主链路 */
      }
      synth.speak(utter);
    };
    // 排序：闸门排最前 → 其余 P0 → P1/P2
    const ordered = [
      ...events.filter((e) => Boolean(e.gate)),
      ...events.filter((e) => !e.gate && e.priority === "p0"),
      ...events.filter((e) => !e.gate && e.priority !== "p0"),
    ];
    for (const ev of ordered) {
      enqueue(ev.speech);
      if (repeatGate && ev.gate) {
        enqueue(`再说一遍，${ev.speech}`);
      }
    }
    return true;
  } catch {
    return false;
  }
}

/** 单条重播/试播封装：手动点击只念一遍（repeatGate=false），拦音回调原样透传。 */
export function speakBroadcast(
  event: Pick<BroadcastEvent, "priority" | "speech" | "tone" | "gate">,
  rate = 1.15,
  options?: { onBlocked?: (reason: string) => void },
): boolean {
  return speakBroadcastBatch([event], rate, { onBlocked: options?.onBlocked, repeatGate: false });
}
