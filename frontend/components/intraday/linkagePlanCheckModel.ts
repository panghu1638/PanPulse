/**
 * 盘中联动计划验证条 · 纯数据模型（2026-10-26 终审契约，2026-11-03 改接联动雷达六态口径）。
 *
 * 后端只读联动雷达进攻态前 10（加速/扩散/启动）× 实时板块快照，给出四态判决：
 * fulfilled（兑现）/ weakening（走弱）/ pending（等待）/ missing（缺实时）。
 * 本模块不拉数据、不设定时器，只做汇总与排序，供 LinkagePlanCheckBar 渲染。
 */

import type {
  LinkagePlanCheckItem,
  LinkagePlanCheckSummary,
  LinkagePlanCheckVerdict,
  LinkagePlanCheckView,
} from "@/types";

export type {
  LinkagePlanCheckItem,
  LinkagePlanCheckSummary,
  LinkagePlanCheckVerdict,
  LinkagePlanCheckView,
};

/** 汇总四态计数（total 含未匹配实时的板块）。 */
export function summarizePlanCheck(items: LinkagePlanCheckItem[]): LinkagePlanCheckSummary {
  return {
    total: items.length,
    fulfilled: items.filter((i) => i.verdict === "fulfilled").length,
    weakening: items.filter((i) => i.verdict === "weakening").length,
    pending: items.filter((i) => i.verdict === "pending").length,
    missing: items.filter((i) => i.verdict === "missing").length,
  };
}

/** 排序：走弱置顶 → 其余保持雷达计划顺序（稳定）→ 缺实时垫底。 */
export function sortPlanCheckItems(items: LinkagePlanCheckItem[]): LinkagePlanCheckItem[] {
  const tier = (item: LinkagePlanCheckItem): number => {
    if (item.verdict === "weakening") return 0;
    if (item.verdict === "missing") return 2;
    return 1;
  };
  return items
    .map((item, index) => ({ item, index }))
    .sort((a, b) => tier(a.item) - tier(b.item) || a.index - b.index)
    .map((entry) => entry.item);
}

export const PLAN_CHECK_VERDICT_LABEL: Record<LinkagePlanCheckVerdict, string> = {
  fulfilled: "兑现",
  weakening: "走弱",
  pending: "等待",
  missing: "缺实时",
};
