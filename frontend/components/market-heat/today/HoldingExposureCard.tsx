"use client";

import { memo } from "react";
import type { HoldingSectorAlert } from "@/types";
import {
  MAINLINE_BATTLE_STAGES,
  type MainlineBattleCard,
  type MainlineBattleStage,
} from "../mainlineBattleModel";

/** M1（2026-11-04，总览全局优化）：我的持仓 × 今日盘面对照卡。
 *
 * 数据契约：持仓×资金验证榜命中（holdingSectorAlerts）由 app/page.tsx
 * 算好经 prop 注入，卡内不重算；「沙盘阶段」用 Dashboard 已有的
 * mainlineBattleCards 按板块匹配——先全量精确相等，再双向包含且
 * alert 侧长度≥3（与 page.tsx 持仓板块告警同口径），未命中显示 —
 * 不硬配。只陈述板块状态，不给操作指令（宪法：模型不给操作指令）。 */

export interface HoldingExposureRow {
  symbol: string;
  name: string;
  sector: string;
  signalLabel: string;
  flowTrendLabel: string;
  etfNetInflowYi: number;
  stageKey: MainlineBattleStage | null;
  stageLabel: string | null;
  stageAction: string | null;
  /** 退潮/分歧阶段的持仓行 → 风险样式（复用既有 text-down，不新增 CSS 体系） */
  risky: boolean;
}

const RISK_STAGES: ReadonlySet<MainlineBattleStage> = new Set(["retreat", "divergence"]);

function matchCard(sector: string, cards: MainlineBattleCard[]): MainlineBattleCard | null {
  // 先全表扫精确相等（榜单序不劫持：持仓「电力」不能被靠前的「电力设备」
  // 抢先包含命中），全无精确命中再做双向包含兜底
  const exact = cards.find((card) => card.members.includes(sector));
  if (exact) return exact;
  return cards.find((card) => card.members.some(
    (member) => member.includes(sector) || (sector.length >= 3 && sector.includes(member)),
  )) || null;
}

export function buildHoldingExposureRows(
  alerts: HoldingSectorAlert[],
  cards: MainlineBattleCard[],
): HoldingExposureRow[] {
  return alerts.map((alert) => {
    const card = matchCard(alert.sector, cards);
    const stage = card
      ? MAINLINE_BATTLE_STAGES.find((entry) => entry.key === card.stage) ?? null
      : null;
    return {
      symbol: alert.symbol,
      name: alert.name || alert.symbol,
      sector: alert.sector,
      signalLabel: alert.signal_label,
      flowTrendLabel: alert.flow_trend_label,
      etfNetInflowYi: alert.etf_net_inflow_yi,
      stageKey: card?.stage ?? null,
      stageLabel: stage?.label ?? null,
      stageAction: stage?.action ?? null,
      risky: card != null && RISK_STAGES.has(card.stage),
    };
  });
}

function HoldingExposureCard({
  alerts,
  cards,
}: {
  alerts?: HoldingSectorAlert[];
  cards?: MainlineBattleCard[];
}) {
  const rows = buildHoldingExposureRows(alerts ?? [], cards ?? []);
  // 空态仅限「无持仓/持仓未进资金验证榜」（alerts 为空，2026-11-04 DS 打回
  // 返修）：沙盘全未命中时仍渲染整卡，每行沙盘列显示 —（不硬配不隐藏）
  if (rows.length === 0) return null;
  return (
    <section className="holding-exposure-card" aria-label="我的持仓与今日盘面对照">
      <header>
        <h3>我的持仓 × 今日盘面</h3>
        <p>资金验证榜口径 · 沙盘阶段为主线战图家族状态（未命中显示 —，不硬配）</p>
      </header>
      <table>
        <thead>
          <tr>
            <th>持仓</th>
            <th>板块</th>
            <th>资金信号</th>
            <th>ETF净流(亿)</th>
            <th>沙盘阶段</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={row.symbol} className={row.risky ? "text-down" : undefined}>
              <td>{row.name}</td>
              <td>{row.sector}</td>
              <td>{row.signalLabel}</td>
              <td>{row.etfNetInflowYi == null ? "--" : row.etfNetInflowYi.toFixed(1)}</td>
              <td>{row.stageLabel && row.stageAction ? `${row.stageLabel} · ${row.stageAction}` : "—"}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}

export default memo(HoldingExposureCard);
