/**
 * 盘中节奏「下拉式全览」布局（2026-10-12 拍板，回改 9/27 主舞台 tab 模型）：
 * 页面 = 顶栏 + 纪律卡 + 时间轴 + 吸顶锚点条 + 八模块纵向平铺（整页滚动）+
 * 预警窄条。所有模块常驻渲染，不再「一次只见一个」——找回 21bc11a 确立的
 * 下拉式全览手感；tab/图钉/时段驱动自动切换退场，吸顶条 chips 变锚点导航。
 *
 * 纯函数层：模块清单、数字键映射与各模块滚动锚点 id，单测锁行为。
 */

export type StageModule =
  | "alerts"    // 开盘预警带（10-17 下杀蒸馏：盟主低开/补跌潮/强趋红开）
  | "digest"    // 板块涨停定格（盘中主战场）
  | "ladder"    // 核心天梯（梯队纵深）
  | "band"      // 节奏带（盘中状态色带）
  | "heatmap"   // 板块轮动热力（2026-11-03 原位补锚点，位置沿用 10-14 C 案）
  | "curve"     // 资金曲线（四档净额）
  | "sentiment" // 情绪周期面板
  | "skyeye";   // 天眼流：全市场异动事件时间线

/** 模块 chip 组（顺序即数字键与纵向排列顺序；预警带常驻页首，
 *  滚下后 chip/数字键 1 一键回看开盘定性） */
export const STAGE_TABS: ReadonlyArray<{ value: StageModule; label: string }> = [
  { value: "alerts", label: "预警" },
  { value: "digest", label: "定格" },
  // 2026-11-12 用户拍板：资金分层紧跟定格，先看主战场再用全日资金确认环境。
  { value: "curve", label: "资金" },
  { value: "ladder", label: "天梯" },
  { value: "skyeye", label: "天眼" },
  { value: "band", label: "节奏带" },
  { value: "heatmap", label: "热力" },
  { value: "sentiment", label: "情绪" },
];

/** 数字键 → 模块（直滚到对应区块；输入框聚焦不抢键） */
export const STAGE_KEYS: Record<string, StageModule> = {
  1: "alerts",
  2: "digest",
  3: "curve",
  4: "ladder",
  5: "skyeye",
  6: "band",
  7: "heatmap",
  8: "sentiment",
};

/** 各模块区块的滚动锚点 id（吸顶条 chips 与数字键都滚到这里；
 *  区块自身带 scroll-mt-28，滚动落点停在吸顶条之下不被遮） */
export const SECTION_ID_OF: Record<StageModule, string> = {
  alerts: "intraday-sec-alerts",
  digest: "intraday-sec-digest",
  ladder: "intraday-sec-ladder",
  band: "intraday-sec-band",
  heatmap: "intraday-sec-heatmap",
  curve: "intraday-sec-curve",
  sentiment: "intraday-sec-sentiment",
  skyeye: "intraday-sec-skyeye",
};
