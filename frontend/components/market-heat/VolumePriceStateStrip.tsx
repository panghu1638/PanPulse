"use client";

import { memo } from "react";
import type { VolumePriceState } from "@/types";

function signed(value: number | null, digits = 2) {
  return value == null ? "--" : `${value > 0 ? "+" : ""}${value.toFixed(digits)}%`;
}

function VolumePriceStateStrip({ state }: { state?: VolumePriceState | null }) {
  if (!state || state.status !== "ok" || !state.grid) return null;

  return (
    <div className="volume-price-strip">
      <div>
        <span>今日量价状态</span>
        <strong>{state.grid}</strong>
        {state.ratio != null && (
          <small>量比 {state.ratio.toFixed(3)}（对前20日均额）</small>
        )}
      </div>
      <dl>
        {(["5d", "10d"] as const).map((key) => {
          const stat = state.history?.[key];
          return (
            <div key={key}>
              <dt>{key === "5d" ? "5日" : "10日"}超额</dt>
              <dd>
                {stat?.excess_pct == null ? "--" : signed(stat.excess_pct)}
                <small>
                  t={stat?.t_stat == null ? "--" : stat.t_stat.toFixed(1)}
                  {stat?.samples == null ? "" : ` · n=${stat.samples}`}
                  {stat?.bonferroni_significant ? " · 校正后显著" : ""}
                </small>
              </dd>
            </div>
          );
        })}
      </dl>
      <p>{state.verdict_note}</p>
      <small>参考信息 · 不参与仓位权限 · docs/research/market-volume-price-backtest-2026-10-24.md</small>
    </div>
  );
}

export default memo(VolumePriceStateStrip);
