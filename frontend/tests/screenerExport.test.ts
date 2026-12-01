import { describe, expect, it } from "vitest";
import { buildDayCodesText, buildOverviewCodesText, buildScreenerText, sanitizeExportFileName } from "@/components/screenerExport";
import type { TodayOverviewItem } from "@/lib/api";
import type { ScreenerPick } from "@/types";

const pick = {
  id: 1,
  screener_id: 7,
  pick_date: "2026-08-04",
  symbol: "600001",
  name: "测试|股票",
  entry_close: 10,
  entry_trade_date: "2026-08-04",
  note: "X_44买入",
  sector: "软件服务",
  // risk_level 是策略标签（各选股器写入中文标签），不是英文风险枚举
  risk_level: "缩量企稳",
  day_returns: [2.5],
  max_return_pct: 2.5,
  end_return_pct: 2.5,
  next_day_return_pct: 2.5,
  day_excess: [1.2],
  max_excess_pct: 1.2,
  end_excess_pct: 1.2,
  next_day_excess_pct: 1.2,
  settled: false,
  available_days: 1,
  evaluated_at: "2026-08-04",
  created_at: "2026-08-04",
} satisfies ScreenerPick;

describe("buildScreenerText", () => {
  it("exports only tracked stock data as plain text", () => {
    const text = buildScreenerText([pick]);

    expect(text).toContain("股票代码：600001");
    expect(text).toContain("名称：测试|股票");
    expect(text).toContain("行业：软件服务");
    expect(text).toContain("策略标签：缩量企稳");
    expect(text).toContain("入选日期：2026-08-04");
    expect(text).toContain("基准价格：10.00（录入=信号日收盘，评估后=T+1开盘买入价）");
    expect(text).toContain("累计涨幅：+2.50%");
    expect(text).toContain("状态：进行中");
    expect(text).toContain("备注：X_44买入");
    expect(text).not.toContain("风险："); // 旧「风险：正常」行已换成真实策略标签
    expect(text).not.toContain("选股方案");
    expect(text).not.toContain("观察天数");
    expect(text).not.toContain("达标阈值");
    expect(text).not.toContain("统计摘要");
  });

  it("marks unbuyable picks as void instead of settled", () => {
    const unbuyable = {
      ...pick,
      unbuyable: true,
      settled: true,
      day_returns: [],
      available_days: 0,
    } satisfies ScreenerPick;
    const text = buildScreenerText([unbuyable]);

    expect(text).toContain("状态：一字未买（不计战绩）");
    expect(text).not.toContain("状态：已结算");
  });

  it("falls back when strategy tag is empty", () => {
    const untagged = { ...pick, risk_level: "" } satisfies ScreenerPick;
    expect(buildScreenerText([untagged])).toContain("策略标签：未标注");
  });

  it("replaces Windows-invalid filename characters", () => {
    expect(sanitizeExportFileName("测试/方案:一*")).toBe("测试_方案_一_");
  });
});

describe("buildDayCodesText", () => {
  it("returns latest-batch codes only, six digits, one per line", () => {
    // 后端契约：pick_date DESC, id DESC —— picks[0] 即最新批次
    const day1 = { ...pick, pick_date: "2026-08-31", symbol: "600540.SH" };
    const latest = [
      { ...pick, pick_date: "2026-09-01", symbol: "000560.SZ" },
      { ...pick, pick_date: "2026-09-01", symbol: "300364.SZ" },
      { ...pick, pick_date: "2026-09-01", symbol: "600127.SH" },
      day1,
    ] satisfies ScreenerPick[];

    const { date, codes, count } = buildDayCodesText(latest);

    expect(date).toBe("2026-09-01");
    expect(count).toBe(3);
    expect(codes).toBe("000560\n300364\n600127");
  });

  it("handles empty list", () => {
    expect(buildDayCodesText([])).toEqual({ date: "", codes: "", count: 0 });
  });
});

describe("buildOverviewCodesText", () => {
  const item = (symbol: string, strategies: TodayOverviewItem["strategies"]): TodayOverviewItem => ({
    symbol,
    name: `名-${symbol}`,
    sector: "软件服务",
    latest_cum: null,
    best_sort: 1,
    strategies,
  });
  const strat = (id: number, name: string) => ({ screener_id: id, screener_name: name, note: "", risk: "" });

  it("returns six-digit codes of all merged candidates, one per line", () => {
    const { codes, count } = buildOverviewCodesText([
      item("000560.SZ", [strat(2, "#2 板块")]),
      item("300364.SZ", [strat(2, "#2 板块"), strat(18, "#18 梯队")]),
      item("600127.SH", [strat(13, "#13 企稳")]),
    ]);

    expect(codes).toBe("000560\n300364\n600127");
    expect(count).toBe(3);
  });

  it("handles empty list", () => {
    expect(buildOverviewCodesText([])).toEqual({ codes: "", count: 0 });
  });
});
