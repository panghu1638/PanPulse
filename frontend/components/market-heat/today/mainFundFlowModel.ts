import type { MainFundFlowDay, MainFundFlowResponse, MainFundFlowWindow } from "@/types";

/** 全市场主力资金（2026-11-13）纯函数：缺档一律显示「缺档」，绝不渲染成 0。 */
export function fmtNet(value: number | null | undefined): string {
  if (value == null || Number.isNaN(value)) return "缺档";
  return `${value >= 0 ? "+" : "-"}${Math.abs(value).toFixed(1)}亿`;
}

export function fmtAmount(value: number | null | undefined): string {
  if (value == null || Number.isNaN(value)) return "缺档";
  return `${value.toFixed(0)}亿`;
}

export function flowBanner(data: MainFundFlowResponse): { tone: "warn"; text: string } | null {
  if (data.status === "unavailable") {
    return { tone: "warn", text: `全市场主力资金暂不可用：${data.detail || "无归档"}` };
  }
  if (data.stale) {
    return { tone: "warn", text: `${data.requested_date ?? "当日"} 盘后档未发布（Tushare 约17:00），显示截至 ${data.trade_date}` };
  }
  const gaps = data.gaps?.length ?? 0;
  if (gaps > 0) {
    return { tone: "warn", text: `近60日有 ${gaps} 个缺档日，含缺档的窗口不计数` };
  }
  return null;
}

/** 近 n 日柱图：买入正柱、卖出负柱、净额折线；缺档保持 null（断柱不补零）。 */
export function flowChart(days: MainFundFlowDay[], n: number) {
  const span = days.slice(-n);
  return {
    dates: span.map((d) => d.date.slice(5)),
    buy: span.map((d) => d.main_buy),
    sell: span.map((d) => (d.main_sell == null ? null : -d.main_sell)),
    net: span.map((d) => d.main_net),
  };
}

export interface WindowRow {
  key: string;
  label: string;
  net: string;
  buy: string;
  sell: string;
  ratio: string;
  tone: "up" | "down" | "neutral";
  note: string;
}

export function windowRows(windows: Partial<Record<"7" | "20" | "60", MainFundFlowWindow>>): WindowRow[] {
  return (["7", "20", "60"] as const).flatMap((key) => {
    const w = windows[key];
    if (!w) return [];
    return [{
      key,
      label: `近${key}日`,
      net: fmtNet(w.net),
      buy: fmtAmount(w.buy),
      sell: fmtAmount(w.sell),
      ratio: w.ratio_pct == null ? "缺档" : `${w.ratio_pct >= 0 ? "+" : ""}${w.ratio_pct.toFixed(2)}%`,
      tone: w.net == null ? "neutral" : w.net >= 0 ? "up" : "down",
      note: w.gaps.length > 0 ? `${w.gaps.length} 日缺档，不计数` : "",
    }];
  });
}

export function pctileText(pctile: number | null | undefined, samples: number | undefined): string {
  if (pctile == null) return `分位样本不足（${samples ?? 0}/20日）`;
  return `近60日 ${Math.round(pctile)}% 分位`;
}
