"use client";

import { memo, useMemo } from "react";
import type { IntradayStateMonitor, IntradayStatePoint } from "@/types";

/** 板块轮动热力（2026-10-14 C案联审定稿）：
 *  行=当日累计|today_net_yi| top10 板块动态排序；格=该板块该档 window_net_yi，
 *  正值橙红浅→深/负值冷绿/量级按全矩阵 max|值| 归一；未进cue榜=灰70%+斜线纹理；
 *  数据缺失/未来档=骨白空占位。纯 CSS grid + 原生 title tooltip + CSS 渐变纹理。
 *  落位：节奏带之后、资金分层之前（模块序=定格/天梯/天眼/节奏带/热力/资金/情绪）。
 *  60s 轮询同节奏带（共用同一条 intraday-state 数据管道，零额外请求）。 */

const GRID_COLS_LABELS = new Set([
  "09:30", "09:35", "10:00", "10:30", "11:00", "11:30",
  "13:00", "13:30", "14:00", "14:30", "15:00",
]);

interface HeatCell {
  /** null=数据缺失/未来档（骨白）；undefined=未进cue榜（灰+斜线） */
  value: number | null | undefined;
}

export function buildHeatMatrix(
  timeline: IntradayStatePoint[],
  topN: number = 10,
): { rows: Array<{ sector: string; rank: number }>; cols: string[]; matrix: Map<string, HeatCell[]> } {
  // 收集所有 sector 及其当日 |today_net_yi| 最大值
  const sectorMaxToday = new Map<string, number>();
  for (const point of timeline) {
    if (point.missing) continue;
    for (const cue of [...(point.rising || []), ...(point.falling || [])]) {
      const abs = Math.abs(cue.today_net_yi ?? 0);
      sectorMaxToday.set(cue.sector, Math.max(sectorMaxToday.get(cue.sector) ?? 0, abs));
    }
  }
  // top N 排序
  const ranked = [...sectorMaxToday.entries()]
    .sort((a, b) => b[1] - a[1])
    .slice(0, topN);
  const rows = ranked.map(([sector], i) => ({ sector, rank: i + 1 }));

  // 列=实档时点（去 missing）
  const cols = timeline.map((p) => p.snapshot_at.slice(11, 16));

  // 矩阵：行=sector，列=每档的 window_net_yi
  const matrix = new Map<string, HeatCell[]>();
  for (const { sector } of rows) {
    const cells: HeatCell[] = timeline.map((point) => {
      if (point.missing) return { value: null };
      const cues = [...(point.rising || []), ...(point.falling || [])];
      const cue = cues.find((c) => c.sector === sector && c.window_net_yi != null);
      return { value: cue ? cue.window_net_yi : undefined };
    });
    matrix.set(sector, cells);
  }
  return { rows, cols, matrix };
}

export function heatColor(value: number, maxAbs: number): string {
  if (maxAbs <= 0) return "#f8fafc";
  const intensity = Math.min(Math.abs(value) / maxAbs, 1);
  if (value > 0) {
    // 橙红系浅→深
    const r = Math.round(255 - 40 * intensity);
    const g = Math.round(200 - 140 * intensity);
    const b = Math.round(180 - 140 * intensity);
    return `rgb(${r},${g},${b})`;
  }
  // 冷绿系浅→深
  const r = Math.round(200 - 120 * intensity);
  const g = Math.round(230 - 60 * intensity);
  const b = Math.round(210 - 80 * intensity);
  return `rgb(${r},${g},${b})`;
}

function signedYi(value: number): string {
  return `${value >= 0 ? "+" : ""}${value.toFixed(1)}亿`;
}

function IntradaySectorHeatmap({
  data,
  loading,
}: {
  data: IntradayStateMonitor | null;
  loading: boolean;
}) {
  const timeline = useMemo(() => data?.timeline ?? [], [data]);
  const heat = useMemo(() => buildHeatMatrix(timeline), [timeline]);
  const maxAbs = useMemo(() => {
    let max = 0;
    for (const cells of heat.matrix.values()) {
      for (const cell of cells) {
        if (cell.value != null) max = Math.max(max, Math.abs(cell.value));
      }
    }
    return max;
  }, [heat]);

  if (loading && !data) {
    return (
      <section className="market-heat-panel intraday-sector-heatmap" aria-label="板块轮动热力">
        <div className="market-heat-panel-head compact">
          <div>
            <h2>板块轮动热力</h2>
            <p>正在读取板块轮动序列...</p>
          </div>
        </div>
        <div className="intraday-heatmap-empty">正在读取...</div>
      </section>
    );
  }

  if (heat.rows.length === 0) {
    return (
      <section className="market-heat-panel intraday-sector-heatmap" aria-label="板块轮动热力">
        <div className="market-heat-panel-head compact">
          <div>
            <h2>板块轮动热力</h2>
            <p>当日累计|净额| top10 板块 × 10分钟档 window_net_yi 热力矩阵</p>
          </div>
        </div>
        <div className="intraday-heatmap-empty">暂无板块轮动数据</div>
      </section>
    );
  }

  const colWidth = Math.max(26, Math.min(32, Math.floor(900 / heat.cols.length)));
  const labelWidth = 110;
  const gridTemplate = `${labelWidth}px repeat(${heat.cols.length}, ${colWidth}px)`;

  return (
    <section className="market-heat-panel intraday-sector-heatmap" id="intraday-sector-heatmap" aria-label="板块轮动热力">
      <div className="market-heat-panel-head compact">
        <div>
          <h2>板块轮动热力</h2>
          <p>
            当日累计|净额| top{heat.rows.length} 板块 × {heat.cols.length} 档 10 分钟窗口净额。
            橙红=净流入（深=量大）· 冷绿=净流出 · 灰斜线=该档未进榜 · 骨白=数据缺失/未来档。
            行序按当日累计量级动态排序，排名变化即轮动信号。
          </p>
        </div>
      </div>
      <div className="intraday-heatmap-scroll" style={{ overflowX: "auto" }}>
        <div
          className="intraday-heatmap-grid"
          style={{ display: "grid", gridTemplateColumns: gridTemplate, gap: "1px" }}
        >
          {/* 列标签行 */}
          <div style={{ fontSize: 9, color: "#75808a", display: "flex", alignItems: "center", paddingLeft: 4 }}>
            板块
          </div>
          {heat.cols.map((time) => (
            <div
              key={time}
              style={{
                fontSize: 9,
                color: "#525c66",
                textAlign: "center",
                borderBottom: GRID_COLS_LABELS.has(time) ? "1px solid #c8d0d6" : "1px solid #eef1f3",
                paddingBottom: 2,
              }}
            >
              {GRID_COLS_LABELS.has(time) ? time : ""}
            </div>
          ))}
          {/* 数据行 */}
          {heat.rows.map(({ sector, rank }) => (
              <div key={`label-${sector}`} style={{ fontSize: 10, color: "#2d3943", display: "flex", alignItems: "center", paddingLeft: 4, gap: 3, whiteSpace: "nowrap", overflow: "hidden" }}>
                <span style={{ color: "#94a3ad", fontSize: 9, minWidth: 16 }}>{rank}</span>
                <span style={{ overflow: "hidden", textOverflow: "ellipsis" }}>{sector}</span>
              </div>
            )).flatMap((labelEl, rowIdx) => {
            const { sector } = heat.rows[rowIdx];
            const cells = heat.matrix.get(sector) || [];
            const cellEls = cells.map((cell, colIdx) => {
              const time = heat.cols[colIdx];
              if (cell.value == null) {
                // 数据缺失/未来档 → 骨白
                return (
                  <div
                    key={`${sector}-${time}`}
                    title="数据缺失/未来档"
                    style={{ height: 22, background: "#fbfcfd", borderRadius: 2 }}
                  />
                );
              }
              if (cell.value === undefined) {
                // 未进cue榜 → 灰70%+斜线纹理
                return (
                  <div
                    key={`${sector}-${time}`}
                    title="该时段未进榜"
                    style={{
                      height: 22,
                      background: "repeating-linear-gradient(45deg, #d9dde1 0px, #d9dde1 3px, #e8ecef 3px, #e8ecef 6px)",
                      opacity: 0.7,
                      borderRadius: 2,
                    }}
                  />
                );
              }
              const v = cell.value;
              return (
                <div
                  key={`${sector}-${time}`}
                  title={`${sector} ${time}：窗口净额 ${signedYi(v)}`}
                  style={{
                    height: 22,
                    background: heatColor(v, maxAbs),
                    borderRadius: 2,
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "center",
                    fontSize: 8,
                    color: Math.abs(v) / (maxAbs || 1) > 0.6 ? "#fff" : "#2d3943",
                    cursor: "default",
                  }}
                >
                  {Math.abs(v) >= 1 ? v.toFixed(0) : ""}
                </div>
              );
            });
            return [labelEl, ...cellEls];
          })}
        </div>
      </div>
    </section>
  );
}

export default memo(IntradaySectorHeatmap);
