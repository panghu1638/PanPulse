"use client";
/**
 * 指数分时条（03 作战一屏 · 阶段 2，2026-10-02）：上证/深成/创业板三指数
 * 最近一个交易时段的 1 分钟微曲线 + 现值 + 涨跌幅。
 *
 * - 数据源是本任务**唯一获批的新上游**（后端 /market/index-trends，东财
 *   trends2）；降级/失败显性透出原因，不渲染假线（market-source-degradation
 *   spec：degraded payload 同构、indexes 空）。
 * - 零渲染期读钟（static-prerender-deploy 三禁）：挂载 effect 才拉取，首帧
 *   两端一致输出占位；盘后自然显示 session=closed 全天线，本组件不读时钟
 *   不读 URL（时段徽标吃响应 session 字段，不本地判定）。
 * - 轮询 60s 对齐后端缓存，走 useIntradayMinutePolling 既有面板级闸门
 *   （交易日今日才转、午休/盘后不空转、不注册 visibilitychange 补打）。
 * - 阶段 3 驾驶舱常驻条会重排挂载位置：本组件自取数，只吃轮询闸 props。
 */
import { useCallback, useEffect, useRef, useState } from "react";

import { getIndexTrends } from "@/lib/api";
import { signed } from "@/lib/format";
import type { IndexTrend, IndexTrendsResponse } from "@/types";
import { useIntradayMinutePolling } from "../useIntradayMinutePolling";

/** 数据源小字（悬停透出后端完整 source_note）。source 吃响应字段映射：
 *  东财 trends2 主源 / 腾讯 minute 备源（2026-10-02 备源补丁：东财掐连时
 *  后端逐指数回退腾讯并标注 source，前端如实显示，不冒充主源） */
const SOURCE_LABELS: Record<string, string> = {
  eastmoney: "数据源：东财 trends2",
  tencent: "数据源：腾讯 minute（东财掐连备源）",
  "eastmoney+tencent": "数据源：东财+腾讯备源混供",
};
const sourceLabelOf = (source?: string) =>
  (source && SOURCE_LABELS[source]) || SOURCE_LABELS.eastmoney;

/** 时段徽标文字（口径在后端：live=当日线在走 / closed=最近交易日全天线） */
export const INDEX_SESSION_LABELS = {
  live: "盘中实时",
  closed: "收盘",
} as const;

export type IndexSparkGeometry = {
  width: number;
  height: number;
  /** 昨收参考线 y：值域并入昨收，线在参考线上方=红区、下方=绿区（分时图同语义） */
  baselineY: number;
  /** polyline points 属性值 "x1,y1 x2,y2 …" */
  points: string;
};

/** 微曲线几何（纯函数，tests 锁口径）：值域取 [min(价,昨收), max(价,昨收)]，
 *  全平盘时线与参考线重合（span 兜底 1 防除零）。点数<2 不画线。 */
export function indexSparklineGeometry(
  prices: number[],
  prevClose: number,
  opts: { width?: number; height?: number; padding?: number } = {},
): IndexSparkGeometry | null {
  const width = opts.width ?? 92;
  const height = opts.height ?? 26;
  const padding = opts.padding ?? 2;
  if (prices.length < 2 || !Number.isFinite(prevClose)) return null;
  let lo = prevClose;
  let hi = prevClose;
  for (const price of prices) {
    if (price < lo) lo = price;
    if (price > hi) hi = price;
  }
  const span = hi - lo || 1;
  const step = (width - padding * 2) / (prices.length - 1);
  const yOf = (price: number) =>
    height - padding - ((price - lo) / span) * (height - padding * 2);
  const coords = prices.map((price, index) => {
    const x = (padding + index * step).toFixed(1);
    const y = yOf(price).toFixed(1);
    return `${x},${y}`;
  });
  return { width, height, baselineY: +yOf(prevClose).toFixed(1), points: coords.join(" ") };
}

function IndexTrendCell({ item }: { item: IndexTrend }) {
  const prices = item.points.map((point) => point.price);
  const geo = indexSparklineGeometry(prices, item.prev_close);
  const up = item.pct_chg >= 0;
  const span = `${item.points[0]?.t ?? ""}–${item.points[item.points.length - 1]?.t ?? ""}`;
  const avgNote = item.avg != null ? ` · 均线 ${item.avg.toFixed(2)}${item.last >= item.avg ? "(站上)" : "(跌破)"}` : "";
  return (
    <div
      className="idx-cell"
      title={`${item.name} 昨收 ${item.prev_close.toFixed(2)}${avgNote} · ${item.points.length} 分钟点 · ${span}`}
    >
      <span className="idx-cell-name">{item.name}</span>
      {geo && (
        <svg
          className="idx-spark"
          width={geo.width}
          height={geo.height}
          viewBox={`0 0 ${geo.width} ${geo.height}`}
          aria-hidden="true"
        >
          <line x1={0} x2={geo.width} y1={geo.baselineY} y2={geo.baselineY} className="idx-spark-base" />
          <polyline points={geo.points} className={`idx-spark-line ${up ? "up" : "down"}`} />
        </svg>
      )}
      <div className="idx-cell-nums">
        <b className="idx-last">{item.last.toFixed(2)}</b>
        <span className={up ? "text-up" : "text-down"}>{signed(item.pct_chg)}</span>
      </div>
    </div>
  );
}

export default function IndexTrendsStrip({
  date,
  todayIsTradingDay,
}: {
  /** 轮询闸（面板级惯例）：交易日今日才转，历史页/盘后不空转 */
  date: string;
  todayIsTradingDay?: boolean | null;
}) {
  const [data, setData] = useState<IndexTrendsResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const generationRef = useRef(0);

  const load = useCallback(async () => {
    const generation = ++generationRef.current;
    setLoading(true);
    setError("");
    try {
      const result = await getIndexTrends();
      if (generation !== generationRef.current) return;
      setData(result);
    } catch (loadError) {
      if (generation !== generationRef.current) return;
      setError((loadError as Error).message || "指数分时暂时不可用");
    } finally {
      if (generation === generationRef.current) setLoading(false);
    }
  }, []);

  // 挂载后拉取（不读钟不读 URL；date 只做轮询闸，分时恒为最近交易时段）
  useEffect(() => {
    void load();
  }, [load]);

  // 60s 轮询对齐后端缓存：交易日今日才转、午休/盘后不空转
  useIntradayMinutePolling(() => void load(), { date, todayIsTradingDay });

  const session = data?.session ?? null;
  const isDegraded = Boolean(data?.degraded);
  const sourceLabel = sourceLabelOf(data?.source);
  const spread = data?.style_spread ?? null;

  return (
    <section className="index-trends-strip" aria-label="指数分时">
      <div className="idx-strip-head">
        <b>指数分时</b>
        {isDegraded ? (
          <span className="idx-session degraded">源降级</span>
        ) : (
          session && (
            <span className={`idx-session ${session}`}>{INDEX_SESSION_LABELS[session]}</span>
          )
        )}
        {spread && !isDegraded && (
          <span
            className={`shrink-0 whitespace-nowrap px-2 py-0.5 rounded text-[11px] font-mono font-bold ${
              spread.regime === "small_lead"
                ? "bg-rose-100 text-rose-700 dark:bg-rose-950/60 dark:text-rose-300"
                : spread.regime === "large_lead"
                  ? "bg-emerald-100 text-emerald-700 dark:bg-emerald-950/60 dark:text-emerald-300"
                  : "bg-slate-100 text-slate-600 dark:bg-slate-800 dark:text-slate-300"
            }`}
            title={`大小盘风格剪刀差 = 中证1000(${signed(spread.small_pct)}) − 上证50(${signed(spread.large_pct)})；正值=小盘题材占优，负值=权重压小盘`}
          >
            {spread.label} {signed(spread.spread_pct)}
          </span>
        )}
        <small
          title={
            isDegraded
              ? data?.degraded?.detail || data?.degraded?.note || data?.source_note || sourceLabel
              : data?.source_note || sourceLabel
          }
        >
          {isDegraded
            ? "数据源：暂不可用"
            : `${sourceLabel}${data && data.trade_date ? ` · ${data.trade_date}` : ""}`}
        </small>
      </div>

      {data && data.degraded && (
        <div className="idx-degraded" role="status">
          <b>指数分时降级：数据源不可用</b>
          <p>{data.degraded.note}</p>
        </div>
      )}

      {data && !data.degraded && (
        <div className="idx-strip-cells">
          {data.indexes.map((item) => (
            <IndexTrendCell key={item.code} item={item} />
          ))}
        </div>
      )}

      {!data && loading && <div className="idx-empty">正在读取指数分时...</div>}
      {!data && !loading && error && (
        <div className="idx-empty is-error" role="alert">{error}</div>
      )}
    </section>
  );
}
