"use client";

import dynamic from "next/dynamic";
import { memo, useMemo } from "react";
import { campColors, flow, signed, type DecisionItem } from "./shared";

const ReactECharts = dynamic(
  () => import("echarts-for-react").then((mod) => mod.default),
  { ssr: false, loading: () => null },
);
import echartsCore, { CHART_THEME } from "@/lib/echartsCore";

function QuadrantChart({ items, selectedSector, onSelect, groupLabel }: {
  items: DecisionItem[];
  selectedSector: string;
  onSelect: (sector: string) => void;
  /** 当前分组名（共振确认/观察与轮动…）：空图时区分「口径收紧的正常空」与「数据缺失」 */
  groupLabel?: string;
}) {
  const chartItems = useMemo(
    () => items.filter((item) => item.currentSectorPct != null && item.directFlowRatePct != null),
    [items],
  );
  const { maxStrength, maxActive } = useMemo(() => {
    const strengthValues = chartItems.map((item) => item.currentSectorPct as number);
    const activeValues = chartItems.map((item) => item.directFlowRatePct as number);
    return {
      maxStrength: Math.max(...strengthValues.map(Math.abs), 1),
      maxActive: Math.max(...activeValues.map(Math.abs), 1),
    };
  }, [chartItems]);
  const option = useMemo(() => ({
    animation: false,
    grid: { left: 62, right: 28, top: 34, bottom: 52 },
    tooltip: {
      trigger: "item",
      formatter: (params: { data?: { name?: string; value?: number[]; item?: DecisionItem } }) => {
        const item = params.data?.item;
        if (!item) return params.data?.name || "";
        return [
          `<strong>${item.sectorDisplay} · ${item.campLabel}</strong>`,
          `今日判词：${item.decisionLabel}`,
          `真实板块涨跌：${signed(item.currentSectorPct)}`,
          `板块主力：${flow(item.directTodayNetYi)} / 占成交${signed(item.directFlowRatePct)}`,
          `5日板块主力：${flow(item.directFiveDayNetYi)}`,
          `上涨家数：${item.currentBreadth == null ? "--" : `${item.currentBreadth.toFixed(0)}%`}`,
          `ETF验证：${item.etfCode ? `${item.etfFlowWindow} ${flow(item.recentEtfFlowYi)}` : "无对应ETF"}`,
        ].join("<br />");
      },
    },
    xAxis: {
      type: "value",
      name: "真实板块今日涨跌",
      nameLocation: "middle",
      nameGap: 30,
      min: -Math.max(4, maxStrength * 1.15),
      max: Math.max(4, maxStrength * 1.15),
      axisLabel: { formatter: (value: number) => `${value.toFixed(0)}%` },
      splitLine: { lineStyle: { color: "#e5e7eb" } },
      axisLine: { lineStyle: { color: "#b7bec6" } },
    },
    yAxis: {
      type: "value",
      name: "板块主力净额 / 成交（%）",
      nameLocation: "middle",
      nameGap: 46,
      min: -Math.max(2, maxActive * 1.15),
      max: Math.max(2, maxActive * 1.15),
      axisLabel: { formatter: (value: number) => `${value.toFixed(1)}%` },
      splitLine: { lineStyle: { color: "#e5e7eb" } },
      axisLine: { lineStyle: { color: "#b7bec6" } },
    },
    series: [{
      type: "scatter",
      symbolSize: (value: number[]) => Math.max(12, Math.min(25, 10 + Math.sqrt(Math.abs(value[2] || 1)) * 1.1)),
      labelLayout: { hideOverlap: true },
      data: chartItems.map((item) => ({
        name: item.sector,
        value: [item.currentSectorPct ?? 0, item.directFlowRatePct ?? 0, item.directFundItem?.amount_yi ?? 1],
        item,
        symbol: item.camp === "technology" ? "circle" : item.camp === "defense" ? "rect" : "diamond",
        label: {
          show: item.decisionState === "mainline" || item.decisionState === "retreat" || selectedSector === item.sector,
          formatter: item.sectorDisplay,
          position: "top",
          color: "#3f4a54",
          fontSize: 11,
        },
        itemStyle: {
          color: campColors[item.camp],
          opacity: selectedSector && selectedSector !== item.sector ? 0.35 : 0.9,
          // 边圈编码判词状态：主线=实线粗圈；避险=琥珀虚线圈（risk-off）；
          // 家族名额降级=灰虚线圈——主线0的日子里图上也能区分轮动/避险/降级
          borderColor: selectedSector === item.sector
            ? "#111827"
            : item.decisionState === "mainline"
              ? "#c2410c"
              : item.isHaven
                ? "#b45309"
                : item.quotaDemoted
                  ? "#9ca3af"
                  : "transparent",
          borderWidth: selectedSector === item.sector ? 2 : item.decisionState === "mainline" || item.isHaven || item.quotaDemoted ? 1.6 : 0,
          borderType: item.isHaven || item.quotaDemoted ? "dashed" : "solid",
        },
      })),
      markLine: {
        silent: true,
        symbol: "none",
        label: { show: false },
        lineStyle: { color: "#9ca3af", type: "dashed", width: 1 },
        data: [{ xAxis: 0 }, { yAxis: 0 }],
      },
    }],
    graphic: [
      { type: "text", left: 76, top: 12, style: { text: "跌中主动承接", fill: "#66717b", fontSize: 11 } },
      { type: "text", right: 34, top: 12, style: { text: "涨中净流入（走强）", fill: "#66717b", fontSize: 11 } },
      { type: "text", left: 76, bottom: 18, style: { text: "跌中流出（撤退）", fill: "#66717b", fontSize: 11 } },
      { type: "text", right: 34, bottom: 18, style: { text: "涨中流出（兑现）", fill: "#66717b", fontSize: 11 } },
    ],
  }), [chartItems, maxActive, maxStrength, selectedSector]);

  const chartEvents = useMemo(() => ({
    click: (params: { data?: { name?: string } }) => {
      if (params.data?.name) onSelect(params.data.name);
    },
  }), [onSelect]);

  if (chartItems.length === 0) {
    // 空图必须区分两种成因：分组口径收紧的正常空（共振确认0=非主升相位）
    // 与数据缺失——前者说成"不具备主力资金口径"会被读成数据故障
    const filteredEmpty = items.length === 0;
    return (
      <div className="market-heat-chart-wrap" aria-label="养家视角主线与退潮四象限图">
        <div className="market-heat-chart-empty">
          {filteredEmpty
            ? (groupLabel
              ? `「${groupLabel}」今日无板块——非主升相位不发主线称号属口径收紧的正常结果，不是数据缺失`
              : "当前筛选下没有可画的板块。")
            : "板块主力资金数据缺失，四象限暂不可画。"}
        </div>
      </div>
    );
  }

  return (
    <div className="market-heat-chart-wrap" role="img" aria-label="养家视角主线与退潮四象限图">
      <ReactECharts echarts={echartsCore} theme={CHART_THEME}
        option={option}
        style={{ height: 440, width: "100%" }}
        notMerge
        lazyUpdate
        onEvents={chartEvents}
      />
      <div className="market-heat-quadrant-legend" aria-label="板块阵营图例">
        <span><i className="legend-dot technology" />科技</span>
        <span><i className="legend-dot defense" />防守</span>
        <span><i className="legend-dot other" />其他</span>
        <span title="点的直径=板块当日成交额">大小=成交额</span>
        <span title="琥珀虚线圈=避险阵营（黄金/银行/白酒/红利等，走强=risk-off证据）">◌ 避险</span>
        <span title="橙实线圈=当日主线确认（共振确认）">● 主线</span>
        <span title="灰虚线圈=家族名额降级（当日确认主线满2个）">◌ 名额降级</span>
        <b>{chartItems.length} 个真实板块具备主力资金口径</b>
      </div>
    </div>
  );
}

export default memo(QuadrantChart);
