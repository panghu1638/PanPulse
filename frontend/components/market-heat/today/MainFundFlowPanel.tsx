"use client";

import dynamic from "next/dynamic";
import { memo, useEffect, useMemo, useState } from "react";
import type { MainFundFlowResponse } from "@/types";
import { getMainFundFlow } from "@/lib/api";
import echartsCore, { CHART_THEME } from "@/lib/echartsCore";
import { flowBanner, flowChart, fmtAmount, fmtNet, pctileText, windowRows } from "./mainFundFlowModel";

const ReactECharts = dynamic(
  () => import("echarts-for-react").then((mod) => mod.default),
  { ssr: false, loading: () => null },
);

const UP_HEX = "#d84a4a";   // 项目 --up：红=买入/净流入
const DOWN_HEX = "#168c7c"; // 项目 --down：绿=卖出/净流出
const RANGES = [7, 20, 60] as const;

/** 全市场主力资金 7/20/60 日（2026-11-13）：Tushare 盘后口径，只展示不入闸；
 * 与盘中节奏分层曲线（THS 口径）方向一致、数值不同，不拼接。
 *  embedded（2026-12-10 进化审）：嵌入 03 折叠抽屉时不画外框与重复 <h2>，只留一行紧凑口径说明。 */
function MainFundFlowPanel({
  date,
  embedded = false,
  onSettled,
}: {
  date: string;
  embedded?: boolean;
  onSettled?: (date: string) => void;
}) {
  const [data, setData] = useState<MainFundFlowResponse | null>(null);
  const [error, setError] = useState(false);
  const [range, setRange] = useState<number>(7);

  useEffect(() => {
    let alive = true;
    setError(false);
    getMainFundFlow(date || undefined)
      .then((resp) => {
        if (alive) {
          setData(resp);
          onSettled?.(date);
        }
      })
      .catch(() => {
        if (alive) {
          setError(true);
          onSettled?.(date);
        }
      });
    return () => { alive = false; };
  }, [date, onSettled]);

  const chartOption = useMemo(() => {
    if (!data?.days?.length) return null;
    const chart = flowChart(data.days, range);
    type Tip = { axisValue: string; seriesName: string; value: number | null; marker: string };
    // 左右轴都按 ±最大绝对值对称，两轴零线重合（否则净额零线与买卖柱零线错位）
    // 上限取「4 等分后刻度为 1/2/2.5/5×10^k」的整数档，两轴同为 4 等分刻度对齐；
    // 净额轴多留 50% 余量，让负值标签（画在点下方）不压到底部日期
    const absMax = (vals: Array<number | null>, headroom = 1) => {
      const raw = (Math.max(1, ...vals.map((v) => Math.abs(v ?? 0))) * headroom) / 4;
      const mag = 10 ** Math.floor(Math.log10(raw));
      const f = [1, 2, 2.5, 5, 10].find((k) => k * mag >= raw) ?? 10;
      return 4 * f * mag;
    };
    const flowMax = absMax([...chart.buy, ...chart.sell]);
    const netMax = absMax(chart.net, 1.5);
    return {
      tooltip: {
        trigger: "axis",
        // 卖出柱画成负值，悬停按绝对额显示；净额带符号并附文字（色盲可及）
        formatter: (params: Tip[]) => [
          params[0]?.axisValue ?? "",
          ...params.map((p) => `${p.marker}${p.seriesName} ${
            p.seriesName === "主力净额"
              ? `${fmtNet(p.value)}${p.value == null ? "" : p.value >= 0 ? " 净流入" : " 净流出"}`
              : fmtAmount(p.value == null ? null : Math.abs(p.value))
          }`),
        ].join("<br/>"),
      },
      legend: { data: ["主力买入", "主力卖出", "主力净额"], top: 0 },
      grid: { left: 56, right: 56, top: 30, bottom: 28 },
      xAxis: { type: "category", data: chart.dates },
      yAxis: [
        { type: "value", name: "买卖额(亿)", min: -flowMax, max: flowMax, interval: flowMax / 4, axisLabel: { formatter: (v: number) => `${Math.abs(Math.round(v))}` } },
        { type: "value", name: "净额(亿)", min: -netMax, max: netMax, interval: netMax / 4, splitLine: { show: false }, axisLabel: { formatter: (v: number) => `${Math.round(v)}` } },
      ],
      series: [
        { name: "主力买入", type: "bar", stack: "flow", data: chart.buy, itemStyle: { color: UP_HEX, opacity: 0.55 } },
        { name: "主力卖出", type: "bar", stack: "flow", data: chart.sell, itemStyle: { color: DOWN_HEX, opacity: 0.55 } },
        {
          name: "主力净额", type: "line", yAxisIndex: 1, connectNulls: false,
          // 净额标签逐点着色：正值红字在点上方、负值绿字在点下方，白底加粗压在柱子上也清楚
          data: chart.net.map((v) => (v == null ? null : {
            value: v,
            label: { position: v >= 0 ? "top" : "bottom", color: v >= 0 ? UP_HEX : DOWN_HEX },
          })),
          symbol: "circle", symbolSize: 8, lineStyle: { color: "#1f2d3a", width: 2 },
          itemStyle: { color: (p: { value: number | null }) => ((p.value ?? 0) >= 0 ? UP_HEX : DOWN_HEX) },
          label: {
            show: range <= 7, fontSize: 13, fontWeight: "bold", distance: 8,
            backgroundColor: "rgba(255,255,255,0.9)", borderRadius: 3, padding: [2, 4],
            formatter: (p: { value: number | null }) => (p.value == null ? "" : `${p.value > 0 ? "+" : ""}${p.value.toFixed(0)}`),
          },
        },
      ],
    };
  }, [data, range]);

  const banner = data ? flowBanner(data) : null;
  const rows = data?.windows ? windowRows(data.windows) : [];
  const latest = data?.days?.length ? data.days[data.days.length - 1] : null;

  const meta = `Tushare 盘后口径（主力=特大单+大单，全市场逐股加总）· 截至 ${data?.trade_date ?? "--"} · 只展示，不入闸`;

  return (
    <section
      id="main-fund-flow"
      className={embedded ? "main-fund-panel is-embedded" : "market-heat-panel main-fund-panel"}
      aria-label="全市场主力资金"
    >
      {embedded ? (
        <p className="etf-share-meta">{meta}</p>
      ) : (
        <div className="market-heat-panel-head compact">
          <div>
            <h2>全市场主力资金 · 7/20/60日</h2>
            <p>{meta}</p>
          </div>
        </div>
      )}
      {error && <p className="etf-share-banner warn">全市场主力资金读取失败</p>}
      {!data && !error && <p className="etf-share-empty main-fund-pad">正在读取全市场主力资金...</p>}
      {banner && <p className={`etf-share-banner ${banner.tone}`}>{banner.text}</p>}
      {data && data.status !== "unavailable" && (
        <div className="etf-share-body">
          {latest && (
            <div className="etf-share-chips">
              <span>{latest.date.slice(5)} 主力净额 <strong className={(latest.main_net ?? 0) >= 0 ? "up" : "down"}>{fmtNet(latest.main_net)}</strong></span>
              <span>特大单 <strong>{fmtNet(latest.elg_net)}</strong></span>
              <span>大单 <strong>{fmtNet(latest.lg_net)}</strong></span>
              <span>散户(中+小) <strong>{fmtNet(latest.retail_net)}</strong></span>
              <span>净占比 <strong>{latest.net_ratio_pct == null ? "缺档" : `${latest.net_ratio_pct.toFixed(2)}%`}</strong></span>
              <span><strong>{pctileText(data.pctile_60, data.pctile_samples)}</strong></span>
            </div>
          )}
          <table className="main-fund-windows">
            <thead><tr><th>窗口</th><th>累计净额</th><th>主力买入</th><th>主力卖出</th><th title="净额÷成交额（四档买入合计）">净占比</th></tr></thead>
            <tbody>
              {rows.map((row) => (
                <tr key={row.key}>
                  <td>{row.label}{row.note && <small>{row.note}</small>}</td>
                  <td className={row.tone}>{row.net}</td>
                  <td>{row.buy}</td>
                  <td>{row.sell}</td>
                  <td className={row.tone}>{row.ratio}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <div className="etf-share-block">
            <div className="etf-share-block-head">
              <h3>逐日主力买入 / 卖出 / 净额</h3>
              <div className="etf-share-toggle">
                {RANGES.map((n) => (
                  <button key={n} type="button" className={range === n ? "active" : ""} onClick={() => setRange(n)}>{n}日</button>
                ))}
              </div>
            </div>
            {chartOption && (
              <ReactECharts echarts={echartsCore} theme={CHART_THEME} option={chartOption} style={{ height: 260, width: "100%" }} notMerge lazyUpdate />
            )}
            <p className="etf-share-empty">A股大单口径主力长期偏净流出，看净占比与分位比看绝对值更有参照；与盘中节奏分层曲线（同花顺口径）方向一致、数值不同。</p>
          </div>
        </div>
      )}
    </section>
  );
}

export default memo(MainFundFlowPanel);
