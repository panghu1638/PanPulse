"use client";
import { memo, useMemo } from "react";
import dynamic from "next/dynamic";
import type { StockIntraday } from "@/types";

// echarts 只在客户端渲染
const ReactECharts = dynamic(
  () => import("echarts-for-react").then((mod) => mod.default),
  { ssr: false, loading: () => null },
);
import echartsCore, { CHART_THEME } from "@/lib/echartsCore";

function IntradayChart({ intraday, loading }: { intraday: StockIntraday | null; loading?: boolean }) {
  const option = useMemo(() => {
    const minutes = intraday?.minutes || [];
    if (!minutes.length) return null;
    const times = minutes.map((m) => m.time);
    const prev = intraday?.prev_close ?? minutes[0]?.price ?? null;
    const up = prev == null ? true : minutes[minutes.length - 1].price >= prev;
    const lineColor = up ? "#ef5350" : "#26a69a";

    // 2026-10-17 联审 A2①：y 轴以昨收为中线对称（A股分时惯例），涨跌幅度
    // 一眼可比。REVISE#2：偏离下界显式两步——一字板全价=昨收时实际波动为 0，
    // prev*0.002 呼吸位硬兜底防 min==max 轴退化，再乘 8% 余量
    const prices = minutes.map((m) => m.price);
    const maxP = Math.max(...prices);
    const minP = Math.min(...prices);
    const symmetricY = prev != null && prev > 0
      ? (() => {
          const dev = Math.max(Math.max(maxP - prev, prev - minP), prev * 0.002) * 1.08;
          return { min: prev - dev, max: prev + dev };
        })()
      : null;

    // 2026-10-17 联审 A2③：时间刻度只落在整点/半点（回调式 interval），
    // 满窗/半天/停牌任意的分钟数下刻度都对齐惯例位，不再硬编码 interval 29。
    // REVISE#1：取首个 HH:MM 捕获组判分钟位，对 "09:30"/带秒/带日期前缀均稳
    // （判官建议的 slice(-5) 在带秒格式下会把每一分钟都判中，故用捕获组）
    const halfHourInterval = (_index: number, value: string) => {
      const m = /(\d{2}):(\d{2})/.exec(value);
      return m != null && (m[2] === "00" || m[2] === "30");
    };

    // 2026-10-17 联审 A2②：午休分界竖线（午后首个分钟点处），半天市无午后点则不画
    const afternoonStart = times.find((t) => t >= "13:00") ?? null;

    return {
      animation: false,
      legend: { data: ["价格", "均价"], top: 0 },
      tooltip: {
        trigger: "axis",
        axisPointer: { type: "cross" },
        valueFormatter: (v: number) => (v == null ? "--" : v.toFixed(2)),
      },
      grid: [
        { left: 54, right: 16, top: "12%", height: "56%" },
        { left: 54, right: 16, top: "76%", height: "16%" },
      ],
      xAxis: [
        { type: "category", data: times, boundaryGap: false, axisLabel: { interval: halfHourInterval, hideOverlap: true } },
        { type: "category", gridIndex: 1, data: times, boundaryGap: false, axisLabel: { show: false } },
      ],
      yAxis: [
        symmetricY
          ? {
              min: symmetricY.min,
              max: symmetricY.max,
              splitArea: { show: true },
              splitNumber: 4,
              axisLabel: { formatter: (v: number) => v.toFixed(2) },
            }
          : { scale: true, splitArea: { show: true }, axisLabel: { formatter: (v: number) => v.toFixed(2) } },
        { gridIndex: 1, splitNumber: 2, axisLabel: { show: false } },
      ],
      dataZoom: [{ type: "inside", xAxisIndex: [0, 1], start: 0, end: 100 }],
      series: [
        {
          name: "价格", type: "line", data: minutes.map((m) => m.price),
          showSymbol: false, lineStyle: { width: 1.2, color: lineColor },
          itemStyle: { color: lineColor },
          ...(prev != null
            ? {
                markLine: {
                  silent: true, symbol: "none",
                  data: [
                    {
                      yAxis: prev,
                      lineStyle: { color: "#9e9e9e", type: "dashed", width: 1 },
                      label: { position: "insideEndTop", formatter: `昨收 ${prev.toFixed(2)}`, color: "#9e9e9e", fontSize: 10 },
                    },
                    ...(afternoonStart
                      ? [{
                          xAxis: afternoonStart,
                          lineStyle: { color: "#b0bec5", type: "dotted", width: 1 },
                          label: { position: "insideEndTop", formatter: "午休", color: "#90a4ae", fontSize: 10 },
                        }]
                      : []),
                  ],
                },
              }
            : {}),
        },
        {
          name: "均价", type: "line", data: minutes.map((m) => m.avg),
          showSymbol: false, lineStyle: { width: 1, color: "#f59e0b" },
          itemStyle: { color: "#f59e0b" },
        },
        {
          name: "分时量", type: "bar", xAxisIndex: 1, yAxisIndex: 1,
          data: minutes.map((m) => m.vol),
          itemStyle: {
            color: (p: { dataIndex: number }) =>
              minutes[p.dataIndex].price >= (minutes[p.dataIndex - 1]?.price ?? minutes[p.dataIndex].price)
                ? "#ef5350" : "#26a69a",
          },
        },
      ],
    };
  }, [intraday]);

  return (
    <section className="tool-panel p-0 overflow-hidden">
      <header className="panel-header">
        <div>

          <h2 className="section-title mt-1">当日分时 · {intraday?.trade_date || "--"}</h2>
        </div>
        <span className="stat-label">分时量红绿按分钟涨跌着色 · 金线为均价</span>
      </header>
      <div className="px-2 pb-2">
        {loading && !intraday ? (
          <div className="text-gray-600 text-sm py-8 text-center">正在加载分时数据...</div>
        ) : option ? (
          <ReactECharts echarts={echartsCore} theme={CHART_THEME} option={option} style={{ height: 300 }} notMerge lazyUpdate />
        ) : (
          <div className="text-gray-600 text-sm py-8 text-center">
            {intraday?.reason || "该日分时暂不可用"}
          </div>
        )}
      </div>
    </section>
  );
}

export default memo(IntradayChart);
