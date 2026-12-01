import { describe, expect, it } from "vitest";
import { buildDirectionColumns, familySide, flowRate5d, flowToday, hasDirectionEvidence, leaderRow } from "@/lib/flowDirection";
import type { DecisionWorkbenchItem } from "@/types";

/** 构造最小可用的判词项（其余字段由类型默认/断言不触及） */
function item(overrides: Partial<DecisionWorkbenchItem> & { sector: string }): DecisionWorkbenchItem {
  return {
    family: overrides.sector,
    family_state: null,
    decision_state: "watch",
    large_order_net_yi: null,
    direct_today_net_yi: null,
    direct_five_day_net_yi: null,
    amount_yi: null,
    relative_strength_5d: null,
    family_member_count: 1,
    ...overrides,
  } as DecisionWorkbenchItem;
}

describe("flowToday / flowRate5d", () => {
  it("大单口径优先，缺失兜底直接口径", () => {
    expect(flowToday(item({ sector: "A", large_order_net_yi: 5, direct_today_net_yi: 9 }))).toBe(5);
    expect(flowToday(item({ sector: "A", direct_today_net_yi: 9 }))).toBe(9);
    expect(flowToday(item({ sector: "A" }))).toBeNull();
  });

  it("净额率以后端预计算为单一事实源，旧缓存回退本地计算", () => {
    expect(flowRate5d(item({ sector: "A", flow_rate_5d_pct: 5.6, direct_five_day_net_yi: 99, amount_yi: 100 }))).toBe(5.6);
    expect(flowRate5d(item({ sector: "A", direct_five_day_net_yi: -20, amount_yi: 400 }))).toBe(-5);
    expect(flowRate5d(item({ sector: "A", direct_five_day_net_yi: -20 }))).toBeNull();
  });
});

describe("familySide 家族口径分向", () => {
  it("主线家族的撤退成员板不占防御席位（AI应用案例）", () => {
    expect(familySide(item({ sector: "AI应用", family_state: "mainline", decision_state: "retreat" }))).toBe("offense");
  });

  it("家族无账回退单板判词", () => {
    expect(familySide(item({ sector: "X", decision_state: "retreat" }))).toBe("defense");
    expect(familySide(item({ sector: "X", decision_state: "mainline" }))).toBe("offense");
  });
});

describe("buildDirectionColumns", () => {
  it("无证据板块被踢出并计数（不再霸榜防御首位）", () => {
    const columns = buildDirectionColumns([
      item({ sector: "无数据板", decision_state: "distribution" }),
      item({ sector: "真出血", decision_state: "retreat", direct_five_day_net_yi: -20, amount_yi: 100 }),
    ]);
    expect(columns.defense.map((i) => i.sector)).toEqual(["真出血"]);
    expect(columns.excludedCount).toBe(1);
  });

  it("同族跨列不共存：家族主线时全体进进攻侧", () => {
    const columns = buildDirectionColumns([
      item({ sector: "通信", family: "通信算力", family_state: "mainline", decision_state: "mainline", large_order_net_yi: 129 }),
      item({ sector: "AI应用", family: "通信算力", family_state: "mainline", decision_state: "retreat", direct_five_day_net_yi: -141, amount_yi: 1212 }),
    ]);
    expect(columns.offense.map((i) => i.sector)).toEqual(["通信"]);
    expect(columns.defense).toEqual([]);
  });

  it("判词强度定梯队：共振确认排在被动承接前（石油案例）", () => {
    const columns = buildDirectionColumns([
      item({ sector: "石油", family: "资源", family_state: "mainline", decision_state: "absorption", flow_rate_5d_pct: 22.9, direct_today_net_yi: 3 }),
      item({ sector: "石墨烯", family: "资源2", family_state: "mainline", decision_state: "mainline", flow_rate_5d_pct: 5, direct_today_net_yi: 6 }),
    ]);
    expect(columns.offense.map((i) => i.sector)).toEqual(["石墨烯", "石油"]);
  });

  it("防御按净额率升序：无量纲排序不靠绝对额霸榜", () => {
    const columns = buildDirectionColumns([
      item({ sector: "央企改革", decision_state: "retreat", direct_five_day_net_yi: -497, amount_yi: 5344 }),
      item({ sector: "保险", decision_state: "retreat", direct_five_day_net_yi: -20, amount_yi: 66 }),
    ]);
    expect(columns.defense.map((i) => i.sector)).toEqual(["保险", "央企改革"]);
  });

  it("hasDirectionEvidence 全空才算无证据", () => {
    expect(hasDirectionEvidence(item({ sector: "A" }))).toBe(false);
    expect(hasDirectionEvidence(item({ sector: "A", relative_strength_5d: 1 }))).toBe(true);
    expect(hasDirectionEvidence(item({ sector: "A", direct_today_net_yi: 1 }))).toBe(true);
  });
});

describe("leaderRow 板块成分核验（用户拍板：家族池彻底不进板块行）", () => {
  const pool = [
    { ts_code: "000831.SH", symbol: "000831", name: "中国稀土", streak: 1, pct_chg: 10 },
    { ts_code: "002628.SZ", symbol: "002628", name: "成都路桥", streak: 1, pct_chg: 10 },
  ];
  const inBoard = [
    { ts_code: "601088.SH", symbol: "601088", name: "中国神华", streak: 1, pct_chg: 2 },
  ];

  it("成分内核验过的龙头是唯一展示口径", () => {
    const row = leaderRow(pool, inBoard);
    expect(row.list).toBe(inBoard);
    expect(row.mode).toBe("board");
  });

  it("核验后本板无成分涨停 → 不显示家族池（煤炭案例）", () => {
    const row = leaderRow(pool, []);
    expect(row.list).toEqual([]);
    expect(row.mode).toBe("verified-empty");
  });

  it("核验不可用（接口失败）→ 也不显示家族池，宁缺毋滥", () => {
    const row = leaderRow(pool, undefined);
    expect(row.list).toEqual([]);
    expect(row.mode).toBe("unverified");
  });
});
