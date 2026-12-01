"use client";
/** ECharts 按需注册（全量引入的替代）。
 *
 * 六个图表组件共用这一份注册表：新增 series 类型或组件（visualMap/toolbox 等）
 * 必须在这里登记，否则运行时静默缺图。注册项来自对现有 option 的枚举：
 * line/bar/candlestick/scatter + markLine/markPoint/markArea + dataZoom + legend 等。
 */
import * as echarts from "echarts/core";
import {
  BarChart, CandlestickChart, GraphChart, HeatmapChart, LineChart, SankeyChart, ScatterChart,
} from "echarts/charts";
import {
  DataZoomComponent,
  GraphicComponent,
  GridComponent,
  LegendComponent,
  MarkAreaComponent,
  MarkLineComponent,
  MarkPointComponent,
  TitleComponent,
  TooltipComponent,
  VisualMapComponent,
} from "echarts/components";
import { CanvasRenderer } from "echarts/renderers";

// 2026-10-17 联审 B1：全局图表主题「gpgzt」单点统一字体与字号。
// 此前各图 option 不设 textStyle，canvas 内回退浏览器默认 sans-serif，
// 轴标签/tooltip 与全局 --font-ui/--font-data 观感割裂。fontFamily 用字面量
// 栈（canvas 不认 CSS 变量）：数字/英文落到等宽体保证对齐，中文回退
// PingFang/雅黑。字号只做轴标签 11px 下限声明（B3 硬指标）——全局默认
// 不动，避免把 ECharts 默认 12px 的未显式设置文本降级（终审第2轮提醒）。
const CHART_FONT_STACK =
  '"Cascadia Mono", "SFMono-Regular", Consolas, "Liberation Mono", "PingFang SC", "Microsoft YaHei", monospace';

export const CHART_THEME = "gpgzt";

echarts.registerTheme(CHART_THEME, {
  textStyle: { fontFamily: CHART_FONT_STACK },
  legend: { textStyle: { fontFamily: CHART_FONT_STACK } },
  tooltip: { textStyle: { fontFamily: CHART_FONT_STACK, fontSize: 12 } },
  categoryAxis: {
    axisLabel: { fontFamily: CHART_FONT_STACK, fontSize: 11 },
    axisLine: { lineStyle: { color: "#c9d1d8" } },
  },
  valueAxis: {
    axisLabel: { fontFamily: CHART_FONT_STACK, fontSize: 11 },
    splitLine: { lineStyle: { color: "#e8ecef" } },
  },
});

echarts.use([
  BarChart,
  CandlestickChart,
  GraphChart,
  HeatmapChart,
  LineChart,
  SankeyChart,
  ScatterChart,
  DataZoomComponent,
  GraphicComponent,
  GridComponent,
  LegendComponent,
  MarkAreaComponent,
  MarkLineComponent,
  MarkPointComponent,
  TitleComponent,
  TooltipComponent,
  VisualMapComponent,
  CanvasRenderer,
]);

export default echarts;
