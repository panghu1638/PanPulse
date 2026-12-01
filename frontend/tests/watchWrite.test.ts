import { afterEach, describe, expect, it, vi } from "vitest";
import { addWatchlistStock } from "@/lib/api";

describe("watchlist write timeout", () => {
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

    const pending = addWatchlistStock("600519");
    const rejection = expect(pending).rejects.toThrow("添加自选超时，请稍后重试");
    await vi.advanceTimersByTimeAsync(60_000);
    await rejection;

    const init = fetchMock.mock.calls[0][1] as RequestInit;
    expect(new Headers(init.headers).get("X-Stock-Review-Client")).toBe("decision-workbench");
  }, 100);
});
