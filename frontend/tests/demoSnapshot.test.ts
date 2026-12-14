import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  DEMO_READONLY_MESSAGE,
  assertDemoWritable,
  getSnapshotUrl,
  normalizeDemoBasePath,
  resetDemoSnapshotCache,
  resolveDemoGet,
} from "@/lib/demoSnapshot";

const mockBundle = {
  meta: {
    snapshot_date: "2026-11-30",
    generated_at: "2026-12-01T18:00:00+08:00",
    disclaimer: "仅用于展示",
    demo_symbols: ["600519", "300750"],
  },
  stocks_catalog: [
    { symbol: "600519", name: "贵州茅台", market: "SH", industry: "白酒" },
    { symbol: "300750", name: "宁德时代", market: "SZ", industry: "电池" },
  ],
  routes: {
    "/api/stocks/market/overview": { trade_date: "2026-11-30", up_count: 3120 },
    "/api/stocks/market/sector-balance-timeline": { mode: "full", slots: 26 },
    "/api/stocks/market/sector-balance-timeline?mode=intraday_delta": { mode: "intraday_delta", slots: 4 },
    "/api/reviews": [
      { id: 1, symbol: "600519", name: "贵州茅台", review_date: "2026-11-30" },
      { id: 2, symbol: "300750", name: "宁德时代", review_date: "2026-11-30" },
    ],
    "/api/stocks/600519/quote": { symbol: "600519", name: "贵州茅台", close: 1520.0 },
    "/api/stocks/600519/moneyflow": {
      __demo_error__: "需配置 TUSHARE_TOKEN",
      status: 503,
      code: "tushare_token_required",
    },
  },
};

describe("demoSnapshot", () => {
  beforeEach(() => {
    resetDemoSnapshotCache();
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue({
        ok: true,
        status: 200,
        json: async () => mockBundle,
      }),
    );
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    resetDemoSnapshotCache();
  });

  it("supports fuzzy stock search over catalog", async () => {
    const res = await resolveDemoGet<Array<{ symbol: string }>>(
      "/api/stocks/search?keyword=%E8%8C%85%E5%8F%B0",
    );
    expect(res).toHaveLength(1);
    expect(res[0].symbol).toBe("600519");
  });

  it("falls back to path-only snapshot ignoring dynamic date query", async () => {
    const overview = await resolveDemoGet<{ trade_date: string }>(
      "/api/stocks/market/overview?date=2099-01-01",
    );
    expect(overview.trade_date).toBe("2026-11-30");
  });

  it("filters /api/reviews by symbol and resolves /api/reviews/by/:symbol/:date", async () => {
    const filtered = await resolveDemoGet<Array<{ symbol: string }>>(
      "/api/reviews?symbol=300750&limit=500",
    );
    expect(filtered).toHaveLength(1);
    expect(filtered[0].symbol).toBe("300750");

    const byStock = await resolveDemoGet<{ symbol: string }>(
      "/api/reviews/by/600519/2099-01-01",
    );
    expect(byStock.symbol).toBe("600519");

    await expect(resolveDemoGet("/api/reviews/by/000001/2026-11-30")).rejects.toMatchObject({
      status: 404,
    });
  });

  it("returns deep clones so UI mutations do not corrupt cached snapshot", async () => {
    const q1 = await resolveDemoGet<{ close: number }>("/api/stocks/600519/quote");
    q1.close = 9999;
    const q2 = await resolveDemoGet<{ close: number }>("/api/stocks/600519/quote");
    expect(q2.close).toBe(1520.0);
  });

  it("rejects missing routes with graceful 503 error", async () => {
    await expect(resolveDemoGet("/api/stocks/999999/quote")).rejects.toMatchObject({
      status: 503,
      code: "demo_unavailable",
    });
    expect(DEMO_READONLY_MESSAGE).toContain("只读");
  });

  it("converts __demo_error__ snapshot entries into structured errors", async () => {
    await expect(resolveDemoGet("/api/stocks/600519/moneyflow")).rejects.toMatchObject({
      status: 503,
      code: "tushare_token_required",
      message: "需配置 TUSHARE_TOKEN",
    });
  });

  it("normalizes basePath including full URLs and builds snapshot URL", () => {
    expect(normalizeDemoBasePath("")).toBe("");
    expect(normalizeDemoBasePath("/")).toBe("");
    expect(normalizeDemoBasePath("/PanPulse/")).toBe("/PanPulse");
    expect(normalizeDemoBasePath("PanPulse")).toBe("/PanPulse");
    expect(
      normalizeDemoBasePath("https://panghu1638.github.io/PanPulse/"),
    ).toBe("/PanPulse");
    expect(getSnapshotUrl("https://panghu1638.github.io/PanPulse/")).toBe(
      "/PanPulse/demo-snapshot.json",
    );
    expect(getSnapshotUrl("")).toBe("/demo-snapshot.json");
  });

  it("resolves sector-balance-timeline by mode and falls back court snapshots to empty list", async () => {
    const full = await resolveDemoGet<{ mode: string }>(
      "/api/stocks/market/sector-balance-timeline?date=2026-12-14&mode=full",
    );
    expect(full.mode).toBe("full");

    const delta = await resolveDemoGet<{ mode: string }>(
      "/api/stocks/market/sector-balance-timeline?date=2026-12-14&mode=intraday_delta",
    );
    expect(delta.mode).toBe("intraday_delta");

    const snaps = await resolveDemoGet<{ items: unknown[] }>(
      "/api/screeners/court/snapshots?limit=10",
    );
    expect(snaps).toEqual({ items: [] });
  });

  it("blocks writes with 403 in demo mode", () => {
    expect(() => assertDemoWritable(false)).not.toThrow();
    expect(() => assertDemoWritable(true)).toThrow(DEMO_READONLY_MESSAGE);
    try {
      assertDemoWritable(true);
    } catch (err) {
      expect(err).toMatchObject({ status: 403, code: "demo_readonly" });
    }
  });
});
