import type {
  WatchMarketBreadth,
  WatchRuleFiredEvent,
  WatchRow,
  WatchSignal,
  WatchVerdictKind,
} from "@/types";

/** 灯灭后多久内重新亮起不算新信号（2026-11-08 拍板）：挡数据缺帧和阈值抖动。 */
export const SIGNAL_REARM_MS = 120_000;

type KnownVerdict = Exclude<WatchVerdictKind, "unknown" | "flat">;

export type AlertSignalRow = {
  code: string;
  signals: Array<{ key: string }>;
  verdict?: { verdict: WatchVerdictKind } | null;
};

export interface AlertTracker {
  /** 上一帧亮着的提醒键：持续亮着的信号不受时间影响，长时间断连恢复也不补响。 */
  present: Set<string>;
  lastSeen: Map<string, number>;
  /** 最后已知判词：判不了、未拉升和午休时继续占住提醒键，不产生假翻转。 */
  verdict: KnownVerdict | null;
}

export function emptyAlertTracker(): AlertTracker {
  return { present: new Set(), lastSeen: new Map(), verdict: null };
}

function knownVerdictOf(row: Pick<AlertSignalRow, "verdict">): KnownVerdict | null {
  const kind = row.verdict?.verdict;
  return kind && kind !== "unknown" && kind !== "flat" ? kind : null;
}

/** 单个 chip 的提醒键：判词 chip 的 key 恒为 verdict，提醒要区分具体判词。 */
export function alertKeyOf(
  signal: { key: string },
  row: Pick<AlertSignalRow, "verdict">,
): string {
  if (signal.key !== "verdict") return signal.key;
  const verdict = knownVerdictOf(row);
  return verdict ? `verdict:${verdict}` : signal.key;
}

/** 推进一帧，返回新状态和本帧新增的提醒键（声音与行脉冲共用）。 */
export function advanceAlertTracker(
  tracker: AlertTracker,
  row: AlertSignalRow,
  nowMs: number,
): { tracker: AlertTracker; fresh: string[] } {
  const verdict = knownVerdictOf(row) ?? tracker.verdict;
  const keys = new Set(row.signals.map((signal) => signal.key).filter((key) => key !== "verdict"));
  if (verdict) keys.add(`verdict:${verdict}`);

  const fresh = [...keys].filter((key) => {
    if (tracker.present.has(key)) return false;
    const seenAt = tracker.lastSeen.get(key);
    return seenAt == null || nowMs - seenAt >= SIGNAL_REARM_MS;
  });
  const lastSeen = new Map(tracker.lastSeen);
  for (const key of keys) lastSeen.set(key, nowMs);
  return { tracker: { present: keys, lastSeen, verdict }, fresh };
}

export function alertSignalsOf(
  rows: AlertSignalRow[],
  nowMs: number = Date.now(),
): Map<string, AlertTracker> {
  return new Map(
    rows.map((row) => [row.code, advanceAlertTracker(emptyAlertTracker(), row, nowMs).tracker]),
  );
}

const ATTACK_ALERT_KEYS = new Set(["seal_up", "surge", "t0_cover", "t0_deep_cover"]);
const DEFENSE_ALERT_KEYS = new Set([
  "dive", "zha_ban", "seal_down", "seal_decay", "verdict:trap", "verdict:dump",
  "holding:clear", "holding:reduce",   // 2026-11-11 P3：持仓结论转减/清
  "t0_sell",                            // 2026-12-09 分时T0 v3.1：高抛=防守音
  // 2026-12-10 全天按分类止盈播报（纯观察提醒）
  "tp_zha_ban", "tp_verdict_risk", "tp_spike_diverge", "tp_flow_giveback",
  "tp_defense_pulse", "tp_lag_sector",
]);

/** 逼空护筹闸阈值（与 backend/t0_v31_engine._squeeze_blocked 同口径，改值必须同步改边界测试）：
 *  红盘占比 >62% 或 涨幅中位数 >0.5% → 逼空日免早卖。 */
export const SQUEEZE_UP_RATIO_PCT = 62;
export const SQUEEZE_MEDIAN_PCT_CHG = 0.5;

/** 状态条「逼空护筹」徽标与 T0 引擎同源判定；广度缺档（null/缺省）不亮。 */
export function isSqueezeBlocked(
  breadth: Pick<WatchMarketBreadth, "up_ratio_pct" | "median_pct_chg"> | null | undefined,
): boolean {
  if (!breadth) return false;
  const upRatio = breadth.up_ratio_pct;
  const median = breadth.median_pct_chg;
  return (upRatio != null && upRatio > SQUEEZE_UP_RATIO_PCT)
    || (median != null && median > SQUEEZE_MEDIAN_PCT_CHG);
}

export function signalAlertSound(fresh: string[]): RuleAlertSound | null {
  if (fresh.some((key) => ATTACK_ALERT_KEYS.has(key))) return "attack";
  if (fresh.some((key) => DEFENSE_ALERT_KEYS.has(key))) return "defense";
  return fresh.includes("verdict:real") ? "light" : null;
}

/** 规则事件的声音档：info 只进 feed，不出声（宁缺勿滥）。 */
export type RuleAlertSound = "attack" | "defense" | "light";

export function ruleSeveritySound(
  events: WatchRuleFiredEvent[],
): RuleAlertSound | null {
  const audible = events.filter((event) => event.severity !== "info");
  if (audible.length === 0) return null;

  const urgent = audible.filter((event) => event.severity === "urgent");
  if (urgent.length > 0) {
    return urgent.some((event) => event.direction === "up") ? "attack" : "defense";
  }
  return "light";
}

export function newFiredRuleEvents(
  lastMaxId: number | null,
  events: WatchRuleFiredEvent[],
): WatchRuleFiredEvent[] {
  if (lastMaxId == null) return [];
  return events.filter((event) => event.id > lastMaxId);
}

export type RuleFeedItem =
  | { kind: "single"; event: WatchRuleFiredEvent }
  | {
      kind: "group";
      rule_id: string;
      rule_name: string;
      severity: WatchRuleFiredEvent["severity"];
      count: number;
      codes: string[];
    };

export function aggregateRuleEvents(events: WatchRuleFiredEvent[]): RuleFeedItem[] {
  const byRule = new Map<string, WatchRuleFiredEvent[]>();
  for (const event of events) {
    const list = byRule.get(event.rule_id) ?? [];
    list.push(event);
    byRule.set(event.rule_id, list);
  }

  const groupedRuleIds = new Set(
    [...byRule.entries()]
      .filter(([, list]) => new Set(list.map((event) => event.code)).size >= 3)
      .map(([ruleId]) => ruleId),
  );
  const groups = new Map<string, RuleFeedItem>();

  const items: RuleFeedItem[] = [];
  for (const event of events) {
    if (!groupedRuleIds.has(event.rule_id)) {
      items.push({ kind: "single", event });
      continue;
    }
    if (groups.has(event.rule_id)) continue;
    const list = byRule.get(event.rule_id) ?? [];
    const group: RuleFeedItem = {
      kind: "group",
      rule_id: event.rule_id,
      rule_name: event.rule_name,
      severity: event.severity,
      count: new Set(list.map((item) => item.code)).size,
      codes: [...new Set(list.map((item) => item.code))],
    };
    groups.set(event.rule_id, group);
    items.push(group);
  }
  return items;
}

const firedKindLabel: Record<WatchRuleFiredEvent["fired_kind"], string> = {
  first: "首次",
  rearm: "再臂",
  repeat: "重复",
};

export function ruleSignalOf(event: WatchRuleFiredEvent): WatchSignal {
  return {
    key: `rule:${event.rule_id}:${event.id}`,
    label: event.rule_name,
    level: event.direction,
    detail: `${firedKindLabel[event.fired_kind]}${event.detail ? ` · ${event.detail}` : ""}`,
    source: "rule",
    severity: event.severity,
    firedKind: event.fired_kind,
  };
}

/** 资金流断供提醒（auto:outflow:gap:*）：数据源状态通知不是交易信号，
 *  2026-12-09 拍板绝不挂行、绝不语音（规则已从库里清理，当日历史事件仍在 feed）。 */
const OUTFLOW_GAP_PREFIX = "auto:outflow:gap:";
/** 分钟流出灯（auto:outflow:10m: / 5m:）行内只亮 15 分钟：它描述的是「刚发生的
 *  一段流出」，挂一整天就成了常亮噪音；止损/触发/手工规则保留全日展示。 */
const OUTFLOW_WINDOW_PREFIXES = ["auto:outflow:10m:", "auto:outflow:5m:"];
export const OUTFLOW_RULE_CHIP_TTL_MS = 15 * 60_000;

function isOutflowWindowRule(ruleId: string): boolean {
  return OUTFLOW_WINDOW_PREFIXES.some((prefix) => ruleId.startsWith(prefix));
}

/** 分钟流出灯是否已过期。ts 解析不了不丢灯（宁多显示不误灭）；nowMs 非法按未提供处理。 */
function isStaleOutflowRule(event: WatchRuleFiredEvent, nowMs: number): boolean {
  if (!isOutflowWindowRule(event.rule_id)) return false;
  const tsMs = Date.parse(event.ts);
  if (!Number.isFinite(tsMs)) return false;
  return nowMs - tsMs > OUTFLOW_RULE_CHIP_TTL_MS;
}

/** 展示层派生 rule chip；不修改 snapshot.stocks，避免破坏后端 T9 零回归契约。
 *  nowMs 由调用方传快照 generated_at（渲染期不读钟，静态预渲染三禁）；缺省才落到 Date.now()。 */
export function attachRuleSignals(
  rows: WatchRow[],
  events: WatchRuleFiredEvent[],
  nowMs?: number,
): WatchRow[] {
  if (events.length === 0) return rows;
  const referenceMs = nowMs != null && Number.isFinite(nowMs) ? nowMs : Date.now();
  const signalsByCode = new Map<string, WatchSignal[]>();
  for (const event of events) {
    if (event.rule_id.startsWith(OUTFLOW_GAP_PREFIX)) continue;
    if (isStaleOutflowRule(event, referenceMs)) continue;
    const signals = signalsByCode.get(event.code) ?? [];
    signals.push(ruleSignalOf(event));
    signalsByCode.set(event.code, signals);
  }
  return rows.map((row) => {
    const signals = signalsByCode.get(row.code);
    return signals ? { ...row, signals: [...row.signals, ...signals] } : row;
  });
}
