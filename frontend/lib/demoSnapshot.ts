"use client";

export interface DemoSnapshotMeta {
  snapshot_date: string;
  generated_at: string;
  disclaimer: string;
  demo_symbols: string[];
}

export interface DemoCatalogStock {
  symbol: string;
  name: string;
  market: string;
  industry?: string;
}

export interface DemoSnapshotBundle {
  meta: DemoSnapshotMeta;
  stocks_catalog: DemoCatalogStock[];
  routes: Record<string, unknown>;
}

export const IS_DEMO_MODE = process.env.NEXT_PUBLIC_DEMO_MODE === "1";
export const DEMO_READONLY_MESSAGE =
  "当前为在线只读演示模式（静态脱敏快照），克隆仓库本地运行后可保存与编辑数据";

let snapshotPromise: Promise<DemoSnapshotBundle> | null = null;

export function normalizeDemoBasePath(raw?: string): string {
  let value = (raw || "").trim();
  if (!value) return "";
  if (/^https?:\/\//i.test(value)) {
    try {
      value = new URL(value).pathname;
    } catch {
      return "";
    }
  }
  value = value.replace(/\/+$/, "");
  if (!value || value === "/") return "";
  return value.startsWith("/") ? value : `/${value}`;
}

export function getSnapshotUrl(basePathOverride?: string): string {
  const basePath = normalizeDemoBasePath(
    basePathOverride ?? process.env.NEXT_PUBLIC_BASE_PATH,
  );
  return `${basePath}/demo-snapshot.json`;
}

export function resetDemoSnapshotCache(): void {
  snapshotPromise = null;
}

export async function loadDemoSnapshot(): Promise<DemoSnapshotBundle> {
  if (!snapshotPromise) {
    snapshotPromise = fetch(getSnapshotUrl())
      .then(async (res) => {
        if (!res.ok) {
          throw new Error(`演示快照加载失败 (${res.status})`);
        }
        return (await res.json()) as DemoSnapshotBundle;
      })
      .catch((err) => {
        snapshotPromise = null;
        throw err;
      });
  }
  return snapshotPromise;
}

function parseApiPath(rawUrl: string): { pathname: string; searchParams: URLSearchParams } {
  const parsed = new URL(rawUrl, "http://demo.local");
  return { pathname: parsed.pathname, searchParams: parsed.searchParams };
}

function createApiError(detail: string, status = 503, code = "demo_unavailable"): Error {
  const err = new Error(detail) as Error & { status?: number; code?: string };
  err.status = status;
  err.code = code;
  return err;
}

function cloneJson<T>(value: T): T {
  if (value === null || value === undefined || typeof value !== "object") {
    return value;
  }
  return JSON.parse(JSON.stringify(value)) as T;
}

export function assertDemoWritable(demoModeOverride?: boolean): void {
  if (demoModeOverride ?? IS_DEMO_MODE) {
    throw createApiError(DEMO_READONLY_MESSAGE, 403, "demo_readonly");
  }
}

export async function resolveDemoGet<T>(rawUrl: string): Promise<T> {
  const snapshot = await loadDemoSnapshot();
  const { pathname, searchParams } = parseApiPath(rawUrl);
  const routes = snapshot.routes || {};

  // 1. 股票搜索：直接在脱敏示范股目录里模糊匹配
  if (pathname === "/api/stocks/search") {
    const keyword = (searchParams.get("keyword") || "").trim().toLowerCase();
    const list = snapshot.stocks_catalog || [];
    const matched = keyword
      ? list.filter(
          (item) =>
            item.symbol.toLowerCase().includes(keyword) ||
            item.name.toLowerCase().includes(keyword) ||
            (item.industry || "").toLowerCase().includes(keyword),
        )
      : list;
    return cloneJson(matched) as T;
  }

  // 2. 完整路径+查询参数精确命中
  const sortedEntries = Array.from(searchParams.entries()).sort(([a], [b]) => a.localeCompare(b));
  const normalizedQuery = sortedEntries.length
    ? `?${new URLSearchParams(sortedEntries).toString()}`
    : "";
  const exactKey = `${pathname}${normalizedQuery}`;
  if (Object.prototype.hasOwnProperty.call(routes, exactKey)) {
    const hit = routes[exactKey];
    return resolveHit<T>(hit);
  }

  // 2b. 多空制衡力场按 mode 区分 full / intraday_delta 快照键
  if (pathname === "/api/stocks/market/sector-balance-timeline") {
    const mode = searchParams.get("mode");
    if (mode === "intraday_delta") {
      const deltaKey = `${pathname}?mode=intraday_delta`;
      if (Object.prototype.hasOwnProperty.call(routes, deltaKey)) {
        return resolveHit<T>(routes[deltaKey]);
      }
    }
    if (Object.prototype.hasOwnProperty.call(routes, pathname)) {
      return resolveHit<T>(routes[pathname]);
    }
  }

  // 3. 特殊动态查询过滤：复盘列表按 symbol 筛选
  if (pathname === "/api/reviews" && Object.prototype.hasOwnProperty.call(routes, "/api/reviews")) {
    const symbol = (searchParams.get("symbol") || "").trim();
    const all = routes["/api/reviews"];
    if (Array.isArray(all) && symbol) {
      return cloneJson(
        all.filter((item) => typeof item === "object" && item !== null && (item as { symbol?: string }).symbol === symbol),
      ) as T;
    }
    return resolveHit<T>(all);
  }

  // 4. 按标的与日期查询单条复盘（/api/reviews/by/{symbol}/{date}）
  const byStockMatch = pathname.match(/^\/api\/reviews\/by\/([^/]+)\/([^/]+)$/);
  if (byStockMatch) {
    const symbol = decodeURIComponent(byStockMatch[1]);
    if (Object.prototype.hasOwnProperty.call(routes, pathname)) {
      return resolveHit<T>(routes[pathname]);
    }
    const all = routes["/api/reviews"];
    if (Array.isArray(all)) {
      const found = all.find(
        (item) => typeof item === "object" && item !== null && (item as { symbol?: string }).symbol === symbol,
      );
      if (found) return cloneJson(found) as T;
    }
    throw createApiError("该标的暂无示例复盘记录", 404, "not_found");
  }

  // 5. 选股器 picks 按 screenerId 匹配或空数组兜底
  const picksMatch = pathname.match(/^\/api\/screeners\/(\d+)\/picks$/);
  if (picksMatch && !Object.prototype.hasOwnProperty.call(routes, pathname)) {
    return [] as T;
  }

  // 5b. 选股器实证法庭快照列表缺失时安全空列表兜底
  if (pathname === "/api/screeners/court/snapshots" && !Object.prototype.hasOwnProperty.call(routes, pathname)) {
    return { items: [] } as T;
  }

  // 6. 去掉 date / days / limit 等查询参数后的纯路径匹配
  if (Object.prototype.hasOwnProperty.call(routes, pathname)) {
    return resolveHit<T>(routes[pathname]);
  }

  // 6b. 路径末尾含日期的接口回落到快照截面日
  const snapshotDate = snapshot.meta?.snapshot_date;
  if (snapshotDate) {
    if (pathname.startsWith("/api/reviews/pool/")) {
      const fallbackKey = `/api/reviews/pool/${snapshotDate}`;
      if (Object.prototype.hasOwnProperty.call(routes, fallbackKey)) {
        return resolveHit<T>(routes[fallbackKey]);
      }
    }
    if (pathname.startsWith("/api/reviews/daily-memo/")) {
      const fallbackKey = `/api/reviews/daily-memo/${snapshotDate}`;
      if (Object.prototype.hasOwnProperty.call(routes, fallbackKey)) {
        return resolveHit<T>(routes[fallbackKey]);
      }
    }
    if (pathname.startsWith("/api/reviews/theme-events/")) {
      const fallbackKey = `/api/reviews/theme-events/${snapshotDate}`;
      if (Object.prototype.hasOwnProperty.call(routes, fallbackKey)) {
        return resolveHit<T>(routes[fallbackKey]);
      }
      return [] as T;
    }
  }

  // 7. 盘中盯单单股健康或规则缺失时给安全空值
  if (pathname === "/api/watchlist/rules") {
    return [] as T;
  }
  if (pathname.startsWith("/api/reviews/") && pathname.endsWith("/versions")) {
    return [] as T;
  }
  if (pathname === "/api/reviews/theme-events") {
    return [] as T;
  }

  // 8. 兜底：若接口或标的未内置在静态快照中，给出友好提示
  throw createApiError(
    "该接口暂未内置于静态演示快照中，克隆仓库本地启动即可使用完整功能",
    503,
    "demo_unavailable",
  );
}

function resolveHit<T>(hit: unknown): T {
  if (
    hit &&
    typeof hit === "object" &&
    "__demo_error__" in (hit as Record<string, unknown>)
  ) {
    const errObj = hit as { __demo_error__: string; status?: number; code?: string };
    throw createApiError(
      errObj.__demo_error__,
      errObj.status ?? 503,
      errObj.code ?? "tushare_token_required",
    );
  }
  return cloneJson(hit) as T;
}
