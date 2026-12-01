import type { MarketOverview } from "@/types";

export type MarketFundBehavior = MarketOverview["market_fund_behavior"];

export interface BroadEtfKpiView {
  value: string;
  detail: string;
  tone: "warn" | "neutral";
  source: string;
}

function yi(value: number | null | undefined): string {
  return value == null ? "--" : `${value > 0 ? "+" : ""}${value.toFixed(1)}亿`;
}

/** 份额法净申购 × 上证涨跌的中性四象限：A股宽基申赎常逆势，只描述不推断「修复」。 */
function flowVsIndex(flow: number, shPct: number | null): string {
  if (shPct == null || flow === 0) return "";
  if (shPct < 0) return flow > 0 ? "逆势申购" : "同步赎回";
  return flow > 0 ? "顺势申购" : "逢高赎回";
}

/** 宽基 ETF 资金 KPI（2026-11-04 ETF 分层）：数据后端已下发（market_fund_behavior）。
 *  宽基不进板块表；它已是后端主升期确认的阻断项之一（宽基未回流即阻断），
 *  这里只展示并如实标注，前端不参与任何闸值判定。缺档时回退到最新完整日，不伪造当日数据。 */
export function buildBroadEtfKpi(behavior: MarketFundBehavior): BroadEtfKpiView {
  // 实时源全失败回退快照时必须显性降级；仅主力源缺失（etf_only）不影响 ETF 份额本身
  const fromSnapshot = behavior.degraded_source === "snapshot";
  const source = `${fromSnapshot ? "降级·本地快照 · " : ""}计入主升期确认 · ETF份额法`;
  const items = behavior.items || [];
  if (behavior.status === "unavailable" || items.length === 0) {
    return { value: "--", detail: "宽基ETF资金暂不可用", tone: "warn", source };
  }
  const complete = [...items].reverse().find((row) => row.etf_broad_net_yi != null);
  if (!complete || complete.etf_broad_net_yi == null) {
    return { value: "当日缺档", detail: "近期份额档均缺失", tone: "warn", source };
  }
  const valid = items.filter((row) => row.etf_broad_net_yi != null);
  const sum5d = valid.reduce((total, row) => total + (row.etf_broad_net_yi as number), 0);
  const days = valid.length === items.length ? "" : `（${valid.length}/${items.length}日）`;
  const parts = [
    `权重 ${yi(complete.etf_weight_broad_net_yi)}`,
    `中小盘 ${yi(complete.etf_midsmall_broad_net_yi)}`,
    `成长 ${yi(complete.etf_growth_broad_net_yi)}`,
    `${items.length}日 ${yi(sum5d)}${days}`,
  ];
  const quadrant = flowVsIndex(complete.etf_broad_net_yi, complete.sh_pct_chg);
  if (quadrant) parts.push(quadrant);
  const isLatest = complete === items[items.length - 1];
  if (isLatest) {
    return {
      value: yi(complete.etf_broad_net_yi), detail: parts.join(" · "), tone: fromSnapshot ? "warn" : "neutral", source,
    };
  }
  return {
    value: "当日缺档",
    detail: `最新完整日 ${complete.trade_date}：宽基 ${yi(complete.etf_broad_net_yi)} · ${parts.join(" · ")}`,
    tone: "warn",
    source,
  };
}
