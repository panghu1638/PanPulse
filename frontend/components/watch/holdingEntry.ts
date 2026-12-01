/** 盯单页录入持仓（2026-11-10 P1.5）：构造 POST /api/reviews 载荷，走既有服务端闸链。
 *  录入已有持仓以 next_action="hold" 保存（不是新买入，不触发买入闸）；无防守价由服务端 400。
 *  防守价下移、持有上限延长、时间止损后仍 hold 服务端已拦（_validate_holding_discipline），这里前端预检同口径。 */
import type { Review } from "@/types";

export interface HoldingForm {
  cost: string;
  stop: string;
  entryDate: string;
  maxDays: string;
}

/** 修改已有持仓时的原纪律参数；新录入传 null。 */
export interface HoldingPrev {
  stop: number | null;
  maxDays: number | null;
  timeStopHit: boolean;
}

const DEFAULT_MAX_DAYS = 2;

/** 时间止损：持有交易日 ≥ 上限且现价未站上成本（≤ 成本）——与 discipline.ts、
 *  服务端 _validate_holding_discipline 同口径（2026-11-11 对齐）。缺数据不判触发。 */
export function isTimeStopHit(
  held: { holding_days: number | null; max_holding_days: number | null; price: number | null; cost: number | null } | null,
): boolean {
  if (!held || held.holding_days == null || held.max_holding_days == null || held.price == null || held.cost == null) {
    return false;
  }
  return held.holding_days >= held.max_holding_days && held.price <= held.cost;
}

function positive(value: string): number | null {
  const n = Number(value);
  return value.trim() !== "" && Number.isFinite(n) && n > 0 ? n : null;
}

export function validateHoldingForm(form: HoldingForm, prev: HoldingPrev | null): string | null {
  const stop = positive(form.stop);
  const maxDays = positive(form.maxDays);
  if (positive(form.cost) == null) return "成本价须为正数";
  if (stop == null) return "防守价须为正数（纪律：持仓必须设防守价）";
  if (maxDays == null || !Number.isInteger(maxDays)) return "持有上限须为正整数";
  if (prev) {
    if (prev.timeStopHit) return "已触发时间止损（超期且未站上成本）：只许减仓或清仓";
    if (prev.stop != null && stop < prev.stop) return `防守价只许上移，不许放宽（原 ${prev.stop}）`;
    if (prev.maxDays != null && maxDays > prev.maxDays) return `持有上限只许缩短，不许延长（原 ${prev.maxDays} 日）`;
  }
  return null;
}

export function buildHoldingReview({
  code, name, today, base, form,
}: {
  code: string;
  name: string;
  today: string;
  base: Review | null;
  form: HoldingForm;
}): Review {
  const stop = Number(form.stop);
  return {
    ...(base ?? {}),
    symbol: code,
    name: base?.name || name,
    review_date: today,
    position_status: "holding",
    next_action: "hold",
    holding_cost: Number(form.cost),
    stop_price: stop,
    initial_stop_price: base?.initial_stop_price ?? stop,
    entry_date: form.entryDate,
    max_holding_days: Number(form.maxDays),
    logic_status: base?.logic_status ?? "valid",
  };
}

export function buildExitReview({
  code, name, today, base, price,
}: {
  code: string;
  name: string;
  today: string;
  base: Review | null;
  price: number | null;
}): Review {
  return {
    ...(base ?? {}),
    symbol: code,
    name: base?.name || name,
    review_date: today,
    position_status: "exited",
    next_action: "sell",
    exit_date: today,
    exit_price: price,
    exit_reason: "manual",
  };
}

export function holdingFormDefaults(
  held: { cost: number | null; stop: number | null; entry_date: string; max_holding_days: number | null } | null,
  today: string,
): HoldingForm {
  if (!held) return { cost: "", stop: "", entryDate: today, maxDays: String(DEFAULT_MAX_DAYS) };
  return {
    cost: held.cost == null ? "" : String(held.cost),
    stop: held.stop == null ? "" : String(held.stop),
    entryDate: held.entry_date || today,
    maxDays: String(held.max_holding_days ?? DEFAULT_MAX_DAYS),
  };
}
