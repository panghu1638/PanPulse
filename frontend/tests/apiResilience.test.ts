import { afterEach, describe, expect, it, vi } from "vitest";
import { deleteReview, listReviewVersions } from "@/lib/api";

describe("api resilience (Wave 1)", () => {
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it("jget does not retry 4xx responses and surfaces backend detail", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: false,
      status: 400,
      statusText: "Bad Request",
      json: async () => ({ detail: "纪律拦截：参数非法" }),
    });
    vi.stubGlobal("window", globalThis);
    vi.stubGlobal("fetch", fetchMock);

    await expect(listReviewVersions(1)).rejects.toThrow("纪律拦截：参数非法");
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("jget does not retry AbortError timeouts", async () => {
    const fetchMock = vi.fn().mockRejectedValue(new DOMException("Aborted", "AbortError"));
    vi.stubGlobal("window", globalThis);
    vi.stubGlobal("fetch", fetchMock);

    await expect(listReviewVersions(2)).rejects.toThrow("数据接口响应超时");
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("jget retries once on 5xx and succeeds on second attempt", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce({
        ok: false,
        status: 503,
        statusText: "Service Unavailable",
        json: async () => ({ detail: "上游暂不可用" }),
      })
      .mockResolvedValueOnce({
        ok: true,
        status: 200,
        json: async () => [],
      });
    vi.stubGlobal("window", globalThis);
    vi.stubGlobal("fetch", fetchMock);

    await expect(listReviewVersions(3)).resolves.toEqual([]);
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("deleteReview carries local write header, checks r.ok, and throws backend detail", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: false,
      status: 403,
      json: async () => ({ detail: "远程访问只读：写入操作仅限本机工作台" }),
    });
    vi.stubGlobal("window", globalThis);
    vi.stubGlobal("fetch", fetchMock);

    await expect(deleteReview(42)).rejects.toThrow("远程访问只读：写入操作仅限本机工作台");
    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(init.method).toBe("DELETE");
    expect(init.headers).toMatchObject({ "X-Stock-Review-Client": "decision-workbench" });
    expect(init.signal).toBeInstanceOf(AbortSignal);
  });

  it("deleteReview aborts hung requests at 60s", async () => {
    vi.useFakeTimers();
    const fetchMock = vi.fn((_url: string, init?: RequestInit) => new Promise((_resolve, reject) => {
      init?.signal?.addEventListener("abort", () => reject(new DOMException("Aborted", "AbortError")));
    }));
    vi.stubGlobal("window", globalThis);
    vi.stubGlobal("fetch", fetchMock);

    const pending = deleteReview(99);
    const assertion = expect(pending).rejects.toThrow("删除复盘超时");
    await vi.advanceTimersByTimeAsync(60_000);
    await assertion;
  });
});
