"use client";

import { memo, useMemo } from "react";
import type { MarketPulseDay } from "@/types";

const PHASE_CLASSES: Record<string, string> = {
  主升期: "phase-markup",
  修复期: "phase-repair",
  混沌期: "phase-chaos",
  退潮期: "phase-retreat",
};

function barHeight(value: number | null, max: number) {
  if (value == null || max <= 0) return 0;
  return Math.max(value > 0 ? 8 : 0, Math.round(value / max * 100));
}

function MarketPulseStrip({
  days,
  loading,
  error,
  currentDate,
  onSelectDate,
}: {
  days: MarketPulseDay[];
  loading: boolean;
  error: string;
  currentDate: string;
  onSelectDate: (date: string) => void;
}) {
  const maxes = useMemo(() => ({
    limitUp: Math.max(...days.map((day) => day.limit_up || 0), 1),
    limitDown: Math.max(...days.map((day) => day.limit_down || 0), 1),
    amount: Math.max(...days.map((day) => day.amount_yi || 0), 1),
  }), [days]);

  if (error) {
    return (
      <div className="market-pulse-strip">
        <div className="market-pulse-head"><span>近 20 日</span><h3>市场脉搏</h3></div>
        <div className="market-pulse-empty text-destructive">{error}</div>
      </div>
    );
  }
  if (loading && days.length === 0) {
    return (
      <div className="market-pulse-strip">
        <div className="market-pulse-head"><span>近 20 日</span><h3>市场脉搏</h3></div>
        <div className="market-pulse-empty">正在读取近20个交易日脉搏数据...</div>
      </div>
    );
  }
  if (days.length === 0) return null;

  return (
    <div className="market-pulse-strip" aria-label="近20个交易日市场脉搏">
      <div className="market-pulse-head">
        <span>近 20 日</span>
        <h3>市场脉搏</h3>
        {/* D1（2026-11-04 口径去冲突）：四档与开仓闸 EXPOSURE_LIMITS 同源，统一叫
            「趋势环境」，不再与六相位（冰点→…→退潮）混名 */}
        <em>趋势环境轨迹 · 涨停 / 最高板 / 跌停 / 涨跌比 / 量能 · 点击任意交易日切换基线</em>
        <div className="market-pulse-legend">
          <i className="phase-markup">主升</i>
          <i className="phase-repair">修复</i>
          <i className="phase-chaos">混沌</i>
          <i className="phase-retreat">退潮</i>
        </div>
      </div>
      <div className="market-pulse-scroll">
        <div className="market-pulse-grid" style={{ gridTemplateColumns: `56px repeat(${days.length}, minmax(30px, 1fr))` }}>
          <div className="market-pulse-row-label">趋势环境</div>
          {days.map((day) => (
            <div
              key={`phase-${day.trade_date}`}
              className={`market-pulse-phase ${PHASE_CLASSES[day.phase] || "phase-unknown"} ${day.phase_source === "estimated" ? "estimated" : ""}`}
              title={`${day.trade_date} ${day.phase || "趋势环境未记录"}${day.phase_source === "estimated" ? "（按情绪评分估算）" : ""} · 评分${day.operation_score ?? "--"}`}
            />
          ))}

          <div className="market-pulse-row-label">涨停</div>
          {days.map((day) => (
            <div key={`lu-${day.trade_date}`} className="market-pulse-cell" title={`${day.trade_date} 涨停 ${day.limit_up ?? "--"} 家`}>
              <div className="market-pulse-bar up" style={{ height: `${barHeight(day.limit_up, maxes.limitUp)}%` }} />
              <b>{day.limit_up ?? "--"}</b>
            </div>
          ))}

          <div className="market-pulse-row-label">最高板</div>
          {days.map((day) => (
            <div
              key={`hb-${day.trade_date}`}
              className={`market-pulse-board ${(day.highest_board || 0) >= 5 ? "hot" : ""}`}
              title={`${day.trade_date} 最高连板 ${day.highest_board ?? "--"} · 2板以上 ${day.multi_board_count ?? "--"} 家`}
            >
              {day.highest_board ?? "--"}
            </div>
          ))}

          <div className="market-pulse-row-label">跌停</div>
          {days.map((day) => (
            <div key={`ld-${day.trade_date}`} className="market-pulse-cell" title={`${day.trade_date} 跌停 ${day.limit_down ?? "--"} 家`}>
              <div className="market-pulse-bar down" style={{ height: `${barHeight(day.limit_down, maxes.limitDown)}%` }} />
              <b>{day.limit_down ?? "--"}</b>
            </div>
          ))}

          <div className="market-pulse-row-label">涨跌比</div>
          {days.map((day) => {
            const total = day.up + day.down;
            const upRatio = total > 0 ? day.up / total * 100 : 0;
            return (
              <div key={`br-${day.trade_date}`} className="market-pulse-cell" title={`${day.trade_date} 上涨${day.up} / 下跌${day.down}（上涨占比${upRatio.toFixed(0)}%）`}>
                <div className={`market-pulse-bar ${upRatio >= 50 ? "up" : "down"}`} style={{ height: `${Math.max(8, Math.round(upRatio))}%` }} />
              </div>
            );
          })}

          <div className="market-pulse-row-label">成交额</div>
          {days.map((day) => (
            <div key={`am-${day.trade_date}`} className="market-pulse-cell" title={`${day.trade_date} 成交 ${day.amount_yi == null ? "--" : `${day.amount_yi.toFixed(0)}亿`}${day.amount_percentile == null ? "" : ` · 近20日${day.amount_percentile.toFixed(0)}%分位`}`}>
              <div className="market-pulse-bar amount" style={{ height: `${barHeight(day.amount_yi, maxes.amount)}%` }} />
            </div>
          ))}

          <div className="market-pulse-row-label" />
          {days.map((day) => (
            <button
              key={`dt-${day.trade_date}`}
              type="button"
              className={`market-pulse-date ${day.trade_date === currentDate ? "active" : ""}`}
              onClick={() => onSelectDate(day.trade_date)}
              title={`切换到 ${day.trade_date}`}
            >
              {day.trade_date.slice(5).replace("-", "/")}
            </button>
          ))}
        </div>
      </div>
    </div>
  );
}

export default memo(MarketPulseStrip);
