import { readFileSync } from "node:fs";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  buildIntradayExportFileName,
  buildWatchExportFileName,
  canCopyPngToClipboard,
  computeExportPixelRatio,
  copyPngToClipboard,
  DEFAULT_MAX_CANVAS_AREA,
  DEFAULT_MAX_CANVAS_DIMENSION,
  downloadPngBlob,
  isOpaqueCssColor,
  renderNodeToPngBlob,
  resolveExportBackgroundColor,
  sanitizePngFileName,
} from "@/lib/exportPng";

const toBlobMock = vi.fn();

vi.mock("html-to-image", () => ({
  toBlob: (...args: unknown[]) => toBlobMock(...args),
}));

const read = (rel: string) => readFileSync(new URL(rel, import.meta.url), "utf8");

describe("exportPng 纯函数与护栏", () => {
  it("computeExportPixelRatio：常规尺寸取 2x，超长/2K 超宽严格不越过单边与总面积上限", () => {
    expect(computeExportPixelRatio(1440, 2400)).toBe(2);

    const tall = computeExportPixelRatio(1440, 12_000);
    expect(tall).toBeGreaterThan(0);
    expect(1440 * tall).toBeLessThanOrEqual(DEFAULT_MAX_CANVAS_DIMENSION);
    expect(12_000 * tall).toBeLessThanOrEqual(DEFAULT_MAX_CANVAS_DIMENSION);
    expect(1440 * 12_000 * tall * tall).toBeLessThanOrEqual(DEFAULT_MAX_CANVAS_AREA);

    const ultrawide = computeExportPixelRatio(2560, 10_000);
    expect(2560 * ultrawide).toBeLessThanOrEqual(DEFAULT_MAX_CANVAS_DIMENSION);
    expect(10_000 * ultrawide).toBeLessThanOrEqual(DEFAULT_MAX_CANVAS_DIMENSION);
    expect(2560 * 10_000 * ultrawide * ultrawide).toBeLessThanOrEqual(DEFAULT_MAX_CANVAS_AREA);

    // 极端高度（如 24000px）：不得用 0.75 下限强撑破 15800 单边上限
    const extreme = computeExportPixelRatio(1440, 24_000);
    expect(extreme).toBeLessThan(0.75);
    expect(24_000 * extreme).toBeLessThanOrEqual(DEFAULT_MAX_CANVAS_DIMENSION);

    // 非法宽高回退 1（由 render 阶段拦空尺寸）
    expect(computeExportPixelRatio(0, 1000)).toBe(1);
    expect(computeExportPixelRatio(1200, -10)).toBe(1);
  });

  it("isOpaqueCssColor：跳过 transparent 与半透明 rgba / CSS4 alpha，保留不透明纯色", () => {
    expect(isOpaqueCssColor("transparent")).toBe(false);
    expect(isOpaqueCssColor("rgba(0, 0, 0, 0)")).toBe(false);
    expect(isOpaqueCssColor("rgba(248, 250, 252, 0.7)")).toBe(false);
    expect(isOpaqueCssColor("rgb(248 250 252 / 70%)")).toBe(false);
    expect(isOpaqueCssColor("rgb(248 250 252 / 0.7)")).toBe(false);

    expect(isOpaqueCssColor("rgb(242, 244, 246)")).toBe(true);
    expect(isOpaqueCssColor("rgba(2, 6, 23, 1)")).toBe(true);
    expect(isOpaqueCssColor("rgb(2 6 23 / 100%)")).toBe(true);
    expect(isOpaqueCssColor("#ffffff")).toBe(true);
  });

  it("sanitizePngFileName 与 buildIntradayExportFileName：规范化非法字符与时间快照", () => {
    expect(sanitizePngFileName("盘中/节奏:14:30.png")).toBe("盘中_节奏_14_30");
    expect(sanitizePngFileName("   ", "fallback")).toBe("fallback");

    expect(
      buildIntradayExportFileName({ compact: true, tradeDate: "2026-12-10", latestAt: "14:30" }),
    ).toBe("盘中节奏_精简_2026-12-10_1430");
    expect(
      buildIntradayExportFileName({ compact: false, tradeDate: "2026-12-10", latestAt: "9:35:00" }),
    ).toBe("盘中节奏_全览_2026-12-10_0935");
    expect(
      buildIntradayExportFileName({ compact: true, tradeDate: "2026-12-10", latestAt: "--" }),
    ).toBe("盘中节奏_精简_2026-12-10");

    expect(
      buildWatchExportFileName({ today: "2026-12-10", generatedAt: "2026-12-10T14:32:18+08:00" }),
    ).toBe("盘中盯单_2026-12-10_1432");
    expect(
      buildWatchExportFileName({ today: "2026-12-10", generatedAt: "" }),
    ).toBe("盘中盯单_2026-12-10");
  });
});

describe("exportPng DOM 捕获、下载与 Safari 剪贴板兼容", () => {
  const originalWindow = globalThis.window;
  const originalDocument = globalThis.document;
  const originalNavigator = globalThis.navigator;
  const originalClipboardItem = globalThis.ClipboardItem;
  const originalHTMLElement = globalThis.HTMLElement;
  const originalRAF = globalThis.requestAnimationFrame;
  const originalCreateObjectURL = URL.createObjectURL;
  const originalRevokeObjectURL = URL.revokeObjectURL;

  beforeEach(() => {
    toBlobMock.mockReset();
  });

  afterEach(() => {
    vi.restoreAllMocks();
    vi.useRealTimers();
    Object.defineProperty(globalThis, "window", { value: originalWindow, configurable: true });
    Object.defineProperty(globalThis, "document", { value: originalDocument, configurable: true });
    Object.defineProperty(globalThis, "navigator", { value: originalNavigator, configurable: true });
    Object.defineProperty(globalThis, "ClipboardItem", { value: originalClipboardItem, configurable: true });
    Object.defineProperty(globalThis, "HTMLElement", { value: originalHTMLElement, configurable: true });
    Object.defineProperty(globalThis, "requestAnimationFrame", { value: originalRAF, configurable: true });
    URL.createObjectURL = originalCreateObjectURL;
    URL.revokeObjectURL = originalRevokeObjectURL;
  });

  it("resolveExportBackgroundColor：跳过半透明父级 bg-slate-50/70，回溯到最近不透明背景", () => {
    const body = { parentElement: null, bg: "rgb(242, 244, 246)" };
    const shell = { parentElement: body, bg: "rgba(248, 250, 252, 0.7)" };
    const main = { parentElement: shell, bg: "rgba(0, 0, 0, 0)" };
    Object.defineProperty(globalThis, "window", {
      value: {
        getComputedStyle: (el: { bg: string }) => ({ backgroundColor: el.bg }),
        matchMedia: () => ({ matches: false }),
      },
      configurable: true,
    });
    expect(resolveExportBackgroundColor(main as unknown as HTMLElement)).toBe("rgb(242, 244, 246)");
  });

  it("resolveExportBackgroundColor：深色系统下无不透明祖先时回落深色底 #020617", () => {
    const leaf = { parentElement: null, bg: "transparent" };
    Object.defineProperty(globalThis, "document", {
      value: {
        documentElement: {
          classList: { contains: () => false },
          getAttribute: () => null,
        },
      },
      configurable: true,
    });
    Object.defineProperty(globalThis, "window", {
      value: {
        getComputedStyle: () => ({ backgroundColor: "transparent" }),
        matchMedia: () => ({ matches: true }),
      },
      configurable: true,
    });
    expect(resolveExportBackgroundColor(leaf as unknown as HTMLElement)).toBe("#020617");
  });

  it("copyPngToClipboard：同步把 Promise<Blob> 传给 ClipboardItem（不先 await，兼容 Safari 手势）", async () => {
    let resolveBlob!: (b: Blob) => void;
    const blobPromise = new Promise<Blob>((resolve) => {
      resolveBlob = resolve;
    });
    const order: string[] = [];

    class FakeClipboardItem {
      data: Record<string, Promise<Blob> | Blob>;
      constructor(data: Record<string, Promise<Blob> | Blob>) {
        this.data = data;
        order.push("ClipboardItem");
      }
    }
    const writeMock = vi.fn((items: FakeClipboardItem[]) => {
      order.push("clipboard.write");
      expect(items).toHaveLength(1);
      expect(items[0].data["image/png"]).toBeInstanceOf(Promise);
      return Promise.resolve();
    });

    Object.defineProperty(globalThis, "ClipboardItem", { value: FakeClipboardItem, configurable: true });
    Object.defineProperty(globalThis, "navigator", {
      value: { clipboard: { write: writeMock } },
      configurable: true,
    });

    expect(canCopyPngToClipboard()).toBe(true);

    const copyTask = copyPngToClipboard(() => {
      order.push("renderBlob");
      return blobPromise;
    });

    // 在 blobPromise 尚未 resolve 前，ClipboardItem 和 clipboard.write 必须已经同步执行
    expect(order).toEqual(["renderBlob", "ClipboardItem", "clipboard.write"]);
    expect(writeMock).toHaveBeenCalledTimes(1);

    resolveBlob(new Blob(["png-bytes"], { type: "image/png" }));
    await expect(copyTask).resolves.toBeUndefined();
  });

  it("copyPngToClipboard：浏览器不支持剪贴板写图时给出明确提示引导导出 PNG", async () => {
    Object.defineProperty(globalThis, "ClipboardItem", { value: undefined, configurable: true });
    Object.defineProperty(globalThis, "navigator", { value: {}, configurable: true });
    expect(canCopyPngToClipboard()).toBe(false);
    await expect(copyPngToClipboard(async () => new Blob())).rejects.toThrow("导出 PNG");
  });

  it("renderNodeToPngBlob：管理 data-exporting 态、过滤 data-export-ignore 节点并在失败时清理属性", async () => {
    class FakeHTMLElement {
      dataset: Record<string, string | undefined>;
      attrs = new Map<string, string>();
      scrollWidth = 1440;
      clientWidth = 1440;
      scrollHeight = 2200;
      clientHeight = 2200;
      parentElement = null;
      constructor(dataset: Record<string, string | undefined> = {}) {
        this.dataset = dataset;
      }
      getAttribute(key: string) {
        return this.attrs.get(key) ?? null;
      }
      setAttribute(key: string, val: string) {
        this.attrs.set(key, val);
      }
      removeAttribute(key: string) {
        this.attrs.delete(key);
      }
    }

    Object.defineProperty(globalThis, "HTMLElement", { value: FakeHTMLElement, configurable: true });
    Object.defineProperty(globalThis, "requestAnimationFrame", {
      value: (cb: FrameRequestCallback) => {
        cb(0);
        return 1;
      },
      configurable: true,
    });
    Object.defineProperty(globalThis, "document", {
      value: {
        fonts: { ready: Promise.resolve() },
        documentElement: { classList: { contains: () => false }, getAttribute: () => null },
      },
      configurable: true,
    });
    Object.defineProperty(globalThis, "window", {
      value: {
        getComputedStyle: () => ({ backgroundColor: "rgb(248, 250, 252)" }),
        matchMedia: () => ({ matches: false }),
      },
      configurable: true,
    });

    const root = new FakeHTMLElement();
    const ignored = new FakeHTMLElement({ exportIgnore: "true" });
    const kept = new FakeHTMLElement({});
    const expectedBlob = new Blob(["fake"], { type: "image/png" });

    toBlobMock.mockImplementationOnce(async (el: FakeHTMLElement, opts: { filter: (n: Node) => boolean; backgroundColor: string; pixelRatio: number }) => {
      expect(el.getAttribute("data-exporting")).toBe("true");
      expect(opts.backgroundColor).toBe("rgb(248, 250, 252)");
      expect(opts.pixelRatio).toBe(2);
      expect(opts.filter(ignored as unknown as Node)).toBe(false);
      expect(opts.filter(kept as unknown as Node)).toBe(true);
      return expectedBlob;
    });

    const blob = await renderNodeToPngBlob(root as unknown as HTMLElement);
    expect(blob).toBe(expectedBlob);
    expect(root.getAttribute("data-exporting")).toBeNull();

    // 失败时同样必须清理 data-exporting
    toBlobMock.mockRejectedValueOnce(new Error("canvas error"));
    await expect(renderNodeToPngBlob(root as unknown as HTMLElement)).rejects.toThrow("canvas error");
    expect(root.getAttribute("data-exporting")).toBeNull();
  });

  it("downloadPngBlob：挂载 <a> 触发下载后移除并延迟 revokeObjectURL", () => {
    vi.useFakeTimers();
    const clicked = vi.fn();
    const removed = vi.fn();
    const appended = vi.fn();
    const fakeLink = { href: "", download: "", click: clicked, remove: removed };
    URL.createObjectURL = vi.fn(() => "blob:mock-url");
    URL.revokeObjectURL = vi.fn();
    Object.defineProperty(globalThis, "document", {
      value: {
        createElement: () => fakeLink,
        body: { appendChild: appended },
      },
      configurable: true,
    });
    Object.defineProperty(globalThis, "window", {
      value: { setTimeout: globalThis.setTimeout },
      configurable: true,
    });

    downloadPngBlob(new Blob(["ok"], { type: "image/png" }), "盘中节奏_精简_2026-12-10_1430");
    expect(fakeLink.download).toBe("盘中节奏_精简_2026-12-10_1430.png");
    expect(appended).toHaveBeenCalledWith(fakeLink);
    expect(clicked).toHaveBeenCalledTimes(1);
    expect(removed).toHaveBeenCalledTimes(1);
    expect(URL.revokeObjectURL).not.toHaveBeenCalled();

    vi.advanceTimersByTime(1000);
    expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:mock-url");
  });
});

describe("盘中节奏导出接线与既有锁兼容", () => {
  const page = read("../components/IntradayRhythmPage.tsx");
  const band = read("../components/intraday/IntradayStateBand.tsx");
  const ticker = read("../components/intraday/IntradayLiveTickerBar.tsx");
  const css = read("../app/globals.css");

  it("IntradayRhythmPage：顶栏提供导出 PNG 与复制图片，捕获区挂战报页头并过滤吸顶条与折叠提示", () => {
    expect(page).toContain('from "@/lib/exportPng"');
    expect(page).toContain('id="intraday-export-area"');
    expect(page).toContain('className="intraday-export-heading"');
    expect(page).toContain("导出 PNG");
    expect(page).toContain("复制图片");
    expect(page).toContain("已复制图片，可直接到微信 ⌘V 粘贴");
    expect(page).toContain("buildIntradayExportFileName");
    expect(page).toContain("copyPngToClipboard");
    expect(page).toContain('data-export-ignore="true"');
    // 严格遵守单 h1 与禁现符号锁
    expect(page.match(/<h1[\s>]/g)).toHaveLength(1);
    expect(page).not.toContain("MarketHeatDashboard");
    expect(page).not.toContain("getMarketOverview");
  });

  it("IntradayStateBand：迁移至共享 exportPng（去静态 toPng），区分文件名且保留失败反馈锁", () => {
    expect(band).not.toContain('from "html-to-image"');
    expect(band).toContain('from "@/lib/exportPng"');
    expect(band).toContain("盘中节奏带_${stamp}");
    expect(band).toContain('data-export-ignore="true"');
    expect(band).toContain("导出失败，请重试");
  });

  it("IntradayLiveTickerBar：导出时隐藏语音播报控件、重播按钮与战报抽屉（防隐私外泄）", () => {
    expect(ticker.match(/data-export-ignore="true"/g)?.length).toBeGreaterThanOrEqual(3);
  });

  it("globals.css：追加盘中节奏导出页头、忽略隐藏与静态表头规则（含深浅色适配）", () => {
    expect(css).toContain(".intraday-export-heading { display: none; }");
    expect(css).toContain('#intraday-export-area[data-exporting="true"] [data-export-ignore="true"]');
    expect(css).toContain('#intraday-export-area[data-exporting="true"] .intraday-rhythm-head');
    expect(css).toContain('#intraday-export-area[data-exporting="true"] .intraday-export-heading');
  });

  it("盘面总览：复用共享 exportPng 引擎，同时提供导出 PNG 与复制图片链路", () => {
    const dashboard = read("../components/MarketHeatDashboard.tsx");
    const header = read("../components/market-heat/MarketHeatHeader.tsx");

    expect(dashboard).toContain('from "@/lib/exportPng"');
    expect(dashboard).toContain("renderNodeToPngBlob");
    expect(dashboard).toContain("downloadPngBlob");
    expect(dashboard).toContain("copyPngToClipboard");
    expect(dashboard).toContain("已复制图片，可直接到微信 ⌘V 粘贴");
    expect(dashboard).toContain("onCopy={handleCopy}");
    expect(header).toContain("复制图片");
    expect(header).toContain("已复制");
    expect(header).toContain("复制失败");
    expect(css).toContain(".market-heat-export-hint");
  });

  it("盘中盯单（个股盯盘）：顶栏提供导出 PNG 与复制图片，导出态隐藏工具条/操作列并挂战报页头", () => {
    const watch = read("../components/watch/WatchlistMonitorPage.tsx");

    expect(watch).toContain('from "@/lib/exportPng"');
    expect(watch).toContain('id="watch-export-area"');
    expect(watch).toContain('className="watch-export-heading"');
    expect(watch).toContain("buildWatchExportFileName");
    expect(watch).toContain("导出 PNG");
    expect(watch).toContain("复制图片");
    expect(watch).toContain("已复制图片，可直接到微信 ⌘V 粘贴");
    expect(watch).toContain('className="watch-toolbar" data-export-ignore="true"');
    expect(css).toContain('#watch-export-area[data-exporting="true"] .watch-grid > :nth-child(13)');
  });
});
