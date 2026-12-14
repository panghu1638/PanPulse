import type { EntryGateResponse } from "@/lib/api";
import { exposureLimitFor, type PortfolioRiskSummary } from "@/lib/portfolioRisk";
import {
  buildEntryGateViewModel,
  type EntryGateViewModel,
} from "@/components/market-heat/trust/EntryGatePreviewCard";
import type {
  HoldingSectorAlert,
  MarketOverview,
  MarketVerdictResponse,
  ReviewPoolItem,
  RiskSettings,
} from "@/types";

export type ReviewHudRedLineLevel = "unavailable" | "blocked" | "warning" | "normal";

export interface ReviewHudMainlineChip {
  name: string;
  fiveDayNetYi: number | null;
  memberCount: number;
  members: string[];
}

export interface DynamicMindsetGroup {
  title: string;
  hint: string;
  items: string[];
}

export interface ReviewHudModel {
  entryGateVm: EntryGateViewModel;
  redLineLevel: ReviewHudRedLineLevel;
  redLineAlerts: string[];
  phaseLabel: string;
  postureLabel: string;
  mainlines: ReviewHudMainlineChip[];
  holdingCount: number;
  missingStopCount: number;
  unconfirmedOrderCount: number;
  breachedStopCount: number;
  riskyHoldingAlertCount: number;
  riskyHoldingNames: string[];
  poolTotal: number;
  poolDone: number;
  singleCapPct: number;
  dailyLossLimitPct: number;
  mindsetGroups: DynamicMindsetGroup[];
}

/**
 * 动态盘前心态自检（10 项，严格与 parseStoredMindsetChecks 长度一致以复用按日 localStorage 持久化）：
 * 仓位上限/止损红线/日亏熔断均由真源参数注入，消灭旧 DailyDecisionBriefing 硬编码 3%/30%/1.5% 与纪律引擎打架。
 */
export function buildDynamicMindsetGroups({
  singleCapPct,
  dailyLossLimitPct,
}: {
  singleCapPct: number;
  dailyLossLimitPct: number;
}): DynamicMindsetGroup[] {
  const capText = singleCapPct <= 0
    ? "服务端开仓闸禁开（新增仓位 0%，只减不加）"
    : `单票仓位 ≤ ${singleCapPct.toFixed(0)}%（服务端情绪子闸上限）`;
  return [
    {
      title: "买入条件 ABC",
      hint: "全勾才进场，否则空仓",
      items: [
        "A · 目标板块处于当日确认主线或资金前排",
        "B · 标的身位清晰且非缩量跟风",
        "C · 买点具可成交触发价（不追一字/情绪顶）",
      ],
    },
    {
      title: "仓位与硬红线",
      hint: "与服务端纪律闸同源",
      items: [
        "防守价已写死（具体价格，只上移不下调）",
        "单笔价格止损 ≤ 5%（与服务端红线一致）",
        capText,
        `当日亏损达 -${dailyLossLimitPct.toFixed(1)}% 立即停手熔断`,
      ],
    },
    {
      title: "执行纪律",
      hint: "机械执行，不临盘改口径",
      items: [
        "9:30-9:45 先看承接与竞价核验，不盲目抢跑",
        "计划外的票不临时开仓，不向下补仓摊成本",
        "破防守价或触发时间止损无条件执行",
      ],
    },
  ];
}

/**
 * 个股复盘顶部紧凑战术 HUD 纯函数模型（2026-12-09 Wave 1）：
 * 复用盘面总览同源 buildEntryGateViewModel，遵循宪法 fail-closed 红线优先级：
 * 1. unavailable：开仓闸不可用/缺档（非首帧 loading）
 * 2. blocked：开仓闸禁开、持仓破防守价、或持仓缺防守价
 * 3. warning：持仓未确认券商条件单、或持仓命中资金撤退板块
 * 4. normal：无红线，单行紧凑展示
 */
export function buildReviewHudModel({
  market,
  marketVerdict,
  entryGate,
  entryGateLoading,
  entryGateError,
  portfolioRisk,
  holdingSectorAlerts,
  pool,
  riskSettings,
}: {
  market: MarketOverview | null;
  marketVerdict: MarketVerdictResponse | null;
  entryGate: EntryGateResponse | null;
  entryGateLoading: boolean;
  entryGateError: string;
  portfolioRisk: PortfolioRiskSummary;
  holdingSectorAlerts: HoldingSectorAlert[];
  pool: ReviewPoolItem[];
  riskSettings?: RiskSettings | null;
}): ReviewHudModel {
  const entryGateVm = buildEntryGateViewModel(entryGate, entryGateLoading, entryGateError);
  const baseCap = exposureLimitFor(market?.suggested_emotion);
  const singleCapPct = !entryGateVm.unavailable && entryGate
    ? Math.max(0, Math.min(baseCap, entryGate.cap_pct))
    : entryGateVm.unavailable
      ? 0
      : Math.min(baseCap, market?.tomorrow_plan?.max_position_pct ?? baseCap);
  const dailyLossLimitPct = riskSettings?.daily_loss_limit_pct && riskSettings.daily_loss_limit_pct > 0
    ? riskSettings.daily_loss_limit_pct
    : 2;

  const riskyAlerts = (holdingSectorAlerts || []).filter(
    (alert) => alert.validation_group === "avoid" || alert.etf_net_inflow_yi < 0,
  );
  const riskyHoldingNames = riskyAlerts.map((a) => `${a.name || a.symbol}(${a.signal_label})`);

  const redLineAlerts: string[] = [];
  if (entryGateVm.unavailable && !entryGateLoading) {
    redLineAlerts.push(entryGateVm.noteText || "服务端开仓闸不可用（按不可开仓处理）");
  } else if (entryGateVm.blocked) {
    const reason = entryGateVm.reasons[0] || "服务端开仓闸禁止新开仓";
    redLineAlerts.push(`开仓闸禁开：${reason}`);
  }
  if (portfolioRisk.breachedStopCount > 0) {
    redLineAlerts.push(`${portfolioRisk.breachedStopCount} 只持仓已破防守价，优先机械退出`);
  }
  if (portfolioRisk.missingStopCount > 0) {
    redLineAlerts.push(`${portfolioRisk.missingStopCount} 只持仓缺少防守价`);
  }
  if (portfolioRisk.unconfirmedStopOrderCount > 0) {
    redLineAlerts.push(`${portfolioRisk.unconfirmedStopOrderCount} 只持仓未确认券商止损条件单`);
  }
  if (riskyAlerts.length > 0) {
    redLineAlerts.push(`持仓板块资金撤退：${riskyHoldingNames.slice(0, 3).join("、")}`);
  }

  let redLineLevel: ReviewHudRedLineLevel = "normal";
  if (entryGateVm.unavailable && !entryGateLoading) {
    redLineLevel = "unavailable";
  } else if (
    entryGateVm.blocked
    || portfolioRisk.breachedStopCount > 0
    || portfolioRisk.missingStopCount > 0
  ) {
    redLineLevel = "blocked";
  } else if (portfolioRisk.unconfirmedStopOrderCount > 0 || riskyAlerts.length > 0) {
    redLineLevel = "warning";
  }

  const confirmedMainlines = (market?.confirmed_mainlines || []).map((m) => ({
    name: m.name,
    fiveDayNetYi: m.five_day_net_yi ?? null,
    memberCount: m.member_count || (m.members?.length ?? 1),
    members: m.members || [],
  }));
  const fallbackMainlines: ReviewHudMainlineChip[] = confirmedMainlines.length > 0
    ? confirmedMainlines
    : (market?.strong_industries || []).slice(0, 3).map((item) => ({
        name: typeof item === "string" ? item : item.name,
        fiveDayNetYi: null,
        memberCount: 1,
        members: [],
      }));

  const poolTotal = pool.length;
  const poolDone = pool.filter((item) => item.status === "done").length;

  return {
    entryGateVm,
    redLineLevel,
    redLineAlerts,
    phaseLabel: marketVerdict?.phase_label || market?.suggested_emotion || "待读盘面",
    postureLabel: marketVerdict?.posture || market?.tomorrow_plan?.label || "",
    mainlines: fallbackMainlines.slice(0, 4),
    holdingCount: portfolioRisk.holdingCount,
    missingStopCount: portfolioRisk.missingStopCount,
    unconfirmedOrderCount: portfolioRisk.unconfirmedStopOrderCount,
    breachedStopCount: portfolioRisk.breachedStopCount,
    riskyHoldingAlertCount: riskyAlerts.length,
    riskyHoldingNames,
    poolTotal,
    poolDone,
    singleCapPct,
    dailyLossLimitPct,
    mindsetGroups: buildDynamicMindsetGroups({ singleCapPct, dailyLossLimitPct }),
  };
}
