"use client";

// 预警窄条（主舞台模型配套，2026-09-27；2026-10-02 驾驶舱阶段 3 常驻化）：
// 告警计数 + 当轮事件**全部**内联常驻（此前只透出最新一条，其余告警藏在
// 抽屉里——「告警必须展开才看见」正是作战一屏要消灭的断点），点开抽屉
// 展开 RoundChangeDigest + BreakWarningPanel 全量。
// 关键语义：children 恒挂载由调用方保证（BreakWarningPanel 的封单衰减
// onDecay 上抛、分钟轮询、Tab 标题联动都依赖组件活着）——本组件只做
// 视图折叠，不做条件渲染卸载；折叠时 children 以 CSS 隐藏。
import type { ReactNode } from "react";
import { ShieldAlert, ChevronDown, ChevronUp, Zap } from "lucide-react";
import type { RhythmAlertEvent } from "./rhythmAlerts";

/** 内联常驻的告警条数上限：每轮事件通常 1-2 条，超量截断进抽屉看全量 */
const INLINE_ALERT_LIMIT = 3;

export default function AlertRail({
  highRiskCount,
  alerts,
  sealDecayCount,
  expanded,
  onToggle,
  children,
  live = true,
}: {
  /** 断板高危票数（buildLiveHighRisk 口径，与主内容同源） */
  highRiskCount: number;
  /** 盘中突变告警（rhythmAlerts 当轮事件） */
  alerts: RhythmAlertEvent[];
  /** 封单衰减榜条数 */
  sealDecayCount: number;
  expanded: boolean;
  onToggle: () => void;
  /** 三池是否真属今日交易窗口；档案高危只提示不脉冲 */
  live?: boolean;
  /** 全量预警内容（恒挂载，折叠时隐藏不卸载） */
  children: ReactNode;
}) {
  const inlineAlerts = (alerts ?? []).slice(0, INLINE_ALERT_LIMIT);
  const hasSignal =
    highRiskCount > 0 || sealDecayCount > 0 || (alerts?.length ?? 0) > 0;

  return (
    <section id="intraday-alert-rail" className="ird-card !py-0 overflow-hidden" aria-label="盘中预警窄条">
      <button
        type="button"
        onClick={onToggle}
        aria-expanded={expanded}
        className={`w-full flex items-center gap-2 px-3 py-2 text-xs text-left transition ${
          hasSignal
            ? "bg-amber-50/70 dark:bg-amber-950/30 hover:bg-amber-100/70 dark:hover:bg-amber-900/30"
            : "hover:bg-slate-100/70 dark:hover:bg-slate-800/50"
        }`}
        title={expanded ? "收起预警抽屉" : "展开预警抽屉（本轮重点变化 + 炸板预警）"}
      >
        <ShieldAlert className={`w-4 h-4 shrink-0 ${hasSignal && live ? "text-rose-600 animate-pulse" : hasSignal ? "text-amber-500" : "text-slate-400"}`} />
        <span className="font-bold text-slate-600 dark:text-slate-300">预警</span>
        {highRiskCount > 0 && (
          <span className={`font-mono ${live ? "text-rose-600 dark:text-rose-400" : "text-amber-600 dark:text-amber-400"}`}>
            {live ? "高危" : "档案高危"} {highRiskCount}
          </span>
        )}
        {sealDecayCount > 0 && (
          <span className="font-mono text-amber-600 dark:text-amber-400">封单衰减 {sealDecayCount}</span>
        )}
        {/* 当轮事件内联常驻（2026-10-02 驾驶舱阶段 3）：不展开也能看到
            全部当轮告警，抽屉只装全量明细（RoundChangeDigest/炸板预警） */}
        {inlineAlerts.length > 0 && (
          <span className="alert-rail-inline flex items-center gap-3 min-w-0">
            {inlineAlerts.map((alert) => (
              <span
                key={`${alert.kind}-${alert.title}`}
                className="inline-flex items-center gap-1 truncate text-rose-700 dark:text-rose-300 font-semibold"
              >
                <Zap className="w-3 h-3 shrink-0" />
                <span className="truncate">{alert.title}</span>
              </span>
            ))}
          </span>
        )}
        {!hasSignal && (
          <span className="text-slate-400 truncate">暂无预警信号 · 高危/衰减/突变自动亮起</span>
        )}
        <span className="ml-auto flex items-center gap-1 text-[11px] text-slate-400 shrink-0">
          {expanded ? "收起" : "展开"}
          {expanded ? <ChevronUp className="w-3.5 h-3.5" /> : <ChevronDown className="w-3.5 h-3.5" />}
        </span>
      </button>
      {/* 恒挂载只折叠视图：children 内的轮询/上抛/标题联动不因折叠断流 */}
      <div hidden={!expanded} className="p-3 border-t border-slate-100 dark:border-slate-800">
        {children}
      </div>
    </section>
  );
}
