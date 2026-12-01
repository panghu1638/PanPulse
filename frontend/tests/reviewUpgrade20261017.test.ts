import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

// 2026-10-17 个股复盘升级联审（Pi 独立分析 × claude-partner 交叉比对 PASS）：
// A1 BackToTop 死按钮删除（backToTop.test.ts 已另行锁定，此处不重复）
// B1 echartsCore registerTheme 单点统一图表字体/字号，全部 echartsCore
//    消费者机械注入 theme prop（字面量字体栈：canvas 不认 CSS 变量）
// A2 分时图 A 股惯例三连：昨收中线对称 y 轴 / 午休分界竖线 / 整点半点刻度
//    （替换硬编码 interval:29，半天市/停牌窗刻度不再错位）
const read = (p: string) => readFileSync(new URL(p, import.meta.url), "utf8");
const echartsCore = read("../lib/echartsCore.ts");
const intraday = read("../components/IntradayChart.tsx");
const kline = read("../components/KlineChart.tsx");

const THEME_CONSUMERS = [
  "../components/KlineChart.tsx",
  "../components/IntradayChart.tsx",
  "../components/OpeningDashboardPanels.tsx",
  "../components/ScreenerTracker.tsx",
  "../components/intraday/IntradaySentimentPanel.tsx",
  "../components/intraday/IntradayTierCurve.tsx",
  "../components/market-heat/QuadrantChart.tsx",
  "../components/market-heat/TechnologyFlowPanel.tsx",
];

describe("chart theme single source (B1)", () => {
  it("echartsCore registers the gpgzt theme with mono-first font stack and size floors", () => {
    expect(echartsCore).toContain('export const CHART_THEME = "gpgzt"');
    expect(echartsCore).toContain("echarts.registerTheme(CHART_THEME");
    // 数字/英文优先等宽体，中文回退 PingFang/雅黑；轴标签 11px、tooltip 12px 下限
    expect(echartsCore).toContain("Cascadia Mono");
    expect(echartsCore).toContain("PingFang SC");
    expect(echartsCore).toMatch(/fontSize: 11/);
    expect(echartsCore).toMatch(/fontSize: 12/);
    // 全局默认字号不动：防止把 ECharts 默认 12px 的未显式文本降级（终审第2轮提醒）。
    // 精确匹配顶层（无缩进行首）textStyle；tooltip 内层的 fontSize:12 是有意声明
    expect(echartsCore).not.toMatch(/^textStyle: \{ fontFamily: CHART_FONT_STACK, fontSize/m);
  });

  it.each(THEME_CONSUMERS)("%s mounts charts with the shared theme", (path) => {
    const src = read(path);
    expect(src).toContain("theme={CHART_THEME}");
    expect(src).toContain("CHART_THEME } from \"@/lib/echartsCore\"");
  });
});

describe("intraday chart A-share conventions (A2)", () => {
  it("y axis is symmetric around prev_close with a hard breathing floor (REVISE#2)", () => {
    expect(intraday).toContain("Math.max(Math.max(maxP - prev, prev - minP), prev * 0.002)");
    expect(intraday).toContain("min: prev - dev");
    expect(intraday).toContain("max: prev + dev");
  });

  it("draws a lunch-break divider at the first afternoon minute, skipped on half days", () => {
    expect(intraday).toContain('times.find((t) => t >= "13:00")');
    expect(intraday).toContain('formatter: "午休"');
    expect(intraday).toContain("?? null"); // 半天市无午后点则不画
  });

  it("time labels match hour/half-hour via captured HH:MM, robust to seconds/prefix (REVISE#1)", () => {
    expect(intraday).toContain('const m = /(\\d{2}):(\\d{2})/.exec(value)');
    expect(intraday).toContain('m[2] === "00" || m[2] === "30"');
    expect(intraday).not.toContain("interval: 29");
  });

  it("kline chart keeps cross-axis and theme without per-chart font literals", () => {
    expect(kline).toContain('axisPointer: { type: "cross" }');
    expect(kline).not.toContain("fontFamily:"); // 字体只允许在 echartsCore 主题单点定义
  });
});
