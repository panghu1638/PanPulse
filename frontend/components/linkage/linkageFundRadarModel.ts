/** 联动雷达（盘面资金 × 板块资金 × 个股资金）展示模型。
 *
 * 类型契约在 types/index.ts（LinkageFundRadarResponse 等），与
 * backend/linkage_fund_radar.py（冻结版 PRD 2026-11-02）一一对应。
 * 金额单位为元（后端契约），本层负责格式化为 亿/万亿；
 * 比率为小数（up_ratio 0.88 = 88%）。
 * 缺数据纪律：字段 null → 渲染「缺数据」，绝不渲染成 0 或「完整」。
 */
import type {
  LinkageScoreItem,
} from "@/types";

/** 元 → 亿（一位小数）；万亿级（≥1万亿）显示 x.xx 万亿。 */
export function formatAmountYuan(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "缺数据";
  if (Math.abs(value) >= 1e12) return `${(value / 1e12).toFixed(2)}万亿`;
  return `${(value / 1e8).toFixed(value !== 0 && Math.abs(value) < 1e9 ? 2 : 1)}亿`;
}

/** 百分数字段（change_pct：3.42 → +3.42%）。 */
export function formatPct(value: number | null | undefined, digits = 2): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "缺数据";
  const text = value.toFixed(digits);
  return value > 0 ? `+${text}%` : `${text}%`;
}

/** 小数比率（inflow_to_turnover 0.086 → 8.60%）。 */
export function formatRatio(value: number | null | undefined, digits = 2): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "缺数据";
  return `${(value * 100).toFixed(digits)}%`;
}

export function formatCount(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "缺数据";
  return String(value);
}

export function formatScore(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "缺数据";
  return value.toFixed(1);
}

/** 六态状态 → 展示类名（进攻态暖色、异常态冷/警示色、观察中性灰）。 */
export function sectorStateClass(state: string | null | undefined): string {
  switch (state) {
    case "加速":
      return "lfr-state-accel";
    case "扩散":
      return "lfr-state-diffuse";
    case "启动":
      return "lfr-state-launch";
    case "背离":
      return "lfr-state-diverge";
    case "拥挤":
      return "lfr-state-crowd";
    case "退潮":
      return "lfr-state-ebb";
    default:
      return "lfr-state-watch";
  }
}

export function stockStateClass(state: string | null | undefined): string {
  switch (state) {
    case "核心共振":
      return "lfr-state-accel";
    case "跟随确认":
      return "lfr-state-diffuse";
    case "独走":
      return "lfr-state-launch";
    case "资金背离":
      return "lfr-state-diverge";
    case "高位滞涨":
      return "lfr-state-crowd";
    case "退潮":
      return "lfr-state-ebb";
    default:
      return "lfr-state-watch";
  }
}

/** 分项悬停摘要：「主力净流入强度(25%) 90分」/「缺数据」。 */
export function breakdownSummary(items: LinkageScoreItem[] | undefined | null): string {
  if (!items || items.length === 0) return "无分项";
  return items
    .map((item) => {
      if (item.status === "missing" || item.score === null) {
        return `${item.label}(${Math.round(item.weight * 100)}%) 缺数据`;
      }
      return `${item.label}(${Math.round(item.weight * 100)}%) ${item.score.toFixed(0)}分`;
    })
    .join(" · ");
}

/** 总分展示口径：实得分 / 有效权重上限（缺数据不摊权重）。 */
export function scoreWithCeiling(row: { total_score: number | null; effective_weight: number }): string {
  if (row.total_score === null || row.total_score === undefined) return "缺数据";
  return `${row.total_score.toFixed(1)} / 上限${Math.round(row.effective_weight * 100)}%`;
}

