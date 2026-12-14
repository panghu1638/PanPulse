import { describe, expect, it } from "vitest";
import type { DecisionWorkbenchItem, DirectSectorFundItem, DirectSectorFundSnapshot } from "@/types";
import { anomalyReason, buildCanonicalRadarGroups, buildExclusiveRadarGroups, buildRadarHealth, isStatisticalSectorName, matchRadarBoard, pickUncoveredAnomalies, radarStructureSummary, uniqueRadarItems } from "@/components/sectorRadarModel";
import { createRequestVersionTracker } from "@/components/useRequestVersionGuard";


const item = (sector: string, boardCode: string): DirectSectorFundItem => ({
  sector,
  side: "technology",
  cluster: "测试",
  board_code: boardCode,
  board_name: sector,
  board_kind: "theme",
  today_net_yi: 10,
  five_day_net_yi: 20,
  ten_day_net_yi: 30,
  pct_chg: 2,
  amount_yi: 100,
  turnover_pct: 6,
  up: 8,
  down: 2,
  flat: 0,
  up_ratio: 80,
  state: "active_reflow",
  state_label: "主动回流",
  conclusion: "测试",
  is_dynamic: true,
  flow_rate_pct: 10,
  flow_delta_yi: 2,
  score: 80,
  lifecycle: "launch",
  lifecycle_label: "启动",
  is_new_entry: true,
});

const snapshot = (overrides: Partial<DirectSectorFundSnapshot> = {}): DirectSectorFundSnapshot => ({
  schema_version: 3,
  status: "ready",
  status_label: "板块雷达正常",
  trade_date: "2026-07-24",
  generated_at: "2026-07-24T15:00:00+08:00",
  source: "eastmoney_sector_fund_flow",
  source_label: "东方财富板块主力资金",
  method: "test",
  detail: "test",
  items: [],
  radar: {
    headline: "test",
    mainlines: [],
    new_entries: [],
    risks: [],
    clusters: [],
    fixed_count: 0,
    dynamic_count: 0,
  },
  ...overrides,
});

describe("sector radar V3 model", () => {
  it("uses the workbench verdict as the only source for spotlight lanes", () => {
    const canonicalMainline = item("统一主线", "BK1");
    const canonicalRisk = item("统一风险", "BK2");
    const waiting = item("等待板块", "BK3");
    const withoutVerdict = item("无判词板块", "BK4");
    const groups = buildCanonicalRadarGroups(snapshot({
      items: [canonicalMainline, canonicalRisk, waiting, withoutVerdict],
      radar: {
        headline: "legacy radar verdict",
        mainlines: [canonicalRisk],
        new_entries: [],
        risks: [canonicalMainline],
        clusters: [],
        fixed_count: 4,
        dynamic_count: 0,
      },
    }), {
      统一主线: { decision_state: "mainline", decision_label: "主线确认" },
      统一风险: { decision_state: "retreat", decision_label: "退潮回避" },
      等待板块: { decision_state: "watch", decision_label: "等待确认" },
    });

    expect(groups.find((group) => group.key === "mainlines")?.items.map((entry) => entry.sector)).toEqual(["统一主线"]);
    expect(groups.find((group) => group.key === "risks")?.items.map((entry) => entry.sector)).toEqual(["统一风险"]);
    expect(groups.flatMap((group) => group.items).map((entry) => entry.sector)).not.toContain("无判词板块");
    expect(groups.flatMap((group) => group.items).map((entry) => entry.sector)).not.toContain("等待板块");
  });

  it("keeps one spotlight card per theme family, strongest board first", () => {
    const computeA = { ...item("算力硬件", "BK10"), score: 83 };
    const computeB = { ...item("光通信", "BK11"), score: 81 };
    const computeC = { ...item("CPO", "BK12"), score: 79 };
    const resource = { ...item("稀土永磁", "BK20"), score: 70 };
    const groups = buildCanonicalRadarGroups(snapshot({ items: [computeB, computeC, computeA, resource] }), {
      算力硬件: { decision_state: "mainline", decision_label: "共振确认", family: "通信算力", family_member_count: 3 },
      光通信: { decision_state: "mainline", decision_label: "共振确认", family: "通信算力", family_member_count: 3 },
      CPO: { decision_state: "mainline", decision_label: "共振确认", family: "通信算力", family_member_count: 3 },
      稀土永磁: { decision_state: "mainline", decision_label: "共振确认", family: "资源周期", family_member_count: 1 },
    });

    const mainlines = groups.find((group) => group.key === "mainlines")?.items.map((entry) => entry.sector);
    expect(mainlines).toEqual(["算力硬件", "稀土永磁"]);
  });

  it("surfaces strong single-day reflows by today net before composite score", () => {
    const liquid = { ...item("液冷服务器", "BK1138"), score: 65, today_net_yi: 86.54 };
    const robot = { ...item("机器人", "BK1090"), score: 60, today_net_yi: 81.4 };
    const grain = { ...item("粮食概念", "BK1086"), score: 86, today_net_yi: 7.27 };
    const computeSibling = { ...item("数据中心", "BK0922"), score: 75, today_net_yi: 51.06 };
    const groups = buildCanonicalRadarGroups(snapshot({ items: [grain, computeSibling, liquid, robot] }), {
      液冷服务器: { decision_state: "reflow", decision_label: "主动回流", family: "通信算力", family_member_count: 2 },
      数据中心: { decision_state: "reflow", decision_label: "主动回流", family: "通信算力", family_member_count: 2 },
      机器人: { decision_state: "reflow", decision_label: "主动回流", family: "基建制造", family_member_count: 1 },
      粮食概念: { decision_state: "reflow", decision_label: "主动回流", family: "粮食概念", family_member_count: 1 },
    });

    const reflows = groups.find((group) => group.key === "new")?.items.map((entry) => entry.sector);
    expect(reflows).toEqual(["液冷服务器", "机器人", "粮食概念"]);
  });

  it("lets the mainline lane claim a family before the risk lane shows its divergent member", () => {
    const mainlineBoard = { ...item("算力硬件", "BK10"), score: 83 };
    const divergentBoard = { ...item("光模块", "BK11"), score: 20 };
    const groups = buildCanonicalRadarGroups(snapshot({ items: [mainlineBoard, divergentBoard] }), {
      算力硬件: { decision_state: "mainline", decision_label: "共振确认", family: "通信算力", family_member_count: 2 },
      光模块: { decision_state: "retreat", decision_label: "退潮回避", family: "通信算力", family_member_count: 2 },
    });

    expect(groups.find((group) => group.key === "mainlines")?.items.map((entry) => entry.sector)).toEqual(["算力硬件"]);
    expect(groups.find((group) => group.key === "risks")?.items).toHaveLength(0);
  });

  it("keeps spotlight lanes exclusive with risk taking precedence", () => {
    const duplicate = item("重复板块", "BK1");
    const groups = buildExclusiveRadarGroups(snapshot({
      items: [duplicate],
      radar: {
        headline: "test",
        mainlines: [duplicate],
        new_entries: [duplicate],
        risks: [duplicate],
        clusters: [],
        fixed_count: 0,
        dynamic_count: 1,
      },
    }));
    expect(groups.find((group) => group.key === "risks")?.items).toHaveLength(1);
    expect(groups.find((group) => group.key === "mainlines")?.items).toHaveLength(0);
    expect(groups.find((group) => group.key === "new")?.items).toHaveLength(0);
  });

  it("deduplicates aliases that share the same board code", () => {
    const canonical = item("CPO", "BK1128");
    const alias = item("CPO概念", "BK1128");

    expect(uniqueRadarItems([canonical, alias])).toEqual([canonical]);
  });

  it("treats backend snapshot age as seconds", () => {
    const health = buildRadarHealth(snapshot({
      items: [item("测试", "BK2")],
      coverage: 100,
      confidence_score: 90,
      snapshot_age_seconds: 120,
    }), Date.parse("2026-07-24T15:10:00+08:00"));
    expect(health.ageMinutes).toBe(2);
    expect(health.ageLabel).toBe("2分钟前");
  });

  it("rejects stale request tokens", () => {
    const tracker = createRequestVersionTracker();
    const first = tracker.begin("radar");
    const second = tracker.begin("radar");
    expect(tracker.isLatest(first)).toBe(false);
    expect(tracker.isLatest(second)).toBe(true);
  });

  it("opens the leading semiconductor subsector instead of the broad parent board", () => {
    const semiconductor = {
      ...item("半导体", "BK1036"),
      taxonomy_level: "parent" as const,
      structure_label: "内部强分化",
      structure_conclusion: "半导体设备领涨，其余细分尚未共振。",
      leading_subsector: "半导体设备",
      leading_subsector_board_code: "BK1326",
      leading_subsector_pct: 3.18,
      strong_subsector_count: 1,
      subsector_count: 5,
    };
    const boards = [
      { code: "BK1036", name: "半导体", kind: "industry" as const, pct_chg: 0.1, amount_yi: 3000, turnover_pct: 2, is_focus: true },
      { code: "BK1326", name: "半导体设备", kind: "industry" as const, pct_chg: 3.18, amount_yi: 645, turnover_pct: 4, is_focus: true },
    ];

    expect(matchRadarBoard(semiconductor, boards)?.code).toBe("BK1326");
    expect(radarStructureSummary(semiconductor)).toContain("半导体设备 +3.2%");
    expect(radarStructureSummary(semiconductor)).toContain("1/5转强");
  });
});

describe("02 未覆盖异动 pickUncoveredAnomalies（2026-12-10 进化审，口径对齐 verification_matrix.pick_anomalies）", () => {
  type Verdicts = Record<string, Pick<DecisionWorkbenchItem, "decision_state">>;
  const anomaly = (sector: string, boardCode: string, overrides: Partial<DirectSectorFundItem> = {}): DirectSectorFundItem => ({
    ...item(sector, boardCode),
    score_pctile: 96,
    today_net_yi: 25.5,
    five_day_net_yi: 40,
    consecutive_days: 3,
    ...overrides,
  });

  it("排除 02 参与向（mainline/reflow/repair）；观望/撤退/派发/无判词仍算未覆盖", () => {
    const rows = [
      anomaly("主线板", "BK01"), anomaly("回流板", "BK02"), anomaly("修复板", "BK03"),
      anomaly("观望板", "BK04"), anomaly("撤退板", "BK05"), anomaly("无判词板", "BK06"),
    ];
    const verdicts: Verdicts = {
      主线板: { decision_state: "mainline" },
      回流板: { decision_state: "reflow" },
      修复板: { decision_state: "repair" },
      观望板: { decision_state: "watch" },
      撤退板: { decision_state: "retreat" },
    };
    expect(pickUncoveredAnomalies(rows, verdicts).map((row) => row.sector)).toEqual(["观望板", "撤退板", "无判词板"]);
    // 判词表未加载（undefined）时：无法排除参与向，全部放行——只可能偏多，不会凭空造异动
    expect(pickUncoveredAnomalies(rows).map((row) => row.sector)).toHaveLength(6);
  });

  it("排除统计/风格类板块（sector_family ∪ linkage_fund_radar 两处后端正则同口径）", () => {
    for (const name of ["昨日涨停", "连板", "大盘", "小盘股", "微盘股", "次新股", "昨日触板", "基金重仓", "融资融券", "宁组合", "高股息", "茅指数", "AB股", "央视50", "百日新高", "保险新进"]) {
      expect(isStatisticalSectorName(name), name).toBe(true);
    }
    // 注意：「沪深300」属 _BROAD_CONCEPT_EXACT 宽概念黑名单，不在统计类两正则内——此处必须与后端同判为否
    for (const name of ["半导体", "消费电子", "电力", "白酒", "机器人概念", "CPO", "算力硬件", "稀土永磁", "沪深300"]) {
      expect(isStatisticalSectorName(name), name).toBe(false);
    }
    const rows = [anomaly("昨日涨停", "BK900"), anomaly("融资融券", "BK901"), anomaly("半导体", "BK902")];
    expect(pickUncoveredAnomalies(rows, {}).map((row) => row.sector)).toEqual(["半导体"]);
  });

  it("门槛：board_code 非空、分位≥85、当日净流入>0，且（连续≥2日 或 5日净额>0）", () => {
    const rows = [
      anomaly("无代码板", ""),                                   // board_code 为空
      anomaly("分位不足", "BK10", { score_pctile: 84.99 }),
      anomaly("分位缺档", "BK11", { score_pctile: null }),
      anomaly("当日流出", "BK12", { today_net_yi: -3 }),
      anomaly("当日零", "BK13", { today_net_yi: 0 }),
      anomaly("当日缺档", "BK14", { today_net_yi: null }),
      anomaly("单日脉冲", "BK15", { consecutive_days: 1, five_day_net_yi: -12 }),   // 既不连续也非5日为正
      anomaly("连续缺档且5日缺档", "BK16", { consecutive_days: undefined, five_day_net_yi: null }),
      anomaly("仅连续达标", "BK17", { consecutive_days: 2, five_day_net_yi: -12 }),
      anomaly("仅5日达标", "BK18", { consecutive_days: 0, five_day_net_yi: 0.5 }),
      anomaly("边界分位85", "BK19", { score_pctile: 85 }),
    ];
    expect(pickUncoveredAnomalies(rows, {}).map((row) => row.sector)).toEqual(["仅连续达标", "仅5日达标", "边界分位85"]);
  });

  it("按 board_code 去重、按分位降序（同分位保持快照原序）取前 8 条，limit 可调", () => {
    const pctile = (score: number, sector: string, code: string) => anomaly(sector, code, { score_pctile: score });
    const rows = [
      pctile(91, "甲", "BK21"), pctile(99, "乙", "BK22"), pctile(95, "丙", "BK23"),
      pctile(88, "丁", "BK24"), pctile(100, "戊", "BK25"), pctile(95, "己", "BK26"),
      pctile(92, "庚", "BK27"), pctile(86, "辛", "BK28"), pctile(97, "壬", "BK29"),
      pctile(93, "癸", "BK30"), pctile(94, "子", "BK31"), pctile(90, "丑", "BK32"),
      // 与「乙」同代码的别名行：必须去重，不得重复占位
      anomaly("乙概念", "BK22", { score_pctile: 99 }),
    ];
    expect(pickUncoveredAnomalies(rows, {}).map((row) => `${row.sector}:${row.score_pctile}`)).toEqual([
      "戊:100", "乙:99", "壬:97", "丙:95", "己:95", "子:94", "癸:93", "庚:92",
    ]);
    expect(pickUncoveredAnomalies(rows, {}, 3).map((row) => row.sector)).toEqual(["戊", "乙", "壬"]);
  });

  it("资金理由 tooltip 与后端 reason 同形：分位 · 当日净额 · 连续N日 / 5日净额", () => {
    expect(anomalyReason(anomaly("半导体", "BK1036"))).toBe("分位 96 · 当日 +25.5亿 · 连续 3 日");
    expect(anomalyReason(anomaly("稀土永磁", "BK0735", { consecutive_days: 0, five_day_net_yi: 8.2 })))
      .toBe("分位 96 · 当日 +25.5亿 · 5日 +8.2亿");
    // 份额/金额缺档一律显「--」，不渲染成 0
    expect(anomalyReason(anomaly("缺档板", "BK0001", { today_net_yi: null }))).toBe("分位 96 · 当日 -- · 连续 3 日");
  });
});
