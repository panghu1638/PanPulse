import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cached, invalidate } from "@/lib/cache";
import {
  addReviewPoolItem,
  deleteReviewPoolItem,
  saveRiskSettings,
  updateReviewPoolItem,
} from "@/lib/api";

describe("cache generation guard & bounded store (Wave 4)", () => {
  beforeEach(() => {
    invalidate();
  });

  it("prevents pre-invalidation in-flight GET from poisoning cache after write", async () => {
    let resolveStale!: (value: string) => void;
    const staleLoader = vi.fn(
      () =>
        new Promise<string>((resolve) => {
          resolveStale = resolve;
        }),
    );

    const inflightPromise = cached("reviews:list", 60_000, staleLoader);
    // 模拟写操作完成触发 invalidate，此时旧 GET 仍在途
    invalidate("reviews:");
    resolveStale("stale-value");
    await expect(inflightPromise).resolves.toBe("stale-value");

    // 紧随其后的读取必须绕过旧值、重新拉取新值
    const freshLoader = vi.fn().mockResolvedValue("fresh-value");
    await expect(cached("reviews:list", 60_000, freshLoader)).resolves.toBe("fresh-value");
    expect(freshLoader).toHaveBeenCalledTimes(1);
  });

  it("evicts oldest entries once store exceeds 256 items", async () => {
    for (let i = 0; i < 270; i += 1) {
      await cached(`k:${i}`, 60_000, async () => i);
    }
    // 最旧的 k:0 应被淘汰，再次读取会重新调用 loader
    const reloadOldest = vi.fn().mockResolvedValue(999);
    await expect(cached("k:0", 60_000, reloadOldest)).resolves.toBe(999);
    expect(reloadOldest).toHaveBeenCalledTimes(1);

    // 最新的 k:269 仍在缓存中
    const reloadNewest = vi.fn().mockResolvedValue(-1);
    await expect(cached("k:269", 60_000, reloadNewest)).resolves.toBe(269);
    expect(reloadNewest).not.toHaveBeenCalled();
  });
});

describe("review pool & risk settings write headers + error detail (Wave 4)", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("all 4 write helpers send X-Stock-Review-Client and surface backend detail", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: false,
      status: 403,
      json: async () => ({ detail: "远程访问只读：写入操作仅限本机工作台" }),
    });
    vi.stubGlobal("window", globalThis);
    vi.stubGlobal("fetch", fetchMock);

    await expect(
      addReviewPoolItem({ review_date: "2026-12-08", symbol: "000001", name: "平安银行" }),
    ).rejects.toThrow("远程访问只读：写入操作仅限本机工作台");

    await expect(updateReviewPoolItem(1, { status: "done" })).rejects.toThrow(
      "远程访问只读：写入操作仅限本机工作台",
    );

    await expect(deleteReviewPoolItem(1)).rejects.toThrow("远程访问只读：写入操作仅限本机工作台");

    await expect(
      saveRiskSettings({
        id: 1,
        account_equity_yuan: 100000,
        available_cash_yuan: 50000,
        daily_pnl_yuan: 0,
        weekly_drawdown_pct: 0,
        daily_loss_limit_pct: 3,
        weekly_drawdown_limit_pct: 6,
        max_portfolio_stop_loss_pct: 5,
        status_date: "2026-12-08",
      }),
    ).rejects.toThrow("远程访问只读：写入操作仅限本机工作台");

    expect(fetchMock).toHaveBeenCalledTimes(4);
    for (const [, init] of fetchMock.mock.calls as [string, RequestInit][]) {
      expect(init.headers).toMatchObject({ "X-Stock-Review-Client": "decision-workbench" });
    }
  });
});
