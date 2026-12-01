"use client";

import { memo } from "react";
import type { MarketGpsResponse, MarketVerdictResponse } from "@/types";
import type { MainlineBattleCard } from "../mainlineBattleModel";

/** M4（2026-11-04，总览全局优化）：今日 vs 昨日变化摘要条。
 *
 * 只用已加载数据（gps / 判词 regime / 主线沙盘卡），不新增任何请求；
 * 措辞只陈述变化，不加「利好/买点」等判断词（宪法：模型不给操作指令）。 */

export interface DayDeltaInput {
  gps?: MarketGpsResponse | null;
  verdict?: MarketVerdictResponse | null;
  cards?: MainlineBattleCard[];
}

/** 主线状态变化最多列 5 条，超出汇总为「等 N 个」（N=变化家族总数） */
const MAX_MAINLINE_ITEMS = 5;

/** 情绪相位：取 phase_band 最后两格；相同不出条，任一缺档明示「昨日缺档」 */
function phaseDeltaItems(gps: MarketGpsResponse | null | undefined): string[] {
  if (!gps) return [];
  const band = gps.phase_band || [];
  const todayLabel = band[band.length - 1]?.phase_label ?? null;
  const yesterdayLabel = band.length >= 2 ? band[band.length - 2].phase_label : null;
  if (todayLabel == null || yesterdayLabel == null) return ["情绪相位：昨日缺档"];
  if (todayLabel === yesterdayLabel) return [];
  return [`情绪相位 ${yesterdayLabel} → ${todayLabel}`];
}

/** 趋势环境：transition 非空且非「阶段延续」才算环境变化 */
function regimeDeltaItems(verdict: MarketVerdictResponse | null | undefined): string[] {
  const transition = verdict?.regime?.transition;
  if (!transition || transition === "阶段延续") return [];
  return [`趋势环境 ${verdict!.regime.phase} · ${transition}`];
}

/** 主线：昨日状态已知（previousKnown，2026-11-04 R1/F1）的家族才参与对账——
 *  昨日非空且≠今日的逐条列出；昨日已知为空计「新进 N 个」；workbench 缺
 *  条目（接口失败/未覆盖）既不计新进也不计变化：缺数据不谎报。
 *  R2/F3（2026-11-04）：有卡但全部缺档时，主线实为「未知」不是「无变化」——
 *  明示缺档，措辞对齐「情绪相位：昨日缺档」 */
function mainlineDeltaItems(cards: MainlineBattleCard[]): string[] {
  const known = cards.filter((card) => card.previousKnown);
  if (cards.length > 0 && known.length === 0) return ["主线：昨日状态缺档"];
  const changed = known.filter(
    (card) => card.previousStateLabel != null && card.previousStateLabel !== card.stateLabel,
  );
  const freshCount = known.filter((card) => card.previousStateLabel == null).length;
  const items = changed
    .slice(0, MAX_MAINLINE_ITEMS)
    .map((card) => `${card.family} ${card.previousStateLabel} → ${card.stateLabel}`);
  if (changed.length > MAX_MAINLINE_ITEMS) items.push(`等 ${changed.length} 个`);
  if (freshCount > 0) items.push(`新进 ${freshCount} 个`);
  return items;
}

export function buildDayDelta({ gps, verdict, cards }: DayDeltaInput): string[] {
  return [
    ...phaseDeltaItems(gps),
    ...regimeDeltaItems(verdict),
    ...mainlineDeltaItems(cards ?? []),
  ];
}

function DayDeltaStrip({ gps, verdict, cards }: DayDeltaInput) {
  // 数据未齐不表态（2026-11-04 DS 打回返修）：任一源未就绪时，缺的
  // 那类不是「无变化」而是「未知」——只有 gps 与 verdict 双就绪且三类
  // 均无条目，才允许渲染「无变化」；单侧未就绪但已就绪侧有变化时
  // 照常陈述已就绪侧的变化。
  const ready = gps != null && verdict != null;
  const items = buildDayDelta({ gps, verdict, cards });
  if (!ready && items.length === 0) return null;
  return (
    <div className="day-delta-strip" aria-label="今日与昨日变化摘要">
      {items.length === 0
        ? "与昨日相比无相位/环境/主线状态变化"
        : items.map((item, index) => <span key={`${index}-${item}`}>{item}</span>)}
    </div>
  );
}

export default memo(DayDeltaStrip);
