import type { WatchRuleFiredEvent, WatchRow, WatchSignal, WatchVerdictKind } from "@/types";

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

const ATTACK_ALERT_KEYS = new Set(["seal_up", "surge"]);
const DEFENSE_ALERT_KEYS = new Set([
  "dive", "zha_ban", "seal_down", "seal_decay", "verdict:trap", "verdict:dump",
  "holding:clear", "holding:reduce",   // 2026-11-11 P3：持仓结论转减/清
]);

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

/** 展示层派生 rule chip；不修改 snapshot.stocks，避免破坏后端 T9 零回归契约。 */
export function attachRuleSignals(
  rows: WatchRow[],
  events: WatchRuleFiredEvent[],
): WatchRow[] {
  if (events.length === 0) return rows;
  const signalsByCode = new Map<string, WatchSignal[]>();
  for (const event of events) {
    const signals = signalsByCode.get(event.code) ?? [];
    signals.push(ruleSignalOf(event));
    signalsByCode.set(event.code, signals);
  }
  return rows.map((row) => {
    const signals = signalsByCode.get(row.code);
    return signals ? { ...row, signals: [...row.signals, ...signals] } : row;
  });
}
