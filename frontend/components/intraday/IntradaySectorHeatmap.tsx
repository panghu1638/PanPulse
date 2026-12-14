"use client";

import { memo, useMemo } from "react";
import type { IntradayStateMonitor, IntradayStatePoint } from "@/types";

/** 板块轮动热力（2026-10-14 C案联审定稿）：
 *  行=当日累计|today_net_yi| top10 板块动态排序；格=该板块该档 window_net_yi，
 *  正值橙红浅→深/负值冷绿/量级按全矩阵 max|值| 归一；未进cue榜=灰70%+斜线纹理；
 *  数据缺失/未来档=骨白空占位。纯 CSS grid + 原生 title tooltip + CSS 渐变纹理。
 *  落位：天眼之后、情绪之前（深钻区，数字键与锚点序由 STAGE_TABS 同步；2026-12-11
 *  方案 A 节奏带下线后 chip「热力」/数字键 7）。
 *  60s 轮询与页面同管道（共用同一条 intraday-state 数据，零额外请求）。
 *  2026-12-10 用户拍板：多空制衡盘中特别版独立为「制衡」模块（紧跟资金分层常驻），
 *  本面板回归纯热力矩阵——同页不再出现两份制衡雷达，也不再带视图切换与本地存储偏好。
 *  2026-12-11 方案 A（节奏带从 /intraday 下线）承接两项唯一资产：
 *  ① rhythm_summary 一句话「全天节奏」导读——与下方 10m 网格热力矩阵同吃 data.timeline，
 *     100% 对齐（早盘矩阵尚空时导读条仍可先出）；
 *  ② 行名点击下钻判词工作台（onSelect 可选；未传退化纯文本，深链形态与制衡雷达同形）。 */

const GRID_COLS_LABELS = new Set([
  "09:30", "09:35", "10:00", "10:30", "11:00", "11:30",
  "13:00", "13:30", "14:00", "14:30", "15:00",
]);

interface HeatCell {
  /** null=数据缺失/未来档（骨白）；undefined=未进cue榜（灰+斜线） */
  value: number | null | undefined;
}

export interface HeatRow {
  /** 东财原名（下钻深链的 sector 参数） */
  sector: string;
  /** 行名显示：sector_display 优先，缺省回退原名 */
  displayName: string;
  /** 主题家族（首个非空 cue.family）：下钻落地时按家族回退到判词宇宙里的代表板 */
  family: string | null;
  rank: number;
}

export function buildHeatMatrix(
  timeline: IntradayStatePoint[],
  topN: number = 10,
): { rows: HeatRow[]; cols: string[]; matrix: Map<string, HeatCell[]> } {
  // 收集所有 sector 及其当日 |today_net_yi| 最大值（顺带记首个非空显示名/家族）
  const sectorMaxToday = new Map<string, number>();
  const displayNameOf = new Map<string, string>();
  const familyOf = new Map<string, string>();
  for (const point of timeline) {
    if (point.missing) continue;
    for (const cue of [...(point.rising || []), ...(point.falling || [])]) {
      const abs = Math.abs(cue.today_net_yi ?? 0);
      sectorMaxToday.set(cue.sector, Math.max(sectorMaxToday.get(cue.sector) ?? 0, abs));
      if (!displayNameOf.has(cue.sector) && cue.sector_display) displayNameOf.set(cue.sector, cue.sector_display);
      if (!familyOf.has(cue.sector) && cue.family) familyOf.set(cue.sector, cue.family);
    }
  }
  // top N 排序
  const ranked = [...sectorMaxToday.entries()]
    .sort((a, b) => b[1] - a[1])
    .slice(0, topN);
  const rows = ranked.map(([sector], i) => ({
    sector,
    displayName: displayNameOf.get(sector) || sector,
    family: familyOf.get(sector) || null,
    rank: i + 1,
  }));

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
  onSelect,
}: {
  data: IntradayStateMonitor | null;
  loading: boolean;
  /** 行名点击下钻：(sector 原名, 主题家族)；未传时行名为纯文本 */
  onSelect?: (sector: string, family?: string) => void;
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
  // 「全天节奏」一句话导读（2026-12-11 自节奏带迁入）：与热力矩阵同吃 timeline，
  // 早盘矩阵尚空时也能先给出定调；不加 role="status"（只读导读，不做实时播报区）
  const rhythmSummary = data?.rhythm_summary?.trim() || null;
  const rhythmBar = rhythmSummary ? (
    <div className="intraday-rhythm-summary" aria-label="全天节奏">
      <span>全天节奏</span>
      <strong>{rhythmSummary}</strong>
    </div>
  ) : null;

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
        {rhythmBar}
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
            {onSelect ? "点击行名进入判词工作台。" : ""}
          </p>
        </div>
      </div>
      {rhythmBar}
      <div className="intraday-heatmap-scroll" style={{ overflowX: "auto" }}>
        <div
          className="intraday-heatmap-grid"
          style={{ display: "grid", gridTemplateColumns: gridTemplate, gap: "1px" }}
        >
          {/* 列标签行 */}
          <div style={{ fontSize: 9, color: "#75808a", display: "flex", alignItems: "center", paddingLeft: 4 }}>
            板块{onSelect ? "（可点）" : ""}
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
          {heat.rows.map(({ sector, displayName, family, rank }) => (
            <div key={`label-${sector}`} style={{ fontSize: 10, color: "#2d3943", display: "flex", alignItems: "center", paddingLeft: 4, gap: 3, whiteSpace: "nowrap", overflow: "hidden" }}>
              <span style={{ color: "#94a3ad", fontSize: 9, minWidth: 16 }}>{rank}</span>
              {onSelect ? (
                <button
                  type="button"
                  className="min-w-0 p-0 border-0 bg-transparent text-left cursor-pointer hover:text-indigo-600 dark:hover:text-indigo-400 hover:underline"
                  style={{ font: "inherit", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}
                  title="点击进入判词工作台"
                  onClick={() => onSelect(sector, family ?? undefined)}
                >
                  {displayName}
                </button>
              ) : (
                <span style={{ overflow: "hidden", textOverflow: "ellipsis" }}>{displayName}</span>
              )}
            </div>
          )).flatMap((labelEl, rowIdx) => {
            const { sector } = heat.rows[rowIdx];
            const cells = heat.matrix.get(sector) || [];
            const cellEls = cells.map((cell, colIdx) => {
              const time = heat.cols[colIdx];
              if (cell.value === null) {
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
