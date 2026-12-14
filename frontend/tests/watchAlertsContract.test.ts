/** 自选盯单规则化契约（2026-10-02 中改 v1 · TDD 红阶段）。
 *
 * 后端 watch_rules.py 随快照出 rule_events（session / rule_events / rules_status 三键），
 * 本文件锁前端三份契约：
 * - components/watch/watchAlerts.ts 三纯函数：分级声音（一轮一声、info 不出声）、
 *   新事件边沿（首帧建基线不补响）、feed 聚合（同规则 ≥3 票归并）；
 * - types/index.ts 的 WatchRuleFiredEvent 与 snapshot 新键；
 * - WatchlistMonitorPage.tsx 接线守卫（空事件走现状路径=零回归锚点）。
 *
 * 模块未实现前整文件红——绿阶段红转绿，不改测试迁就实现。 */
import { readFileSync } from "node:fs";
import { beforeAll, describe, expect, it } from "vitest";

type FiredEvent = {
  id: number;
  ts: string;
  code: string;
  name: string;
  rule_id: string;
  rule_name: string;
  severity: "info" | "important" | "urgent";
  direction: "up" | "down" | "warn";
  fired_kind: "first" | "rearm" | "repeat";
  detail: string;
};

type AlertsModule = typeof import("../components/watch/watchAlerts");

let alerts: AlertsModule | null = null;
beforeAll(async () => {
  try {
    alerts = await import("../components/watch/watchAlerts");
  } catch {
    alerts = null;
  }
});

function mod(): AlertsModule {
  expect(alerts, "frontend/components/watch/watchAlerts.ts 未实现（契约红阶段预期）").toBeTruthy();
  return alerts!;
}

function ev(id: number, over: Partial<FiredEvent> = {}): FiredEvent {
  return {
    id,
    ts: `2026-10-02T10:${String(id).padStart(2, "0")}:00+08:00`,
    code: `6000${String(id).padStart(3, "0")}`,
    name: `票${id}`,
    rule_id: "auto:stop:600001",
    rule_name: "破止损",
    severity: "urgent",
    direction: "down",
    fired_kind: "first",
    detail: "",
    ...over,
  };
}

describe("盯单规则 · 分级声音（一轮一声）", () => {
  it("urgent+down 多事件一轮只一声 defense", () => {
    const sound = mod().ruleSeveritySound([ev(1), ev(2, { severity: "important" })]);
    expect(sound).toBe("defense");
  });

  it("urgent+up → attack", () => {
    expect(mod().ruleSeveritySound([ev(1, { direction: "up" })])).toBe("attack");
  });

  it("仅 important → light", () => {
    expect(mod().ruleSeveritySound([ev(1, { severity: "important" })])).toBe("light");
  });

  it("info 级不出声（feed 级提醒，声音档位宁缺勿滥）", () => {
    expect(mod().ruleSeveritySound([ev(1, { severity: "info" })])).toBeNull();
  });

  it("空事件不出声", () => {
    expect(mod().ruleSeveritySound([])).toBeNull();
  });
});

describe("盯单规则 · 新事件边沿（声音触发）", () => {
  it("只取 id 大于已见最大值的事件（增量=新触发）", () => {
    const fresh = mod().newFiredRuleEvents(5, [ev(3), ev(7), ev(9)]);
    expect(fresh.map((e) => e.id)).toEqual([7, 9]);
  });

  it("lastMaxId=null 首帧建基线：不把存量当新增补响（对齐现基线语义）", () => {
    expect(mod().newFiredRuleEvents(null, [ev(3), ev(7)])).toEqual([]);
  });

  it("无新事件返回空", () => {
    expect(mod().newFiredRuleEvents(9, [ev(3), ev(9)])).toEqual([]);
  });
});

describe("盯单规则 · feed 聚合", () => {
  it("同规则 ≥3 票归并一条（「破止损 ×3」）", () => {
    const grouped = mod().aggregateRuleEvents([
      ev(1), ev(2), ev(3),
    ]);
    expect(grouped).toHaveLength(1);
    expect(grouped[0].kind).toBe("group");
    if (grouped[0].kind === "group") {
      expect(grouped[0].count).toBe(3);
      expect(grouped[0].rule_name).toBe("破止损");
      expect(grouped[0].codes).toHaveLength(3);
    }
  });

  it("不足 3 票逐条展示", () => {
    const items = mod().aggregateRuleEvents([
      ev(1), ev(2), ev(3, { rule_id: "r-flow", rule_name: "放量" }),
    ]);
    expect(items).toHaveLength(3);
    expect(items.every((item) => item.kind === "single")).toBe(true);
  });

  it("空事件空数组", () => {
    expect(mod().aggregateRuleEvents([])).toEqual([]);
  });
});

describe("盯单规则 · 行内 chip 挂载过滤（2026-12-09：断供提醒不挂行 / 分钟流出灯 15 分钟过期）", () => {
  const rows = [
    { code: "600001", name: "票1", suspended: false, signals: [] },
    { code: "600002", name: "票2", suspended: false, signals: [] },
  ];
  const NOW = Date.parse("2026-12-09T10:30:00+08:00");
  const at = (hhmm: string) => `2026-12-09T${hhmm}:00+08:00`;
  // ev() 默认 code 是 7 位 `6000xxx`，这里显式对齐 rows 的 6 位码
  const flowEv = (id: number, code: string, rule_id: string, ts: string) =>
    ev(id, { code, rule_id, rule_name: rule_id.includes("10m") ? "10分钟流出" : "5分钟流出", severity: "important", direction: "down", ts });

  it("auto:outflow:gap:*（资金流断供提醒）一律不挂行，同批其他规则不受影响", () => {
    const out = mod().attachRuleSignals(rows, [
      ev(1, { code: "600001", rule_id: "auto:outflow:gap:600001", rule_name: "分钟资金流断供", severity: "info", direction: "warn", ts: at("10:29") }),
      ev(2, { code: "600002", rule_id: "auto:stop:600002", rule_name: "破止损", ts: at("10:29") }),
    ], NOW);
    expect(out[0].signals).toHaveLength(0);
    expect(out[1].signals.map((s) => s.label)).toEqual(["破止损"]);
  });

  it("auto:outflow:10m/5m：15 分钟内（含边界）保留，超 15 分钟的过期灯不挂行", () => {
    const out = mod().attachRuleSignals(rows, [
      flowEv(1, "600001", "auto:outflow:10m:600001", at("10:20")), // 10 分钟 → 保留
      flowEv(2, "600001", "auto:outflow:5m:600001", at("10:14")),  // 16 分钟 → 过期
      flowEv(3, "600002", "auto:outflow:10m:600002", at("10:15")), // 恰 15 分钟 → 保留
    ], NOW);
    expect(out[0].signals.map((s) => s.label)).toEqual(["10分钟流出"]);
    expect(out[1].signals.map((s) => s.label)).toEqual(["10分钟流出"]);
  });

  it("止损/触发/手工规则保留全日展示，不受 15 分钟 TTL 影响", () => {
    const out = mod().attachRuleSignals(rows, [
      ev(1, { code: "600001", rule_id: "auto:stop:600001", rule_name: "破止损", ts: at("09:31") }),
      ev(2, { code: "600002", rule_id: "manual:7", rule_name: "放量上穿", severity: "important", direction: "up", ts: at("09:35") }),
    ], NOW);
    expect(out[0].signals.map((s) => s.label)).toEqual(["破止损"]);
    expect(out[1].signals.map((s) => s.label)).toEqual(["放量上穿"]);
  });

  it("ts 解析不了不丢灯；nowMs 非法按未提供处理（回落 Date.now()）", () => {
    const out = mod().attachRuleSignals(rows, [
      flowEv(1, "600001", "auto:outflow:10m:600001", "not-a-date"),
    ], NOW);
    expect(out[0].signals.map((s) => s.label)).toEqual(["10分钟流出"]);
    const realNow = Date.now();
    const out2 = mod().attachRuleSignals(rows, [
      flowEv(1, "600001", "auto:outflow:5m:600001", new Date(realNow - 60_000).toISOString()),
      flowEv(2, "600002", "auto:outflow:5m:600002", new Date(realNow - 20 * 60_000).toISOString()),
    ], Number.NaN);
    expect(out2[0].signals).toHaveLength(1);
    expect(out2[1].signals).toHaveLength(0);
  });

  it("空事件零回归：原数组原样返回", () => {
    expect(mod().attachRuleSignals(rows, [], NOW)).toBe(rows);
  });

  it("声音映射：t0_sell=防守音，t0_cover/t0_deep_cover=进攻音", () => {
    expect(mod().signalAlertSound(["t0_sell"])).toBe("defense");
    expect(mod().signalAlertSound(["t0_cover"])).toBe("attack");
    expect(mod().signalAlertSound(["t0_deep_cover"])).toBe("attack");
  });
});

describe("逼空护筹闸判定（状态条徽标与后端 T0 引擎同口径）", () => {
  it("红盘占比 >62 或 涨幅中位数 >0.5 触发；边界值（62 / 0.5）与缺档不触发", () => {
    expect(mod().isSqueezeBlocked(null)).toBe(false);
    expect(mod().isSqueezeBlocked({})).toBe(false);
    expect(mod().isSqueezeBlocked({ up_ratio_pct: null, median_pct_chg: null })).toBe(false);
    expect(mod().isSqueezeBlocked({ up_ratio_pct: 62, median_pct_chg: 0.1 })).toBe(false);
    expect(mod().isSqueezeBlocked({ up_ratio_pct: 62.01, median_pct_chg: null })).toBe(true);
    expect(mod().isSqueezeBlocked({ up_ratio_pct: null, median_pct_chg: 0.5 })).toBe(false);
    expect(mod().isSqueezeBlocked({ up_ratio_pct: 40, median_pct_chg: 0.51 })).toBe(true);
  });

  it("页面状态条按 market_breadth 点亮「逼空护筹」徽标，且徽标样式存在", () => {
    const pageSrc = readFileSync(new URL("../components/watch/WatchlistMonitorPage.tsx", import.meta.url), "utf8");
    const css = readFileSync(new URL("../app/globals.css", import.meta.url), "utf8");
    expect(pageSrc).toContain("isSqueezeBlocked(marketBreadth)");
    expect(pageSrc).toContain("watch-squeeze-badge");
    expect(pageSrc).toContain("免早卖");
    expect(css).toMatch(/\.watch-squeeze-badge\s*{/);
  });
});

describe("盯单规则 · 类型与页面接线源契约", () => {
  const typesSrc = readFileSync(
    new URL("../types/index.ts", import.meta.url),
    "utf8",
  );
  const pageSrc = readFileSync(
    new URL("../components/watch/WatchlistMonitorPage.tsx", import.meta.url),
    "utf8",
  );

  it("types 定义 WatchRuleFiredEvent（severity/direction/fired_kind 三联合）", () => {
    expect(typesSrc).toContain("WatchRuleFiredEvent");
    expect(typesSrc).toContain('"info" | "important" | "urgent"');
    expect(typesSrc).toContain('"first" | "rearm" | "repeat"');
  });

  it("WatchlistSnapshot 增量三键：session / rule_events / rules_status", () => {
    expect(typesSrc).toContain("rule_events");
    expect(typesSrc).toContain("rules_status");
    expect(typesSrc).toMatch(/session\?\s*:\s*string/);
  });

  it("页面接线存在 rule_events 守卫（空事件走现状路径）", () => {
    expect(pageSrc).toContain("rule_events");
  });

  it("T9 零回归锚点：既有基线声音逻辑保留不动", () => {
    expect(pageSrc).toContain("alertStreamPrimedRef");
    expect(pageSrc).toContain("playAlert");
  });

  it("防双响：全局播报非 off 时本页提示音静默（基线照常推进），T9 锚点仍在", () => {
    expect(pageSrc).toContain("useBroadcastStore");
    expect(pageSrc).toMatch(/if \(broadcastMode !== "off"\) return;/);
    // return 位于两枚 T9 锚点之后：基线推进/判新逻辑不受影响，只跳过 playAlert
    const guardAt = pageSrc.indexOf('if (broadcastMode !== "off") return;');
    expect(guardAt).toBeGreaterThan(pageSrc.indexOf("snapshotBaselineRef.current = nextBaseline"));
    expect(pageSrc.indexOf("playAlert(\"attack\")")).toBeGreaterThan(guardAt);
  });

  it("渲染期不读钟：行内 chip 的 nowMs 取快照 generated_at（盯单页与右栏同款）", () => {
    expect(pageSrc).toContain("Date.parse(snapshot.generated_at)");
    expect(pageSrc).toContain("attachRuleSignals(snapshot?.stocks ?? [], ruleEvents, snapshotTimeMs)");
    const railSrc = readFileSync(new URL("../components/watch/WatchRail.tsx", import.meta.url), "utf8");
    expect(railSrc).toContain("Date.parse(snapshot.generated_at)");
    expect(railSrc).toContain("attachRuleSignals(stocks, ruleEvents, snapshotTimeMs)");
  });

  it("types 定义分时T0 / 广度 / 预热三键（WatchRow.t0、flow_warming_up、snapshot.market_breadth）", () => {
    expect(typesSrc).toContain("export interface WatchT0SignalPoint");
    expect(typesSrc).toContain("export interface WatchT0State");
    expect(typesSrc).toContain("export interface WatchMarketBreadth");
    expect(typesSrc).toMatch(/t0\?:\s*WatchT0State \| null;/);
    expect(typesSrc).toMatch(/flow_warming_up\?:\s*boolean;/);
    expect(typesSrc).toMatch(/market_breadth\?:\s*WatchMarketBreadth \| null;/);
  });

  it("共享行组件：13 列结构零改动，均差列内包 watch-cell-dev 挂 T0 轨标签，主力今二行「采集中」", () => {
    const rowSrc = readFileSync(new URL("../components/watch/WatchStockRow.tsx", import.meta.url), "utf8");
    expect(rowSrc).toContain("watch-cell-dev");
    expect(rowSrc).toContain("watch-t0-tag");
    expect(rowSrc).toContain('逼空免卖');
    expect(rowSrc).toContain("采集中");
    expect(rowSrc).toContain("flow_warming_up");
    expect(rowSrc).not.toContain("gridTemplateColumns");
  });
});
