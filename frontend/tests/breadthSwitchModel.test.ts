import { describe, expect, it } from "vitest";
import { BREADTH_SAMPLE_FLOOR_DAYS, breadthStatLine, breadthTodayBadge } from "@/components/breadthSwitchModel";

describe("breadthStatLine", () => {
  it("零样本", () => {
    expect(breadthStatLine(undefined)).toBe("零样本");
    expect(breadthStatLine({ n: 0, days: 0, win: 0, avg: 0, med: 0 })).toBe("零样本");
  });

  it("交易日不足样本线时明示样本不足、不给均值", () => {
    const line = breadthStatLine({ n: 120, days: BREADTH_SAMPLE_FLOOR_DAYS - 1, win: 41.2, avg: -1.04, med: -1.27 });
    expect(line).toBe("120只/29天·胜41%·中位-1.27%·样本不足");
  });

  it("达到样本线给均值与中位", () => {
    const line = breadthStatLine({ n: 300, days: BREADTH_SAMPLE_FLOOR_DAYS, win: 52, avg: 0.5, med: 0.12 });
    expect(line).toBe("300只/30天·胜52%·均+0.50%·中位+0.12%");
  });
});

describe("breadthTodayBadge", () => {
  it("开/关带10日均占比", () => {
    expect(breadthTodayBadge({ state: "关", avg_ratio: 0.3027, reason: "" })).toBe("宽度开关：关 · 10日均上涨占比 30.3%");
  });

  it("未知透传原因", () => {
    expect(breadthTodayBadge({ state: null, avg_ratio: null, reason: "宽度表缺失" })).toBe("宽度开关：未知（宽度表缺失）");
    expect(breadthTodayBadge(null)).toBe("宽度开关：未知");
  });
});
