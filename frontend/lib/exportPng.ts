/**
 * 全站共享 PNG 导出与剪贴板图片复制引擎（单源实现，2026-12-11）。
 *
 * 设计要点：
 * - 动态按需加载 `html-to-image`（`toBlob`），不把截图库打进首屏主包；
 * - 严格按单边与总像素面积上限计算 `pixelRatio`，杜绝长图突破 Canvas 极限出空白图；
 * - 仅采纳不透明计算背景色（跳过 `transparent` 与半透明 `rgba`，防止微信深色模式透底），
 *   深浅色主题自适应；
 * - 剪贴板复制采用同步传入 `Promise<Blob>` 给 `ClipboardItem`（兼容 Mac Safari 手势窗口），
 *   不可用或被拒时清晰报错，由调用方提示改用下载 PNG。
 */

export const DEFAULT_EXPORT_PIXEL_RATIO = 2;
export const DEFAULT_MAX_CANVAS_DIMENSION = 15_800;
export const DEFAULT_MAX_CANVAS_AREA = 48_000_000;

export interface ExportPixelRatioOptions {
  preferredRatio?: number;
  maxDimension?: number;
  maxArea?: number;
}

export interface RenderNodeToPngOptions extends ExportPixelRatioOptions {
  /** 显式指定背景色；未传时自动向上查找最近不透明背景并适配深浅色。 */
  backgroundColor?: string;
  /** 额外过滤节点（返回 false 表示不进图）；默认已排除 `[data-export-ignore="true"]`。 */
  filter?: (node: HTMLElement) => boolean;
  /** 捕获前的异步准备钩子（在设置 `data-exporting="true"` 之后、测量尺寸之前执行）。 */
  onBeforeCapture?: () => Promise<void> | void;
}

/**
 * 清洗导出文件名（不含 `.png` 后缀），去除非法路径/控制字符。
 */
export function sanitizePngFileName(raw: string, fallback = "export"): string {
  const cleaned = raw
    .replace(/\.png$/i, "")
    .replace(/[<>:"/\\|?*\u0000-\u001f]/g, "_")
    .replace(/\s+/g, " ")
    .trim();
  return cleaned || fallback;
}

/**
 * 构造带时间快照的盘中节奏导出文件名（不含扩展名）。
 * 示例：`盘中节奏_精简_2026-12-10_1430`、`盘中节奏_全览_2026-12-10`。
 */
export function buildIntradayExportFileName(params: {
  compact: boolean;
  tradeDate?: string | null;
  latestAt?: string | null;
}): string {
  const modeLabel = params.compact ? "精简" : "全览";
  const datePart = (params.tradeDate || "").trim() || "latest";
  const rawTime = (params.latestAt || "").trim();
  const timeMatch = rawTime.match(/(\d{1,2}):(\d{2})/);
  const timePart = timeMatch ? `_${timeMatch[1].padStart(2, "0")}${timeMatch[2]}` : "";
  return sanitizePngFileName(`盘中节奏_${modeLabel}_${datePart}${timePart}`, "盘中节奏");
}

/**
 * 构造带时间快照的盘中盯单导出文件名（不含扩展名）。
 * 示例：`盘中盯单_2026-12-10_1430`、`盘中盯单_2026-12-10`。
 */
export function buildWatchExportFileName(params: {
  today?: string | null;
  generatedAt?: string | null;
}): string {
  const datePart = (params.today || "").trim() || "latest";
  const rawGen = (params.generatedAt || "").trim();
  const timeMatch = rawGen.match(/(?:T|\s)(\d{1,2}):(\d{2})/) ?? rawGen.match(/^(\d{1,2}):(\d{2})/);
  const timePart = timeMatch ? `_${timeMatch[1].padStart(2, "0")}${timeMatch[2]}` : "";
  return sanitizePngFileName(`盘中盯单_${datePart}${timePart}`, "盘中盯单");
}

/**
 * 按宽高、单边上限与总像素上限计算安全的 `pixelRatio`。
 * 始终严格满足 `width * ratio <= maxDimension`、`height * ratio <= maxDimension`、
 * `width * height * ratio^2 <= maxArea` 且 `ratio <= preferredRatio`。
 */
export function computeExportPixelRatio(
  width: number,
  height: number,
  options: ExportPixelRatioOptions = {},
): number {
  const preferredRatio = options.preferredRatio ?? DEFAULT_EXPORT_PIXEL_RATIO;
  const maxDimension = options.maxDimension ?? DEFAULT_MAX_CANVAS_DIMENSION;
  const maxArea = options.maxArea ?? DEFAULT_MAX_CANVAS_AREA;

  if (!Number.isFinite(width) || !Number.isFinite(height) || width <= 0 || height <= 0) {
    return 1;
  }

  const byWidth = maxDimension / width;
  const byHeight = maxDimension / height;
  const byArea = Math.sqrt(maxArea / (width * height));
  const raw = Math.min(preferredRatio, byWidth, byHeight, byArea);
  if (!Number.isFinite(raw) || raw <= 0) return 0;
  // 向下取 3 位小数，避免浮点进位把像素顶过 Canvas 上限
  return Math.floor(raw * 1000) / 1000;
}

/**
 * 判断 CSS 颜色字符串是否为不透明纯色（拒绝 `transparent` 与 `alpha < 0.99`）。
 */
export function isOpaqueCssColor(color: string | null | undefined): boolean {
  if (!color) return false;
  const normalized = color.trim().toLowerCase();
  if (!normalized || normalized === "transparent" || normalized === "none") return false;
  const rgbaMatch = normalized.match(/^rgba?\(([^)]+)\)$/);
  if (rgbaMatch) {
    const body = rgbaMatch[1].trim();
    // 支持 `rgba(r, g, b, a)` 与 CSS Color 4 `rgb(r g b / a)`
    let alphaRaw: string | null = null;
    if (body.includes("/")) {
      alphaRaw = body.split("/")[1]?.trim() ?? null;
    } else {
      const parts = body.split(",").map((p) => p.trim());
      if (parts.length >= 4) alphaRaw = parts[3];
    }
    if (alphaRaw != null) {
      const alpha = alphaRaw.endsWith("%")
        ? parseFloat(alphaRaw) / 100
        : parseFloat(alphaRaw);
      if (!Number.isFinite(alpha) || alpha < 0.99) return false;
    }
  }
  return true;
}

function prefersDarkSurface(): boolean {
  if (typeof document !== "undefined") {
    const root = document.documentElement;
    if (root.classList.contains("dark") || root.getAttribute("data-theme") === "dark") {
      return true;
    }
  }
  if (typeof window !== "undefined" && typeof window.matchMedia === "function") {
    return window.matchMedia("(prefers-color-scheme: dark)").matches;
  }
  return false;
}

/**
 * 自下而上查找最近的不透明背景色，避免深色模式配死白底或半透明背景在微信里透底。
 */
export function resolveExportBackgroundColor(node: HTMLElement, fallback?: string): string {
  if (typeof window !== "undefined" && typeof window.getComputedStyle === "function") {
    let cur: HTMLElement | null = node;
    while (cur) {
      const bg = window.getComputedStyle(cur).backgroundColor;
      if (isOpaqueCssColor(bg)) return bg;
      cur = cur.parentElement;
    }
  }
  if (fallback) return fallback;
  return prefersDarkSurface() ? "#020617" : "#f8fafc";
}

function nextTwoFrames(): Promise<void> {
  if (typeof requestAnimationFrame !== "function") {
    return Promise.resolve();
  }
  return new Promise<void>((resolve) => {
    requestAnimationFrame(() => {
      requestAnimationFrame(() => resolve());
    });
  });
}

function isExportIgnored(node: Node): boolean {
  return typeof HTMLElement !== "undefined"
    && node instanceof HTMLElement
    && node.dataset.exportIgnore === "true";
}

/**
 * 将 DOM 节点渲染为 PNG Blob（动态导入 `html-to-image`，自动管理 `data-exporting` 态）。
 */
export async function renderNodeToPngBlob(
  node: HTMLElement,
  options: RenderNodeToPngOptions = {},
): Promise<Blob> {
  const prevExporting = node.getAttribute("data-exporting");
  node.setAttribute("data-exporting", "true");
  try {
    if (options.onBeforeCapture) {
      await options.onBeforeCapture();
    }
    if (typeof document !== "undefined" && document.fonts?.ready) {
      await document.fonts.ready.catch(() => undefined);
    }
    await nextTwoFrames();

    const width = Math.ceil(Math.max(node.scrollWidth, node.clientWidth));
    const height = Math.ceil(Math.max(node.scrollHeight, node.clientHeight));
    if (width <= 0 || height <= 0) {
      throw new Error("导出区域尺寸为空，请等待页面内容加载完成后重试");
    }

    const pixelRatio = computeExportPixelRatio(width, height, options);
    if (pixelRatio <= 0) {
      throw new Error("页面内容超长，超出浏览器画布上限");
    }

    const backgroundColor = options.backgroundColor ?? resolveExportBackgroundColor(node);
    const { toBlob } = await import("html-to-image");
    const blob = await toBlob(node, {
      backgroundColor,
      cacheBust: true,
      pixelRatio,
      width,
      height,
      style: {
        margin: "0",
        transform: "none",
      },
      filter: (domNode) => {
        if (isExportIgnored(domNode)) return false;
        if (options.filter && typeof HTMLElement !== "undefined" && domNode instanceof HTMLElement) {
          return options.filter(domNode);
        }
        return true;
      },
    });
    if (!blob) {
      throw new Error("PNG 生成返回空数据");
    }
    return blob;
  } finally {
    if (prevExporting == null) {
      node.removeAttribute("data-exporting");
    } else {
      node.setAttribute("data-exporting", prevExporting);
    }
  }
}

/**
 * 触发浏览器下载 PNG 文件（兼容 Safari：临时挂载 `<a>` 并延迟释放 Object URL）。
 */
export function downloadPngBlob(blob: Blob, fileName: string): void {
  const href = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = href;
  link.download = `${sanitizePngFileName(fileName)}.png`;
  document.body.appendChild(link);
  link.click();
  link.remove();
  window.setTimeout(() => URL.revokeObjectURL(href), 1000);
}

/**
 * 检测当前浏览器上下文是否支持写入 PNG 图片到系统剪贴板。
 */
export function canCopyPngToClipboard(): boolean {
  return (
    typeof navigator !== "undefined"
    && typeof navigator.clipboard?.write === "function"
    && typeof ClipboardItem !== "undefined"
  );
}

/**
 * 将异步生成的 PNG 写入系统剪贴板（便于直接 ⌘V 粘贴进微信）。
 *
 * 关键兼容性：同步发起 `renderBlob()` 并把 `Promise<Blob>` 直接交给 `ClipboardItem`，
 * 不先 `await` 渲染再调用 `clipboard.write`，避免 Safari 判定用户手势过期报 `NotAllowedError`。
 */
export async function copyPngToClipboard(renderBlob: () => Promise<Blob>): Promise<void> {
  if (!canCopyPngToClipboard()) {
    throw new Error("当前浏览器环境不支持直接复制图片，请点击导出 PNG");
  }
  const generating = renderBlob();
  // 两侧预挂静默 catch，避免任一方先 reject 时另一方触发未处理拒绝告警；真实异常仍由 Promise.all 上抛
  generating.catch(() => undefined);
  const item = new ClipboardItem({ "image/png": generating });
  const writing = navigator.clipboard.write([item]);
  writing.catch(() => undefined);
  await Promise.all([generating, writing]);
}
