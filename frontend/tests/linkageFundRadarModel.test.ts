/** 联动雷达展示模型纯函数契约（格式化 / 状态配色 / 分项摘要 / 缺数据纪律）。 */
import { describe, expect, it } from "vitest";
import {
  breakdownSummary,
  formatAmountYuan,
  formatCount,
  formatPct,
  formatRatio,
  formatScore,
  scoreWithCeiling,
  sectorStateClass,
  stockStateClass,
} from "@/components/linkage/linkageFundRadarModel";

describe("联动雷达金额/比率格式化", () => {
  it("元 → 亿，万亿级换算，缺数据不渲染成 0", () => {
    expect(formatAmountYuan(4.25e9)).toBe("42.5亿");
    expect(formatAmountYuan(1.425e12)).toBe("1.43万亿");
    expect(formatAmountYuan(-3.9e10)).toBe("-390.0亿");
    expect(formatAmountYuan(null)).toBe("缺数据");
    expect(formatAmountYuan(undefined)).toBe("缺数据");
  });

  it("涨幅带符号，比率为小数口径，null 全部缺数据", () => {
    expect(formatPct(3.42)).toBe("+3.42%");
    expect(formatPct(-1.2)).toBe("-1.20%");
    expect(formatPct(null)).toBe("缺数据");
    expect(formatRatio(0.086)).toBe("8.60%");
    expect(formatRatio(null)).toBe("缺数据");
    expect(formatCount(null)).toBe("缺数据");
    expect(formatCount(78)).toBe("78");
    expect(formatScore(null)).toBe("缺数据");
    expect(formatScore(86.25)).toBe("86.3");
  });
});

describe("六态状态配色映射", () => {
  it("板块六态严格映射，未知态归中性观察", () => {
    expect(sectorStateClass("加速")).toBe("lfr-state-accel");
    expect(sectorStateClass("扩散")).toBe("lfr-state-diffuse");
    expect(sectorStateClass("启动")).toBe("lfr-state-launch");
    expect(sectorStateClass("背离")).toBe("lfr-state-diverge");
    expect(sectorStateClass("拥挤")).toBe("lfr-state-crowd");
    expect(sectorStateClass("退潮")).toBe("lfr-state-ebb");
    expect(sectorStateClass("观察")).toBe("lfr-state-watch");
    expect(sectorStateClass(null)).toBe("lfr-state-watch");
  });

  it("个股六态映射，盘面状态映射", () => {
    expect(stockStateClass("核心共振")).toBe("lfr-state-accel");
    expect(stockStateClass("跟随确认")).toBe("lfr-state-diffuse");
    expect(stockStateClass("独走")).toBe("lfr-state-launch");
    expect(stockStateClass("资金背离")).toBe("lfr-state-diverge");
    expect(stockStateClass("高位滞涨")).toBe("lfr-state-crowd");
    expect(stockStateClass("退潮")).toBe("lfr-state-ebb");
    expect(stockStateClass(undefined)).toBe("lfr-state-watch");
  });
});

describe("分项与总分展示（缺数据不摊权重）", () => {
  it("分项摘要逐项输出，缺失项标缺数据", () => {
    expect(breakdownSummary(null)).toBe("无分项");
    expect(breakdownSummary([])).toBe("无分项");
    const text = breakdownSummary([
      { key: "net_inflow", label: "主力净流入强度", weight: 0.25, raw: 1, score: 90, status: "ok" },
      { key: "stock_diffusion", label: "个股扩散度", weight: 0.1, raw: null, score: null, status: "missing" },
    ]);
    expect(text).toBe("主力净流入强度(25%) 90分 · 个股扩散度(10%) 缺数据");
  });

  it("总分 = 实得分 / 有效权重上限", () => {
    expect(scoreWithCeiling({ total_score: 86.2, effective_weight: 1 })).toBe("86.2 / 上限100%");
    expect(scoreWithCeiling({ total_score: 88.3, effective_weight: 0.9 })).toBe("88.3 / 上限90%");
    expect(scoreWithCeiling({ total_score: null, effective_weight: 0 })).toBe("缺数据");
  });
});
