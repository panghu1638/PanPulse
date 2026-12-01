import { afterEach, describe, expect, it, vi } from "vitest";
import { refreshScreenerStats } from "@/lib/api";

describe("screener write timeout", () => {
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("aborts a hung write at 60s and carries the local write marker", async () => {
    vi.useFakeTimers();
    vi.stubGlobal("window", { setTimeout, clearTimeout });
    const fetchMock = vi.fn((_url: string, init?: RequestInit) => new Promise<never>((_resolve, reject) => {
      init?.signal?.addEventListener("abort", () => reject(new DOMException("Aborted", "AbortError")));
    }));
    vi.stubGlobal("fetch", fetchMock);

    const pending = refreshScreenerStats(1, "all");
    const rejection = expect(pending).rejects.toThrow("选股跟踪操作超时，请稍后重试");
    await vi.advanceTimersByTimeAsync(60_000);
    await rejection;

    const init = fetchMock.mock.calls[0][1] as RequestInit;
    expect(new Headers(init.headers).get("X-Stock-Review-Client")).toBe("decision-workbench");
  });
});
