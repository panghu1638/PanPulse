import { readFileSync } from "node:fs";
import { createElement } from "react";
import { act, create, type ReactTestRenderer } from "react-test-renderer";
import { describe, expect, it, vi } from "vitest";

import { buildDisciplineAssessment } from "@/lib/discipline";
import type { PortfolioRiskSummary } from "@/lib/portfolioRisk";
import DisciplineCard from "@/components/DisciplineCard";
import {
  buildDynamicMindsetGroups,
  buildReviewHudModel,
} from "@/components/review/reviewHudModel";
import {
  buildStockDayDelta,
  buildStockExecutionGuard,
} from "@/components/review/stockReviewModel";
import type {
  HoldingSectorAlert,
  MarketOverview,
  Quote,
  Review,
  ReviewPoolItem,
  StockStrength,
} from "@/types";

const basePortfolioRisk: PortfolioRiskSummary = {
  holdingCount: 1,
  holdings: [],
  investedCapitalYuan: 20000,
  exposurePct: 20,
  exposureLimitPct: 40,
  breachedStopCount: 0,
  missingStopCount: 0,
  unconfirmedStopOrderCount: 0,
  blockNewPositions: false,
  blockers: [],
  warnings: [],
};

function makeReview(patch: Partial<Review> = {}): Review {
  return {
    symbol: "000001",
    name: "平安银行",
    review_date: "2026-12-09",
    position_status: "holding",
    next_action: "hold",
    holding_cost: 10,
    stop_price: 9.6,
    current_position: 20,
    entry_date: "2026-12-08",
    logic_status: "valid",
    ...patch,
  };
}

describe("Wave 0: P0 纪律外骨骼前后端口径对齐与 fail-closed 护栏", () => {
  it("持仓缺 entry_date 或晚于 review_date 升为 block 并锁定 hold/add/buy/observe，仅放行 reduce/sell", () => {
    const missing = buildDisciplineAssessment({
      review: makeReview({ entry_date: "" }),
      quote: null,
      kline: [],
      market: null,
      totalCapitalYuan: 20000,
      portfolioRisk: basePortfolioRisk,
    });
    const issue = missing.issues.find((i) => i.code === "missing_entry_date");
    expect(issue?.severity).toBe("block");
    expect(missing.blockedActions).toEqual(expect.arrayContaining(["hold", "add", "buy", "observe"]));
    expect(missing.blockedActions).not.toContain("reduce");
    expect(missing.blockedActions).not.toContain("sell");
    expect(missing.recommendation.action).toBe("reduce");

    const futureDate = buildDisciplineAssessment({
      review: makeReview({ entry_date: "2026-12-10", review_date: "2026-12-09" }),
      quote: null,
      kline: [],
      market: null,
      totalCapitalYuan: 20000,
      portfolioRisk: basePortfolioRisk,
    });
    expect(futureDate.issues.find((i) => i.code === "missing_entry_date")?.severity).toBe("block");
    expect(futureDate.blockedActions).toContain("hold");
  });

  it("DisciplineCard 永不展示指向已锁定动作的「采用建议」按钮，且支持持仓健康一行外露", async () => {
    const assessment = buildDisciplineAssessment({
      review: makeReview({ entry_date: "" }),
      quote: null,
      kline: [],
      market: null,
      totalCapitalYuan: 20000,
      portfolioRisk: basePortfolioRisk,
    });
    // 人工制造 recommendation 落入 blockedActions 的极端场景验证按钮守卫
    const lockedAssessment = {
      ...assessment,
      recommendation: { ...assessment.recommendation, action: "hold" as const },
    };
    const onApply = vi.fn();
    let renderer!: ReactTestRenderer;
    await act(async () => {
      renderer = create(createElement(DisciplineCard, {
        assessment: lockedAssessment,
        currentAction: "observe",
        onApplyRecommendation: onApply,
        positionHealthStrip: {
          holdingCost: 10,
          unrealizedPct: 3.5,
          stopDistancePct: 2.1,
          drawdownFromPeakPct: -1.2,
          riskScore: 22,
        },
      }));
    });
    expect(renderer.root.findAllByType("button")).toHaveLength(0);
    const strip = renderer.root.findByProps({ className: "discipline-health-strip" });
    expect(strip).toBeTruthy();
  });

  it("page.tsx 接线锁：onSave 必传 entryGate、失败 fail-closed 设 unavailableEntryGate、换日重拉 entryGate、分时懒加载、自动首票只读不写池", () => {
    const page = readFileSync(new URL("../app/page.tsx", import.meta.url), "utf8");
    const saveBody = page.slice(page.indexOf("const onSave = async"), page.indexOf("const onPickHistory"));
    expect(saveBody).toContain("entryGate,");
    expect(page).toContain("function unavailableEntryGate(");
    expect(page).toContain('permission: "unavailable"');
    // 换日重拉 entryGate
    const loadBody = page.slice(page.indexOf("const loadStock = useCallback"), page.indexOf("const requestStockIntraday"));
    expect(loadBody).toContain("getEntryGate(actualDate)");
    // 分时移出 loadStock 初始并发，走 requestStockIntraday 按需加载
    expect(loadBody).not.toContain("getStockIntraday(");
    expect(page).toContain('beginRequest("stock-intraday")');
    expect(page).toContain('invalidateRequest("stock-intraday")');
    // 自动加载队列首票不调用 onPickPool（避免写服务端 in_progress）
    const autoPickBlock = page.slice(page.indexOf("autoPickedDateRef.current === date"));
    expect(autoPickBlock.slice(0, 420)).not.toContain("onPickPool(");
    expect(autoPickBlock.slice(0, 420)).toContain("beginStockSwitch(");
  });
});

describe("Wave 1: 紧凑纪律 HUD 模型、单票 DayDelta 与交易可执行性显微镜", () => {
  it("buildReviewHudModel 遵循 4 级 fail-closed 红线优先级并生成动态 10 项自检（无硬编码 3%/30%/1.5% 冲突）", () => {
    const market = {
      trade_date: "2026-12-09",
      suggested_emotion: "混沌期",
      confirmed_mainlines: [{ name: "AI算力", five_day_net_yi: 42.3, member_count: 3, members: ["CPO", "光模块"] }],
      strong_industries: ["半导体"],
      tomorrow_plan: { permission: "trial", label: "小仓试错", primary_action: "轻仓试错", max_position_pct: 40, reasons: [] },
    } as unknown as MarketOverview;

    // 1. unavailable 优先级最高
    const unavailableVm = buildReviewHudModel({
      market,
      marketVerdict: null,
      entryGate: null,
      entryGateLoading: false,
      entryGateError: "超时",
      portfolioRisk: basePortfolioRisk,
      holdingSectorAlerts: [],
      pool: [],
      riskSettings: { daily_loss_limit_pct: 2 } as never,
    });
    expect(unavailableVm.redLineLevel).toBe("unavailable");
    expect(unavailableVm.singleCapPct).toBe(0);

    // 2. blocked（开仓闸禁开）
    const blockedVm = buildReviewHudModel({
      market,
      marketVerdict: null,
      entryGate: { permission: "blocked", base_cap_pct: 40, cap_pct: 0, reasons: ["冰点期×0"], sentiment: { available: true, factor: 0 } },
      entryGateLoading: false,
      entryGateError: "",
      portfolioRisk: basePortfolioRisk,
      holdingSectorAlerts: [],
      pool: [],
      riskSettings: { daily_loss_limit_pct: 2 } as never,
    });
    expect(blockedVm.redLineLevel).toBe("blocked");
    expect(blockedVm.redLineAlerts[0]).toContain("冰点期×0");

    // 3. warning（持仓板块资金撤退）
    const alerts: HoldingSectorAlert[] = [{
      symbol: "000001",
      name: "平安银行",
      sector: "银行",
      signal_label: "资金撤退",
      validation_group: "avoid",
      etf_net_inflow_yi: -3.2,
      flow_trend_label: "连续流出",
    }];
    const warningVm = buildReviewHudModel({
      market,
      marketVerdict: null,
      entryGate: { permission: "trial", base_cap_pct: 40, cap_pct: 20, reasons: ["折半×0.5"], sentiment: { available: true, factor: 0.5 } },
      entryGateLoading: false,
      entryGateError: "",
      portfolioRisk: basePortfolioRisk,
      holdingSectorAlerts: alerts,
      pool: [],
      riskSettings: { daily_loss_limit_pct: 2.5 } as never,
    });
    expect(warningVm.redLineLevel).toBe("warning");
    expect(warningVm.singleCapPct).toBe(20);
    expect(warningVm.mainlines[0].name).toBe("AI算力");

    // 4. 动态盘前自检严格 10 项且含真实阈值
    const groups = buildDynamicMindsetGroups({ singleCapPct: 20, dailyLossLimitPct: 2.5 });
    const allItems = groups.flatMap((g) => g.items);
    expect(allItems).toHaveLength(10);
    expect(allItems.join(" ")).toContain("≤ 20%");
    expect(allItems.join(" ")).toContain("≤ 5%");
    expect(allItems.join(" ")).toContain("-2.5%");
    expect(allItems.join(" ")).not.toContain("-1.5%");
  });

  it("buildStockDayDelta 提炼防守价变动、持有天数、家族身位与主力资金反转", () => {
    const assessment = buildDisciplineAssessment({
      review: makeReview({ stop_price: 9.8, max_holding_days: 2 }),
      quote: { close: 10.2, pct_chg: 2.0, trade_date: "2026-12-09" } as Quote,
      kline: [
        { date: "2026-12-08", open: 10, high: 10.1, low: 9.9, close: 10, vol: 1, amount: 1 },
        { date: "2026-12-09", open: 10, high: 10.3, low: 9.95, close: 10.2, vol: 1, amount: 1 },
      ],
      market: null,
      totalCapitalYuan: 20000,
      portfolioRisk: basePortfolioRisk,
    });
    const chips = buildStockDayDelta({
      review: makeReview({ stop_price: 9.8, max_holding_days: 2 }),
      previousReview: makeReview({ review_date: "2026-12-08", stop_price: 9.5 }),
      quote: { close: 10.2, pct_chg: 2.0 } as Quote,
      stockStrength: {
        family: { family: "算力", state: "mainline", state_label: "主线共振", direction: "bullish", member_count: 4, five_day_net_yi: 30 },
        moneyflow: {
          state: "inflow",
          today_net_yi: -0.45,
          daily: [{ date: "2026-12-08", net_yi: 0.8 }, { date: "2026-12-09", net_yi: -0.45 }],
        },
      } as unknown as StockStrength,
      positionHealth: {
        unrealizedPct: 2.0,
        stopDistancePct: 3.92,
        riskScore: 18,
      } as never,
      disciplineAssessment: assessment,
    });
    expect(chips.some((c) => c.label.includes("防守上移 9.50→9.80"))).toBe(true);
    expect(chips.some((c) => c.label.includes("持有第2/2日"))).toBe(true);
    expect(chips.some((c) => c.label.includes("家族 算力·主线共振"))).toBe(true);
    expect(chips.some((c) => c.label.includes("主力转流出"))).toBe(true);
  });

  it("buildStockExecutionGuard 识别一字涨停风险并按风险预算反算 100 股整数可买股数", () => {
    const assessment = buildDisciplineAssessment({
      review: makeReview({
        position_status: "watch",
        next_action: "buy",
        holding_cost: null,
        trigger_price: 20,
        trigger_condition: "放量突破",
        stop_price: 19.5,
        initial_stop_price: 19.5,
        planned_position: 15,
        position_unit_amount: 100000,
        risk_budget_pct: 0.5,
      }),
      quote: { open: 22, high: 22, low: 22, close: 22, pct_chg: 10.0 } as Quote,
      kline: [],
      market: null,
      totalCapitalYuan: 0,
      portfolioRisk: basePortfolioRisk,
    });
    const guard = buildStockExecutionGuard({
      symbol: "000001",
      name: "平安银行",
      review: makeReview({
        position_status: "watch",
        next_action: "buy",
        trigger_price: 20,
        stop_price: 19.5,
        position_unit_amount: 100000,
      }),
      quote: { open: 22, high: 22, low: 22, close: 22, pct_chg: 10.0 } as Quote,
      poolItem: {
        auto_review_status: "ready",
        auto_action: "buy",
        auto_action_label: "可试仓",
        auto_stop_price: 19.5,
        auto_target_1r: 21.0,
        auto_target_2r: 22.0,
        auto_summary: "放量站上均线",
      } as unknown as ReviewPoolItem,
      disciplineAssessment: assessment,
    });
    expect(guard.limitState).toBe("limit_up");
    expect(guard.limitWarning).toContain("一字涨停");
    // 止损距离 2.5%，风险预算 0.5% -> 建议仓位 20% -> 2万元 / 20元 = 1000 股
    expect(guard.maxBuyPct).toBe(20);
    expect(guard.maxBuyShares).toBe(1000);
    expect(guard.hasAutoDraft).toBe(true);
  });

  it("ReviewForm 2×2 持仓风控对齐外提入场日期、支持折叠笔记与快捷版本理由；StockWorkspace 持仓健康空态有明确引导", () => {
    const formSrc = readFileSync(new URL("../components/ReviewForm.tsx", import.meta.url), "utf8");
    const wsSrc = readFileSync(new URL("../components/StockWorkspace.tsx", import.meta.url), "utf8");
    expect(formSrc).toContain("持仓硬风控四件套");
    expect(formSrc).toContain("入场日期（时间止损必填）");
    expect(formSrc).toContain("QUICK_VERSION_REASONS");
    expect(formSrc).toContain("复盘笔记与明日预案");
    expect(wsSrc).toContain('useState<"intraday" | "kline" | "both">("kline")');
    expect(wsSrc).toContain('data-testid="position-health-empty"');
  });
});
