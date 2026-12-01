/**
 * 每日决策简报四处手术（pi-advisor 与 claude-partner 联审 2026-10）：
 * 1) 盘前心态自检按交易日持久化（localStorage mindset-checks-${date}，SSR 安全）
 * 2) 简报内嵌候选池收窄成导航条（拆元数据列，保留名称+行动色块+点击直达）
 * 3) 明日开盘应对卡 StockLevels 去重（高开/低开两场景合一，闸门下共用一行）
 * 4) 卡头标题行与「昨日操作对账」整节退场（用户裁决：长期空内容删除）
 */
import React from "react";
import { readFileSync } from "node:fs";
import { act, create, type ReactTestInstance, type ReactTestRenderer } from "react-test-renderer";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import DailyDecisionBriefing, {
  MINDSET_CHECKS_STORAGE_PREFIX,
  mindsetChecksStorageKey,
  parseStoredMindsetChecks,
} from "@/components/DailyDecisionBriefing";
import type { ReviewPoolItem } from "@/types";

vi.mock("@/lib/api", () => ({
  getDecisionWorkbench: vi.fn().mockResolvedValue({ items: [] }),
}));

let renderer: ReactTestRenderer | null = null;
let storage: Map<string, string>;

function poolItem(overrides: Record<string, unknown>): ReviewPoolItem {
  return {
    id: 1,
    review_date: "2026-10-12",
    symbol: "600519",
    name: "贵州茅台",
    priority: "normal",
    status: "pending",
    sort_order: 1,
    risk_score: 10,
    logic_status: "",
    latest_position_status: "",
    active_stop_price: 0,
    stop_order_confirmed: false,
    suggested_action: "observe",
    suggested_action_label: "观察",
    suggested_action_reason: "",
    auto_review_status: "",
    auto_data_date: "2026-10-12",
    auto_asset_type: "stock",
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
    auto_sector_group: "",
    auto_sector_label: "",
    auto_market_permission: "",
    auto_market_label: "",
    auto_trigger_condition: "",
    auto_execution_plan: "",
    ...overrides,
  } as ReviewPoolItem;
}

async function mountBriefing(props?: {
  date?: string;
  pool?: ReviewPoolItem[];
  onPickPool?: (item: ReviewPoolItem) => void;
}) {
  const onPickPool = props?.onPickPool ?? vi.fn();
  await act(async () => {
    renderer = create(React.createElement(DailyDecisionBriefing, {
      market: null,
      pool: props?.pool ?? [],
      date: props?.date ?? "2026-10-12",
      onPickPool,
    }));
  });
  return onPickPool;
}

function screenText(): string {
  function text(node: ReactTestInstance | string | number): string {
    if (typeof node === "string" || typeof node === "number") return String(node);
    if (Array.isArray(node)) return node.map(text).join("");
    if (node && typeof node === "object" && "children" in node) {
      return text((node as { children?: unknown }).children as ReactTestInstance | string | number);
    }
    return "";
  }
  return text(renderer!.root);
}

function checkboxes(): ReactTestInstance[] {
  return renderer!.root.findAll((node) =>
    node.type === "input" && node.props.type === "checkbox");
}

function checkedStates(): boolean[] {
  return checkboxes().map((box) => Boolean(box.props.checked));
}

beforeEach(() => {
  // node 环境无 window/localStorage：stub 进 globalThis（组件只在 effect/handler 内访问）
  storage = new Map();
  (globalThis as Record<string, unknown>).window = {
    localStorage: {
      getItem: (key: string) => storage.get(key) ?? null,
      setItem: (key: string, value: string) => void storage.set(key, value),
      removeItem: (key: string) => void storage.delete(key),
    },
  };
});

afterEach(async () => {
  if (renderer) await act(async () => renderer!.unmount());
  renderer = null;
  delete (globalThis as Record<string, unknown>).window;
});

/* ---------------- ① 心态自检按日持久化 ---------------- */

describe("盘前心态自检：按交易日持久化", () => {
  const FRESH = new Array(10).fill(false);

  it("storage key 按交易日拼接", () => {
    expect(MINDSET_CHECKS_STORAGE_PREFIX).toBe("mindset-checks-");
    expect(mindsetChecksStorageKey("2026-10-12")).toBe("mindset-checks-2026-10-12");
    expect(mindsetChecksStorageKey("2026-10-13")).toBe("mindset-checks-2026-10-13");
  });

  it("parseStoredMindsetChecks：合法数组原样恢复；空值/长度不符/类型不对/坏 JSON 一律回全 false", () => {
    expect(parseStoredMindsetChecks(null)).toEqual(FRESH);
    expect(parseStoredMindsetChecks(JSON.stringify([true, ...FRESH.slice(1)])))
      .toEqual([true, ...FRESH.slice(1)]);
    expect(parseStoredMindsetChecks(JSON.stringify(new Array(10).fill(1)))).toEqual(FRESH);
    expect(parseStoredMindsetChecks(JSON.stringify([true, false]))).toEqual(FRESH);
    expect(parseStoredMindsetChecks("[true,true")).toEqual(FRESH);
  });

  it("初值全 false，挂载后按当日 key 恢复勾选", async () => {
    storage.set("mindset-checks-2026-10-12", JSON.stringify([true, true, ...FRESH.slice(2)]));
    await mountBriefing({ date: "2026-10-12" });
    expect(checkedStates()).toEqual([true, true, ...FRESH.slice(2)]);
  });

  it("勾选即写回当日 key：state 更新与持久化一致", async () => {
    await mountBriefing({ date: "2026-10-12" });
    expect(checkedStates().every(Boolean)).toBe(false);

    await act(async () => { checkboxes()[0].props.onChange({ target: { checked: true } }); });
    expect(checkedStates()[0]).toBe(true);
    expect(storage.get("mindset-checks-2026-10-12"))
      .toBe(JSON.stringify([true, ...FRESH.slice(1)]));

    await act(async () => { checkboxes()[1].props.onChange({ target: { checked: true } }); });
    expect(storage.get("mindset-checks-2026-10-12"))
      .toBe(JSON.stringify([true, true, ...FRESH.slice(2)]));
  });

  it("同日重挂载恢复；切换日期重置（无记录=重新过一遍），切回原日期仍可恢复", async () => {
    storage.set("mindset-checks-2026-10-12", JSON.stringify([true, true, ...FRESH.slice(2)]));
    await mountBriefing({ date: "2026-10-12" });
    expect(checkedStates()[0]).toBe(true);

    // 同日刷新（卸载重挂）恢复
    await act(async () => renderer!.unmount());
    await mountBriefing({ date: "2026-10-12" });
    expect(checkedStates()).toEqual([true, true, ...FRESH.slice(2)]);

    // 切到新交易日：无记录 → 全 false
    await act(async () => {
      renderer!.update(React.createElement(DailyDecisionBriefing, {
        market: null, pool: [], date: "2026-10-13", onPickPool: vi.fn(),
      }));
    });
    expect(checkedStates()).toEqual(FRESH);

    // 切回原日期：当日记录仍在
    await act(async () => {
      renderer!.update(React.createElement(DailyDecisionBriefing, {
        market: null, pool: [], date: "2026-10-12", onPickPool: vi.fn(),
      }));
    });
    expect(checkedStates()).toEqual([true, true, ...FRESH.slice(2)]);
  });
});

/* ---------------- ② 候选池导航条瘦身 ---------------- */

describe("简报内嵌候选池：导航条瘦身", () => {
  const candidates = [
    poolItem({
      id: 11, symbol: "600519", name: "贵州茅台", latest_position_status: "watch",
      auto_stop_price: 12.5, auto_target_1r: 15.2, auto_max_shares: 200, auto_sector: "白酒",
    }),
    poolItem({
      id: 12, symbol: "300750", name: "宁德时代", latest_position_status: "watch",
      suggested_action: "buy", suggested_action_label: "买入",
      auto_stop_price: 188, auto_target_1r: 210, auto_max_shares: 300,
    }),
  ];

  it("保留名称+行动色块：点击行触发 onPickPool 直达复盘池", async () => {
    const onPickPool = await mountBriefing({ pool: candidates, onPickPool: vi.fn() });
    const navItems = renderer!.root.findAll((node) =>
      typeof node.props.className === "string" && node.props.className.includes("briefing-pool-nav-item"));
    expect(navItems).toHaveLength(2);

    await act(async () => { navItems[1].props.onClick(); });
    expect(onPickPool).toHaveBeenCalledWith(candidates[1]);

    const text = screenText();
    expect(text).toContain("贵州茅台");
    expect(text).toContain("600519");
    expect(text).toContain("买入");
  });

  it("防守/1R/上限元数据列已拆（与 ReviewPool 重复），导航条不再双显", async () => {
    await mountBriefing({ pool: candidates });
    const text = screenText();
    expect(text).not.toContain("1R");
    expect(text).not.toContain("上限");
    // 旧元数据列格式为「防守 12.5」（带空格）；候选池段不再出现
    expect(text).not.toContain("防守 ");
  });
});

/* ---------------- ③ 应对卡 StockLevels 去重 ---------------- */

describe("明日开盘应对卡：持仓防守价去重", () => {
  const holdings = [
    poolItem({
      id: 21, symbol: "601318", name: "中国平安", latest_position_status: "holding",
      active_stop_price: 52.8, stop_order_confirmed: true,
    }),
    poolItem({
      id: 22, symbol: "000858", name: "五粮液", latest_position_status: "holding",
      active_stop_price: 128.4, stop_order_confirmed: true,
    }),
  ];

  it("防守价只渲染一次（闸门下共用一行），不再高开/低开各来一份", async () => {
    await mountBriefing({ pool: holdings });
    const text = screenText();
    expect(text.match(/防守52\.8/g)).toHaveLength(1);
    expect(text.match(/防守128\.4/g)).toHaveLength(1);
    expect(text).toContain("持仓防守价");
  });

  it("高开/低开/盘中/铁律静态话术保留不动（行为锚点不压缩）", async () => {
    await mountBriefing({ pool: holdings });
    const text = screenText();
    expect(text).toContain("高开看承接：高开高走拿着，高开不冲就走");
    expect(text).toContain("卖飞永赚，格局是亏损之源");
    expect(text).toContain("低开看修复：快速补缺口可留，不补就走");
    expect(text).toContain("破防守价无条件离场");
    expect(text).toContain("双峰破位卖：分时双顶不过前高 → 卖，破早盘低点 → 卖");
    expect(text).toContain("所有价位昨晚写死，盘中只比对不判断");
    expect(text).toContain("当日亏损 -1.5% 停手（优先级最高）");
  });
});

/* ---------------- 形态与接线锁（文件锁） ---------------- */

describe("简报三处手术：源码形态锁", () => {
  const source = readFileSync(new URL("../components/DailyDecisionBriefing.tsx", import.meta.url), "utf8");
  const css = readFileSync(new URL("../app/globals.css", import.meta.url), "utf8");

  it("① 持久化：初值全 false（SSR 安全），effect 内按 date 恢复，勾选写回当日 key", () => {
    expect(source).toContain("useState<boolean[]>(ALL_CHECK_ITEMS.map(() => false))");
    expect(source).toContain("window.localStorage.getItem(mindsetChecksStorageKey(date))");
    expect(source).toContain("window.localStorage.setItem(mindsetChecksStorageKey(date)");
    // window 访问全部带 window. 前缀（SSR/测试 stub 均只走这条路）
    expect(source).not.toMatch(/[^.\w]localStorage\./);
  });

  it("② 候选池：元数据列类名退场，导航条类名接上；段头候选计数与前5截断保留", () => {
    expect(source).not.toContain("briefing-action-meta");
    expect(source).not.toContain("briefing-action-list");
    expect(source).toContain('className="briefing-pool-nav-item"');
    expect(source).toContain('nav className="briefing-pool-nav"');
    expect(source).toContain("{candidateTotal}{candidateTotal > 5 ?");
    expect(source).toContain(".slice(0, 5);");
    expect(css).toContain(".briefing-pool-nav{");
    expect(css).not.toContain(".briefing-action-meta");
  });

  it("③ StockLevels 全文件仅闸门下一处调用，位于 ScenarioGate 之后；共用行样式在场", () => {
    expect((source.match(/<StockLevels /g) || []).length).toBe(1);
    const gateAt = source.indexOf("<ScenarioGate");
    const sharedAt = source.indexOf('<StockLevels items={holdings} mode="stop" shared />');
    expect(gateAt).toBeGreaterThan(-1);
    expect(sharedAt).toBeGreaterThan(gateAt);
    expect(css).toContain(".briefing-scenario-levels-shared");
  });
});

/* ---------------- ④ 卡头与昨日操作对账退场（2026-10 用户裁决：两空块删除） ---------------- */

describe("简报瘦身：卡头标题行与昨日操作对账整节退场", () => {
  const source = readFileSync(new URL("../components/DailyDecisionBriefing.tsx", import.meta.url), "utf8");
  const css = readFileSync(new URL("../app/globals.css", import.meta.url), "utf8");
  const api = readFileSync(new URL("../lib/api.ts", import.meta.url), "utf8");

  it("标题行/对账节/拉取链/CSS 源码退场，杜绝残页回潮", () => {
    expect(source).not.toContain("每日决策简报");
    expect(source).not.toContain("昨日操作对账");
    expect(source).not.toContain("getPoolVerdictAudit");
    expect(source).not.toContain("pool-verdict");
    expect(api).not.toContain("getPoolVerdictAudit");
    expect(css).not.toContain(".pool-verdict-");
  });
});
