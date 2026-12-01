import { createElement } from "react";
import { readFileSync } from "node:fs";
import { act, create, type ReactTestRenderer } from "react-test-renderer";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { getWatchlistSnapshot } from "@/lib/api";
import type { WatchlistSnapshot } from "@/types";

/* 自选快照单一数据源（03 作战一屏阶段 3，2026-10-02）：useWatchSnapshot
 * 的模块级 store 语义锁——PRD R4「轮询不翻倍」。
 * - 同屏多消费方共享一条 10s interval（10s 一拍一请求，不随消费方数量翻倍）；
 * - 引用计数：最后一个消费方卸载才停轮询；
 * - 并发合并：进行中的请求被复用（refresh 与轮询 tick 撞车只发一次）；
 * - 失败保旧快照只亮错（对齐原 /watch 页行为）。
 * 轮询闸门 mock 为恒过（真实三道闸归 useIntradayMinutePolling 自测）；
 * 每用例 vi.resetModules 重建 store 单例，互不串档。 */

vi.mock("@/lib/api", () => ({
  getWatchlistSnapshot: vi.fn(),
}));
vi.mock("@/components/useIntradayMinutePolling", () => ({
  intradayPollingTickAllowed: vi.fn(() => true),
}));

const fetchMock = vi.mocked(getWatchlistSnapshot);

interface HookValue {
  snapshot: WatchlistSnapshot | null;
  loading: boolean;
  error: string;
  refresh: () => Promise<void>;
}

function snap(n: number): WatchlistSnapshot {
  return {
    today: "2026-10-02",
    generated_at: `2026-10-02T10:0${n}:00+08:00`,
    is_trading_day: true,
    in_session: true,
    stocks: [],
  };
}

const renderers: ReactTestRenderer[] = [];

async function mountConsumers(count: number, sink: HookValue[]) {
  const { useWatchSnapshot } = await import("@/components/watch/useWatchSnapshot");
  const Consumer = () => {
    const value = useWatchSnapshot() as HookValue;
    sink.push(value);
    return null;
  };
  const tree = createElement(
    "div",
    null,
    ...Array.from({ length: count }, () => createElement(Consumer)),
  );
  let renderer!: ReactTestRenderer;
  await act(async () => {
    renderer = create(tree);
  });
  renderers.push(renderer);
  return renderer;
}

async function unmount(renderer: ReactTestRenderer) {
  await act(async () => {
    renderer.unmount();
  });
}

beforeEach(() => {
  vi.useFakeTimers();
  // node 环境 window 未定义：store 的 interval 走 window.setInterval
  vi.stubGlobal("window", { setInterval, clearInterval });
  vi.resetModules();
  fetchMock.mockReset();
});

afterEach(async () => {
  while (renderers.length) await unmount(renderers.pop()!);
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

describe("useWatchSnapshot 单一数据源语义", () => {
  it("初始拉取只有一次：同屏两消费方共享同一份 store（不各自拉取）", async () => {
    fetchMock.mockResolvedValue(snap(1));
    const sink: HookValue[] = [];
    await mountConsumers(2, sink);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    // 两消费方拿到同一份快照（同一对象引用，无视图漂移）：sink 含首帧
    // null 与落定后的对象，只比较落定值
    const resolved = sink.map((value) => value.snapshot).filter((s) => s != null);
    expect(resolved.length).toBeGreaterThanOrEqual(2);
    expect(new Set(resolved).size).toBe(1);
  });

  it("轮询不翻倍：两消费方在挂，10s 一拍只发一次请求", async () => {
    fetchMock.mockResolvedValue(snap(1));
    await mountConsumers(2, []);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10_000);
    });
    expect(fetchMock).toHaveBeenCalledTimes(2); // 单 interval：不随消费方翻倍
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10_000);
    });
    expect(fetchMock).toHaveBeenCalledTimes(3);
  });

  it("引用计数：卸载一个消费方轮询继续，最后一个卸载才停", async () => {
    fetchMock.mockResolvedValue(snap(1));
    const first = await mountConsumers(1, []);
    await mountConsumers(1, []);
    await unmount(first); // 还剩一个消费方
    const callsAfterUnmount = fetchMock.mock.calls.length;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10_000);
    });
    expect(fetchMock.mock.calls.length).toBe(callsAfterUnmount + 1); // 仍在轮询
    await unmount(renderers.pop()!); // 最后一个也卸载
    await act(async () => {
      await vi.advanceTimersByTimeAsync(30_000);
    });
    expect(fetchMock.mock.calls.length).toBe(callsAfterUnmount + 1); // 已停
  });

  it("写后 refresh 走 force：不复用在途旧请求（新请求）；旧响应晚到不覆盖新响应（2026-10-08 审查 P2-4）", async () => {
    // 两个请求都手动释放：第一个 resolve 走旧请求，第二个走新请求
    let release1!: (value: WatchlistSnapshot) => void;
    let release2!: (value: WatchlistSnapshot) => void;
    let call = 0;
    fetchMock.mockImplementation(() => {
      call += 1;
      return call === 1
        ? new Promise((resolve) => { release1 = resolve; })
        : new Promise((resolve) => { release2 = resolve; });
    });
    const sink: HookValue[] = [];
    await mountConsumers(1, sink);
    expect(fetchMock).toHaveBeenCalledTimes(1); // 初始拉取在途
    const refresh = sink[sink.length - 1].refresh;
    await act(async () => {
      void refresh();
    });
    // 写操作后的 refresh 必须发新请求：在途请求是删除前发出的，
    // 复用会让已删票复活到下一轮 tick
    expect(fetchMock).toHaveBeenCalledTimes(2);
    // 旧响应先到（删除前快照）→ 新响应后到（删除后快照）：终态必须是新值
    await act(async () => {
      release1(snap(1));
      release2(snap(2));
      await Promise.resolve();
    });
    expect(sink[sink.length - 1].snapshot?.generated_at).toContain("10:02");
  });

  it("失败保旧快照只亮错（东财抖动一分钟 ≠ 清屏）", async () => {
    fetchMock.mockResolvedValueOnce(snap(1));
    const sink: HookValue[] = [];
    await mountConsumers(1, sink);
    const before = sink[sink.length - 1].snapshot;
    fetchMock.mockRejectedValueOnce(new Error("快照源抖动"));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10_000);
    });
    const after = sink[sink.length - 1];
    expect(after.error).toBe("快照源抖动");
    expect(after.snapshot).toBe(before); // 旧数据保留
    expect(after.loading).toBe(false);
  });

  it("时钟只在订阅 effect 内读取（渲染路径零读钟：today 初值为空串）", () => {
    const source = readFileSync(
      new URL("../components/watch/useWatchSnapshot.ts", import.meta.url),
      "utf8",
    );
    expect(source).toContain('let today = "";');
    // 读钟只发生在 startPolling（订阅 effect 路径）与时钟 ticker 内
    expect(source).toMatch(/startPolling\(\)[\s\S]*?today = dayjs\(\)\.format\("YYYY-MM-DD"\);/);
  });
});
