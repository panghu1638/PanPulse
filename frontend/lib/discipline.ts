import type { KlineItem, MarketOverview, NextAction, Quote, Review } from "@/types";
import type { EntryGateResponse } from "@/lib/api";
import { exposureLimitFor, investedCapitalYuan } from "@/lib/portfolioRisk";
import type { PortfolioRiskSummary } from "@/lib/portfolioRisk";

export type DisciplineSeverity = "block" | "warning";

export interface DisciplineIssue {
  code: string;
  severity: DisciplineSeverity;
  title: string;
  detail: string;
}

export interface DisciplineAssessment {
  marketPhase: string;
  singlePositionLimitPct: number;
  totalCapitalYuan: number;
  currentCapitalYuan: number;
  estimatedLossYuan: number | null;
  holdingTradingDays: number | null;
  stopLossPct: number | null;
  recommendedPositionPct: number | null;
  positionCapReason?: string | null;
  issues: DisciplineIssue[];
  blockingCount: number;
  blockedActions: NextAction[];
  recommendation: {
    action: NextAction;
    label: string;
    detail: string;
    tone: "danger" | "warning" | "neutral";
  };
}

function latestReviews(items: Review[], current: Review): Review[] {
  const bySymbol = new Map<string, Review>();
  [...items]
    .sort((a, b) => `${a.review_date}|${a.id || 0}`.localeCompare(`${b.review_date}|${b.id || 0}`))
    .forEach((item) => bySymbol.set(item.symbol, item));
  if (current.symbol) bySymbol.set(current.symbol, current);
  return [...bySymbol.values()];
}

export function calculatePortfolioCapital(items: Review[], current: Review): number {
  return investedCapitalYuan(
    latestReviews(items, current).filter((item) => item.position_status === "holding"),
  );
}

export function countHoldingTradingDays(kline: KlineItem[], entryDate?: string, endDate?: string): number | null {
  if (!entryDate) return null;
  const dates = new Set(
    kline
      .map((item) => item.date)
      .filter((date) => date >= entryDate && (!endDate || date <= endDate)),
  );
  return dates.size || null;
}

export function calculateResultR(review: Review): number | null {
  const entry = review.holding_cost;
  const initialStop = review.initial_stop_price;
  const exit = review.exit_price;
  if (entry == null || initialStop == null || exit == null) return null;
  const initialRisk = entry - initialStop;
  if (entry <= 0 || initialRisk <= 0) return null;
  return Number(((exit - entry) / initialRisk).toFixed(2));
}

function marketPhase(review: Review, market: MarketOverview | null): string {
  if (market?.suggested_emotion) return market.suggested_emotion;
  if (review.emotion_cycle) return review.emotion_cycle;
  const score = review.operation_score ?? market?.operation_score;
  if (score == null) return "未判断";
  if (score >= 75) return "主升期";
  if (score >= 58) return "修复期";
  if (score >= 42) return "混沌期";
  return "退潮期";
}

export function buildDisciplineAssessment({
  review,
  quote,
  kline,
  market,
  totalCapitalYuan,
  portfolioRisk,
  sessionStopPrice,
  entryGate,
}: {
  review: Review;
  quote: Quote | null;
  kline: KlineItem[];
  market: MarketOverview | null;
  totalCapitalYuan: number;
  portfolioRisk: PortfolioRiskSummary;
  sessionStopPrice?: number | null;
  entryGate?: EntryGateResponse | null;
}): DisciplineAssessment {
  const issues: DisciplineIssue[] = [];
  const phase = marketPhase(review, market);
  const basePositionLimitPct = exposureLimitFor(phase);
  // 2026-12-08 进化审 Wave 2：接入服务端 /api/reviews/entry-gate 情绪子闸折算上限，
  // 避免前端展示未乘 cycle_cap_factor 的大限仓、点保存却撞后端 400
  const hasEntryGate = entryGate !== undefined && entryGate !== null;
  const entryGateBlocked = hasEntryGate && (
    entryGate.permission === "blocked"
    || entryGate.permission === "unavailable"
    || entryGate.cap_pct <= 0
  );
  const singlePositionLimitPct = hasEntryGate
    ? Math.min(basePositionLimitPct, Math.max(0, entryGate.cap_pct))
    : basePositionLimitPct;
  const tomorrowPlan = market?.tomorrow_plan;
  const action = review.next_action || "observe";
  const isEntryAction = action === "buy" || action === "add";
  const isHolding = review.position_status === "holding";
  const close = quote?.close ?? null;
  const open = quote?.open ?? null;
  const low = quote?.low ?? null;
  const cost = review.holding_cost ?? null;
  const positionUnitAmount = review.position_unit_amount && review.position_unit_amount > 0
    ? review.position_unit_amount
    : 100000;
  const currentPositionPct = Math.max(review.current_position || 0, 0);
  const currentCapitalYuan = positionUnitAmount * currentPositionPct / 100;
  const activeStop = (review.stop_price || 0) > 0
    ? review.stop_price!
    : (review.initial_stop_price || 0) > 0 ? review.initial_stop_price! : null;
  // 当日触发判定用「当时生效的防守价」（2026-09-18 二轮审查拍板：修）：
  // 盘后刚上调的防守价回头判当日 open/low/close 是假触发——防守价必须是
  // 「当时在场」才能审判当日走势，新防守价从次日生效。sessionStopPrice 由
  // 页面传入「本次编辑前已保存的防守价」（结转持仓 stop 优先于本日已存
  // stop，本日盘后上调不追溯当日），缺省回落 activeStop（行为与旧版一致）。
  const sessionStop = sessionStopPrice != null && sessionStopPrice > 0
    ? sessionStopPrice
    : activeStop;
  const referenceEntry = cost && cost > 0 ? cost : (review.trigger_price || close);
  // 止损距离统一用「当前防守价」（stop_price 优先，缺省回落初始止损）：
  // 盈利后防守价上移，仍按原始初始止损判"超5%禁止"会高估风险——与
  // positionHealth 的口径保持一致
  const sizingStop = activeStop;
  const stopLossPct = referenceEntry && sizingStop && referenceEntry > sizingStop
    ? ((referenceEntry - sizingStop) / referenceEntry) * 100
    : null;
  const riskBudgetPct = review.risk_budget_pct ?? 0.5;
  const baseSizingLimitPct = isEntryAction && tomorrowPlan
    ? Math.min(singlePositionLimitPct, tomorrowPlan.max_position_pct)
    : singlePositionLimitPct;
  const sizingLimitPct = isEntryAction && hasEntryGate
    ? Math.min(baseSizingLimitPct, Math.max(0, entryGate.cap_pct))
    : baseSizingLimitPct;
  // 建议仓位基数=账户/单元本金（2026-09-18 二轮审查 P1）：此前一旦有持仓，
  // 基数取「已投入本金」(investedCapitalYuan 含本票)——持仓20%+止损3% 会
  // 算出 3.33% 而非 16.67%，且持有越少建议越少（空仓走缺省反而算对），
  // 与后端 auto_review 的 equity/unit_amount 口径相反。PortfolioRisk 未
  // 携带账户资金，恒用 unit_amount 口径（与后端 equity 未填时的兜底一致）。
  const recommendedPositionPct = stopLossPct && stopLossPct > 0
    ? Math.min((riskBudgetPct / stopLossPct) * 100, sizingLimitPct)
    : null;
  const positionCapReason = isEntryAction && sizingLimitPct === 0
    ? (hasEntryGate ? entryGate.reasons?.[0] : null)
      ?? market?.tomorrow_plan?.permission_reasons?.[0]
      ?? "明日权限为禁止新开仓"
    : hasEntryGate && entryGate.cap_pct < basePositionLimitPct && entryGate.reasons?.length
      ? `服务端情绪子闸限仓 ${entryGate.cap_pct}%：${entryGate.reasons.join("；")}`
      : null;
  const estimatedLossYuan = stopLossPct != null && currentCapitalYuan > 0
    ? currentCapitalYuan * stopLossPct / 100
    : null;
  const holdingTradingDays = countHoldingTradingDays(kline, review.entry_date, quote?.trade_date);
  const maxHoldingDays = Math.max(review.max_holding_days || 2, 1);

  const addIssue = (issue: DisciplineIssue) => issues.push(issue);

  if (isHolding && currentPositionPct > singlePositionLimitPct + 0.01) {
    addIssue({
      code: "single_position_over_limit",
      severity: "block",
      title: "单票仓位超过环境上限",
      detail: `当前单票仓位 ${currentPositionPct.toFixed(0)}%，${phase}建议不超过 ${singlePositionLimitPct}%。`,
    });
  }

  if (isEntryAction && entryGateBlocked) {
    addIssue({
      code: "server_entry_gate_closed",
      severity: "block",
      title: "服务端开仓闸已关闭",
      detail: entryGate?.reasons?.join("；") || "当前权限或情绪周期闸门禁止新开仓。",
    });
  } else if (isEntryAction && tomorrowPlan && ["forbidden", "observe"].includes(tomorrowPlan.permission)) {
    addIssue({
      code: "tomorrow_gate_closed",
      severity: "block",
      title: tomorrowPlan.label,
      detail: `今日收盘数据给出的明日总策略是“${tomorrowPlan.primary_action}”，新增仓位上限为0。`,
    });
  } else if (phase === "退潮期" && isEntryAction) {
    addIssue({
      code: "entry_in_risk_off",
      severity: "block",
      title: "退潮期禁止主动开仓",
      detail: "当前只允许观察、减仓或清仓，等待市场重新证明强度。",
    });
  }

  if (isEntryAction && portfolioRisk.blockNewPositions) {
    addIssue({
      code: "account_risk_gate_closed",
      severity: "block",
      title: "账户风险闸门已关闭",
      detail: portfolioRisk.blockers.join("；"),
    });
  }

  if (isHolding && review.logic_status === "invalid" && !["reduce", "sell"].includes(action)) {
    addIssue({
      code: "invalid_logic_not_exiting",
      severity: "block",
      title: "逻辑失效却没有退出",
      detail: "明日动作应为减仓或清仓，不能继续观察、持有或加仓。",
    });
  } else if (!isHolding && review.logic_status === "invalid" && isEntryAction) {
    addIssue({
      code: "invalid_logic_not_exiting",
      severity: "block",
      title: "逻辑已失效，禁止开仓",
      detail: "观察标的逻辑失效时只允许回避观察，不能买入或加仓。",
    });
  }

  if (review.logic_status === "weakened" && action === "add") {
    addIssue({
      code: "add_on_weakened_logic",
      severity: "block",
      title: "逻辑变弱时禁止加仓",
      detail: "加仓只能发生在原逻辑有效且价格确认之后。",
    });
  }

  const entryDateText = (review.entry_date || "").trim();
  const hasValidEntryDate = /^\d{4}-\d{2}-\d{2}$/.test(entryDateText)
    && (!review.review_date || entryDateText <= review.review_date);
  if (isHolding) {
    // 2026-12-09 拍板（Wave 0 纪律对齐）：后端 _validate_holding_discipline 对缺有效入场日期
    // 一律 400（fail-closed，仅放行 reduce/sell）；前端同步升为 block，消灭前端放行后端拒单撕裂
    if (!hasValidEntryDate) {
      addIssue({
        code: "missing_entry_date",
        severity: "block",
        title: "缺少有效入场日期",
        detail: "持仓须填写不晚于复盘日的入场日期，否则无法核验时间止损，只允许减仓或清仓。",
      });
    }
    if (cost == null || cost <= 0) {
      addIssue({ code: "missing_cost", severity: "block", title: "缺少有效成本价", detail: "持仓风险和最终 R 无法计算。" });
    }
    if ((review.current_position ?? 0) <= 0) {
      addIssue({ code: "missing_position", severity: "warning", title: "缺少单票仓位", detail: `请按${(positionUnitAmount / 10000).toFixed(0)}万元等于100%的口径填写。` });
    }
    if (!activeStop) {
      addIssue({ code: "missing_stop", severity: "block", title: "持仓没有防守价", detail: "横盘交易必须同时具备价格止损。" });
    }
  }

  if (review.initial_stop_price != null && cost != null && review.initial_stop_price >= cost) {
    addIssue({
      code: "invalid_initial_stop",
      severity: "warning",
      title: "初始止损位置无效",
      detail: "多头交易的初始止损应低于入场成本；盈利后的移动止损请填在当前防守价。",
    });
  }

  if ((review.stop_price || 0) > 0 && (review.initial_stop_price || 0) > 0 && review.stop_price! < review.initial_stop_price!) {
    addIssue({
      code: "stop_widened",
      severity: "block",
      title: "防守价被向下放宽",
      detail: "当前防守价只能上移或保持，不能低于买入时的初始止损。",
    });
  }

  if (stopLossPct != null && stopLossPct > 5) {
    addIssue({
      code: "stop_over_five_pct",
      severity: "block",
      title: "价格止损超过5%",
      detail: `当前止损距离为 ${stopLossPct.toFixed(2)}%，超过计划中的最大亏损边界。`,
    });
  }

  if (isHolding && sessionStop != null && open != null && open <= sessionStop) {
    addIssue({
      code: "gap_below_stop",
      severity: "block",
      title: "开盘已经跳空越过防守价",
      detail: `开盘 ${open.toFixed(3)}，防守价 ${sessionStop.toFixed(3)}，实际损失可能超过计划，按可成交价格优先退出。`,
    });
  } else if (isHolding && sessionStop != null && low != null && low <= sessionStop) {
    addIssue({
      code: "intraday_stop_touched",
      severity: "block",
      title: "盘中已经触发防守价",
      detail: `最低 ${low.toFixed(3)}，防守价 ${sessionStop.toFixed(3)}；即使收盘拉回，也应按条件单纪律处理。`,
    });
  }

  if (close != null && sessionStop != null && close <= sessionStop && isHolding) {
    addIssue({
      code: "stop_breached",
      severity: "block",
      title: "收盘已经跌破防守价",
      detail: `收盘 ${close.toFixed(3)}，防守价 ${sessionStop.toFixed(3)}，下一动作应退出。`,
    });
  }

  if (isHolding && close != null && cost != null && close <= cost * 0.95) {
    addIssue({
      code: "five_pct_loss_triggered",
      severity: "block",
      title: "亏损已经达到5%",
      detail: `成本 ${cost.toFixed(3)}，收盘 ${close.toFixed(3)}，触发最大价格止损。`,
    });
  }

  if (isHolding && holdingTradingDays != null && holdingTradingDays >= maxHoldingDays && close != null && cost != null && close <= cost) {
    addIssue({
      code: "time_stop_triggered",
      severity: "block",
      title: `${maxHoldingDays}个交易日未证明买点`,
      detail: `已经持有 ${holdingTradingDays} 个交易日且未站上成本，触发时间止损。`,
    });
  }

  if (action === "add") {
    if (review.logic_status !== "valid") {
      addIssue({ code: "add_without_valid_logic", severity: "block", title: "加仓条件不完整", detail: "只有逻辑仍然有效时才允许加仓。" });
    }
    if (close != null && cost != null && close < cost) {
      addIssue({ code: "average_down", severity: "block", title: "正在向下补仓", detail: "当前价格仍低于成本，应等待止跌确认，而不是摊低成本。" });
    }
    if ((review.trigger_price ?? 0) <= 0 || !review.trigger_condition?.trim()) {
      addIssue({ code: "missing_add_trigger", severity: "block", title: "缺少加仓触发条件", detail: "请同时填写触发价和确认条件。" });
    }
    if ((review.planned_position ?? 0) <= (review.current_position ?? 0)) {
      addIssue({ code: "invalid_add_position", severity: "warning", title: "加仓后仓位不明确", detail: "目标单票仓位应高于当前单票仓位。" });
    }
  }

  if (action === "buy") {
    if (!review.setup_type?.trim()) {
      addIssue({ code: "missing_setup", severity: "warning", title: "缺少交易模式", detail: "请明确这是回踩确认、超跌反转还是平台突破。" });
    }
    if ((review.trigger_price ?? 0) <= 0 || !review.trigger_condition?.trim()) {
      addIssue({ code: "missing_entry_trigger", severity: "block", title: "买点没有确认条件", detail: "必须填写触发价以及价格如何证明买点成立。" });
    }
    if (!activeStop) {
      addIssue({ code: "entry_without_stop", severity: "block", title: "计划买入但没有止损", detail: "先定义错在哪里，再决定买多少。" });
    }
  }

  if (isEntryAction && (review.planned_position ?? 0) <= 0) {
    addIssue({ code: "missing_planned_position", severity: "block", title: "缺少目标仓位", detail: "买入或加仓前必须确定单票仓位。" });
  }

  if (recommendedPositionPct != null && (review.planned_position ?? 0) > recommendedPositionPct + 0.01) {
    addIssue({
      code: "position_over_risk_budget",
      severity: "block",
      title: "计划仓位超过单笔风险预算",
      detail: `按 ${riskBudgetPct.toFixed(2)}% 风险预算和当前止损距离，建议不超过 ${recommendedPositionPct.toFixed(1)}%。`,
    });
  }

  if (review.position_status === "watch" && ["hold", "reduce", "sell"].includes(action)) {
    addIssue({ code: "action_status_mismatch", severity: "warning", title: "状态与动作不一致", detail: "观察标的不应选择持有、减仓或清仓。" });
  }

  if (review.position_status === "exited" && (!review.exit_date || (review.exit_price ?? 0) <= 0 || !review.exit_reason)) {
    addIssue({ code: "incomplete_exit", severity: "block", title: "退出结算不完整", detail: "请填写卖出日期、卖出价和退出原因。" });
  }

  const issueCodes = new Set(issues.map((item) => item.code));
  const forcedExit = [
    "gap_below_stop", "intraday_stop_touched", "stop_breached", "five_pct_loss_triggered", "time_stop_triggered",
  ].some((code) => issueCodes.has(code));
  const blockedActions = new Set<NextAction>();
  if (
    phase === "退潮期"
    || entryGateBlocked
    || portfolioRisk.blockNewPositions
    || (tomorrowPlan && ["forbidden", "observe"].includes(tomorrowPlan.permission))
  ) {
    blockedActions.add("buy");
    blockedActions.add("add");
  }
  if (review.logic_status === "weakened") blockedActions.add("add");
  if (isHolding && issues.some((item) => item.severity === "block")) {
    blockedActions.add("observe");
    blockedActions.add("buy");
    blockedActions.add("add");
    blockedActions.add("hold");
  }
  if (review.logic_status === "invalid" || forcedExit) {
    blockedActions.add("buy");
    blockedActions.add("add");
    blockedActions.add("hold");
    // 观察票逻辑失效的合理动作是 observe（回避+跟踪）；只有持仓才必须
    // 减/清——不区分持仓状态会把观察票死锁成毫无意义的减仓/清仓
    if (review.position_status === "holding") {
      blockedActions.add("observe");
    }
  }
  // 开/加仓计划的 block 级缺口（2026-09-23 全板块审查 P1-E）：此前这些
  // issue 只展示不锁动作——观察票选「买入」不填触发价/止损时 issues 有
  // block 但 blockedActions 为空，前后端闸门都不拦，与表单「禁止项不能
  // 通过备注绕过」的承诺矛盾。凡阻断开仓计划的 block 一律锁 buy+add：
  // entry_without_stop / missing_entry_trigger / missing_add_trigger /
  // missing_planned_position / position_over_risk_budget / stop_over_five_pct /
  // stop_widened / average_down / invalid_logic_not_exiting
  if (issueCodes.has("entry_without_stop")
    || issueCodes.has("missing_entry_trigger")
    || issueCodes.has("missing_add_trigger")
    || issueCodes.has("missing_planned_position")
    || issueCodes.has("position_over_risk_budget")
    || issueCodes.has("stop_over_five_pct")
    || issueCodes.has("stop_widened")
    || issueCodes.has("average_down")
    || issueCodes.has("invalid_logic_not_exiting")) {
    blockedActions.add("buy");
    blockedActions.add("add");
  }
  let recommendation: DisciplineAssessment["recommendation"];

  if (review.position_status === "exited") {
    recommendation = {
      action: "observe",
      label: "完成结算",
      detail: "补齐退出原因、执行评分和 R，结束这笔交易。",
      tone: "neutral",
    };
  } else if (isHolding && (review.logic_status === "invalid" || forcedExit)) {
    recommendation = {
      action: "sell",
      label: "清仓",
      detail: "已经触发逻辑、价格或时间止损，下一可交易时点按计划退出，不再等待反弹。",
      tone: "danger",
    };
  } else if (!isHolding && review.logic_status === "invalid") {
    recommendation = {
      action: "observe",
      label: "回避观察",
      detail: "观察标的逻辑已失效，保持回避，不主动开仓。",
      tone: "warning",
    };
  } else if (review.logic_status === "weakened") {
    recommendation = {
      action: "reduce",
      label: "减仓",
      detail: "持仓逻辑已经变弱，先降低风险，剩余仓位严格守防守价。",
      tone: "warning",
    };
  } else if (isHolding && currentPositionPct > singlePositionLimitPct + 0.01) {
    recommendation = {
      action: "reduce",
      label: "降低单票仓位",
      detail: `当前约投入 ${(currentCapitalYuan / 10000).toFixed(1)}万元，先降至${phase}单票上限 ${singlePositionLimitPct}%。`,
      tone: "warning",
    };
  } else if (isHolding && !activeStop) {
    recommendation = {
      action: "reduce",
      label: "先补防守价或减仓",
      detail: "没有有效防守价之前服务端仅放行减仓或清仓；请先补齐防守价。",
      tone: "warning",
    };
  } else if (isHolding && issueCodes.has("missing_entry_date")) {
    recommendation = {
      action: "reduce",
      label: "先补入场日期或减仓",
      detail: "缺少有效入场日期时服务端仅放行减仓或清仓；请先补填入场日期，或选择减仓/清仓。",
      tone: "warning",
    };
  } else if (!isHolding && tomorrowPlan && ["forbidden", "observe"].includes(tomorrowPlan.permission)) {
    recommendation = {
      action: "observe",
      label: tomorrowPlan.label,
      detail: `明日总策略：${tomorrowPlan.primary_action}。等待下一次收盘数据重新评估。`,
      tone: tomorrowPlan.permission === "forbidden" ? "danger" : "neutral",
    };
  } else if (phase === "退潮期") {
    recommendation = isHolding
      ? {
          action: "hold",
          label: "持有但不加仓",
          detail: "退潮期只守原计划；跌破防守价立即执行，不扩大风险。",
          tone: "warning",
        }
      : {
          action: "observe",
          label: "空仓等待",
          detail: "退潮期不主动开仓，等待市场重新进入混沌期或修复期。",
          tone: "neutral",
        };
  } else if (isHolding) {
    recommendation = {
      action: "hold",
      label: "按计划持有",
      detail: "逻辑仍有效且未触发止损，继续观察并保持原防守价。",
      tone: "neutral",
    };
  } else if (isEntryAction && issues.every((item) => item.severity !== "block")) {
    recommendation = {
      action,
      label: action === "add" ? "等待加仓触发" : "等待买入触发",
      detail: "只在触发价与确认条件同时满足后执行，不提前抢跑。",
      tone: "neutral",
    };
  } else {
    recommendation = {
      action: "observe",
      label: "继续观察",
      detail: "当前没有符合纪律的主动交易动作。",
      tone: "neutral",
    };
  }

  return {
    marketPhase: phase,
    singlePositionLimitPct,
    totalCapitalYuan,
    currentCapitalYuan,
    estimatedLossYuan,
    holdingTradingDays,
    stopLossPct,
    recommendedPositionPct,
    positionCapReason,
    issues,
    blockingCount: issues.filter((item) => item.severity === "block").length,
    blockedActions: [...blockedActions],
    recommendation,
  };
}
