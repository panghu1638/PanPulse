import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

import { classifyKlineVolumeKind } from "@/components/KlineChart";
import type { KlineItem } from "@/types";

function bar(patch: Partial<KlineItem>): KlineItem {
  return {
    date: "2026-12-09",
    open: 10,
    high: 10.5,
    low: 9.8,
    close: 10.4,
    vol: 2000,
    amount: 20000,
    ...patch,
  };
}

describe("2026-12-09 波段风控主图与分时图修复契约", () => {
  it("classifyKlineVolumeKind 正确区分倍量真阳、放量阴/长上影分歧与常态", () => {
    expect(classifyKlineVolumeKind(bar({ open: 10, high: 10.5, low: 9.9, close: 10.45 }), 2.3)).toBe("yang_surge");
    // 长上影假阳（上影占全幅 80% > 45%）→ diverge_surge
    expect(classifyKlineVolumeKind(bar({ open: 10, high: 11.0, low: 10.0, close: 10.2 }), 2.5)).toBe("diverge_surge");
    // 放量阴线 → diverge_surge
    expect(classifyKlineVolumeKind(bar({ open: 10.5, high: 10.6, low: 9.9, close: 10.0 }), 2.2)).toBe("diverge_surge");
    // 非倍量 → normal
    expect(classifyKlineVolumeKind(bar({ open: 10, high: 10.5, low: 9.9, close: 10.45 }), 1.5)).toBe("normal");
    // 后端显式分类优先
    expect(classifyKlineVolumeKind(bar({}), 1.0, "diverge_surge")).toBe("diverge_surge");
  });

  it("KlineChart 默认隐藏零超额历史B点、启用多空双色X3与过热轨、折叠裸支撑/短压并修复单柱描边", () => {
    const kline = readFileSync(new URL("../components/KlineChart.tsx", import.meta.url), "utf8");
    expect(kline).toContain("useState(false)");
    expect(kline).toContain("多空线(多)");
    expect(kline).toContain("多空线(空)");
    expect(kline).toContain("过热轨");
    expect(kline).toContain("乖离过热·禁追高");
    expect(kline).toContain('"支撑10日低": false');
    expect(kline).toContain('"短压5日高": false');
    expect(kline).toContain('"前高120日": false');
    // 修复旧版把对象传给 itemStyle.color 导致倍量描边失效的 Bug
    expect(kline).toContain("data: volData");
    expect(kline).not.toContain("color: volItemStyle");
  });

  it("IntradayChart 修复午休标签与 11:30/13:00 X轴重叠", () => {
    const intraday = readFileSync(new URL("../components/IntradayChart.tsx", import.meta.url), "utf8");
    expect(intraday).toContain("hideOverlap: true");
    expect(intraday).toContain('position: "insideEndTop", formatter: "午休"');
  });
});
