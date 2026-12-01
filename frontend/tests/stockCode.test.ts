import { describe, expect, it } from "vitest";

import { stockCode6 } from "../lib/stockCode";

// 盘中节奏审查 2026-09-10 方案4：股票身份键归一——全站 Map/Set 键统一口径
describe("stockCode6 股票身份键归一", () => {
  it("带后缀 ts_code 与六位 symbol 归一到同一键", () => {
    expect(stockCode6("301390.SZ")).toBe("301390");
    expect(stockCode6("600519.SH")).toBe("600519");
    expect(stockCode6("430047.BJ")).toBe("430047");
    expect(stockCode6("301390")).toBe("301390");
    expect(stockCode6("301390.SZ")).toBe(stockCode6("301390"));
  });

  it("空值安全返回空串", () => {
    expect(stockCode6("")).toBe("");
    expect(stockCode6(null)).toBe("");
    expect(stockCode6(undefined)).toBe("");
  });
});
