import { readFileSync } from "node:fs";
import { createElement } from "react";
import { act, create, type ReactTestRenderer } from "react-test-renderer";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  AUDIO_LEADER_STORAGE_KEY,
  BROADCAST_STORAGE_VOICE,
  buildHoldingStopEvents,
  buildSkyeyeBroadcastEvents,
  buildWatchBroadcastEvents,
  claimBroadcastAudioLeader,
  compressBurstEvents,
  computeUnifiedEnvironment,
  diffOpeningSignalEvents,
  diffUnifiedEnvDefendEvent,
  filterAndDedupeEvents,
  formatZhVoiceLabel,
  fromRhythmAlerts,
  getBroadcastSessionState,
  getPreferredBroadcastVoice,
  isRoboticOrMaleZhVoice,
  listZhFemaleVoices,
  parseSavedBroadcastMode,
  pickZhVoice,
  rankZhFemaleVoice,
  releaseBroadcastAudioLeader,
  resetBroadcastSpeechState,
  setPreferredBroadcastVoice,
  speakBroadcast,
  speakBroadcastBatch,
  type BroadcastEvent,
  type OpeningTransitionState,
} from "@/lib/broadcastEngine";
import { playAlert, unlockAudio } from "@/components/watch/alertSound";
import {
  __resetBroadcastStoreForTest,
  appendBroadcastFeed,
  clearBroadcastFeed,
  hydrateBroadcastStore,
  markSpeechBlocked,
  setBroadcastVoice,
  unlockAudioSilently,
  useBroadcastStore,
  type BroadcastStoreState,
} from "@/lib/broadcastStore";
import type { RhythmAlertEvent } from "@/components/intraday/rhythmAlerts";
import type {
  OpeningSignalsResponse,
  ReviewPoolItem,
  SkyeyeEvent,
  WatchRow,
  WatchRuleFiredEvent,
} from "@/types";

function makePoolItem(partial: Partial<ReviewPoolItem>): ReviewPoolItem {
  return {
    id: 1,
    review_date: "2026-12-08",
    symbol: "002980",
    name: "华盛昌",
    priority: "holding",
    status: "pending",
    sort_order: 0,
    risk_score: 0,
    logic_status: "valid",
    latest_position_status: "holding",
    active_stop_price: 69.0,
    latest_close: 70.0,
    stop_order_confirmed: false,
    suggested_action: "hold",
    suggested_action_label: "持有观察",
    suggested_action_reason: "",
    auto_review_status: "",
    auto_data_date: "",
    auto_asset_type: "",
    auto_action: "",
    auto_action_label: "",
    auto_summary: "",
    auto_current_price: null,
    auto_stop_price: null,
    auto_stop_basis: "",
    auto_stop_triggered: false,
    auto_risk_per_share: null,
    auto_remaining_risk_yuan: null,
    auto_risk_budget_yuan: null,
    auto_max_shares: null,
    auto_excess_shares: null,
    auto_target_1r: null,
    auto_target_2r: null,
    auto_resistance_price: null,
    auto_target_basis: "",
    auto_trailing_plan: "",
    auto_sector: "",
    ...partial,
  } as ReviewPoolItem;
}

function makeWatchRow(partial: Partial<WatchRow>): WatchRow {
  return {
    code: "002980",
    name: "华盛昌",
    suspended: false,
    signals: [],
    price: 70.0,
    pct_chg: 1.2,
    industry: "科技",
    ...partial,
  };
}

describe("broadcastEngine Wave B/C (dual-computer full-market audio)", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    // 闸门 10s 防抓断保护窗是模块级状态：用例间必须清零，避免串扰后续 cancel 断言
    resetBroadcastSpeechState();
  });

  it("defaults broadcast mode ON ('core'), respects explicit 'off', and auto-mutes outside trading hours", () => {
    expect(parseSavedBroadcastMode(null)).toBe("core");
    expect(parseSavedBroadcastMode("mine")).toBe("core");
    expect(parseSavedBroadcastMode("all")).toBe("all");
    expect(parseSavedBroadcastMode("off")).toBe("off");

    // 交易时段发声 vs 盘前/午休/15:00收盘/周末自动静音
    expect(getBroadcastSessionState(new Date("2026-12-08T09:14:00+08:00"))).toEqual({ active: false, muteLabel: "盘前静音" });
    expect(getBroadcastSessionState(new Date("2026-12-08T09:15:00+08:00"))).toEqual({ active: true, muteLabel: null });
    expect(getBroadcastSessionState(new Date("2026-12-08T11:30:00+08:00"))).toEqual({ active: true, muteLabel: null });
    expect(getBroadcastSessionState(new Date("2026-12-08T12:00:00+08:00"))).toEqual({ active: false, muteLabel: "午休静音" });
    expect(getBroadcastSessionState(new Date("2026-12-08T13:00:00+08:00"))).toEqual({ active: true, muteLabel: null });
    expect(getBroadcastSessionState(new Date("2026-12-08T15:00:00+08:00"))).toEqual({ active: true, muteLabel: null });
    expect(getBroadcastSessionState(new Date("2026-12-08T15:01:00+08:00"))).toEqual({ active: false, muteLabel: "已收盘静音" });
    expect(getBroadcastSessionState(new Date("2026-12-06T10:30:00+08:00"))).toEqual({ active: false, muteLabel: "已收盘静音" });

    const cooldown = new Map<string, number>();
    const p0Ev: BroadcastEvent = {
      id: "1",
      dedupeKey: "skyeye:sector:机械设备:14:45",
      ts: 1000,
      timeLabel: "14:45:00",
      priority: "p0",
      scope: "market",
      title: "板块起爆",
      speech: "板块起爆",
    };
    const p1Ev: BroadcastEvent = {
      id: "2",
      dedupeKey: "market:state:科技",
      ts: 1000,
      timeLabel: "14:45:00",
      priority: "p1",
      scope: "market",
      title: "主线切换",
      speech: "主线切换",
    };

    expect(filterAndDedupeEvents([p0Ev, p1Ev], cooldown, 1000, "off")).toHaveLength(0);
    // core 仅放行 P0
    expect(filterAndDedupeEvents([p0Ev, p1Ev], cooldown, 1000, "core").map((e) => e.id)).toEqual(["1"]);
    // 冷却期内 P0 不重复，但 P1 在 all 模式下可放行
    expect(filterAndDedupeEvents([p0Ev, p1Ev], cooldown, 60_000, "all").map((e) => e.id)).toEqual(["2"]);
    // 冷却期后 P0 恢复
    expect(filterAndDedupeEvents([p0Ev], cooldown, 200_000, "core")).toHaveLength(1);
  });

  it("matches real watch_rules signal keys (zha_ban, verdict:trap, seal_up) with code prefix", () => {
    const watchMap = new Map<string, WatchRow>([
      ["600371", makeWatchRow({ code: "600371", name: "万向德农", price: 13.7 })],
    ]);
    const rules = [
      {
        id: 1,
        ts: "2026-12-08T10:00:00",
        code: "600371",
        name: "万向德农",
        rule_id: "manual:1",
        rule_name: "破位止损",
        severity: "urgent",
        detail: "",
      } as unknown as WatchRuleFiredEvent,
    ];
    const events = buildWatchBroadcastEvents(
      ["600371:zha_ban", "600371:verdict:trap", "600371:seal_up"],
      rules,
      watchMap,
      5000,
    );
    expect(events.map((e) => `${e.priority}:${e.dedupeKey}`)).toEqual([
      "p0:rule:600371:manual:1",
      "p0:watch:sig:600371:zha_ban",
      "p0:watch:sig:600371:verdict:trap",
      "p1:watch:sig:600371:seal_up",
    ]);
  });

  it("drops stale rule events whose stock code is no longer in active watchByCode", () => {
    const watchMap = new Map<string, WatchRow>([
      ["600371", makeWatchRow({ code: "600371", name: "万向德农", price: 11.5 })],
    ]);
    const rules = [
      {
        id: 101,
        ts: "2026-12-21T10:29:23+08:00",
        code: "300408",
        name: "三环集团",
        rule_id: "auto:outflow:5m:300408",
        rule_name: "5分钟主力急撤",
        severity: "urgent",
        detail: "近5分 -0.17亿",
      },
      {
        id: 102,
        ts: "2026-12-21T10:29:30+08:00",
        code: "600371",
        name: "万向德农",
        rule_id: "auto:outflow:5m:600371",
        rule_name: "5分钟主力急撤",
        severity: "urgent",
        detail: "近5分 -0.11亿",
      },
    ] as unknown as WatchRuleFiredEvent[];

    const events = buildWatchBroadcastEvents([], rules, watchMap, 5000);
    expect(events.map((e) => e.symbol)).toEqual(["600371"]);
    expect(events.some((e) => e.symbol === "300408")).toBe(false);
  });

  it("enforces cross-tab audio leader lock with /intraday priority and expiry takeover", () => {
    const store = new Map<string, string>();
    const fakeStorage = {
      getItem: (k: string) => store.get(k) ?? null,
      setItem: (k: string, v: string) => { store.set(k, v); },
      removeItem: (k: string) => { store.delete(k); },
    };
    const origWindow = globalThis.window;
    vi.stubGlobal("window", { localStorage: fakeStorage });
    try {
      // 其他标签页以普通优先级持锁未过期 → 本标签普通优先级被拒绝，/intraday 优先可抢占
      fakeStorage.setItem(
        AUDIO_LEADER_STORAGE_KEY,
        JSON.stringify({ tabId: "other-tab", priority: 0, expiresAt: 10_000 }),
      );
      expect(claimBroadcastAudioLeader(false, 8_000)).toBe(false);
      expect(claimBroadcastAudioLeader(true, 8_000)).toBe(true);
      // 释放锁后可重新获取；其他高优锁过期后也可接管
      releaseBroadcastAudioLeader();
      expect(store.has(AUDIO_LEADER_STORAGE_KEY)).toBe(false);
      fakeStorage.setItem(
        AUDIO_LEADER_STORAGE_KEY,
        JSON.stringify({ tabId: "other-intraday", priority: 1, expiresAt: 9_000 }),
      );
      expect(claimBroadcastAudioLeader(false, 8_500)).toBe(false);
      expect(claimBroadcastAudioLeader(false, 9_500)).toBe(true);
    } finally {
      releaseBroadcastAudioLeader();
      vi.stubGlobal("window", origWindow);
    }
  });

  it("extracts P0 sector ignition and P1 high-board reseal from skyeye feed", () => {
    const seen = new Set<string>();
    const skyEvents = [
      {
        ts: "2026-12-08 14:45",
        time: "14:45",
        kind: "sector",
        kind_label: "板块异动",
        direction: null,
        code: "",
        name: "",
        sector: "机械设备",
        summary: "机械设备 接力成立：新增2家（共18家）",
      },
      {
        ts: "2026-12-08 14:45",
        time: "14:45",
        kind: "reseal",
        kind_label: "回封",
        direction: "up",
        code: "001306.SZ",
        name: "夏厦精密",
        sector: "机械设备",
        summary: "回封 · 2连板",
        detail: { streak: 2 },
      },
    ] as unknown as SkyeyeEvent[];

    const first = buildSkyeyeBroadcastEvents(skyEvents, seen, 10_000);
    expect(first.map((e) => `${e.priority}:${e.dedupeKey}`)).toEqual([
      "p0:skyeye:sector:机械设备:14:45",
      "p1:skyeye:reseal:001306:14:45",
    ]);
    expect(first[0].speech).toContain("机械设备起爆");
    expect(first[0].tone).toBe("attack");
    expect(first[1].tone).toBe("attack");
    // 幂等去重：同批不重复产生
    expect(buildSkyeyeBroadcastEvents(skyEvents, seen, 20_000)).toHaveLength(0);
  });

  // 2026-12-09 拍板：全市场封单骤降（buildSealDecayBroadcastEvents）已下线语音与「刚发生」推送，
  // 自选/持仓个股的封单衰减仍由 buildWatchBroadcastEvents 的 scope:"mine" 边沿通道独立播报。
  it("keeps watch-list seal_decay as scope:mine P0 defense broadcast (market-wide seal decay removed)", () => {
    const watchMap = new Map<string, WatchRow>([
      ["000721", makeWatchRow({ code: "000721", name: "西安饮食", price: 13.7 })],
    ]);
    const events = buildWatchBroadcastEvents(["000721:seal_decay"], [], watchMap, 10_000);
    expect(events).toHaveLength(1);
    expect(events[0].scope).toBe("mine");
    expect(events[0].priority).toBe("p0");
    expect(events[0].tone).toBe("defense");
    expect(events[0].dedupeKey).toBe("watch:sig:000721:seal_decay");
    expect(events[0].title).toBe("自选预警 · 西安饮食 封单骤降");
    expect(events[0].speech).toBe("警惕，西安饮食封单骤降");
  });

  // 2026-12-15 拍板：战报标题透传后端实数明细，口播保持极简，消除“光秃秃预警像乱报”
  it("appends backend signal detail to watch broadcast title while keeping minimal speech", () => {
    const watchMap = new Map<string, WatchRow>([
      [
        "600641",
        makeWatchRow({
          code: "600641",
          name: "先导基电",
          price: 33.05,
          signals: [
            { key: "zha_ban", label: "炸板回落", level: "warn", detail: "第2次 · 现价33.05 距板-0.5%" },
            { key: "seal_decay", label: "封单衰减", level: "warn", detail: "峰值8.7亿→3.2亿(-63%)" },
            { key: "seal_up", label: "封板", level: "up", detail: "封单7.0亿" },
          ],
        }),
      ],
    ]);
    const events = buildWatchBroadcastEvents(
      ["600641:zha_ban", "600641:seal_decay", "600641:seal_up"],
      [],
      watchMap,
      20_000,
    );
    expect(events).toHaveLength(3);
    expect(events[0].title).toBe("自选预警 · 先导基电 涨停炸板（第2次 · 现价33.05 距板-0.5%）");
    expect(events[0].speech).toBe("警惕，先导基电涨停炸板");
    expect(events[1].title).toBe("自选预警 · 先导基电 封单骤降（峰值8.7亿→3.2亿(-63%)）");
    expect(events[1].speech).toBe("警惕，先导基电封单骤降");
    expect(events[2].title).toBe("自选异动 · 先导基电 强势封板（封单7.0亿）");
    expect(events[2].speech).toBe("先导基电强势封板");
  });

  // 2026-12-09 分时T0（v3.1 实验）：三信号一律 P0/mine 极简口播（≤3 秒），默认 core 档长挂
  // /intraday 副屏直接放行；资金流断供提醒（auto:outflow:gap:*）是源状态通知，绝不进语音。
  it("builds P0 scope:mine minimal-speech T0 broadcasts (t0_sell/t0_cover/t0_deep_cover) and never speaks outflow gap rules", () => {
    const t0Base = {
      version: "v3.1", regime: "range" as const, regime_label: "震·宜倒T", rail_pct: 1.5,
      rail_price: 14.0, dev_pct: 0.3, vwap: 13.8, on_rail: true, squeeze_blocked: false,
    };
    const watchMap = new Map<string, WatchRow>([
      ["600001", makeWatchRow({
        code: "600001", name: "华盛昌", price: 13.7,
        t0: {
          ...t0Base, state: "sold_wait_cover",
          sell: { time: "09:40", price: 14.2, weak: false },
          cover: { time: "10:05", price: 13.9, kind: "cover" as const, profit_pct: 2.11 },
        },
      })],
      ["600002", makeWatchRow({
        code: "600002", name: "西安饮食", price: 13.7,
        t0: {
          ...t0Base, state: "closed",
          sell: { time: "09:45", price: 14.0, weak: true },
          cover: { time: "10:10", price: 13.5, kind: "deep_cover" as const, profit_pct: 3.57 },
        },
      })],
    ]);
    const gapRules = [{
      id: 9, ts: "2026-12-09T10:00:00+08:00", code: "600001", name: "华盛昌",
      rule_id: "auto:outflow:gap:600001", rule_name: "分钟资金流断供", severity: "urgent", direction: "warn",
    } as unknown as WatchRuleFiredEvent];

    const events = buildWatchBroadcastEvents(
      ["600001:t0_sell", "600001:t0_cover", "600002:t0_deep_cover"],
      gapRules,
      watchMap,
      10_000,
    );
    expect(events.map((e) => `${e.priority}:${e.scope}:${e.tone}:${e.dedupeKey}`)).toEqual([
      "p0:mine:defense:watch:sig:600001:t0_sell",
      "p0:mine:attack:watch:sig:600001:t0_cover",
      "p0:mine:attack:watch:sig:600002:t0_deep_cover",
    ]);
    expect(events.map((e) => e.title)).toEqual([
      "分时高抛 · 华盛昌 (14.20)",
      "均价回补 · 华盛昌 (13.90)",
      "弱单深补 · 西安饮食 (13.50)",
    ]);
    // 口语 ≤3 秒：动作词 + 名字 + 口语化价（整数去 .00，小数去尾零）
    expect(events.map((e) => e.speech)).toEqual([
      "高抛，华盛昌14.2",
      "回补，华盛昌13.9",
      "深补，西安饮食13.5",
    ]);
    for (const e of events) expect(e.speech.length).toBeLessThanOrEqual(12);
    // urgent 级的断供提醒也不进语音
    expect(events.some((e) => e.dedupeKey.includes("outflow:gap"))).toBe(false);
    // 默认 core 档直接放行全部三条（P0）
    expect(filterAndDedupeEvents(events, new Map(), 10_000, "core")).toHaveLength(3);

    // 价格回落：行无 t0 点位 → 行现价；行缺席 → 只念代码不带价
    const fallback = buildWatchBroadcastEvents(["600003:t0_sell", "000999:t0_cover"], [], new Map<string, WatchRow>([
      ["600003", makeWatchRow({ code: "600003", name: "甲股", price: 9 })],
    ]), 10_000);
    expect(fallback.map((e) => e.speech)).toEqual(["高抛，甲股9", "回补，000999"]);
    expect(fallback.map((e) => e.title)).toEqual(["分时高抛 · 甲股 (9.00)", "均价回补 · 000999"]);
    expect(fallback.every((e) => e.priority === "p0" && e.scope === "mine")).toBe(true);
  });

  // 2026-12-09 修复：高标炸板标题「高标炸板：甲股、乙股」旧实现按空格切分取到整句，口播成「高标炸板：甲股、乙股炸板」
  it("fromRhythmAlerts extracts stock names after colon for high-board-broken (no duplicated 炸板)", () => {
    const single: RhythmAlertEvent[] = [
      { kind: "high-board-broken", title: "高标炸板：西安饮食", symbols: ["000721"] },
    ];
    const singleEv = fromRhythmAlerts(single, 10_000);
    expect(singleEv).toHaveLength(1);
    expect(singleEv[0].priority).toBe("p0");
    expect(singleEv[0].tone).toBe("defense");
    expect(singleEv[0].scope).toBe("market");
    expect(singleEv[0].dedupeKey).toBe("rhythm:broken:000721");
    expect(singleEv[0].name).toBe("西安饮食");
    expect(singleEv[0].speech).toBe("西安饮食炸板");
    expect(singleEv[0].speech.match(/炸板/g)).toHaveLength(1);
    expect(singleEv[0].speech).not.toContain("高标炸板");

    // 多票：冒号后整段作为名字，不按空格/顿号截断
    const multi: RhythmAlertEvent[] = [
      { kind: "high-board-broken", title: "高标炸板：甲股、乙股", symbols: ["000001", "000002"] },
    ];
    const multiEv = fromRhythmAlerts(multi, 10_000);
    expect(multiEv[0].speech).toBe("甲股、乙股炸板");
    expect(multiEv[0].name).toBe("甲股、乙股");
    expect(multiEv[0].dedupeKey).toBe("rhythm:broken:000001,000002");

    // 英文冒号同样兼容
    expect(
      fromRhythmAlerts([{ kind: "high-board-broken", title: "高标炸板:丙股", symbols: ["000003"] }], 10_000)[0].speech,
    ).toBe("丙股炸板");

    // 旧空格格式「甲股 炸板」仍兼容，且尾部冗余「炸板」被剥掉不重复
    expect(
      fromRhythmAlerts([{ kind: "high-board-broken", title: "甲股 炸板", symbols: ["000004"] }], 10_000)[0].speech,
    ).toBe("甲股炸板");
    expect(
      fromRhythmAlerts([{ kind: "high-board-broken", title: "甲股 炸板", symbols: ["000004"] }], 10_000)[0].name,
    ).toBe("甲股");

    // 炸板潮固定口播不变
    expect(
      fromRhythmAlerts([{ kind: "break-surge", title: "5分钟内新炸6家", symbols: [] }], 10_000)[0],
    ).toMatchObject({ priority: "p0", tone: "defense", speech: "炸板激增，警惕风险", dedupeKey: "rhythm:break-surge:5分钟内新炸6家" });

    // 非炸板类（板块生命周期）仍走标题截断的 P1 轻提示
    const lifecycle = fromRhythmAlerts(
      [{ kind: "sector-lifecycle", title: "机器人·高潮分歧", symbols: [] }],
      10_000,
    );
    expect(lifecycle[0]).toMatchObject({ priority: "p1", tone: "light", speech: "机器人" });
  });

  it("speakBroadcastBatch cancels speechSynthesis only ONCE even with multiple P0 events", () => {
    const cancel = vi.fn();
    const speak = vi.fn();
    class FakeUtterance {
      text: string;
      lang = "";
      rate = 1;
      voice: unknown = null;
      constructor(text: string) {
        this.text = text;
      }
    }
    vi.stubGlobal("window", {
      speechSynthesis: { cancel, speak, getVoices: () => [] },
    });
    vi.stubGlobal("SpeechSynthesisUtterance", FakeUtterance);

    const ok = speakBroadcastBatch(
      [
        { priority: "p0", speech: "第一条急报" },
        { priority: "p0", speech: "第二条急报" },
        { priority: "p1", speech: "第三条拐点" },
      ],
      1.2,
    );
    expect(ok).toBe(true);
    expect(cancel).toHaveBeenCalledTimes(1);
    expect(speak).toHaveBeenCalledTimes(3);
  });

  it("compresses >=3 broken stock alerts into a single P0 burst event", () => {
    const events: BroadcastEvent[] = ["甲股", "乙股", "丙股"].map((name, i) => ({
      id: `b-${i}`,
      dedupeKey: `rhythm:broken:${i}`,
      ts: 5000,
      timeLabel: "10:05:00",
      priority: "p1",
      scope: "market",
      title: `${name} 炸板`,
      speech: `${name}炸板`,
      name,
    }));
    const merged = compressBurstEvents(events);
    expect(merged).toHaveLength(1);
    expect(merged[0].priority).toBe("p0");
    expect(merged[0].tone).toBe("defense");
    expect(merged[0].speech).toBe("炸板潮，3只炸板，警惕");
  });

  it("emits P0 stop alerts only from live watch prices and tracks fund_momentum outflow", () => {
    const pool = [makePoolItem({ symbol: "002980", name: "华盛昌", active_stop_price: 69.0 })];
    const watchMap = new Map<string, WatchRow>([
      ["002980", makeWatchRow({ code: "002980", name: "华盛昌", price: 68.5 })],
    ]);
    const stopEvs = buildHoldingStopEvents(pool, watchMap, 10_000);
    expect(stopEvs.map((e) => e.dedupeKey)).toEqual(["stop:breach:002980"]);
    expect(stopEvs[0].speech).toBe("破位，华盛昌破69，止损");
    expect(stopEvs[0].tone).toBe("defense");

    const initial: OpeningTransitionState = {
      primed: false,
      verdict: null,
      severeWave: false,
      reversalStage: null,
      momentumStage: null,
    };
    const base = {
      status: "ok",
      is_today_live: true,
      verdict: "neutral",
      selloff_wave: { severe: false, wave_count: 0 },
      reversal_warning: null,
      fund_momentum: { stage: "none" },
    } as unknown as OpeningSignalsResponse;
    const step1 = diffOpeningSignalEvents(initial, base, 1000);
    expect(step1.events).toHaveLength(0);

    const bad = {
      status: "ok",
      is_today_live: true,
      verdict: "defend",
      selloff_wave: { severe: true, wave_count: 4 },
      reversal_warning: { stage: "confirm", stage_label: "冲高回落确认" },
      fund_momentum: { stage: "outflow", stage_label: "流入转流出" },
    } as unknown as OpeningSignalsResponse;
    const step2 = diffOpeningSignalEvents(step1.next, bad, 2000);
    expect(step2.events.map((e) => e.dedupeKey)).toEqual([
      "market:opening:defend",
      "market:opening:selloff-wave",
      "market:opening:reversal-high",
      "market:momentum:outflow",
    ]);
  });

  it("computeUnifiedEnvironment picks strictest fail-closed level and unified broken tone", () => {
    const res = computeUnifiedEnvironment({
      opening: {
        verdict: "neutral",
        fund_momentum: { stage: "outflow" },
      } as unknown as OpeningSignalsResponse,
      gateOpen: true,
      brokenRatePct: 33.5,
      downTotal: 4,
      marketStateLabel: "科技主导",
    });
    expect(res.level).toBe("defend");
    expect(res.brokenTone).toBe("danger");
  });

  it("emits concise 3s P0/P1 broadcasts with 3-color tones for cross-zero, 5-gate unlock and revoke", () => {
    const start: OpeningTransitionState = {
      primed: true,
      verdict: "neutral",
      severeWave: false,
      reversalStage: null,
      momentumStage: null,
      reversalUnlockStage: "watching",
      crossZeroBucket: null,
    };

    // 1. 主力穿零翻红前哨（P1 轻提示）
    const crossZeroOpening = {
      status: "ok",
      is_today_live: true,
      verdict: "neutral",
      selloff_wave: { severe: false, wave_count: 0 },
      intraday_reversal_unlock: {
        in_retreat_context: true,
        stage: "approaching",
        unlocked: false,
        curve_markers: { cross_zero_bucket: "10:10" },
      },
    } as unknown as OpeningSignalsResponse;
    const stepCross = diffOpeningSignalEvents(start, crossZeroOpening, 2500);
    expect(stepCross.events.map((e) => e.dedupeKey)).toEqual(["market:reversal-unlock:cross-zero"]);
    expect(stepCross.events[0].priority).toBe("p1");
    expect(stepCross.events[0].tone).toBe("light");
    expect(stepCross.events[0].speech).toBe("主力穿零翻红，关注反转");

    // 2. 五闸全通解禁（P0 绿灯双升调，极简 ≤16 字）
    const unlockedOpening = {
      status: "ok",
      is_today_live: true,
      verdict: "neutral",
      selloff_wave: { severe: false, wave_count: 0 },
      intraday_reversal_unlock: {
        in_retreat_context: true,
        stage: "unlocked",
        unlocked: true,
        trial_cap_pct: 16.7,
        metrics: { main_net_yi: 397.1, broken_rate_pct: 13.3 },
        curve_markers: { cross_zero_bucket: "10:10", unlock_bucket: "10:50" },
      },
    } as unknown as OpeningSignalsResponse;
    const stepUnlock = diffOpeningSignalEvents(stepCross.next, unlockedOpening, 3000);
    expect(stepUnlock.events.map((e) => e.dedupeKey)).toEqual(["market:reversal-unlock:unlocked"]);
    expect(stepUnlock.events[0].priority).toBe("p0");
    expect(stepUnlock.events[0].tone).toBe("attack");
    expect(stepUnlock.events[0].speech).toBe("允许试错，五闸全通，限六分之一仓");
    expect(stepUnlock.events[0].speech.length).toBeLessThanOrEqual(16);

    const envUnlocked = computeUnifiedEnvironment({
      opening: unlockedOpening,
      gateOpen: false,
      brokenRatePct: 13.3,
      downTotal: 5,
    });
    expect(envUnlocked.level).toBe("attack");
    expect(envUnlocked.label).toContain("1/6");

    // 3. 反转证伪收回（P0 红灯双降调，极简 ≤16 字）
    const revokedOpening = {
      status: "ok",
      is_today_live: true,
      verdict: "neutral",
      selloff_wave: { severe: false, wave_count: 0 },
      intraday_reversal_unlock: {
        in_retreat_context: true,
        stage: "revoked",
        unlocked: false,
        revoke_reason: "主力回吐 28.0% > 25%",
        curve_markers: { cross_zero_bucket: "10:10", revoked_bucket: "14:00" },
      },
    } as unknown as OpeningSignalsResponse;
    const stepRevoke = diffOpeningSignalEvents(stepUnlock.next, revokedOpening, 4000);
    expect(stepRevoke.events.map((e) => e.dedupeKey)).toEqual(["market:reversal-unlock:revoked"]);
    expect(stepRevoke.events[0].priority).toBe("p0");
    expect(stepRevoke.events[0].tone).toBe("defense");
    expect(stepRevoke.events[0].speech).toBe("证伪，停止加仓，主力回吐");
    expect(stepRevoke.events[0].speech.length).toBeLessThanOrEqual(16);

    const envRevoked = computeUnifiedEnvironment({
      opening: revokedOpening,
      gateOpen: true,
      brokenRatePct: 18.0,
      downTotal: 5,
    });
    expect(envRevoked.level).toBe("defend");
    expect(envRevoked.label).toContain("反转证伪");

    // 4. 常规日总令由绿转红（如跌停扩至 ≥15 家）兜底 P0 急报 + 防重抑制
    const envDown15 = computeUnifiedEnvironment({
      opening: { verdict: "attack" } as unknown as OpeningSignalsResponse,
      gateOpen: true,
      brokenRatePct: 16.0,
      downTotal: 15,
    });
    expect(envDown15.level).toBe("defend");
    expect(diffUnifiedEnvDefendEvent(null, envDown15, 5000)).toBeNull(); // 首帧静默建基线
    const fallbackEv = diffUnifiedEnvDefendEvent("attack", envDown15, 5000);
    expect(fallbackEv?.priority).toBe("p0");
    expect(fallbackEv?.tone).toBe("defense");
    expect(fallbackEv?.speech).toBe("转防守，跌停15家，停追");
    expect(
      diffUnifiedEnvDefendEvent("attack", envDown15, 5000, { suppressDueToSpecificAlert: true }),
    ).toBeNull();
  });

  it("wiring locks: global dock in layout, IntradayLiveTickerBar on /intraday, strict Heatmap null check", () => {
    const layout = readFileSync(new URL("../app/layout.tsx", import.meta.url), "utf8");
    const intraday = readFileSync(new URL("../components/IntradayRhythmPage.tsx", import.meta.url), "utf8");
    const heatmap = readFileSync(new URL("../components/intraday/IntradaySectorHeatmap.tsx", import.meta.url), "utf8");
    expect(layout).toContain("<IntradayBroadcastDock />");
    expect(intraday).toContain("<IntradayLiveTickerBar");
    expect(intraday).not.toContain("MyBattlefieldStrip");
    expect(heatmap).toContain("if (cell.value === null)");
  });

  // 2026-12-09 拍板不可退化锁：全市场封单骤降语音/「刚发生」推送永久下线，但页面下方视觉榜单数据流必须保留
  it("wiring locks: market-wide seal decay broadcast is removed while the visual sealDecayItems flow stays", () => {
    const engine = readFileSync(new URL("../lib/broadcastEngine.ts", import.meta.url), "utf8");
    const intraday = readFileSync(new URL("../components/IntradayRhythmPage.tsx", import.meta.url), "utf8");
    const dock = readFileSync(new URL("../components/IntradayBroadcastDock.tsx", import.meta.url), "utf8");
    const ticker = readFileSync(new URL("../components/intraday/IntradayLiveTickerBar.tsx", import.meta.url), "utf8");

    // 1) 引擎层：全市场封单骤降 builder 与 SealDecayRow 依赖彻底移除
    expect(engine).not.toContain("buildSealDecayBroadcastEvents");
    expect(engine).not.toContain("SealDecayRow");
    expect(engine).not.toContain("seal:decay:");
    expect(engine).not.toContain("封单腰斩");
    // 自选/持仓封单骤降的 scope:"mine" 通道保持不变
    expect(engine).toContain('seal_decay: "封单骤降"');
    expect(engine).toContain("buildWatchBroadcastEvents");

    // 2) 页面层：不再导入/发布全市场封单骤降，但视觉数据流（状态 + 传参）必须保留
    expect(intraday).not.toContain("buildSealDecayBroadcastEvents");
    expect(intraday).not.toContain("sealDecaySeenRef");
    expect(intraday).not.toContain("sealDecayPrimedRef");
    expect(intraday).toContain("const [sealDecayItems, setSealDecayItems] = useState<SealDecayRow[]>");
    expect(intraday).toContain("sealDecayCount={sealDecayItems.length}");
    // 2026-12-09 瘦身主包：RoundChangeDigest 挂载下线（文件保留供单测与回退），
    // sealDecayItems={sealDecayItems} 的唯一消费方随之退场；视觉流的入口（onDecay 上抛）
    // 与计数出口（sealDecayCount → 预警窄条「封单衰减 N」）原样保留
    expect(intraday).not.toContain("<RoundChangeDigest");
    expect(intraday).not.toContain("sealDecayItems={sealDecayItems}");
    expect(intraday).toContain("onDecay={(d) => setSealDecayItems(d?.items ?? [])}");
    expect(intraday).toContain("2026-12-09 拍板：全市场封单衰减仅留下方视觉榜单与变化摘要");

    // 3) 空态文案不再宣称播报全市场「封单骤降」
    expect(dock).toContain("实时播报板块起爆、高标炸板与自选预警");
    expect(dock).not.toContain("高标炸板与封单骤降");
    expect(ticker).toContain("高标炸板/炸板潮 · 主力资金转流出 · 自选预警（仅播增量变化）");
    expect(ticker).not.toContain("核心回封 · 封单骤降");
  });

  // 2026-12-09 瘦身主包不可退化锁：/intraday 路由左下角悬浮控制条不渲染（顶部总令条承接
  // 播报开关 + 战报抽屉，消灭双控制条与左下角遮挡正文），但 BroadcastActiveRunner 与路由
  // 无关照常挂载——切页/同页常驻都不断播（行为级断言见 tests/intradaySlimPack.test.ts）
  it("wiring locks: /intraday hides the floating broadcast bar while BroadcastActiveRunner stays mounted", () => {
    const dock = readFileSync(new URL("../components/IntradayBroadcastDock.tsx", import.meta.url), "utf8");
    const ticker = readFileSync(new URL("../components/intraday/IntradayLiveTickerBar.tsx", import.meta.url), "utf8");
    // Runner 在路由判断之外（fragment 首子项，不随 pathname 卸载）
    expect(dock).toContain('{mode !== "off" && <BroadcastActiveRunner mode={mode} rate={rate} />}');
    expect(dock).toContain("const hideFloatingBar = isIntradayRoute(usePathname());");
    expect(dock.indexOf("<BroadcastActiveRunner")).toBeLessThan(dock.indexOf("hideFloatingBar &&"));
    expect(dock).toContain("{!hideFloatingBar && (");
    // 静态预渲染三禁：用 next/navigation 的 usePathname，代码不读 window.location 属性
    expect(dock).toContain('import { usePathname } from "next/navigation";');
    expect(dock).not.toMatch(/window\.location\./);
    // 总令条承接控制中心：战报抽屉（共用 BroadcastFeedReport）+ 未读 P0 角标 + 语速切换
    expect(ticker).toContain('import { BroadcastFeedReport } from "@/components/IntradayBroadcastDock";');
    expect(ticker).toContain('<BroadcastFeedReport feed={feed} className="w-full" onPickStock={onPickStock} />');
    expect(ticker).toContain("clearBroadcastUnread()");
    expect(ticker).toContain("unreadP0");
    expect(ticker).toContain("onClick={cycleBroadcastRate}");
  });
});

// =====================================================================
// 2026-12-10 拍板：仅「反转闸门 / 防守闸门」大盘总令级语音升级为
// 强提示音 + 重复播报两遍 + 防被普通 P0 掐断；个股/板块/前哨一律原提示音、只播一遍。
// 同批补齐当日战报 localStorage 持久化与 speechSynthesis 拦音回退。
// =====================================================================

const GATE_KEY = "gpgzt-broadcast-feed-v1";

/** 由真实 builder 产出 5 个大盘闸门事件（不手写 gate，防止 builder 与断言各说各话）。 */
function buildGateEventsFromBuilders(): BroadcastEvent[] {
  const base = {
    status: "ok",
    is_today_live: true,
    verdict: "neutral",
    selloff_wave: { severe: false, wave_count: 0 },
    reversal_warning: null,
    fund_momentum: { stage: "none" },
    intraday_reversal_unlock: {
      in_retreat_context: true,
      stage: "watching",
      unlocked: false,
      curve_markers: { cross_zero_bucket: null },
    },
  } as unknown as OpeningSignalsResponse;
  let prev: OpeningTransitionState = {
    primed: true,
    verdict: "neutral",
    severeWave: false,
    reversalStage: null,
    momentumStage: null,
    reversalUnlockStage: "watching",
    crossZeroBucket: null,
  };
  const out: BroadcastEvent[] = [];
  const step = (opening: OpeningSignalsResponse) => {
    const res = diffOpeningSignalEvents(prev, opening, out.length * 1000 + 1000);
    prev = res.next;
    out.push(...res.events);
  };
  step({
    ...base,
    intraday_reversal_unlock: { ...base.intraday_reversal_unlock, stage: "unlocked", unlocked: true },
  } as unknown as OpeningSignalsResponse);
  step({
    ...base,
    intraday_reversal_unlock: {
      ...base.intraday_reversal_unlock,
      stage: "revoked",
      revoke_reason: "主力回吐 28.0% > 25%",
    },
  } as unknown as OpeningSignalsResponse);
  step({
    ...base,
    verdict: "defend",
    selloff_wave: { severe: true, wave_count: 4 },
  } as unknown as OpeningSignalsResponse);
  const env = computeUnifiedEnvironment({
    opening: { verdict: "defend" } as unknown as OpeningSignalsResponse,
    gateOpen: true,
    brokenRatePct: 10,
    downTotal: 3,
  });
  const fallback = diffUnifiedEnvDefendEvent("attack", env, 9000);
  if (fallback) out.push(fallback);
  return out;
}

const GATE_EVENTS = buildGateEventsFromBuilders();
const GATE_BY_KEY = new Map(GATE_EVENTS.map((e) => [e.dedupeKey, e]));
const gateUnlocked = () => GATE_BY_KEY.get("market:reversal-unlock:unlocked")!;
const gateDefend = () => GATE_BY_KEY.get("market:opening:defend")!;

/** 非闸门样本：自选急跌 P0 / 板块起爆 P0 / 穿零前哨 P1。 */
const STOCK_P0 = { priority: "p0" as const, tone: "defense" as const, speech: "警惕，华盛昌急跳水" };
const SECTOR_P0 = { priority: "p0" as const, tone: "attack" as const, speech: "机械设备起爆，2只封板" };
const CROSS_ZERO_P1 = { priority: "p1" as const, tone: "light" as const, speech: "主力穿零翻红，关注反转" };

type Tone = { wave: string; freq: number; peak: number; at: number; dur: number };

/** 最小 AV 桩：speechSynthesis（可触发 onerror）+ AudioContext（记录每次 tone 的波形/频率/增益/时序）。 */
function installFakeAv() {
  const cancel = vi.fn();
  const speak = vi.fn();
  const tones: Tone[] = [];
  const round = (v: number) => Number(v.toFixed(4));
  class FakeParam {
    ramps: number[] = [];
    setValueAtTime() {
      return this;
    }
    exponentialRampToValueAtTime(v: number) {
      this.ramps.push(v);
      return this;
    }
  }
  class FakeGain {
    gain = new FakeParam();
    connect() {
      return {};
    }
  }
  class FakeOsc {
    type = "sine";
    frequency = { value: 0 };
    private amp: FakeParam | null = null;
    private startAt = 0;
    connect(amp: FakeGain | FakeParam) {
      this.amp = amp instanceof FakeGain ? amp.gain : amp;
      return amp;
    }
    start(at: number) {
      this.startAt = at;
    }
    stop(at: number) {
      // 真实 tone() 以 osc.stop(at + duration + 0.02) 收尾，这里还原出 duration
      tones.push({
        wave: this.type,
        freq: this.frequency.value,
        peak: round(Math.max(0, ...(this.amp?.ramps ?? []))),
        at: round(this.startAt),
        dur: round(at - 0.02 - this.startAt),
      });
    }
  }
  class FakeCtx {
    state = "running";
    currentTime = 0;
    destination = {};
    createOscillator() {
      return new FakeOsc();
    }
    createGain() {
      return new FakeGain();
    }
    async resume() {
      this.state = "running";
    }
  }
  class FakeUtterance {
    text: string;
    lang = "";
    rate = 1;
    voice: unknown = null;
    onerror: ((event: { error?: string }) => void) | null = null;
    constructor(text: string) {
      this.text = text;
    }
  }
  vi.stubGlobal("window", {
    AudioContext: FakeCtx,
    speechSynthesis: { cancel, speak, getVoices: () => [] },
  });
  vi.stubGlobal("SpeechSynthesisUtterance", FakeUtterance);
  const spoken = () => speak.mock.calls.map((c) => (c[0] as InstanceType<typeof FakeUtterance>).text);
  const utterAt = (i: number) => speak.mock.calls[i][0] as InstanceType<typeof FakeUtterance>;
  return { cancel, speak, tones, spoken, utterAt };
}

/** 最小 localStorage 桩（仅 getItem/setItem/removeItem——不得假设有 key/length/clear）。 */
function installFakeStorage() {
  const map = new Map<string, string>();
  vi.stubGlobal("window", {
    localStorage: {
      getItem: (k: string) => map.get(k) ?? null,
      setItem: (k: string, v: string) => {
        map.set(k, String(v));
      },
      removeItem: (k: string) => {
        map.delete(k);
      },
    },
  });
  return map;
}

const dayStamp = (d: Date) =>
  `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;

/** 挂一个只订阅 store 的探针组件，读取 useBroadcastStore 快照（无 jsdom 依赖）。 */
async function mountStoreProbe() {
  const states: BroadcastStoreState[] = [];
  function StoreProbe() {
    states.push(useBroadcastStore());
    return null;
  }
  let renderer!: ReactTestRenderer;
  await act(async () => {
    renderer = create(createElement(StoreProbe));
  });
  return {
    states,
    latest: () => states[states.length - 1],
    unmount: () => act(async () => { renderer.unmount(); }),
  };
}

describe("2026-12-10 大盘闸门强提示 + 当日战报持久化 + 拦音回退", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.useRealTimers();
    // 模块级 10s 保护窗必须清零，否则串扰下一个用例的 cancel 断言
    resetBroadcastSpeechState();
  });

  it("a) 仅 5 个大盘闸门事件带 gate：unlocked=reversal；revoked/opening:defend/selloff-wave/unified-env:defend=defense，speech 原文不变", () => {
    expect(GATE_EVENTS.map((e) => `${e.dedupeKey}=${e.gate}`)).toEqual([
      "market:reversal-unlock:unlocked=reversal",
      "market:reversal-unlock:revoked=defense",
      "market:opening:defend=defense",
      "market:opening:selloff-wave=defense",
      "market:unified-env:defend=defense",
    ]);
    for (const ev of GATE_EVENTS) {
      expect(ev.priority).toBe("p0");
      expect(ev.scope).toBe("market");
      expect(ev.speech.length).toBeLessThanOrEqual(16);
    }
    // 源码锁：引擎里字面量 gate 标注恰好 5 处（多标一处个股/板块即打回）
    const engine = readFileSync(new URL("../lib/broadcastEngine.ts", import.meta.url), "utf8");
    expect(engine.match(/^\s*gate: "(?:reversal|defense)",$/gm)).toEqual([
      '      gate: "reversal",',
      '      gate: "defense",',
      '      gate: "defense",',
      '      gate: "defense",',
      '    gate: "defense",',
    ]);
  });

  it("b) 全部个股/板块/前哨/黄灯事件一律不带 gate（ev.gate === undefined）", () => {
    const watchMap = new Map<string, WatchRow>([
      ["002980", makeWatchRow({ code: "002980", name: "华盛昌" })],
    ]);
    const rules = [
      {
        id: 1,
        ts: "2026-12-10T10:00:00",
        code: "002980",
        name: "华盛昌",
        rule_id: "manual:1",
        rule_name: "破位止损",
        severity: "urgent",
        detail: "",
      } as unknown as WatchRuleFiredEvent,
    ];
    const stockEvents = buildWatchBroadcastEvents(
      ["002980:dive", "002980:seal_decay", "002980:seal_up", "002980:t0_sell"],
      rules,
      watchMap,
      10_000,
    );
    const stopEvents = [
      ...buildHoldingStopEvents(
        [makePoolItem({})],
        new Map([["002980", makeWatchRow({ price: 68.5 })]]),
        10_000,
      ),
      ...buildHoldingStopEvents(
        [makePoolItem({})],
        new Map([["002980", makeWatchRow({ price: 69.5 })]]),
        10_000,
      ),
    ];
    const skyEvents = buildSkyeyeBroadcastEvents(
      [
        {
          ts: "2026-12-10 10:45", time: "10:45", kind: "sector", kind_label: "板块异动", direction: null,
          code: "", name: "", sector: "机械设备", summary: "机械设备 接力成立：新增2家（共18家）",
        },
        {
          ts: "2026-12-10 10:45", time: "10:45", kind: "reseal", kind_label: "回封", direction: "up",
          code: "001306.SZ", name: "夏厦精密", sector: "机械设备", summary: "回封 · 2连板", detail: { streak: 2 },
        },
      ] as unknown as SkyeyeEvent[],
      new Set<string>(),
      10_000,
    );
    const rhythmEvents = fromRhythmAlerts(
      [
        { kind: "high-board-broken", title: "高标炸板：西安饮食", symbols: ["000721"] },
        { kind: "break-surge", title: "5分钟内新炸6家", symbols: [] },
        { kind: "sector-lifecycle", title: "机器人·高潮分歧", symbols: [] },
      ],
      10_000,
    );

    const base = {
      status: "ok",
      is_today_live: true,
      verdict: "neutral",
      selloff_wave: { severe: false, wave_count: 0 },
      reversal_warning: null,
      fund_momentum: { stage: "none" },
      intraday_reversal_unlock: {
        in_retreat_context: true,
        stage: "approaching",
        unlocked: false,
        curve_markers: { cross_zero_bucket: null },
      },
    } as unknown as OpeningSignalsResponse;
    let prev: OpeningTransitionState = {
      primed: true,
      verdict: "neutral",
      severeWave: false,
      reversalStage: null,
      momentumStage: null,
      reversalUnlockStage: "approaching",
      crossZeroBucket: null,
    };
    const openingEvents: BroadcastEvent[] = [];
    const step = (opening: OpeningSignalsResponse) => {
      const res = diffOpeningSignalEvents(prev, opening, 10_000 + openingEvents.length);
      prev = res.next;
      openingEvents.push(...res.events);
    };
    step({ ...base, intraday_reversal_unlock: { ...base.intraday_reversal_unlock, curve_markers: { cross_zero_bucket: "10:10" } } } as unknown as OpeningSignalsResponse);
    step({ ...base, reversal_warning: { stage: "warn", stage_label: "冲高回落预警" } } as unknown as OpeningSignalsResponse);
    // none → outflow（坏拐点）；回到 none 再进 decay，保证两个资金拐点都是真实边沿
    step({ ...base, reversal_warning: { stage: "warn", stage_label: "冲高回落预警" }, fund_momentum: { stage: "outflow" } } as unknown as OpeningSignalsResponse);
    step({ ...base, reversal_warning: { stage: "warn", stage_label: "冲高回落预警" }, fund_momentum: { stage: "none" } } as unknown as OpeningSignalsResponse);
    step({ ...base, reversal_warning: { stage: "warn", stage_label: "冲高回落预警" }, fund_momentum: { stage: "decay" } } as unknown as OpeningSignalsResponse);

    const all = [...stockEvents, ...stopEvents, ...skyEvents, ...rhythmEvents, ...openingEvents];
    expect([...new Set(all.map((e) => e.dedupeKey.split(":").slice(0, 2).join(":")))].sort()).toEqual([
      "market:momentum",
      "market:opening",
      "market:reversal-unlock",
      "rhythm:break-surge",
      "rhythm:broken",
      "rhythm:sector-lifecycle",
      "rule:002980",
      "skyeye:reseal",
      "skyeye:sector",
      "stop:breach",
      "stop:near",
      "watch:sig",
    ]);
    expect(openingEvents.map((e) => e.dedupeKey)).toEqual([
      "market:reversal-unlock:cross-zero",
      "market:opening:reversal-high",
      "market:momentum:outflow",
      "market:momentum:decay",
    ]);
    expect(all.length).toBeGreaterThan(10);
    for (const ev of all) {
      expect(ev.gate, `${ev.dedupeKey} 不得标 gate`).toBeUndefined();
    }
  });

  it("闸门冷却 15s：真翻转 unlock→revoked→re-unlock 不被 3 分钟 P0 冷却吞掉；普通 P0 仍是 3 分钟", () => {
    const cooldown = new Map<string, number>();
    const unlocked = gateUnlocked();
    const revoked = GATE_BY_KEY.get("market:reversal-unlock:revoked")!;
    expect(filterAndDedupeEvents([unlocked], cooldown, 100_000, "core")).toHaveLength(1);
    // 14s 内同键重触发仍被冷却（防抖）
    expect(filterAndDedupeEvents([unlocked], cooldown, 114_000, "core")).toHaveLength(0);
    expect(filterAndDedupeEvents([revoked], cooldown, 114_000, "core")).toHaveLength(1);
    // 15s 后再解锁（真翻转）立刻放行——若沿用 3 分钟 P0 冷却会被吞到 280s
    expect(filterAndDedupeEvents([unlocked], cooldown, 116_000, "core")).toHaveLength(1);
    // 普通 P0 仍走 3 分钟冷却
    cooldown.clear();
    const plain: BroadcastEvent = {
      id: "p", dedupeKey: "watch:sig:002980:dive", ts: 1, timeLabel: "10:00:00",
      priority: "p0", scope: "mine", title: "自选预警", speech: "警惕",
    };
    expect(filterAndDedupeEvents([plain], cooldown, 100_000, "core")).toHaveLength(1);
    expect(filterAndDedupeEvents([plain], cooldown, 116_000, "core")).toHaveLength(0);
    expect(filterAndDedupeEvents([plain], cooldown, 280_000, "core")).toHaveLength(1);
  });

  it("c) 闸门念两遍（第二遍「再说一遍，…」）且排最前；个股/板块只念一遍；speakBroadcast 单条重播即使 gate 也只念一遍", () => {
    const av = installFakeAv();
    resetBroadcastSpeechState();

    expect(speakBroadcastBatch([gateDefend()], 1.2)).toBe(true);
    expect(av.spoken()).toEqual(["防守，开盘转弱，停开新仓", "再说一遍，防守，开盘转弱，停开新仓"]);
    expect(av.utterAt(0).lang).toBe("zh-CN");
    expect(av.utterAt(0).rate).toBe(1.2);
    expect(av.utterAt(1).lang).toBe("zh-CN");
    expect(av.utterAt(1).rate).toBe(1.2);

    av.speak.mockClear();
    expect(speakBroadcastBatch([STOCK_P0, SECTOR_P0, CROSS_ZERO_P1], 1.2)).toBe(true);
    expect(av.spoken()).toEqual(["警惕，华盛昌急跳水", "机械设备起爆，2只封板", "主力穿零翻红，关注反转"]);

    // 混批：闸门（+第二遍紧跟）→ 其余 P0 → P1；个股/板块绝不重复
    av.speak.mockClear();
    expect(speakBroadcastBatch([CROSS_ZERO_P1, STOCK_P0, gateUnlocked(), SECTOR_P0], 1.2)).toBe(true);
    expect(av.spoken()).toEqual([
      "允许试错，五闸全通，限六分之一仓",
      "再说一遍，允许试错，五闸全通，限六分之一仓",
      "警惕，华盛昌急跳水",
      "机械设备起爆，2只封板",
      "主力穿零翻红，关注反转",
    ]);

    // 手动重播/试播：gate 事件也只念一遍
    av.speak.mockClear();
    expect(speakBroadcast(gateUnlocked(), 1.2)).toBe(true);
    expect(av.spoken()).toEqual(["允许试错，五闸全通，限六分之一仓"]);
    av.speak.mockClear();
    expect(speakBroadcast(STOCK_P0, 1.2)).toBe(true);
    expect(av.spoken()).toEqual(["警惕，华盛昌急跳水"]);

    // 显式 repeatGate=false 同样只念一遍
    av.speak.mockClear();
    expect(speakBroadcastBatch([gateUnlocked()], 1.2, { repeatGate: false })).toBe(true);
    expect(av.spoken()).toEqual(["允许试错，五闸全通，限六分之一仓"]);
  });

  it("d) Gate 10s 保护窗：闸门两遍播报期间普通 P0（自选急跌/炸板）不 cancel 掐断；窗外恢复 cancel；P1 从不 cancel", () => {
    const av = installFakeAv();
    vi.useFakeTimers();
    const t0 = new Date("2026-12-10T10:30:00+08:00");
    vi.setSystemTime(t0);
    resetBroadcastSpeechState();

    // 无闸门历史：普通 P0 照常 cancel 旧队列一次
    expect(speakBroadcastBatch([STOCK_P0])).toBe(true);
    expect(av.cancel).toHaveBeenCalledTimes(1);

    // 闸门批次：cancel 一次并开启 10s 保护窗
    av.cancel.mockClear();
    av.speak.mockClear();
    expect(speakBroadcastBatch([gateDefend()])).toBe(true);
    expect(av.cancel).toHaveBeenCalledTimes(1);
    expect(av.speak).toHaveBeenCalledTimes(2);

    // 窗内 +3s：普通 P0 不得掐断正在念两遍的闸门语音
    vi.setSystemTime(new Date(t0.getTime() + 3_000));
    expect(speakBroadcastBatch([STOCK_P0])).toBe(true);
    expect(av.cancel).toHaveBeenCalledTimes(1);
    expect(av.speak).toHaveBeenCalledTimes(3);

    // 窗内 +5s 再来闸门：照常 cancel（闸门永远最高优先）并把窗口续到 +15s
    vi.setSystemTime(new Date(t0.getTime() + 5_000));
    expect(speakBroadcastBatch([gateUnlocked()])).toBe(true);
    expect(av.cancel).toHaveBeenCalledTimes(2);

    vi.setSystemTime(new Date(t0.getTime() + 12_000));
    expect(speakBroadcastBatch([SECTOR_P0])).toBe(true);
    expect(av.cancel).toHaveBeenCalledTimes(2);

    // 窗外 +16s：普通 P0 恢复 cancel
    vi.setSystemTime(new Date(t0.getTime() + 16_000));
    expect(speakBroadcastBatch([STOCK_P0])).toBe(true);
    expect(av.cancel).toHaveBeenCalledTimes(3);

    // 纯 P1 批次从不 cancel（原行为不变）
    expect(speakBroadcastBatch([CROSS_ZERO_P1])).toBe(true);
    expect(av.cancel).toHaveBeenCalledTimes(3);
  });

  it("e) utter.onerror：not-allowed / language-unavailable / audio-busy / synthesis-unavailable 触发 onBlocked；canceled / interrupted 显式忽略", () => {
    const av = installFakeAv();
    const onBlocked = vi.fn();
    expect(speakBroadcastBatch([STOCK_P0, gateDefend()], 1.2, { onBlocked })).toBe(true);
    expect(av.speak).toHaveBeenCalledTimes(3);
    const fire = (i: number, code: string | undefined) => {
      av.utterAt(i).onerror?.({ error: code });
    };

    // 我们自己 cancel 掐旧队列的正常副产物：不算拦音
    fire(0, "canceled");
    fire(0, "interrupted");
    fire(0, undefined);
    av.utterAt(0).onerror?.(undefined as never);
    expect(onBlocked).not.toHaveBeenCalled();

    fire(0, "not-allowed");
    expect(onBlocked).toHaveBeenLastCalledWith("not-allowed");
    fire(1, "language-unavailable");
    expect(onBlocked).toHaveBeenLastCalledWith("language-unavailable");
    fire(2, "audio-busy");
    fire(2, "synthesis-unavailable");
    expect(onBlocked).toHaveBeenCalledTimes(4);
    fire(1, "canceled");
    expect(onBlocked).toHaveBeenCalledTimes(4);

    // 未传 onBlocked 时触发拦音码也不抛错
    expect(speakBroadcastBatch([gateUnlocked()], 1.2)).toBe(true);
    expect(() => fire(3, "not-allowed")).not.toThrow();
  });

  it("强提示音仅闸门可用：prominent=triangle 三音（峰值 0.20）；个股/板块/前哨单参仍是原轻正弦波", async () => {
    const av = installFakeAv();
    await unlockAudio();

    // 原三档（单参）100% 不变
    playAlert("attack");
    playAlert("defense");
    playAlert("light");
    playAlert("attack", { prominent: false });
    playAlert("defense", {});
    expect(av.tones).toEqual([
      { wave: "sine", freq: 660, peak: 0.055, at: 0, dur: 0.11 },
      { wave: "sine", freq: 880, peak: 0.055, at: 0.13, dur: 0.13 },
      { wave: "sine", freq: 494, peak: 0.06, at: 0, dur: 0.11 },
      { wave: "sine", freq: 330, peak: 0.06, at: 0.14, dur: 0.16 },
      { wave: "sine", freq: 520, peak: 0.035, at: 0, dur: 0.08 },
      { wave: "sine", freq: 660, peak: 0.055, at: 0, dur: 0.11 },
      { wave: "sine", freq: 880, peak: 0.055, at: 0.13, dur: 0.13 },
      { wave: "sine", freq: 494, peak: 0.06, at: 0, dur: 0.11 },
      { wave: "sine", freq: 330, peak: 0.06, at: 0.14, dur: 0.16 },
    ]);

    // 闸门：triangle 三音上行号角（attack）/ 下行警示（defense），首尾不重叠、峰值 0.20 不削波
    av.tones.length = 0;
    playAlert("attack", { prominent: true });
    expect(av.tones).toEqual([
      { wave: "triangle", freq: 523, peak: 0.2, at: 0, dur: 0.11 },
      { wave: "triangle", freq: 659, peak: 0.2, at: 0.12, dur: 0.11 },
      { wave: "triangle", freq: 1046, peak: 0.2, at: 0.24, dur: 0.18 },
    ]);
    av.tones.length = 0;
    playAlert("defense", { prominent: true });
    expect(av.tones).toEqual([
      { wave: "triangle", freq: 880, peak: 0.2, at: 0, dur: 0.1 },
      { wave: "triangle", freq: 659, peak: 0.2, at: 0.12, dur: 0.1 },
      { wave: "triangle", freq: 440, peak: 0.2, at: 0.24, dur: 0.2 },
    ]);
    av.tones.length = 0;
    playAlert("light", { prominent: true });
    expect(av.tones).toEqual([
      { wave: "triangle", freq: 520, peak: 0.2, at: 0, dur: 0.1 },
      { wave: "triangle", freq: 520, peak: 0.2, at: 0.12, dur: 0.1 },
    ]);

    // 端到端：闸门批次走 triangle 强提示；普通个股/板块批次仍是原 sine 轻音
    av.tones.length = 0;
    speakBroadcastBatch([gateUnlocked()]);
    expect(av.tones.map((t) => `${t.wave}:${t.freq}`)).toEqual(["triangle:523", "triangle:659", "triangle:1046"]);
    av.tones.length = 0;
    speakBroadcastBatch([STOCK_P0, SECTOR_P0]);
    expect(av.tones.map((t) => `${t.wave}:${t.freq}`)).toEqual(["sine:494", "sine:330"]);
    av.tones.length = 0;
    speakBroadcastBatch([SECTOR_P0]);
    expect(av.tones.map((t) => `${t.wave}:${t.freq}`)).toEqual(["sine:660", "sine:880"]);
    av.tones.length = 0;
    speakBroadcastBatch([CROSS_ZERO_P1]);
    expect(av.tones.map((t) => `${t.wave}:${t.freq}`)).toEqual(["sine:520"]);
  });

  it("f) 当日战报持久化：刷新重新水合恢复当日 feed 且 unreadP0 不回涨；跨日/脏数据自动忽略；清空同步移除 storage", async () => {
    const storage = installFakeStorage();
    const probe = await mountStoreProbe();
    try {
      const p0: BroadcastEvent = {
        id: "s-p0", dedupeKey: "watch:sig:002980:dive", ts: 1, timeLabel: "10:00:00",
        priority: "p0", scope: "mine", tone: "defense", title: "自选预警 · 华盛昌 急跳水", speech: "警惕，华盛昌急跳水",
      };
      const p1: BroadcastEvent = {
        id: "s-p1", dedupeKey: "market:reversal-unlock:cross-zero", ts: 2, timeLabel: "10:10:00",
        priority: "p1", scope: "market", tone: "light", title: "主力穿零翻红", speech: "主力穿零翻红，关注反转",
      };
      const p0b: BroadcastEvent = { ...p0, id: "s-p0b", dedupeKey: "watch:sig:002980:zha_ban" };

      act(() => { __resetBroadcastStoreForTest(); hydrateBroadcastStore(); });
      expect(probe.latest().feed).toEqual([]);
      expect(storage.has(GATE_KEY)).toBe(false);

      act(() => { appendBroadcastFeed([p0, p1]); });
      expect(probe.latest().feed.map((e) => e.id)).toEqual(["s-p0", "s-p1"]);
      expect(probe.latest().unreadP0).toBe(1);
      const saved = JSON.parse(storage.get(GATE_KEY)!);
      expect(saved.day).toBe(dayStamp(new Date()));
      expect(saved.items.map((e: BroadcastEvent) => e.id)).toEqual(["s-p0", "s-p1"]);

      // 模拟刷新：模块内存清零、localStorage 保留 → 重新水合恢复当日战报，未读角标不回涨
      act(() => { __resetBroadcastStoreForTest(); });
      expect(probe.latest().feed).toEqual([]);
      expect(probe.latest().hydrated).toBe(false);
      act(() => { hydrateBroadcastStore(); });
      expect(probe.latest().hydrated).toBe(true);
      expect(probe.latest().feed.map((e) => e.id)).toEqual(["s-p0", "s-p1"]);
      expect(probe.latest().feed[0].title).toBe("自选预警 · 华盛昌 急跳水");
      expect(probe.latest().unreadP0).toBe(0);

      // 恢复后再追加：写回仍是当日完整 feed
      act(() => { appendBroadcastFeed([p0b]); });
      expect(JSON.parse(storage.get(GATE_KEY)!).items.map((e: BroadcastEvent) => e.id)).toEqual(["s-p0b", "s-p0", "s-p1"]);

      // 清空：内存与 storage 同步移除
      act(() => { clearBroadcastFeed(); });
      expect(probe.latest().feed).toEqual([]);
      expect(storage.has(GATE_KEY)).toBe(false);

      // 跨日：昨天的存档不恢复
      storage.set(GATE_KEY, JSON.stringify({ day: dayStamp(new Date(Date.now() - 86_400_000)), items: [p0] }));
      act(() => { __resetBroadcastStoreForTest(); hydrateBroadcastStore(); });
      expect(probe.latest().feed).toEqual([]);

      // 脏数据：非法 JSON 不抛错
      storage.set(GATE_KEY, "{not json");
      act(() => { __resetBroadcastStoreForTest(); hydrateBroadcastStore(); });
      expect(probe.latest().feed).toEqual([]);

      // 脏数据：字段不合法的条目被过滤，合法条目保留
      storage.set(GATE_KEY, JSON.stringify({
        day: dayStamp(new Date()),
        items: [{ id: 1 }, null, "x", { ...p0, priority: "p9" }, { ...p0, timeLabel: undefined }, p0],
      }));
      act(() => { __resetBroadcastStoreForTest(); hydrateBroadcastStore(); });
      expect(probe.latest().feed.map((e) => e.id)).toEqual(["s-p0"]);

      // 内存里已有战报时水合不得覆盖
      act(() => { __resetBroadcastStoreForTest(); appendBroadcastFeed([p0b]); });
      act(() => { hydrateBroadcastStore(); });
      expect(probe.latest().feed.map((e) => e.id)).toEqual(["s-p0b"]);
    } finally {
      await probe.unmount();
      __resetBroadcastStoreForTest();
    }
  });

  it("markSpeechBlocked：已解锁 → 置回未解锁并通知 UI（重新显示「点此解锁语音」+ 重绑手势）；未解锁时幂等不刷帧", async () => {
    installFakeStorage();
    const probe = await mountStoreProbe();
    try {
      act(() => { __resetBroadcastStoreForTest(); });
      expect(probe.latest().audioUnlocked).toBe(false);

      // 未解锁：幂等，不 emit（探针快照数不增）
      const before = probe.states.length;
      act(() => { markSpeechBlocked(); });
      expect(probe.states.length).toBe(before);
      expect(probe.latest().audioUnlocked).toBe(false);

      // 已解锁 → 拦音回退：置回 false 并 emit
      act(() => { unlockAudioSilently(); });
      expect(probe.latest().audioUnlocked).toBe(true);
      act(() => { markSpeechBlocked(); });
      expect(probe.latest().audioUnlocked).toBe(false);
      expect(probe.states.length).toBeGreaterThan(before + 1);
    } finally {
      await probe.unmount();
      __resetBroadcastStoreForTest();
    }
  });

  it("wiring locks：Dock 透传 onBlocked / RhythmPage 仅 defense gate 抑制兜底 / store localStorage 全带 window 前缀", () => {
    const dock = readFileSync(new URL("../components/IntradayBroadcastDock.tsx", import.meta.url), "utf8");
    const page = readFileSync(new URL("../components/IntradayRhythmPage.tsx", import.meta.url), "utf8");
    const store = readFileSync(new URL("../lib/broadcastStore.ts", import.meta.url), "utf8");
    const sound = readFileSync(new URL("../components/watch/alertSound.ts", import.meta.url), "utf8");

    // Dock：自动播报批次把拦音回调查接到 markSpeechBlocked
    expect(dock).toContain("speakBroadcastBatch(accepted, rateRef.current, { onBlocked: markSpeechBlocked })");
    expect(dock).toContain("markSpeechBlocked,");
    expect(dock).toContain("  markSpeechBlocked,\n  refreshBroadcastSession,");

    // RhythmPage：只有防守闸门（gate=defense）才算「刚播过细分防守急报」
    expect(page).toContain('if (events.some((e) => e.gate === "defense")) {');
    expect(page).not.toContain('e.priority === "p0" && e.tone === "defense"');
    expect(page).toContain("suppressDueToSpecificAlert: nowMs - lastSpecificDefendAtRef.current < 5_000");

    // store：当日战报键 + 手动重播只念一遍且带拦音回退；localStorage 一律 window 前缀
    expect(store).toContain('BROADCAST_STORAGE_FEED = "gpgzt-broadcast-feed-v1"');
    expect(store).toContain("speakBroadcast(ev, state.rate, { onBlocked: markSpeechBlocked })");
    expect(store.match(/window\.localStorage/g)?.length).toBe(store.match(/localStorage/g)?.length);
    expect(store.match(/localStorage/g)?.length).toBeGreaterThan(5);

    // alertSound：源码字符串锁不变
    expect(sound).toContain("export async function unlockAudio()");
    expect(sound).toContain("await audioCtx.resume()");
    expect(sound).toContain('wave: OscillatorType = "sine"');
    expect(sound).toContain("options?: { prominent?: boolean }");
  });
});

// =====================================================================
// 2026-12-10 拍板（方案二）：屏蔽 macOS Eloquence 机械音与男声，
// 按音质自动优选中文女声 + /intraday 顶部女声音色切换器（切即试听、持久化记忆）
// =====================================================================

function makeVoice(name: string, lang: string, voiceURI = name): SpeechSynthesisVoice {
  return {
    name,
    lang,
    voiceURI,
    default: false,
    localService: !/google|online/i.test(name),
  } as SpeechSynthesisVoice;
}

describe("中文女声优选与音色切换（2026-12-10 方案二）", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    resetBroadcastSpeechState();
    __resetBroadcastStoreForTest();
  });

  const macEloquenceVoices: SpeechSynthesisVoice[] = [
    makeVoice("Eddy (中文（中国大陆）)", "zh-CN", "com.apple.eloquence.zh-CN.Eddy"),
    makeVoice("Flo (中文（中国大陆）)", "zh-CN", "com.apple.eloquence.zh-CN.Flo"),
    makeVoice("Grandma (中文（中国大陆）)", "zh-CN", "com.apple.eloquence.zh-CN.Grandma"),
    makeVoice("Grandpa (中文（中国大陆）)", "zh-CN", "com.apple.eloquence.zh-CN.Grandpa"),
    makeVoice("Reed (中文（中国大陆）)", "zh-CN", "com.apple.eloquence.zh-CN.Reed"),
    makeVoice("Rocko (中文（中国大陆）)", "zh-CN", "com.apple.eloquence.zh-CN.Rocko"),
    makeVoice("Sandy (中文（中国大陆）)", "zh-CN", "com.apple.eloquence.zh-CN.Sandy"),
    makeVoice("Shelley (中文（中国大陆）)", "zh-CN", "com.apple.eloquence.zh-CN.Shelley"),
  ];

  const maleVoices: SpeechSynthesisVoice[] = [
    makeVoice("Microsoft Yunjian Online (Natural) - Chinese (Mainland)", "zh-CN"),
    makeVoice("Microsoft Yunxi Online (Natural) - Chinese (Mainland)", "zh-CN"),
    makeVoice("声音1", "zh-CN", "com.apple.siri.natural.Voice1"),
    makeVoice("声音3", "zh-CN", "com.apple.siri.natural.Voice3"),
  ];

  const femaleLadder: SpeechSynthesisVoice[] = [
    makeVoice("Sinji", "zh-HK", "com.apple.voice.compact.zh-HK.Sinji"),
    makeVoice("Meijia", "zh-TW", "com.apple.voice.super-compact.zh-TW.Meijia"),
    makeVoice("Tingting (中文（中国大陆）)", "zh-CN", "com.apple.voice.super-compact.zh-CN.Tingting"),
    makeVoice("Tingting (中文（中国大陆）)", "zh-CN", "com.apple.voice.compact.zh-CN.Tingting"),
    makeVoice("声音2", "zh-CN", "com.apple.siri.natural.Linfei"),
    makeVoice("声音4", "zh-CN", "com.apple.ttsbundle.gryphon-neural_zh-CN-D_zh-CN_premium"),
    makeVoice("Google 普通话（中国大陆）", "zh-CN", "Google 普通话（中国大陆）"),
    makeVoice("Microsoft Xiaoxiao Online (Natural) - Chinese (Mainland)", "zh-CN"),
  ];

  it("屏蔽 8 个 Eloquence 机械电子音与常见男声，绝不误杀 Siri 声音2/声音4 与中文女声", () => {
    for (const v of [...macEloquenceVoices, ...maleVoices]) {
      expect(isRoboticOrMaleZhVoice(v)).toBe(true);
      expect(rankZhFemaleVoice(v)).toBe(-1);
    }
    for (const v of femaleLadder) {
      expect(isRoboticOrMaleZhVoice(v)).toBe(false);
      expect(rankZhFemaleVoice(v)).toBeGreaterThan(0);
    }
    // 非中文直接淘汰
    expect(rankZhFemaleVoice(makeVoice("Samantha", "en-US"))).toBe(-1);
  });

  it("按音质分级优选女声：微软晓晓 > Google 普通话 > Siri 声音4/声音2 > 婷婷(compact > super-compact) > 美佳 > 善怡", () => {
    const synthOf = (voices: SpeechSynthesisVoice[]) =>
      ({ getVoices: () => voices }) as unknown as SpeechSynthesis;

    // 1) macOS 实机典型列表（Eddy 排第一 + 双 Tingting + Meijia + Sinji）：必选 compact Tingting，绝不选 Eddy
    const macBasic = [...macEloquenceVoices, femaleLadder[0], femaleLadder[1], femaleLadder[2], femaleLadder[3]];
    expect(pickZhVoice(synthOf(macBasic))?.voiceURI).toBe("com.apple.voice.compact.zh-CN.Tingting");

    // 2) 加入 Siri 神经女声声音2/声音4：优选声音4（gryphon premium）
    const withSiri = [...macBasic, femaleLadder[4], femaleLadder[5]];
    expect(pickZhVoice(synthOf(withSiri))?.voiceURI).toBe("com.apple.ttsbundle.gryphon-neural_zh-CN-D_zh-CN_premium");

    // 3) Chrome 实机含 Google 普通话：优先 Google 普通话（tier 1 压过同分 tier 2）
    const withGoogle = [...withSiri, femaleLadder[6]];
    expect(pickZhVoice(synthOf(withGoogle))?.name).toBe("Google 普通话（中国大陆）");

    // 4) Edge 实机含微软晓晓：最高优先微软晓晓
    const withMs = [...withGoogle, ...maleVoices, femaleLadder[7]];
    expect(pickZhVoice(synthOf(withMs))?.name).toContain("Xiaoxiao");

    // 5) listZhFemaleVoices：去重两个 Tingting（仅留 compact），且彻底排除 Eloquence 与男声
    const opts = listZhFemaleVoices(withMs);
    expect(opts.map((o) => o.label)).toEqual([
      "微软晓晓",
      "Google 普通话",
      "Siri 清晰女声",
      "Siri 柔和女声",
      "婷婷（大陆）",
      "美佳（温柔）",
      "善怡（粤语）",
    ]);
    expect(opts.find((o) => o.label === "婷婷（大陆）")?.key).toBe("com.apple.voice.compact.zh-CN.Tingting");

    // 6) 极端兜底：仅剩 Eddy + 微软男声（无女声）时，优先避开 Eloquence 机械音
    expect(pickZhVoice(synthOf([macEloquenceVoices[0], maleVoices[0]]))?.name).toContain("Yunjian");
  });

  it("手动指定女声精确命中并跟随其 lang 发声；不存在时回退最高分女声", () => {
    const voices = [...macEloquenceVoices, ...femaleLadder];
    const synth = { getVoices: () => voices } as unknown as SpeechSynthesis;

    // 指定美佳（zh-TW）
    setPreferredBroadcastVoice("com.apple.voice.super-compact.zh-TW.Meijia");
    expect(getPreferredBroadcastVoice()).toBe("com.apple.voice.super-compact.zh-TW.Meijia");
    expect(pickZhVoice(synth)?.name).toBe("Meijia");

    // 实际发声时 utter.voice=美佳 且 utter.lang="zh-TW"（不硬编码 zh-CN 导致切声失效）
    const speak = vi.fn();
    class FakeUtterance {
      text: string;
      lang = "";
      rate = 1;
      voice: SpeechSynthesisVoice | null = null;
      onerror: unknown = null;
      constructor(text: string) {
        this.text = text;
      }
    }
    vi.stubGlobal("window", {
      speechSynthesis: { cancel: vi.fn(), speak, getVoices: () => voices },
    });
    vi.stubGlobal("SpeechSynthesisUtterance", FakeUtterance);
    speakBroadcast({ priority: "p1", tone: "light", speech: "试听美佳" }, 1.2);
    const u = speak.mock.calls[0][0] as InstanceType<typeof FakeUtterance>;
    expect(u.voice?.name).toBe("Meijia");
    expect(u.lang).toBe("zh-TW");

    // 显式传不存在的 key → 回退最高分女声（微软晓晓）
    expect(pickZhVoice(synth, "non-existent-voice")?.name).toContain("Xiaoxiao");
    expect(formatZhVoiceLabel(makeVoice("Tingting (Enhanced)", "zh-CN"))).toBe("婷婷（高清）");
  });

  it("broadcastStore.setBroadcastVoice 持久化记忆、同步引擎、立即试播且不污染战报 feed", async () => {
    const map = new Map<string, string>();
    const speak = vi.fn();
    const voices = [femaleLadder[1], femaleLadder[6]];
    class FakeUtterance {
      text: string;
      lang = "";
      rate = 1;
      voice: SpeechSynthesisVoice | null = null;
      onerror: unknown = null;
      constructor(text: string) {
        this.text = text;
      }
    }
    vi.stubGlobal("window", {
      localStorage: {
        getItem: (k: string) => map.get(k) ?? null,
        setItem: (k: string, v: string) => { map.set(k, String(v)); },
        removeItem: (k: string) => { map.delete(k); },
      },
      speechSynthesis: { cancel: vi.fn(), speak, getVoices: () => voices },
    });
    vi.stubGlobal("SpeechSynthesisUtterance", FakeUtterance);

    const probe = await mountStoreProbe();
    try {
      act(() => { __resetBroadcastStoreForTest(); hydrateBroadcastStore(); });
      expect(probe.latest().voiceKey).toBe("");

      // 切到美佳并立即试播（不进 feed）
      await act(async () => {
        setBroadcastVoice("com.apple.voice.super-compact.zh-TW.Meijia");
        await new Promise((r) => setTimeout(r, 0));
      });
      expect(probe.latest().voiceKey).toBe("com.apple.voice.super-compact.zh-TW.Meijia");
      expect(getPreferredBroadcastVoice()).toBe("com.apple.voice.super-compact.zh-TW.Meijia");
      expect(map.get(BROADCAST_STORAGE_VOICE)).toBe("com.apple.voice.super-compact.zh-TW.Meijia");
      expect(probe.latest().feed).toHaveLength(0);
      expect(speak).toHaveBeenCalledTimes(1);
      expect((speak.mock.calls[0][0] as InstanceType<typeof FakeUtterance>).voice?.name).toBe("Meijia");

      // 模拟刷新水合：恢复用户选中的美佳并同步进引擎
      act(() => { __resetBroadcastStoreForTest(); hydrateBroadcastStore(); });
      expect(probe.latest().voiceKey).toBe("com.apple.voice.super-compact.zh-TW.Meijia");
      expect(getPreferredBroadcastVoice()).toBe("com.apple.voice.super-compact.zh-TW.Meijia");

      // 切回自动优选（空串）→ 移除 storage 键
      act(() => { setBroadcastVoice("", { preview: false }); });
      expect(probe.latest().voiceKey).toBe("");
      expect(map.has(BROADCAST_STORAGE_VOICE)).toBe(false);
    } finally {
      await probe.unmount();
    }
  });

  it("wiring & SSR locks：IntradayLiveTickerBar 渲染女声切换下拉且仅在 effect 内读 speechSynthesis", () => {
    const ticker = readFileSync(new URL("../components/intraday/IntradayLiveTickerBar.tsx", import.meta.url), "utf8");
    const store = readFileSync(new URL("../lib/broadcastStore.ts", import.meta.url), "utf8");
    expect(ticker).toContain('aria-label="切换播报女声"');
    expect(ticker).toContain("listZhFemaleVoices");
    expect(ticker).toContain("voiceschanged");
    expect(ticker).toContain("setBroadcastVoice(e.target.value)");
    // SSR 安全：useState 初始空数组，speechSynthesis 仅出现在 useEffect 之后
    expect(ticker).toContain("useState<ZhVoiceOption[]>([])");
    expect(ticker.indexOf("useEffect(() => {")).toBeLessThan(ticker.indexOf("window.speechSynthesis"));
    expect(store).toContain("BROADCAST_STORAGE_VOICE");
    expect(store.match(/window\.localStorage/g)?.length).toBe(store.match(/localStorage/g)?.length);
  });
});
