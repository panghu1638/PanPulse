import type { Review } from "@/types";

// 保存前的身份闸：草稿必须仍属于当前工作区（标的+复盘日）。换股/换日
// 期间旧草稿可能还挂在表单里，此刻保存会把 A 的判断盖进 B 的记录——
// 宁可拦下一次保存，也不允许闭包里的 symbol/date 给旧草稿盖章
export function reviewDraftMismatch(
  draft: Pick<Review, "symbol" | "review_date">,
  symbol: string,
  date: string,
): string | null {
  if (draft.symbol !== symbol) {
    return "工作区已切到其他标的，表单里还是旧标的的草稿，已阻止保存；请等加载完成后重新确认";
  }
  if (draft.review_date !== date) {
    return "复盘日期已切换，表单里还是旧日期的草稿，已阻止保存；请等加载完成后重新确认";
  }
  return null;
}
