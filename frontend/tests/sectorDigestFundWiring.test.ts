/** 板块资金窗接线回归（2026-09-23 审查 P1）：DigestSection 透传断线案——
 * 9/8 上线以来 boardFundMap/fundWindowAt 停在 SectorLimitDigest 入参层，
 * up 区 DigestSection 调用没透传，buildBoardMetrics 恒拿 null，「资金窗±X.X亿」
 * 从未上屏。纯函数测试（intradayUpgrade.test.ts 的 buildBoardMetrics）测不到
 * JSX 接线层，这里用 renderToStaticMarkup 串断言锁整条链——vitest 是 node
 * 环境只收 .test.ts，故 createElement 而非 JSX，不引 testing-library 新依赖。 */
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import SectorLimitDigest from "@/components/intraday/SectorLimitDigest";
import type { MarketLimitStock } from "@/types";

function stock(code: string, name: string, industry: string): MarketLimitStock {
  return {
    symbol: code,
    ts_code: `${code}.SZ`,
    name,
    industry,
    price: 10,
    pct_chg: 10,
    amount_yi: 5,
    turnover_pct: 10,
    sealed_amount_yi: 2,
    streak: 1,
    limit_days: 1,
    limit_count: 1,
    first_limit_time: "09:31:00",
    last_limit_time: "09:31:00",
    open_count: 0,
  } as MarketLimitStock;
}

// 同行业 3 家成真板块组（单家会归并「其他」，boardFund 键对不上组名）
const upStocks = [
  stock("300001", "甲", "电子"),
  stock("300002", "乙", "电子"),
  stock("300003", "丙", "电子"),
];

function renderDigest(extra: Record<string, unknown> = {}): string {
  return renderToStaticMarkup(createElement(SectorLimitDigest, {
    upStocks,
    downStocks: [],
    brokenStocks: [],
    snapshots: null,
    loading: false,
    error: "",
    poolMode: "live",
    ...extra,
  } as never));
}

describe("板块资金窗接线（SectorLimitDigest → DigestSection → BoardMetricsLine）", () => {
  it("有资金档的板渲染「资金窗+X.X亿」，检查点时间进 tooltip", () => {
    const html = renderDigest({
      boardFundMap: new Map([["电子", { window: 3.2, today: 8.1 }]]),
      fundWindowAt: "2026-09-23 10:30:00",
    });
    expect(html).toContain("资金窗+3.2亿");
    expect(html).toContain("10:30 档");
  });

  it("负净额带负号", () => {
    const html = renderDigest({
      boardFundMap: new Map([["电子", { window: -1.2, today: -3 }]]),
      fundWindowAt: null,
    });
    expect(html).toContain("资金窗-1.2亿");
  });

  it("无资金档的板不硬造 0.0亿（boardFundMap 缺该板/整体未传都不得出现资金窗）", () => {
    const html = renderDigest({
      boardFundMap: new Map([["别的板", { window: 1, today: 2 }]]),
      fundWindowAt: null,
    });
    expect(html).not.toContain("资金窗");
    // 整体未传（旧行为=断线形态）同样不出现——接线修好与否以传入为准
    expect(renderDigest()).not.toContain("资金窗");
  });

  it("archive 徽标带真实归属日（盘前/节假日回退档自证归属）", () => {
    const html = renderDigest({
      poolMode: "archive",
      poolTradeDate: "2026-09-22",
    });
    expect(html).toContain("已冻结·09-22 收盘终态档");
  });
});
