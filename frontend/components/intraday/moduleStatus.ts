/**
 * 模块数据状态三态（盘中节奏升级第 1 步，2026-09-08 拍板）：
 * live=实时（数据真属页面当日）/ frozen=已冻结（历史档案或盘前回退档）/
 * partial=数据不全（源失败/残缺）——缺数据不得被解释成健康或退潮。
 *
 * 纯函数：四验收场景（跨日进程、切历史日期、单源失败、午休恢复）可直接单测。
 */
export type ModuleDataStatus = "live" | "frozen" | "partial";

export function moduleStatus(input: {
  /** 页面当前日期 YYYY-MM-DD */
  date: string;
  /** 今天 YYYY-MM-DD */
  today: string;
  /** 数据真实交易日（池/量能自带的 trade_date）；null=未知按当日处理 */
  dataDate?: string | null;
  /** 源失败/残缺标记（各模块自己的 error 口径） */
  error?: string;
}): ModuleDataStatus {
  if (input.error) return "partial";
  // 历史档案页：无论数据多新都是冻结态
  if (input.date !== input.today) return "frozen";
  // 跨日进程/盘前回退：数据属于前一日（后端 9:25 前回退返回昨日终态池）
  if (input.dataDate && input.dataDate !== input.date) return "frozen";
  return "live";
}
