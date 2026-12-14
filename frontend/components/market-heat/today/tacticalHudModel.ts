import type { EntryGateResponse } from "@/lib/api";
import { buildLiveHighRisk, indexRegimeBadge, type LiveHighRiskStock } from "@/lib/openingDashboard";
import type {
  HoldingSectorAlert,
  MarketGpsResponse,
  MarketLimitStock,
  MarketOverview,
  MarketVerdictResponse,
  StyleIndexComparison,
} from "@/types";
import type { MainlineBattleCard } from "../mainlineBattleModel";
import { buildMarketReadout, signed } from "../shared";
import { buildEntryGateViewModel, type EntryGateViewModel } from "../trust/EntryGatePreviewCard";
import { buildDayDelta } from "./DayDeltaStrip";
import { buildHoldingExposureRows, type HoldingExposureRow } from "./HoldingExposureCard";
import { buildMarginLeverageKpi } from "./marginLeverageKpi";

export type HudRedLineLevel = "unavailable" | "blocked" | "warning" | "normal";
export type Ma20Status = "above" | "below" | "missing";

export interface HudKpiCell {
  key: string;
  label: string;
  value: string;
  sub: string;
  tone: "up" | "down" | "warn" | "neutral";
  title?: string;
}

export interface TacticalHudModel {
  redLineLevel: HudRedLineLevel;
  redLineAlerts: string[];
  entryGateVm: EntryGateViewModel;
  holdingRows: HoldingExposureRow[];
  riskyHoldingCount: number;
  highRiskStocks: LiveHighRiskStock[];
  dayDeltaItems: string[];
  dayDeltaReady: boolean;
  shIndex: StyleIndexComparison | null;
  ma20Status: Ma20Status;
  ma20SummaryValue: string;
  ma20SummarySub: string;
  ma20Title: string;
  permissionLabel: string;
  permissionKey: string;
  achievedGates: number;
  totalGates: number;
  kpis: HudKpiCell[];
}

const PERMISSION_LABELS: Record<string, string> = {
  forbidden: "禁止新开仓",
  observe: "只观察",
  trial: "小仓试错",
  normal: "正常试仓",
};

export function formatPermissionLabel(permission: string | null | undefined): string {
  if (!permission) return "";
  return PERMISSION_LABELS[permission] || permission;
}

function shortIndexName(name: string): string {
  if (name.includes("上证")) return "上证";
  if (name.includes("300")) return "300";
  if (name.includes("500")) return "500";
  if (name.includes("1000")) return "1000";
  if (name.includes("创业")) return "创指";
  if (name.includes("科创")) return "科创";
  return name.replace("指数", "").replace("成指", "成");
}

function findShanghaiIndex(indexes: StyleIndexComparison[]): StyleIndexComparison | null {
  return (
    indexes.find((item) => item.ts_code === "000001.SH" || item.name.includes("上证"))
    || indexes[0]
    || null
  );
}

/**
 * 01 紧凑战术 HUD 纯函数视图模型（2026-12-09 Wave 1）：
 *
 * 纪律宪法红线优先级（fail-closed）：
 * 1. unavailable：开仓闸接口失败/缺档（非首帧 loading）→ 最高优先级警报，绝不伪装成可开仓或普通限仓 0%；
 * 2. blocked：服务端开仓闸禁开（cap_pct<=0 / permission=blocked）或判词禁止新开仓；
 * 3. warning：上证跌破 MA20、上证 MA20 缺档（不默许为站上）、持仓命中退潮/分歧风险阶段、或高危断板警示；
 * 4. normal：无红线，保持 ~175px 紧凑战术带。
 */
export function buildTacticalHudModel({
  data,
  verdict,
  readout,
  gps,
  entryGate,
  entryGateLoading,
  entryGateError,
  holdingAlerts,
  mainlineBattleCards,
  upStocks,
  premiumTrend5d,
}: {
  data: MarketOverview;
  verdict: MarketVerdictResponse | null;
  readout: ReturnType<typeof buildMarketReadout>;
  gps: MarketGpsResponse | null;
  entryGate: EntryGateResponse | null;
  entryGateLoading: boolean;
  entryGateError: string;
  holdingAlerts?: HoldingSectorAlert[];
  mainlineBattleCards: MainlineBattleCard[];
  upStocks: MarketLimitStock[];
  premiumTrend5d: Array<number | null>;
}): TacticalHudModel {
  const entryGateVm = buildEntryGateViewModel(entryGate, entryGateLoading, entryGateError);
  const holdingRows = buildHoldingExposureRows(holdingAlerts ?? [], mainlineBattleCards);
  const riskyHoldingCount = holdingRows.filter((row) => row.risky).length;
  const highRiskStocks = buildLiveHighRisk(upStocks);
  const dayDeltaItems = buildDayDelta({ gps, verdict, cards: mainlineBattleCards });
  const dayDeltaReady = gps != null && verdict != null;

  const indexes = data.style_indexes || [];
  const shIndex = findShanghaiIndex(indexes);
  const hasShMa20 = shIndex != null && shIndex.above_ma20 != null && shIndex.pct_vs_ma20 != null;
  const ma20Status: Ma20Status = !hasShMa20
    ? "missing"
    : shIndex!.above_ma20
      ? "above"
      : "below";

  const ma20SummaryValue = !shIndex
    ? "指数缺档"
    : !hasShMa20
      ? `${shIndex.name} MA20缺档`
      : `${shIndex.name}${shIndex.above_ma20 ? "站上" : "破位"} ${signed(shIndex.pct_vs_ma20, 1)}`;
  const ma20SummarySub = indexes.length > 0
    ? indexes
      .slice(0, 3)
      .map((item) => {
        const mark = item.above_ma20 == null ? "?" : item.above_ma20 ? "↑" : "↓";
        return `${shortIndexName(item.name)}${mark}${signed(item.pct_chg, 1)}`;
      })
      .join(" ")
    : "MA20 均线数据未就绪（不按站上放行）";
  const ma20Title = indexes.length > 0
    ? indexes
      .map((item) => `${item.name} 收${item.close != null ? item.close.toFixed(0) : "—"} (${signed(item.pct_chg)}) ${indexRegimeBadge(item)}`)
      .join(" ｜ ")
    : "指数 MA20 数据缺失";

  const redLineAlerts: string[] = [];
  const gateFailed = !entryGateLoading && entryGateVm.unavailable;
  const verdictForbidden = verdict?.effective_permission === "forbidden";

  if (gateFailed) {
    redLineAlerts.push(`服务端开仓闸不可用（${entryGateVm.noteText}），fail-closed 按禁止新开仓处理`);
  } else if (entryGateVm.blocked || verdictForbidden) {
    const reasonText = entryGateVm.reasons.length > 0
      ? `：${entryGateVm.reasons.slice(0, 2).join("；")}`
      : "";
    redLineAlerts.push(`触发开仓禁止红线（闸上限 ${entryGateVm.capText}）${reasonText}`);
  }

  if (riskyHoldingCount > 0) {
    const names = holdingRows.filter((row) => row.risky).map((row) => row.name).slice(0, 3).join("、");
    redLineAlerts.push(`持仓风险预警：${riskyHoldingCount} 只处于退潮/分歧板块（${names}）`);
  }

  if (ma20Status === "below") {
    redLineAlerts.push(`趋势红线：${shIndex!.name} 位于 MA20 下方（${signed(shIndex!.pct_vs_ma20, 1)}），未解锁前严控仓位`);
  } else if (ma20Status === "missing" && indexes.length > 0) {
    redLineAlerts.push("指数 MA20 口径缺档（不默认按站上放行）");
  }

  if (readout.repairFailed) {
    redLineAlerts.push("修复失败警示：亏钱效应或跌停风险未收敛，防止情绪二次下杀");
  }

  const redLineLevel: HudRedLineLevel = gateFailed
    ? "unavailable"
    : (entryGateVm.blocked || verdictForbidden)
      ? "blocked"
      : redLineAlerts.length > 0
        ? "warning"
        : "normal";

  const lowVolumeStrongBreadth = data.amount_trend === "缩量"
    && data.amount_percentile != null
    && data.amount_percentile <= 20
    && (data.breadth_state === "strong" || data.breadth_state === "positive");
  const relay = data.short_term_relay;
  const marginLeverageKpi = buildMarginLeverageKpi(data.margin_leverage_risk);

  const kpis: HudKpiCell[] = [
    {
      key: "breadth",
      label: "赚钱效应",
      value: `${data.breadth_state_label} ${data.up}↑`,
      sub: `跌${data.down} · 跌比${data.down_ratio.toFixed(0)}%${lowVolumeStrongBreadth ? " · 缩量" : ""}`,
      tone: lowVolumeStrongBreadth
        ? "warn"
        : data.breadth_state === "extremely_weak" || data.breadth_state === "weak"
          ? "down"
          : data.breadth_state === "strong" || data.breadth_state === "positive"
            ? "up"
            : "neutral",
      title: `${data.breadth_source_label || ""} · 上涨${data.up} / 下跌${data.down}（下跌占比${data.down_ratio.toFixed(1)}%）`,
    },
    {
      key: "limit_up",
      label: "涨停 / 晋级",
      value: `${data.limit_up}家`,
      sub: `连板${relay.promoted_count ?? "--"} · 晋级${relay.promotion_rate == null ? "--" : `${relay.promotion_rate.toFixed(1)}%`}`,
      tone: relay.previous_limit_up_count != null && data.limit_up < relay.previous_limit_up_count * 0.6
        ? "down"
        : "neutral",
      title: `${data.limit_source_label || ""} · ${relay.previous_limit_up_count == null ? "昨日池缺失" : `昨${relay.previous_limit_up_count}→今${data.limit_up}`}`,
    },
    {
      key: "limit_down",
      label: "亏钱效应",
      value: `跌停 ${data.limit_down}`,
      sub: relay.previous_limit_down_count == null
        ? "昨池缺失"
        : `昨${relay.previous_limit_down_count}→今${data.limit_down} ${data.limit_down > relay.previous_limit_down_count ? "扩散" : data.limit_down < relay.previous_limit_down_count ? "收敛" : "持平"}`,
      tone: data.limit_down >= 20 || (relay.previous_limit_down_count != null && data.limit_down > relay.previous_limit_down_count)
        ? "down"
        : "neutral",
      title: data.limit_source_label || undefined,
    },
    {
      key: "premium",
      label: "连板溢价",
      value: relay.next_day_premium_pct == null ? "--" : signed(relay.next_day_premium_pct),
      sub: relay.lianban_premium_pct == null
        ? `样本${relay.premium_sample_count}只`
        : `连板${signed(relay.lianban_premium_pct)} (${relay.lianban_sample_count ?? 0})`,
      tone: relay.next_day_premium_pct == null
        ? "neutral"
        : relay.next_day_premium_pct < -2
          ? "down"
          : relay.next_day_premium_pct < 0
            ? "warn"
            : "up",
      title: `${relay.next_day_premium_pct != null && relay.next_day_premium_pct < 0 ? "昨涨停今平均负收益：打板生态冰点" : "昨涨停股今日平均涨幅"} · ${relay.lianban_premium_pct == null ? "连板股细分待积累" : `连板股 ${signed(relay.lianban_premium_pct)}（${relay.lianban_sample_count ?? 0}只）`} · 样本${relay.premium_sample_count}只 · 近5日 ${premiumTrend5d.length > 0 ? premiumTrend5d.map((v) => v == null ? "--" : signed(v, 1)).join(" / ") : "待积累"}`,
    },
    {
      key: "amount",
      label: "两市量能",
      value: `${data.amount_yi.toFixed(0)}亿`,
      sub: `${data.amount_percentile == null ? "分位待定" : `${data.amount_percentile.toFixed(0)}%位`}${data.amount_change_pct == null ? "" : ` · ${signed(data.amount_change_pct, 1)}`}`,
      tone: "neutral",
      title: `近${data.amount_reference_days || 20}日分位 · 较前日 ${data.amount_change_pct == null ? "缺失" : signed(data.amount_change_pct)}`,
    },
    {
      key: "leverage",
      label: "杠杆环境",
      value: marginLeverageKpi.value,
      sub: marginLeverageKpi.detail.split("·")[0]?.trim() || marginLeverageKpi.detail,
      tone: marginLeverageKpi.tone,
      title: `${marginLeverageKpi.detail}（${marginLeverageKpi.source}）`,
    },
    {
      key: "ma20",
      label: "指数 MA20",
      value: ma20SummaryValue,
      sub: ma20SummarySub,
      tone: ma20Status === "above" ? "up" : ma20Status === "below" ? "down" : "warn",
      title: ma20Title,
    },
  ];

  const permissionGates = verdict?.permission_gates || [];
  const achievedGates = permissionGates.filter((gate) => gate.achieved === true).length;

  return {
    redLineLevel,
    redLineAlerts,
    entryGateVm,
    holdingRows,
    riskyHoldingCount,
    highRiskStocks,
    dayDeltaItems,
    dayDeltaReady,
    shIndex,
    ma20Status,
    ma20SummaryValue,
    ma20SummarySub,
    ma20Title,
    permissionLabel: formatPermissionLabel(verdict?.effective_permission),
    permissionKey: verdict?.effective_permission || "",
    achievedGates,
    totalGates: permissionGates.length,
    kpis,
  };
}
