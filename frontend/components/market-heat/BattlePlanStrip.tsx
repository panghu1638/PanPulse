"use client";

import { memo } from "react";
import type { BattlePlanResponse } from "@/types";
import { signed } from "./shared";
import Link from "next/link";

function contrarianStatsText(stats: BattlePlanResponse["contrarian_stats"]) {
  if (!stats) return "战绩样本积累中";
  const excess = stats.avg_t1_excess_pct != null ? `T+1超额${signed(stats.avg_t1_excess_pct)}` : "超额待评估";
  const win = stats.t1_win_rate_pct != null
    ? `胜率${stats.t1_win_rate_pct.toFixed(0)}%（${stats.sample_count}次）`
    : stats.note || `${stats.sample_count}次样本`;
  return `逆势主线历史：${excess} · ${win}`;
}

function BattlePlanStrip({
  plan,
  onSelectSector,
  onOpenHotMoney,
}: {
  plan: BattlePlanResponse | null;
  onSelectSector?: (sector: string) => void;
  /** 2026-11-04：龙虎榜另设主页视图；主页传入时页内切换，不传则链接落地 /?view=hotmoney */
  onOpenHotMoney?: () => void;
}) {
  if (!plan) return null;
  const market = plan.market;
  return (
    <section className={`battle-plan-strip tone-${market.posture_class}`} aria-label="今日作战单">
      <div className="battle-plan-head">
        <span className="market-heat-overline">今日作战单 · {plan.trade_date}</span>
        <small>{plan.note}</small>
      </div>
      <div className="battle-plan-grid">
        {/* 「能不能打」「禁止动作」两格已删（2026-08-22 并入大盘判词区）：
            姿态/相位/解锁与禁止动作全文就在上方的判词四卡里，同区再放=整句重复。
            作战单瘦成纯执行清单，正好接住「当下打法」卡的结论 */}
        <div className="battle-plan-cell" aria-label="打哪里">
          <span>打哪里</span>
          {plan.targets.length === 0 ? (
            <strong className="battle-plan-none">
              无可执行主线
              {plan.capped_count > 0 ? `（${plan.capped_count}个候选被大盘${plan.market_tier_label}盖帽）` : ""}
              {plan.mainline_count === 0 && " · 今日无确认主线（非主升相位不发主线称号，属正常）"}
            </strong>
          ) : (
            <div className="battle-plan-chips">
              {plan.targets.map((target) => (
                <a
                  key={target.sector}
                  href="#decision-workbench"
                  className={`battle-plan-chip tier-${target.exec_tier}`}
                  title={[
                    target.decision_label,
                    target.lifecycle_label,
                    target.cap_note,
                  ].filter(Boolean).join(" · ")}
                  onClick={() => onSelectSector?.(target.sector)}
                >
                  <b>{target.sector_display || target.sector}</b>
                  {target.search_code && <code>{target.search_code}</code>}
                  <i>{target.exec_tier_label}{target.capped ? "·盖帽" : ""}</i>
                </a>
              ))}
            </div>
          )}
          {(plan.haven_watch ?? []).length > 0 && (
            <div className="battle-plan-haven" aria-label="避险观察">
              {(plan.haven_watch ?? []).map((item) => (
                <a
                  key={item.sector}
                  href="#decision-workbench"
                  className="battle-plan-chip is-haven"
                  title={item.cap_note || undefined}
                  onClick={() => onSelectSector?.(item.sector)}
                >
                  <b>{item.sector_display || item.sector}</b>
                  {item.search_code && <code>{item.search_code}</code>}
                  <i>避险观察{item.sector_pct != null ? ` ${signed(item.sector_pct, 1)}` : ""}</i>
                </a>
              ))}
              <small>避险阵营走强=资金避险信号，只观察不进攻</small>
            </div>
          )}
          {plan.contrarian.length > 0 && (
            <div className="battle-plan-contrarian">
              {plan.contrarian.map((item) => (
                <a
                  key={item.sector}
                  href="#decision-workbench"
                  className="battle-plan-chip is-contrarian"
                  title={`${item.decision_label} · 今日${signed(item.sector_pct)}`}
                  onClick={() => onSelectSector?.(item.sector)}
                >
                  <b>{item.sector_display || item.sector}</b>
                  {item.search_code && <code>{item.search_code}</code>}
                  <i>逆势抗跌</i>
                </a>
              ))}
              <small>{contrarianStatsText(plan.contrarian_stats)}</small>
            </div>
          )}
        </div>
        <Link
          className="battle-plan-cell"
          href="/?view=hotmoney"
          aria-label="打什么"
          onClick={onOpenHotMoney ? (event) => { event.preventDefault(); onOpenHotMoney(); } : undefined}
        >
          <span>打什么</span>
          {plan.picks.length === 0 ? (
            <strong className="battle-plan-none" title="当日游资合力票的行业家族与打哪里候选家族无交集，无从挂钩个股">合力票与当日候选家族无交集</strong>
          ) : (
            <div className="battle-plan-picks">
              {plan.picks.map((pick) => (
                <div key={pick.ts_code}>
                  <b>{pick.stock_name}</b>
                  <small>
                    {pick.sector_display || pick.sector}{pick.contrarian ? "（逆势）" : ""} · {pick.seat_count}席位
                    {pick.pct_chg != null ? ` · ${signed(pick.pct_chg, 1)}` : ""}
                  </small>
                </div>
              ))}
            </div>
          )}
        </Link>
      </div>
    </section>
  );
}

export default memo(BattlePlanStrip);
