/** 全站统一的数字/金额/百分比格式化与红涨绿跌 tone。
 *
 * 此前 signed/flow/fmtPct/formatMoney/tone 有 20+ 处独立定义（digits 默认值
 * 1 与 2 并存、tone 用原生 red/green 与全局 text-up/text-down 并存），
 * 收敛到这里。默认精度统一为 2；需要 1 位小数的调用点显式传 digits。
 */

type Num = number | null | undefined;

export function signed(value: Num, digits = 2, suffix = "%") {
  if (value == null || Number.isNaN(value)) return "--";
  return `${value > 0 ? "+" : ""}${value.toFixed(digits)}${suffix}`;
}

/** 亿级资金流（带正负号），输入单位已是亿；默认 1 位小数（全站主流口径）。 */
export function flow(value: Num, digits = 1) {
  if (value == null || Number.isNaN(value)) return "--";
  return `${value > 0 ? "+" : ""}${value.toFixed(digits)}亿`;
}

/** 元 → 万/亿（输入单位是元）。 */
export function amountYuan(value: Num) {
  if (value == null || Number.isNaN(value)) return "--";
  if (Math.abs(value) >= 1e8) return `${(value / 1e8).toFixed(2)}亿`;
  return `${(value / 1e4).toFixed(0)}万`;
}

/** 万元 → 亿（市值等，输入单位是万元）。 */
export function amountWan(value: Num) {
  if (value == null || Number.isNaN(value)) return "--";
  return `${(value / 1e4).toFixed(1)}亿`;
}

/** 红涨绿跌 class：涨/平 text-up，跌 text-down，缺数据无色。 */
export function toneClass(value: Num) {
  if (value == null || Number.isNaN(value)) return "";
  return value >= 0 ? "text-up" : "text-down";
}

/** 红涨绿跌原生色（ECharts 等无法吃 class 的场合）。 */
export const TONE_UP = "#c23531";
export const TONE_DOWN = "#2f9e44";
