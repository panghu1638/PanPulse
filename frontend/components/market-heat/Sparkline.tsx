"use client";

import { useMemo } from "react";
import { useNearViewport } from "../useDeferredHashScroll";

export type SparkBar = {
  x: number;
  y: number;
  width: number;
  height: number;
  tone: "up" | "down" | "none";
};

export type SparkGeometry = {
  width: number;
  height: number;
  mid: number;
  maxAbs: number;
  bars: SparkBar[];
};

/**
 * 迷你柱几何计算（纯函数，tests/sparkline.test.ts 的锚点）：
 * 正值从中轴向上涨红、负值向下绿、缺数画灰点、maxAbs<=0 时全部降级为灰点。
 * 与盘中节奏页 CampSparkline 同一画法，抽出来供全站复用。
 */
export function computeSparkBars(
  values: Array<number | null>,
  opts: { height?: number; barWidth?: number; gap?: number; maxAbs?: number } = {},
): SparkGeometry {
  const height = opts.height ?? 22;
  const barWidth = opts.barWidth ?? 4;
  const gap = opts.gap ?? 2;
  const mid = height / 2;
  let maxAbs = opts.maxAbs ?? 0;
  if (opts.maxAbs == null) {
    for (const value of values) {
      if (value != null && Math.abs(value) > maxAbs) maxAbs = Math.abs(value);
    }
  }
  const width = Math.max(0, values.length * (barWidth + gap) - gap);
  const bars = values.map((value, index) => {
    const x = index * (barWidth + gap);
    if (value == null || maxAbs <= 0) {
      return { x, y: mid - 0.5, width: barWidth, height: 1, tone: "none" as const };
    }
    const magnitude = Math.max(1.5, (Math.abs(value) / maxAbs) * (mid - 1.5));
    return value >= 0
      ? { x, y: mid - magnitude, width: barWidth, height: magnitude, tone: "up" as const }
      : { x, y: mid, width: barWidth, height: magnitude, tone: "down" as const };
  });
  return { width, height, mid, maxAbs, bars };
}

/**
 * 行内正负双向迷你柱图（数据墨水风基础件）。
 * 数值本身以文本呈现在旁侧，图形只是冗余编码，svg 标 aria-hidden。
 * 进视口才渲染（useNearViewport），长表格里不产生渲染负担。
 */
export function Sparkline({
  values,
  labels,
  height = 22,
  barWidth = 4,
  gap = 2,
  maxAbs,
  className = "",
}: {
  values: Array<number | null>;
  labels?: string[];
  height?: number;
  barWidth?: number;
  gap?: number;
  maxAbs?: number;
  className?: string;
}) {
  const { ref, isNear } = useNearViewport<HTMLSpanElement>();
  const geo = useMemo(
    () => computeSparkBars(values, { height, barWidth, gap, maxAbs }),
    [values, height, barWidth, gap, maxAbs],
  );
  if (values.length < 2 || geo.maxAbs <= 0) return null;
  const fallbackTitle = values
    .map((value, index) => `${labels?.[index] ?? index + 1}：${value == null ? "--" : value.toFixed(2)}`)
    .join(" · ");
  return (
    <span ref={ref} className={`data-spark ${className}`.trim()} title={fallbackTitle}>
      {isNear && (
        <svg width={geo.width} height={geo.height} aria-hidden="true">
          <line x1={0} x2={geo.width} y1={geo.mid} y2={geo.mid} className="spark-axis" />
          {geo.bars.map((bar, index) => (
            <rect
              key={index}
              x={bar.x}
              y={bar.y}
              width={bar.width}
              height={bar.height}
              rx={1}
              className={`spark-${bar.tone}`}
            />
          ))}
        </svg>
      )}
    </span>
  );
}
