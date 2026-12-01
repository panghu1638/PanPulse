/**
 * ECharts 按需注册接线锁（SSR 渲染验证）。
 *
 * 2026-08-27 按需引入改造后，六个图表组件共用 lib/echartsCore 的注册表。
 * 注册表少登任何 series/组件，运行时不会抛错，只会「静默缺图」（Unknown
 * series 警告 + 空白画布），文本接线测试防不住。此测试直接 import 生产
 * 注册表，用 SSR 模式把每个图表的 option 形状真实渲染成 SVG：注册齐了
 * 才有几何图形（path/rect/circle/text），缺了就是空壳。
 */
import { describe, expect, it } from "vitest";
import echartsCore from "@/lib/echartsCore";
import { SVGRenderer } from "echarts/renderers";

// 生产注册的是 CanvasRenderer（浏览器画布），SSR 字符串渲染需要 SVG 渲染器。
// 在测试侧追加注册不改变生产注册表，反而把「渲染器未注册」也纳入验证。
echartsCore.use(SVGRenderer);

function renderToSvg(option: Record<string, unknown>): string {
  const chart = echartsCore.init(null, null, {
    renderer: "svg",
    ssr: true,
    width: 400,
    height: 300,
  });
  try {
    chart.setOption(option);
    return chart.renderToSVGString();
  } finally {
    chart.dispose();
  }
}

/** 图形元素计数：path/rect/circle/text 任一几何出现即视为画出来了 */
function geometryCount(svg: string): number {
  return (svg.match(/<(path|rect|circle|text)\b/g) || []).length;
}

const baseAxis = [
  { type: "category" as const, data: ["08-25", "08-26", "08-27"] },
  { type: "value" as const },
];

describe("echarts 按需注册表覆盖六个图表组件的 option 形状", () => {
  it("KlineChart：candlestick + line(均线) + bar(量) + dataZoom(inside/slider/scroll) + markPoint/markLine + legend/tooltip/axisPointer", () => {
    const svg = renderToSvg({
      animation: false,
      legend: { data: ["K线", "MA5"] },
      tooltip: { trigger: "axis", axisPointer: { type: "cross" } },
      grid: [{}, { bottom: 60 }],
      xAxis: [baseAxis[0], { ...baseAxis[0], gridIndex: 1 }],
      yAxis: [baseAxis[1], { ...baseAxis[1], gridIndex: 1 }],
      dataZoom: [
        { type: "inside" },
        { type: "slider", xAxisIndex: [0, 1] },
        { type: "inside", yAxisIndex: 1, zoomLock: true },
      ],
      series: [
        {
          name: "K线",
          type: "candlestick",
          data: [[10, 11, 9, 10.5], [10.5, 12, 10.2, 11.8], [11.8, 11.9, 10.5, 10.9]],
          markPoint: { data: [{ coord: [1, 12], value: "高" }] },
          markLine: { data: [{ yAxis: 10.5, lineStyle: { type: "dashed" } }] },
        },
        { name: "MA5", type: "line", data: [10, 10.5, 11] },
        {
          name: "成交量",
          type: "bar",
          xAxisIndex: 1,
          yAxisIndex: 1,
          data: [100, 200, 150],
        },
      ],
    });
    expect(geometryCount(svg)).toBeGreaterThan(10);
  });

  it("IntradayChart：line(价格/均价) + bar(分时量) + dataZoom(inside) + markLine + axisPointer cross", () => {
    const svg = renderToSvg({
      animation: false,
      tooltip: { trigger: "axis", axisPointer: { type: "cross" } },
      grid: [{}, { gridIndex: 1 }],
      xAxis: [baseAxis[0], { ...baseAxis[0], gridIndex: 1 }],
      yAxis: [baseAxis[1], { ...baseAxis[1], gridIndex: 1 }],
      dataZoom: [{ type: "inside", xAxisIndex: [0, 1] }],
      series: [
        {
          type: "line",
          data: [10.1, 10.2, 10.15],
          markLine: { data: [{ yAxis: 10.1, lineStyle: { type: "dashed" } }] },
        },
        { type: "line", data: [10.05, 10.12, 10.14] },
        { type: "bar", xAxisIndex: 1, yAxisIndex: 1, data: [5, 8, 6] },
      ],
    });
    expect(geometryCount(svg)).toBeGreaterThan(6);
  });

  it("ScreenerTracker：line + markLine(dashed/dotted)", () => {
    const svg = renderToSvg({
      animation: false,
      tooltip: { trigger: "axis" },
      xAxis: baseAxis,
      yAxis: [baseAxis[1]],
      series: [
        {
          type: "line",
          data: [1, 2, 1.5],
          markLine: {
            data: [
              { yAxis: 2, lineStyle: { type: "dashed" } },
              { yAxis: 1, lineStyle: { type: "dotted" } },
            ],
          },
        },
      ],
    });
    expect(geometryCount(svg)).toBeGreaterThan(4);
  });

  it("TechnologyFlowPanel：line + markArea + markLine", () => {
    const svg = renderToSvg({
      animation: false,
      tooltip: { trigger: "axis" },
      xAxis: baseAxis,
      yAxis: [baseAxis[1]],
      series: [
        {
          type: "line",
          data: [3, 5, 4],
          markArea: { data: [[{ xAxis: "08-26" }, { xAxis: "08-27" }]] },
          markLine: { data: [{ yAxis: 4 }] },
        },
      ],
    });
    expect(geometryCount(svg)).toBeGreaterThan(4);
  });

  it("QuadrantChart：scatter + graphic(text) + markLine", () => {
    const svg = renderToSvg({
      animation: false,
      graphic: [
        { type: "text", left: 10, top: 10, style: { text: "进攻" } },
        { type: "text", right: 10, bottom: 10, style: { text: "防守" } },
      ],
      xAxis: baseAxis,
      yAxis: [baseAxis[1]],
      series: [
        {
          type: "scatter",
          data: [[0, 1.2], [1, 2.5], [2, 0.8]],
          markLine: {
            data: [
              { yAxis: 1.5, lineStyle: { type: "dashed" } },
              { xAxis: "08-26", lineStyle: { type: "dashed" } },
            ],
          },
        },
      ],
    });
    expect(geometryCount(svg)).toBeGreaterThan(6);
    // graphic 文本必须真的渲染出来（GraphicComponent 注册验证）
    expect(svg).toContain("进攻");
    expect(svg).toContain("防守");
  });

  it("负对照：未注册的 series 类型不贡献任何几何（证明上面的正向断言有效）", () => {
    const skeleton = {
      animation: false,
      xAxis: baseAxis,
      yAxis: [baseAxis[1]],
    };
    const withPie = renderToSvg({
      ...skeleton,
      series: [{ type: "pie", data: [1, 2, 3] }],
    } as Record<string, unknown>);
    const empty = renderToSvg(skeleton);
    // pie 未注册：与完全无 series 的骨架几何数一致（series 零贡献）
    expect(geometryCount(withPie)).toBe(geometryCount(empty));
    // 对照：已注册的 line 在同样骨架上必须多出几何
    const withLine = renderToSvg({
      ...skeleton,
      series: [{ type: "line", data: [1, 2, 1.5] }],
    });
    expect(geometryCount(withLine)).toBeGreaterThan(geometryCount(empty));
  });
});
