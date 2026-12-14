"use client";
import { memo, useMemo, useState } from "react";
import dynamic from "next/dynamic";
import type { KlineItem, Review, StockIndicators } from "@/types";

// echarts 只在客户端渲染
const ReactECharts = dynamic(
  () => import("echarts-for-react").then((mod) => mod.default),
  { ssr: false, loading: () => null },
);
import echartsCore, { CHART_THEME } from "@/lib/echartsCore";

function ma(data: (number | null)[], n: number): (number | null)[] {
  const out: (number | null)[] = [];
  for (let i = 0; i < data.length; i++) {
    if (i < n - 1) {
      out.push(null);
      continue;
    }
    let s = 0;
    let ok = true;
    for (let j = i - n + 1; j <= i; j++) {
      if (data[j] == null) {
        ok = false;
        break;
      }
      s += data[j] as number;
    }
    out.push(ok ? s / n : null);
  }
  return out;
}

function isValidPrice(value: number | null | undefined): value is number {
  return value != null && Number.isFinite(value) && value > 0;
}

// 倍量阈值：与后端 stock_indicators 保持一致
const VOL_MULTIPLE_THRESHOLD = 2;

export function classifyKlineVolumeKind(
  item: KlineItem,
  volMultiple: number | null | undefined,
  backendKind?: "yang_surge" | "diverge_surge" | "normal",
): "yang_surge" | "diverge_surge" | "normal" {
  if (backendKind) return backendKind;
  if (volMultiple == null || volMultiple < VOL_MULTIPLE_THRESHOLD) return "normal";
  if (item.open == null || item.high == null || item.low == null || item.close == null) return "yang_surge";
  const span = item.high - item.low;
  const isTrueYang = item.close >= item.open && (span <= 0 || (item.high - item.close) <= span * 0.45);
  return isTrueYang ? "yang_surge" : "diverge_surge";
}

function KlineChart({ data, review, indicators }: {
  data: KlineItem[];
  review?: Review;
  indicators?: StockIndicators | null;
}) {
  // 2026-12-09 实证法庭拍板：X_44 买信号全市场 T+1 零超额（t=+0.68），默认关闭避免诱发冲动交易；
  // 保留 X_45 破位警示（T+5 超额 -0.47%, t=-2.81），历史 B 点降为手动可选开关。
  const [showLegacyBuy, setShowLegacyBuy] = useState(false);

  const derived = useMemo(() => {
    if (!data || data.length === 0) return null;

    const dates = data.map((d) => d.date);
    const closes = data.map((d) => d.close);
    const ohlc = data.map((d) => [d.open, d.close, d.low, d.high]);
    const vols = data.map((d) => d.vol);
    const colors = data.map((d) =>
      d.open != null && d.close != null && d.close >= d.open ? "#ef5350" : "#26a69a",
    );
    const last20 = data.slice(-20).filter((d) => d.close != null);
    const firstClose = last20[0]?.close || 0;
    const lastClose = last20[last20.length - 1]?.close || 0;
    const perf20 = firstClose ? ((lastClose / firstClose) - 1) * 100 : null;
    const high20 = Math.max(...last20.map((d) => d.high || 0));
    const low20 = Math.min(...last20.map((d) => d.low || Infinity));

    // 波段风控主图指标按日期对齐（接口与K线同窗口，按日期映射防错位）
    const indMap = new Map((indicators?.items || []).map((item) => [item.date, item]));
    const indOf = (i: number) => indMap.get(dates[i]);
    const x3BullLine = dates.map((_, i) => {
      const x3 = indOf(i)?.x3 ?? null;
      const c = closes[i];
      if (x3 == null || c == null) return null;
      return c >= x3 ? x3 : null;
    });
    const x3BearLine = dates.map((_, i) => {
      const x3 = indOf(i)?.x3 ?? null;
      const c = closes[i];
      if (x3 == null || c == null) return null;
      return c < x3 ? x3 : null;
    });
    const overheatLine = dates.map((_, i) => indOf(i)?.overheat ?? null);
    const suppLine = dates.map((_, i) => indOf(i)?.supp ?? null);
    const presLine = dates.map((_, i) => indOf(i)?.pres ?? null);
    const phighLine = dates.map((_, i) => indOf(i)?.phigh ?? null);
    const hasIndicators = indicators != null && indicators.count > 0;
    const hasOverheat = overheatLine.some((v) => v != null);

    const signalPoints = hasIndicators
      ? data.flatMap((d, i) => {
          const ind = indOf(i);
          if (!ind) return [];
          const points: { coord: [string, number]; dir: "buy" | "sell" }[] = [];
          if (showLegacyBuy && ind.buy && d.low != null) points.push({ coord: [d.date, d.low], dir: "buy" });
          if (ind.sell && d.high != null) points.push({ coord: [d.date, d.high], dir: "sell" });
          return points;
        })
      : [];

    const priceLines: { value: number; name: string; color: string; lineType: string }[] = [];
    if (review) {
      if (isValidPrice(review.holding_cost)) {
        priceLines.push({ value: review.holding_cost, name: "成本", color: "#546e7a", lineType: "solid" });
      }
      if (isValidPrice(review.stop_price)) {
        priceLines.push({ value: review.stop_price, name: "防守", color: "#ef5350", lineType: "dashed" });
      }
      if (isValidPrice(review.initial_stop_price) && review.initial_stop_price !== review.stop_price) {
        priceLines.push({ value: review.initial_stop_price, name: "初始止损", color: "#b71c1c", lineType: "dotted" });
      }
      if (isValidPrice(review.target_price)) {
        priceLines.push({ value: review.target_price, name: "目标", color: "#2e7d32", lineType: "dashed" });
      }
    }
    const markLineData: Record<string, unknown>[] = priceLines.map((line) => ({
      yAxis: line.value,
      lineStyle: { color: line.color, type: line.lineType, width: 1 },
      label: {
        position: "insideEndTop",
        formatter: `${line.name} ${line.value.toFixed(2)}`,
        color: line.color,
        fontSize: 10,
      },
    }));
    // 复盘日竖线：历史复盘时标出「那天」在图上的位置
    if (review?.review_date && dates.includes(review.review_date)) {
      markLineData.push({
        xAxis: review.review_date,
        lineStyle: { color: "#f59e0b", type: "solid", width: 1 },
        label: { position: "end", formatter: "复盘日", color: "#f59e0b", fontSize: 10 },
      });
    }
    const markLine = markLineData.length > 0 ? { silent: true, symbol: "none", data: markLineData } : undefined;

    const entryIndex = review?.entry_date ? dates.indexOf(review.entry_date) : -1;
    const entryHigh = entryIndex >= 0 ? data[entryIndex].high : null;
    const markPointData: Record<string, unknown>[] = [];
    if (entryIndex >= 0 && entryHigh != null) {
      markPointData.push({
        coord: [dates[entryIndex], entryHigh],
        symbol: "pin",
        symbolSize: 36,
        itemStyle: { color: "#f59e0b" },
        label: { show: true, formatter: "入场", color: "#fff", fontSize: 10 },
      });
    }
    // 默认仅展示实证有效的 X_45 破位警示（▼）；历史 B 点按需开关显示
    for (const point of signalPoints) {
      markPointData.push({
        coord: point.coord,
        symbol: "triangle",
        symbolSize: 9,
        symbolRotate: point.dir === "buy" ? 0 : 180,
        itemStyle: { color: point.dir === "buy" ? "#d81b60" : "#00897b" },
        label: {
          show: true,
          position: point.dir === "buy" ? "bottom" : "top",
          formatter: point.dir === "buy" ? "B" : "破",
          color: point.dir === "buy" ? "#d81b60" : "#00897b",
          fontSize: 10,
          fontWeight: 700,
        },
      });
    }
    const markPoint = markPointData.length > 0 ? { silent: true, data: markPointData } : undefined;

    const lineValues = priceLines.map((line) => line.value);
    const mainYAxis = lineValues.length > 0
      ? {
          scale: true, splitArea: { show: true },
          min: (extent: { min: number }) => Math.min(extent.min, Math.min(...lineValues) * 0.99),
          max: (extent: { max: number }) => Math.max(extent.max, Math.max(...lineValues) * 1.01),
        }
      : { scale: true, splitArea: { show: true } };

    const legendData = ["日K", "MA5", "MA10", "MA20", "成交量"];
    if (hasIndicators) {
      const insert = hasOverheat
        ? ["多空线(多)", "多空线(空)", "过热轨", "支撑10日低", "短压5日高", "前高120日"]
        : ["多空线(多)", "多空线(空)", "支撑10日低", "短压5日高", "前高120日"];
      legendData.splice(1, 0, ...insert);
    }

    // 2026-12-09 主图去噪：默认点亮 日K + 多空双色X3 + 过热轨 + MA5/MA20 + 成交量；
    // 裸支撑/短压/前高/MA10 默认折叠，避免 8 线蜘蛛网并与系统机械防守价打架（点图例可随时开启）
    const legendSelected: Record<string, boolean> = {
      MA10: false,
      "支撑10日低": false,
      "短压5日高": false,
      "前高120日": false,
    };

    const indicatorLines = hasIndicators
      ? [
          { name: "多空线(多)", data: x3BullLine, color: "#9333ea", width: 2, type: "solid" as const },
          { name: "多空线(空)", data: x3BearLine, color: "#16a34a", width: 2, type: "solid" as const },
          ...(hasOverheat
            ? [{ name: "过热轨", data: overheatLine, color: "#0891b2", width: 1.3, type: "dashed" as const }]
            : []),
          { name: "支撑10日低", data: suppLine, color: "#26a69a", width: 1, type: "dashed" as const },
          { name: "短压5日高", data: presLine, color: "#fb8c00", width: 1, type: "dashed" as const },
          { name: "前高120日", data: phighLine, color: "#9e9e9e", width: 1, type: "dotted" as const },
        ]
      : [];

    // 2026-12-09 修复 ECharts 单柱描边 Bug：必须挂在 data[i].itemStyle（旧版传对象给 itemStyle.color 失效）
    // 同时区分「倍量真阳（琥珀描边）」与「放量阴/长上影分歧（青蓝描边警惕派发）」
    const volData = vols.map((v, i) => {
      const ind = indOf(i);
      const kind = classifyKlineVolumeKind(data[i], ind?.vol_multiple, ind?.vol_kind);
      const baseColor = colors[i];
      if (kind === "yang_surge") {
        return {
          value: v,
          itemStyle: { color: baseColor, borderColor: "#f59e0b", borderWidth: 1.6 },
        };
      }
      if (kind === "diverge_surge") {
        return {
          value: v,
          itemStyle: { color: baseColor, borderColor: "#0284c7", borderWidth: 1.6 },
        };
      }
      return {
        value: v,
        itemStyle: { color: baseColor, borderColor: "transparent", borderWidth: 0 },
      };
    });

    const option = {
      animation: false,
      legend: { data: legendData, selected: legendSelected, top: 0, type: "scroll" },
      tooltip: { trigger: "axis", axisPointer: { type: "cross" } },
      axisPointer: { link: [{ xAxisIndex: "all" }] },
      grid: [
        { left: 54, right: 16, top: "12%", height: "58%" },
        { left: 54, right: 16, top: "76%", height: "16%" },
      ],
      xAxis: [
        {
          type: "category", data: dates, scale: true, boundaryGap: false,
          splitLine: { show: false }, min: "dataMin", max: "dataMax",
        },
        {
          type: "category", gridIndex: 1, data: dates, scale: true,
          boundaryGap: false, splitLine: { show: false },
          min: "dataMin", max: "dataMax", axisLabel: { show: false },
        },
      ],
      yAxis: [
        mainYAxis,
        { gridIndex: 1, splitNumber: 2, axisLabel: { show: false } },
      ],
      dataZoom: [
        { type: "inside", xAxisIndex: [0, 1], start: 60, end: 100 },
        { show: true, xAxisIndex: [0, 1], type: "slider", top: "94%", start: 60, end: 100 },
      ],
      series: [
        {
          name: "日K", type: "candlestick", data: ohlc,
          itemStyle: {
            color: "#ef5350", color0: "#26a69a",
            borderColor: "#ef5350", borderColor0: "#26a69a",
          },
          ...(markLine ? { markLine } : {}),
          ...(markPoint ? { markPoint } : {}),
        },
        ...indicatorLines.map((line) => ({
          name: line.name, type: "line" as const, data: line.data,
          smooth: false, showSymbol: false,
          lineStyle: { width: line.width, color: line.color, type: line.type },
          itemStyle: { color: line.color },
        })),
        { name: "MA5", type: "line", data: ma(closes, 5), smooth: false, lineStyle: { width: 1 }, showSymbol: false },
        { name: "MA10", type: "line", data: ma(closes, 10), smooth: false, lineStyle: { width: 1 }, showSymbol: false },
        { name: "MA20", type: "line", data: ma(closes, 20), smooth: false, lineStyle: { width: 1 }, showSymbol: false },
        {
          name: "成交量", type: "bar", xAxisIndex: 1, yAxisIndex: 1, data: volData,
        },
      ],
    };

    const lastInd = indicators?.items?.[indicators.items.length - 1];
    const lastMultiple = lastInd?.vol_multiple ?? null;
    const latestDevPct = indicators?.latest_dev_pct ?? lastInd?.dev_pct ?? null;
    const latestIsOverheat = Boolean(indicators?.latest_is_overheat ?? lastInd?.is_overheat);
    const overheatThresholdPct = indicators?.overheat_threshold_pct ?? null;
    const limitUp20d = indicators?.limit_up_20d ?? null;
    const limitUp60d = indicators?.limit_up_60d ?? null;
    return {
      option,
      perf20,
      high20,
      low20,
      hasIndicators,
      lastMultiple,
      latestDevPct,
      latestIsOverheat,
      overheatThresholdPct,
      limitUp20d,
      limitUp60d,
    };
  }, [data, review, indicators, showLegacyBuy]);

  if (!derived) {
    return <div className="card text-gray-600 text-sm">暂无K线数据</div>;
  }

  const {
    option,
    perf20,
    high20,
    low20,
    hasIndicators,
    lastMultiple,
    latestDevPct,
    latestIsOverheat,
    overheatThresholdPct,
    limitUp20d,
    limitUp60d,
  } = derived;

  return (
    <section className="tool-panel p-0 overflow-hidden">
      <header className="panel-header">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2 mt-1">
            <h2 className="section-title m-0">量价结构{hasIndicators ? " · 波段风控主图" : ""}</h2>
            {latestIsOverheat && (
              <span
                className="px-2 py-0.5 rounded text-[11px] font-bold bg-rose-50 text-rose-700 border border-rose-200"
                title={overheatThresholdPct != null ? `收盘偏离多空线超过 +${overheatThresholdPct}% 过热轨，全市场实证5日超额 -0.99% (t=-2.72)，严禁追高` : "乖离过热，严禁追高"}
              >
                乖离过热·禁追高
              </span>
            )}
            {limitUp20d != null && limitUp60d != null && (limitUp20d > 0 || limitUp60d > 0) && (
              <span className="px-1.5 py-0.5 rounded text-[11px] font-mono bg-slate-100 text-slate-600">
                涨停 20日{limitUp20d}次 · 60日{limitUp60d}次
              </span>
            )}
          </div>
          {(hasIndicators || lastMultiple != null) && (
            <div className="stat-label mt-1 flex flex-wrap items-center gap-x-2 gap-y-1">
              <span>紫/绿多空线 · 青虚线过热轨(禁追高) · ▼破位警示 · 琥珀=倍量真阳 / 青蓝=放量分歧</span>
              {hasIndicators && (
                <button
                  type="button"
                  className="text-[11px] underline text-slate-500 hover:text-slate-800"
                  onClick={() => setShowLegacyBuy((v) => !v)}
                  title="X_44 历史买点经全市场 174 交易日实证无显著超额（t=+0.68），默认隐藏"
                >
                  {showLegacyBuy ? "隐藏历史B点" : "显示历史B点"}
                </button>
              )}
            </div>
          )}
        </div>
        <div className="flex gap-4 text-right shrink-0">
          {latestDevPct != null && (
            <div>
              <span className="stat-label" title="收盘价相对 X3 多空线的偏离率">偏离多空线</span>
              <b className={`block font-mono text-sm ${latestIsOverheat ? "text-rose-600" : latestDevPct >= 0 ? "text-up" : "text-down"}`}>
                {latestDevPct > 0 ? "+" : ""}{latestDevPct.toFixed(1)}%
              </b>
            </div>
          )}
          <div>
            <span className="stat-label" title="最近20根收盘的首尾区间涨幅（跨19个交易日）">20日涨跌</span>
            <b className={`block font-mono ${perf20 != null && perf20 < 0 ? "text-down" : "text-up"}`}>
              {perf20 == null ? "--" : `${perf20 > 0 ? "+" : ""}${perf20.toFixed(2)}%`}
            </b>
          </div>
          <div className="hidden sm:block">
            <span className="stat-label">量比5均</span>
            <b className={`block font-mono text-sm ${lastMultiple != null && lastMultiple >= VOL_MULTIPLE_THRESHOLD ? "text-amber-600" : ""}`}>
              {lastMultiple == null ? "--" : `${lastMultiple.toFixed(2)}×`}
            </b>
          </div>
          <div className="hidden md:block">
            <span className="stat-label">20日区间</span>
            <b className="block font-mono text-sm">
              {Number.isFinite(low20) ? low20.toFixed(2) : "--"} - {high20 ? high20.toFixed(2) : "--"}
            </b>
          </div>
        </div>
      </header>
      <div className="px-2 pb-2">
        <ReactECharts echarts={echartsCore} theme={CHART_THEME} option={option} style={{ height: 440 }} notMerge lazyUpdate />
      </div>
    </section>
  );
}

export default memo(KlineChart);
