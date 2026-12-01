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
});
