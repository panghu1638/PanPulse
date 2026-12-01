/**
 * 盘面总览全局优化（2026-11-04，Claude 出题 Pi 执行）：
 * D1 脉搏条四档改名「趋势环境」 / D2 情绪门→跟风滤网（开盘面板） /
 * D3 权限徽章去「（上限 X%）」后缀与闸卡去英文「大盘权限」 /
 * M1 持仓×盘面对照 buildHoldingExposureRows / M3 两融杠杆 KPI /
 * M4 今日 vs 昨日变化摘要 buildDayDelta。
 * 渲染走 renderToStaticMarkup（项目测试惯例，node 环境）。
 */
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import MarketPulseStrip from "@/components/market-heat/MarketPulseStrip";
import { SentimentCyclePanel } from "@/components/OpeningDashboardPanels";
import HoldingExposureCard, { buildHoldingExposureRows } from "@/components/market-heat/today/HoldingExposureCard";
import DayDeltaStrip, { buildDayDelta } from "@/components/market-heat/today/DayDeltaStrip";
import { buildMarginLeverageKpi } from "@/components/market-heat/today/marginLeverageKpi";
import type {
  HoldingSectorAlert,
  MarketGpsPhaseCell,
  MarketGpsResponse,
  MarketOverview,
  MarketPulseDay,
  MarketVerdictResponse,
  OpeningDashboard,
} from "@/types";
import type { MainlineBattleCard } from "@/components/market-heat/mainlineBattleModel";

/* ---------------------------------- D1 ---------------------------------- */

function pulseDay(date: string, phase: string): MarketPulseDay {
  return {
    trade_date: date,
    up: 3000, flat: 200, down: 2000,
    amount_yi: 15000, amount_percentile: 60,
    limit_up: 80, limit_down: 6, highest_board: 5, multi_board_count: 12,
    previous_limit_up_count: 70, promoted_count: 20, promotion_rate: 30,
    next_day_premium_pct: 1.2, premium_sample_count: 30,
    operation_score: 60, phase, phase_source: "recorded",
    plan_permission: "trial", plan_label: "", plan_max_position_pct: 40,
    plan_source: "overview", data_source: "tushare",
  } as MarketPulseDay;
}

describe("D1 脉搏条：四档统一叫「趋势环境」，不再与六相位混名", () => {
  const html = renderToStaticMarkup(createElement(MarketPulseStrip, {
    days: [pulseDay("2026-11-03", "修复期"), pulseDay("2026-11-04", "主升期")],
    loading: false,
    error: "",
    currentDate: "2026-11-04",
    onSelectDate: () => {},
  }));

  it("行标签与头部轨迹名均为「趋势环境」", () => {
    expect(html).toContain("趋势环境");
    expect(html).toContain("趋势环境轨迹");
    expect(html).not.toContain("情绪阶段轨迹");
    expect(html).not.toContain('">阶段</div>');
  });

  it("缺档 title 文案改为「趋势环境未记录」（四档档案缺失不再叫阶段）", () => {
    const htmlMissing = renderToStaticMarkup(createElement(MarketPulseStrip, {
      days: [pulseDay("2026-11-04", "")],
      loading: false,
      error: "",
      currentDate: "2026-11-04",
      onSelectDate: () => {},
    }));
    expect(htmlMissing).toContain("趋势环境未记录");
    expect(htmlMissing).not.toContain("阶段未记录");
  });
});

/* ---------------------------------- D2 ---------------------------------- */

const openingFixture: OpeningDashboard = {
  trade_date: "2026-11-04",
  sentiment: {
    pool: 30, top_streak: 3, lianban: 8,
    broken: 10, broken_rate: 25, streak_delta: -1,
    days: [], source_note: "",
  },
  rotation: null,
  high_risk: [],
} as unknown as OpeningDashboard;

describe("D2 情绪周期面板：「情绪门」更名「跟风滤网（非开仓闸）」", () => {
  const html = renderToStaticMarkup(createElement(SentimentCyclePanel, {
    data: openingFixture, loading: false, error: "",
  }));

  it("口径文案标注为跟风滤网并声明非开仓闸（与限仓百分比不再打架）", () => {
    expect(html).toContain("跟风滤网");
    expect(html).toContain("非开仓闸");
    expect(html).not.toContain("情绪门");
  });

  it("门判定口径不变：池≥40 或 高度≥4（fixture 30/3 → 关闭）", () => {
    expect(html).toContain("关闭");
  });
});

/* ---------------------------------- M1 ---------------------------------- */

function battleCard(family: string, members: string[], stage: MainlineBattleCard["stage"], previous: string | null, previousKnown = true): MainlineBattleCard {
  return {
    family, stage,
    stateLabel: "共振确认", previousStateLabel: previous,
    previousKnown,
    representativeSector: members[0] ?? family, members,
    directTodayNetYi: null, directFiveDayNetYi: null, sectorPct: null,
    breadth: null, score: null, leaders: [], riskLeaders: [],
    execTierLabel: null, capNote: null, invalidationReasons: [],
    degraded: false, evidence: "",
  };
}

function alert(sector: string, symbol = `SH${sector.length}0000`): HoldingSectorAlert {
  return {
    symbol, name: `${sector}股`, sector,
    signal_label: "共振确认", validation_group: "confirmed",
    etf_net_inflow_yi: 2.5, flow_trend_label: "连续流入",
  };
}

describe("M1 buildHoldingExposureRows：精确相等优先，其次双向包含，未命中不硬配", () => {
  it("精确相等优先于包含匹配（榜单序不劫持：先全表扫 ===，再包含）", () => {
    // 「半导体及元件」在前且包含「半导体」，但精确卡「半导体」必须赢
    const cards = [
      battleCard("半导体长族", ["半导体及元件"], "accelerating", null),
      battleCard("半导体", ["半导体"], "retreat", null),
    ];
    const rows = buildHoldingExposureRows([alert("半导体")], cards);
    expect(rows).toHaveLength(1);
    expect(rows[0].stageLabel).toBe("退潮");
    expect(rows[0].stageAction).toBe("回避");
    expect(rows[0].risky).toBe(true);
  });

  it("双向包含兜底（alert 侧长度≥3 才反向包含）", () => {
    const cards = [battleCard("电力系", ["电力"], "divergence", "共振确认")];
    // alert「电力设备」(4字) 反向包含成员「电力」→ 命中，分歧阶段标风险
    const rows = buildHoldingExposureRows([alert("电力设备")], cards);
    expect(rows[0].stageLabel).toBe("分歧");
    expect(rows[0].risky).toBe(true);
    // 成员包含 alert（正向）无长度门槛
    const cards2 = [battleCard("AI算力", ["AI算力硬件"], "confirming", null)];
    expect(buildHoldingExposureRows([alert("AI算力")], cards2)[0].stageLabel).toBe("确认");
  });

  it("未命中沙盘 → 阶段为 null（渲染 —），非退潮/分歧不算风险行", () => {
    const rows = buildHoldingExposureRows([alert("白酒")], [battleCard("半导体", ["半导体"], "accelerating", null)]);
    expect(rows[0].stageKey).toBeNull();
    expect(rows[0].stageLabel).toBeNull();
    expect(rows[0].risky).toBe(false);
  });

  it("空持仓（未命中资金验证榜）→ 空行数组，整卡不渲染", () => {
    expect(buildHoldingExposureRows([], [battleCard("半导体", ["半导体"], "retreat", null)])).toEqual([]);
    const html = renderToStaticMarkup(createElement(HoldingExposureCard, {
      alerts: [], cards: [battleCard("半导体", ["半导体"], "retreat", null)],
    }));
    expect(html).toBe("");
  });

  it("渲染：卡头「我的持仓 × 今日盘面」，命中行显示「退潮 · 回避」，未命中行显示 —", () => {
    const html = renderToStaticMarkup(createElement(HoldingExposureCard, {
      alerts: [alert("半导体", "SH600001"), alert("白酒", "SH600002")],
      cards: [battleCard("半导体", ["半导体"], "retreat", null)],
    }));
    expect(html).toContain("我的持仓 × 今日盘面");
    expect(html).toContain("退潮 · 回避");
    expect(html).toContain("—");
  });

  it("DS 返修锁：沙盘全未命中 → 整卡仍渲染，每行沙盘列显示 —（不隐藏不硬配）", () => {
    const html = renderToStaticMarkup(createElement(HoldingExposureCard, {
      alerts: [alert("白酒", "SH600002"), alert("地产", "SH600003")],
      cards: [battleCard("半导体", ["半导体"], "retreat", null)],
    }));
    expect(html).toContain("我的持仓 × 今日盘面");
    expect(html).not.toContain("退潮");
    // 两行未命中沙盘都显示 —
    expect((html.match(/<td>—<\/td>/g) || []).length).toBe(2);
  });
});

/* ---------------------------------- M3 ---------------------------------- */

type MarginRisk = MarketOverview["margin_leverage_risk"];

function marginRisk(patch: Partial<MarginRisk> = {}): MarginRisk {
  return {
    status: "ready",
    trade_date: "2026-11-04",
    latest_complete_trade_date: "2026-11-04",
    coverage_label: "",
    missing_exchanges: [],
    balance_yi: 18000, financing_balance_yi: 17900, securities_balance_yi: 100,
    balance_change_yi: 20, financing_balance_change_yi: 20,
    financing_balance_change_pct: 0.11, financing_net_buy_yi: 20,
    range_days: 20, cumulative_financing_change_yi: 100,
    cumulative_financing_change_pct: 0.6, increase_days: 12, decrease_days: 8,
    consecutive_decrease_days: 0, financing_buy_intensity_pct: 9,
    intensity_20d_avg_pct: 8.5, intensity_vs_20d_pct: 5.9,
    deleveraging_percentile_20d: 30, index_change_pct: 0.5,
    relation: "strengthening", relation_label: "融资与指数同涨",
    risk_level: "normal", risk_label: "正常", action: "", source: "tushare",
    items: [],
    ...patch,
  } as MarginRisk;
}

describe("M3 buildMarginLeverageKpi：三档 tone + unavailable/partial 口径", () => {
  it("ready·normal → neutral，融资余额与带符号变动入 detail，数据日=当日", () => {
    const kpi = buildMarginLeverageKpi(marginRisk());
    expect(kpi.value).toBe("正常");
    expect(kpi.tone).toBe("neutral");
    expect(kpi.detail).toContain("融资余额 17900");
    expect(kpi.detail).toContain("较前日 +20");
    expect(kpi.detail).toContain("融资与指数同涨");
    expect(kpi.detail).not.toContain("覆盖");
    expect(kpi.source).toBe("数据日 2026-11-04");
  });

  it("risk_level=defense → tone down；watch → warn（只展示，不参与判定）", () => {
    expect(buildMarginLeverageKpi(marginRisk({ risk_level: "defense", risk_label: "防守" })).tone).toBe("down");
    expect(buildMarginLeverageKpi(marginRisk({ risk_level: "watch", risk_label: "警惕" })).tone).toBe("warn");
  });

  it("unavailable → value --，detail 两融数据暂不可用", () => {
    const kpi = buildMarginLeverageKpi(marginRisk({ status: "unavailable", risk_level: "unavailable", risk_label: "" }));
    expect(kpi.value).toBe("--");
    expect(kpi.detail).toBe("两融数据暂不可用");
  });

  it("partial → detail 末尾追加 coverage_label；完整日≠数据日 → source 换最新完整日", () => {
    const kpi = buildMarginLeverageKpi(marginRisk({
      status: "partial",
      coverage_label: "覆盖 沪/深（缺北交）",
      trade_date: "2026-11-04",
      latest_complete_trade_date: "2026-11-03",
    }));
    expect(kpi.detail.endsWith("覆盖 沪/深（缺北交）")).toBe(true);
    expect(kpi.source).toBe("最新完整日 2026-11-03");
  });

  it("字段缺档显示 --，不伪造数字；负变动带负号", () => {
    const kpi = buildMarginLeverageKpi(marginRisk({
      financing_balance_yi: null,
      financing_balance_change_yi: -15.25,
    }));
    expect(kpi.detail).toContain("融资余额 --");
    expect(kpi.detail).toContain("较前日 -15.3亿");
  });
});

/* ---------------------------------- M4 ---------------------------------- */

function gpsCell(date: string, label: string | null): MarketGpsPhaseCell {
  return { date, phase: label ? "repair" : null, phase_label: label, status: label ? "confirmed" : "unknown" };
}

function gpsWith(band: MarketGpsPhaseCell[]): MarketGpsResponse {
  return {
    date: "2026-11-04", requested_date: "2026-11-04", phase_band: band,
    today: null, analogs: [], verdict_stats: {
      total_days: 100, matched_days: 0, samples: 0,
    } as unknown as MarketGpsResponse["verdict_stats"],
    coverage: {} as unknown as MarketGpsResponse["coverage"],
    degraded: null, generated_at: "",
  };
}

function verdictWith(transition: string, phase = "修复期"): MarketVerdictResponse {
  return {
    regime: { phase, detail: "", confirmed: true, streak: 1, transition },
  } as unknown as MarketVerdictResponse;
}

describe("M4 buildDayDelta：今日 vs 昨日，只用已加载数据", () => {
  it("相位切换：末两格不同 → 「情绪相位 X → Y」", () => {
    const items = buildDayDelta({
      gps: gpsWith([gpsCell("2026-11-03", "修复"), gpsCell("2026-11-04", "发酵")]),
      verdict: null,
      cards: [],
    });
    expect(items).toEqual(["情绪相位 修复 → 发酵"]);
  });

  it("相位相同 → 不出相位条；任一缺档 → 「情绪相位：昨日缺档」", () => {
    expect(buildDayDelta({ gps: gpsWith([gpsCell("2026-11-03", "修复"), gpsCell("2026-11-04", "修复")]), verdict: null, cards: [] })).toEqual([]);
    expect(buildDayDelta({ gps: gpsWith([gpsCell("2026-11-03", null), gpsCell("2026-11-04", "修复")]), verdict: null, cards: [] })).toEqual(["情绪相位：昨日缺档"]);
    expect(buildDayDelta({ gps: gpsWith([gpsCell("2026-11-04", "修复")]), verdict: null, cards: [] })).toEqual(["情绪相位：昨日缺档"]);
  });

  it("趋势环境：transition 非空且非「阶段延续」才出条", () => {
    expect(buildDayDelta({ gps: null, verdict: verdictWith("切换至修复期"), cards: [] })).toEqual(["趋势环境 修复期 · 切换至修复期"]);
    expect(buildDayDelta({ gps: null, verdict: verdictWith("阶段延续"), cards: [] })).toEqual([]);
    expect(buildDayDelta({ gps: null, verdict: verdictWith(""), cards: [] })).toEqual([]);
  });

  it("主线变化：最多 5 条 + 「等 N 个」（N=变化家族总数），新进计「新进 N 个」", () => {
    const changed = Array.from({ length: 7 }, (_, i) =>
      battleCard(`家族${i}`, [`板块${i}`], "accelerating", "等待确认"));
    const items = buildDayDelta({ gps: null, verdict: null, cards: changed });
    expect(items).toHaveLength(6);
    expect(items[0]).toBe("家族0 等待确认 → 共振确认");
    expect(items[5]).toBe("等 7 个");

    const fresh = [battleCard("新家族A", ["新板块A"], "brewing", null), battleCard("新家族B", ["新板块B"], "brewing", null)];
    expect(buildDayDelta({ gps: null, verdict: null, cards: fresh })).toEqual(["新进 2 个"]);
    // previousStateLabel == null 计 0 个时不显示
    expect(buildDayDelta({ gps: null, verdict: null, cards: [] })).toEqual([]);
  });

  it("全无变化 → 空数组；渲染一行「与昨日相比无相位/环境/主线状态变化」", () => {
    const strip = renderToStaticMarkup(createElement(DayDeltaStrip, {
      gps: gpsWith([gpsCell("2026-11-03", "修复"), gpsCell("2026-11-04", "修复")]),
      verdict: verdictWith("阶段延续"),
      cards: [battleCard("家族0", ["板块0"], "accelerating", "共振确认")],
    }));
    expect(strip).toContain("与昨日相比无相位/环境/主线状态变化");
    // 有变化时逐条陈述，不加利好/买点等判断词
    const strip2 = renderToStaticMarkup(createElement(DayDeltaStrip, {
      gps: gpsWith([gpsCell("2026-11-03", "修复"), gpsCell("2026-11-04", "发酵")]),
      verdict: verdictWith("切换至发酵期", "发酵期"),
      cards: [],
    }));
    expect(strip2).toContain("情绪相位 修复 → 发酵");
    expect(strip2).toContain("趋势环境 发酵期 · 切换至发酵期");
    expect(strip2).not.toContain("买点");
    expect(strip2).not.toContain("利好");
  });

  it("gps/verdict 均为 null（加载中）→ 组件不渲染，不谎报「无变化」", () => {
    const strip = renderToStaticMarkup(createElement(DayDeltaStrip, { gps: null, verdict: null, cards: [] }));
    expect(strip).toBe("");
  });

  it("DS 返修锁：单侧未就绪且已就绪侧无变化 → 不渲染（缺档≠无变化）；有变化则照常说", () => {
    // gps 未就绪、verdict 就绪但无环境变化、主线无变化 → 不表态
    const quiet = renderToStaticMarkup(createElement(DayDeltaStrip, {
      gps: null, verdict: verdictWith("阶段延续"), cards: [],
    }));
    expect(quiet).toBe("");
    // gps 未就绪但环境有转换 → 照常陈述已就绪侧的变化
    const loud = renderToStaticMarkup(createElement(DayDeltaStrip, {
      gps: null, verdict: verdictWith("切换至发酵期", "发酵期"), cards: [],
    }));
    expect(loud).toContain("趋势环境 发酵期 · 切换至发酵期");
    expect(loud).not.toContain("与昨日相比无");
  });
});

/* ------------------------------ R1/F1 ------------------------------ */

describe("R1/F1：「新进」只认昨日状态已知（previousKnown），workbench 缺档不谎报", () => {
  it("全部卡 previousKnown=false（workbench 无条目/接口失败）→ 不出新进，改报主线缺档（R2/F3 契约）", () => {
    const items = buildDayDelta({
      gps: null,
      verdict: null,
      cards: [
        battleCard("缺档家族A", ["缺档板块A"], "brewing", null, false),
        battleCard("缺档家族B", ["缺档板块B"], "accelerating", null, false),
      ],
    });
    expect(items).toEqual(["主线：昨日状态缺档"]);
    expect(items.join("")).not.toContain("新进");
  });

  it("混合：known 且 previous=null 才计入新进 N；unknown 的卡不计", () => {
    const items = buildDayDelta({
      gps: null,
      verdict: null,
      cards: [
        battleCard("真新进", ["真新板块"], "brewing", null, true),
        battleCard("缺档家族", ["缺档板块"], "brewing", null, false),
      ],
    });
    expect(items).toEqual(["新进 1 个"]);
  });

  it("变化条目同样只取 previousKnown 卡（unknown 纵有 stateLabel 也不出「→」条）", () => {
    const items = buildDayDelta({
      gps: null,
      verdict: null,
      cards: [battleCard("缺档家族", ["缺档板块"], "accelerating", "等待确认", false)],
    });
    expect(items).toEqual(["主线：昨日状态缺档"]);
    expect(items.join("")).not.toContain("→");
  });
});

/* ------------------------------ R2/F3 ------------------------------ */

describe("R2/F3：主线全缺档≠无变化，出「主线：昨日状态缺档」", () => {
  it("全部 previousKnown=false 且相位/环境无变化 → 含缺档条，渲染不出「无变化」", () => {
    const cards = [
      battleCard("缺档家族A", ["缺档板块A"], "brewing", null, false),
      battleCard("缺档家族B", ["缺档板块B"], "accelerating", null, false),
    ];
    const items = buildDayDelta({
      gps: gpsWith([gpsCell("2026-11-03", "修复"), gpsCell("2026-11-04", "修复")]),
      verdict: verdictWith("阶段延续"),
      cards,
    });
    expect(items).toEqual(["主线：昨日状态缺档"]);

    const strip = renderToStaticMarkup(createElement(DayDeltaStrip, {
      gps: gpsWith([gpsCell("2026-11-03", "修复"), gpsCell("2026-11-04", "修复")]),
      verdict: verdictWith("阶段延续"),
      cards,
    }));
    expect(strip).toContain("主线：昨日状态缺档");
    expect(strip).not.toContain("无相位/环境/主线状态变化");
  });

  it("部分 unknown、known 无变化 → 不出缺档条（保持 R1 行为）", () => {
    const items = buildDayDelta({
      gps: null,
      verdict: null,
      cards: [
        battleCard("已知无变化", ["已知板块"], "accelerating", "共振确认", true),
        battleCard("缺档家族", ["缺档板块"], "brewing", null, false),
      ],
    });
    expect(items).toEqual([]);
    expect(items.join("")).not.toContain("缺档");
  });
});
