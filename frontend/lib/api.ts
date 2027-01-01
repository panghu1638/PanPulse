import type {
  Stock, Quote, KlineItem, MoneyflowItem, Review, ReviewVersion, MarketOverview, ReviewPoolItem,
  RiskSettings, DailyMemo, ThemeEvent, ThemeSectorSuggestion, ThemeSourceLevel,
  HotMoneyOverview, LowPositionEtfOverview, MarketBoardListResponse, MarketBoardStocksResponse, MarketLimitPoolResponse, MarketLimitPoolsBundleResponse, MarketLimitSnapshotsResponse, SealDecayResponse,
  TechnologyFlowOverview, IntradayStateMonitor, StyleRotationAudit,
  DirectSectorFundSnapshot, MarketPulseResponse, DecisionHistoryResponse, DecisionWorkbenchResponse,
  SectorBalanceTimelineResponse, IntradayBalanceDeltaResponse,
  MarketVerdictResponse, BattlePlanResponse, OpeningDashboard, MarketGpsResponse,
  VerificationMatrixResponse,
  TurningPointPoolResponse, OpeningSignalsResponse, RegimeRouteResponse, EtfShareReviewResponse, MainFundFlowResponse,
  SkyeyeFeedResponse, SkyeyeKind, IndexTrendsResponse,
  SectorDrilldownResponse,
  LinkageFundRadarResponse,
  LinkageSectorStocksResponse,
  LinkagePlanCheckView,
  DailyPlanSyncView,
  NewsResponse,
  StockNewsResponse,
  StockDragonTiger,
  Screener, ScreenerPick, ScreenerStats,
  ScreenerAttribution, ScreenerAttributionDetail, ScreenerScanStatus,
  ShapePatternsCatalog, ShapeScanResponse,
  RadarSignal, RadarLedgerStats,
  StockStrength,
  StockIndicators, StockIntraday, SectorRankResponse,
  DxcBaseResponse,
  WatchlistStockMeta, WatchlistSnapshot, WatchPushResponse, PushTierStatsResponse,
  WatchLeadersResponse, VerdictStatsResponse, WatchHealth, PositionVerdictStats,
  WatchRule, WatchRuleInput, WatchRulePatch,
  SeatSearchResponse, SeatProfileResponse, StockSeatsResponse, TrackedSeatsView,
  TrackedSeatWriteResult,
} from "@/types";
import { cached, invalidate } from "./cache";
import { IS_DEMO_MODE, assertDemoWritable, resolveDemoGet } from "./demoSnapshot";

// 浏览器端走同源 /api（Next rewrites 代理到本机后端）：远程设备只连前端一个
// 地址端口，不存在第二主机名解析、跨域预检和 8000 端口直达问题。
// 服务端（SSR/测试环境）仍直连本机后端。
const runtimeApiBase = typeof window === "undefined" ? "http://127.0.0.1:8000" : "";
const BASE = process.env.NEXT_PUBLIC_API_BASE || runtimeApiBase;
const GET_TIMEOUT_MS = 20_000;
// 判词类接口冷缓存后端要串外部三源（并行化后仍可能 20s+），20s 预算会在
// 开机首开时必超时并降级「等待确认」——放宽到 60s 等完总比 40s 白等强
const VERDICT_TIMEOUT_MS = 60_000;
const WRITE_TIMEOUT_MS = 60_000;
const LOCAL_WRITE_HEADERS = { "X-Stock-Review-Client": "decision-workbench" };
// 行情分析类 GET 的共享缓存 TTL：历史日期数据不可变（缓存零成本），
// 当日数据 30 秒内允许复用——足够合并复盘页/盘面总览的重复请求与视图切换重挂
const CACHE_TTL_MS = 30_000;

async function jget<T>(url: string, timeoutMs = GET_TIMEOUT_MS): Promise<T> {
  if (IS_DEMO_MODE) {
    return resolveDemoGet<T>(url);
  }
  let lastError: Error | null = null;
  for (let attempt = 0; attempt < 2; attempt += 1) {
    const controller = new AbortController();
    const timer = window.setTimeout(() => controller.abort(), timeoutMs);
    let nonRetryable = false;
    try {
      const r = await fetch(url, { signal: controller.signal });
      if (!r.ok) {
        let detail = r.statusText;
        let errorCode = "";
        try {
          const d = await r.json();
          detail = d.detail || detail;
          errorCode = typeof d.error === "string" ? d.error : "";
        } catch {
          /* ignore */
        }
        const error = new Error(detail || `接口返回 ${r.status}`) as Error & {
          status?: number;
          code?: string;
        };
        error.status = r.status;
        if (errorCode) error.code = errorCode;
        const nonRetryable503 =
          r.status === 503 &&
          (errorCode === "tushare_token_required" ||
            errorCode === "not_configured" ||
            detail.includes("TUSHARE_TOKEN"));
        // 2026-12-08 进化审 Wave 1：4xx 业务/权限错与缺 Token 503 立抛不重试（此前 throw 在 try 内被 catch 吞掉强行重试第 2 次）
        if (r.status < 500 || nonRetryable503 || attempt === 1) {
          nonRetryable = true;
          throw error;
        }
        lastError = error;
      } else {
        return r.json() as Promise<T>;
      }
    } catch (error) {
      const isAbort = error instanceof DOMException && error.name === "AbortError";
      const requestError = isAbort
        ? new Error("数据接口响应超时，请稍后刷新")
        : error as Error;
      lastError = requestError;
      // 4xx 与超时中止（AbortError）均不重试，避免 60s 慢请求放大为 120s 雪崩
      if (nonRetryable || isAbort || attempt === 1) throw requestError;
    } finally {
      window.clearTimeout(timer);
    }
    await new Promise((resolve) => window.setTimeout(resolve, 350));
  }
  throw lastError || new Error("数据接口暂时不可用");
}

async function jpost<T>(url: string): Promise<T> {
  assertDemoWritable();
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), WRITE_TIMEOUT_MS);
  try {
    const response = await fetch(url, {
      method: "POST",
      headers: LOCAL_WRITE_HEADERS,
      signal: controller.signal,
    });
    if (!response.ok) {
      let detail = response.statusText || "本地写入失败";
      try {
        const payload = await response.json();
        detail = payload.detail || detail;
      } catch {
        /* ignore malformed error body */
      }
      throw new Error(detail);
    }
    return response.json() as Promise<T>;
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") {
      throw new Error("本地写入超时，请稍后重试");
    }
    throw error;
  } finally {
    window.clearTimeout(timer);
  }
}

export async function searchStocks(keyword: string): Promise<Stock[]> {
  return jget<Stock[]>(`${BASE}/api/stocks/search?keyword=${encodeURIComponent(keyword)}`);
}

export async function getQuote(symbol: string, date: string): Promise<Quote> {
  return jget<Quote>(`${BASE}/api/stocks/${symbol}/quote?date=${date}`);
}

export async function getKline(
  symbol: string,
  days = 120,
  date?: string
): Promise<KlineItem[]> {
  const d = date ? `&date=${date}` : "";
  return jget<KlineItem[]>(`${BASE}/api/stocks/${symbol}/kline?days=${days}${d}`);
}

export async function getMoneyflow(
  symbol: string,
  days = 20,
  date?: string
): Promise<MoneyflowItem[]> {
  const d = date ? `&date=${date}` : "";
  return jget<MoneyflowItem[]>(`${BASE}/api/stocks/${symbol}/moneyflow?days=${days}${d}`);
}

export async function getStockStrength(symbol: string, date: string): Promise<StockStrength> {
  return jget<StockStrength>(
    `${BASE}/api/stocks/${symbol}/strength?date=${encodeURIComponent(date)}`,
  );
}

export async function getStockIndicators(
  symbol: string,
  days = 160,
  date?: string,
): Promise<StockIndicators> {
  const d = date ? `&date=${encodeURIComponent(date)}` : "";
  return jget<StockIndicators>(`${BASE}/api/stocks/${symbol}/indicators?days=${days}${d}`);
}

export async function getStockIntraday(symbol: string, date?: string): Promise<StockIntraday> {
  const d = date ? `?date=${encodeURIComponent(date)}` : "";
  return jget<StockIntraday>(`${BASE}/api/stocks/${symbol}/intraday${d}`);
}

export async function getSectorRank(symbol: string, date?: string): Promise<SectorRankResponse> {
  const d = date ? `?date=${encodeURIComponent(date)}` : "";
  return jget<SectorRankResponse>(`${BASE}/api/stocks/${symbol}/sector-rank${d}`);
}

export function getMarketOverview(date?: string): Promise<MarketOverview> {
  const d = date ? `?date=${date}` : "";
  return cached(`market-overview:${date || "latest"}`, CACHE_TTL_MS, () =>
    jget<MarketOverview>(`${BASE}/api/stocks/market/overview${d}`));
}

export function invalidateMarketHeatCache(date: string) {
  // latest 变体必须同清（审查 P3-2）：挂载首帧以空日期发起的调用写入
  // market-overview:latest 等 key，只清具体日期前缀会让 30s TTL 内
  // 再次的空日期调用回放旧档
  const prefixes = [
    `market-overview:${date}`,
    "market-overview:latest",
    `market-pulse:${date}:`,
    "market-pulse:latest:",
    `opening-dashboard:${date}`,
    "opening-dashboard:latest",
    `market-gps:${date}`,
    "market-gps:latest",
    `decision-workbench:${date}`,
    "decision-workbench:latest",
    `sector-balance-timeline:${date}`,
    "sector-balance-timeline:latest",
    `market-verdict:${date}`,
    "market-verdict:latest",
    `battle-plan:${date}`,
    "battle-plan:latest",
    `low-position-etfs:${date}:`,
    "low-position-etfs:latest:",
    `technology-flow:${date}`,
    "technology-flow:latest",
    `style-audit:${date}:`,
    "style-audit:latest:",
    `sector-radar:${date}`,
    "sector-radar:latest",
    `verification-matrix:${date}`,
    "verification-matrix:latest",
  ];
  for (const prefix of prefixes) invalidate(prefix);
}

export function getMarketPulse(date?: string, days = 20): Promise<MarketPulseResponse> {
  const query = new URLSearchParams();
  if (date) query.set("date", date);
  query.set("days", String(days));
  return cached(`market-pulse:${date || "latest"}:${days}`, CACHE_TTL_MS, () =>
    jget<MarketPulseResponse>(`${BASE}/api/stocks/market/pulse?${query.toString()}`));
}

/** 转折窗口首板观察池（10-17：大佬知识落地 MVP，懒判定+懒结算）。 */
export function getTurningPointPool(date?: string): Promise<TurningPointPoolResponse> {
  const query = date ? `?date=${encodeURIComponent(date)}` : "";
  return jget<TurningPointPoolResponse>(`${BASE}/api/radar/turning-point-pool${query}`);
}

/** 开盘预警带（10-17 下杀蒸馏 #2/#3/#4）：盟主低开 + 补跌潮 + 强趋红开。 */
export function getOpeningSignals(date?: string): Promise<OpeningSignalsResponse> {
  const query = date ? `?date=${encodeURIComponent(date)}` : "";
  return jget<OpeningSignalsResponse>(`${BASE}/api/stocks/market/opening-signals${query}`);
}

/** ETF 份额复盘（2026-11-05 P1）：指数归并申赎 + 国家队宽基 + 主题申赎榜，只展示不入闸。 */
export function getEtfShareReview(date?: string): Promise<EtfShareReviewResponse> {
  const query = date ? `?date=${encodeURIComponent(date)}` : "";
  return jget<EtfShareReviewResponse>(`${BASE}/api/stocks/market/etf-share-review${query}`);
}

/** 全市场主力资金 7/20/60 日（Tushare 盘后口径，只展示不入闸）。 */
export function getMainFundFlow(date?: string): Promise<MainFundFlowResponse> {
  const query = date ? `?date=${encodeURIComponent(date)}` : "";
  return cached(`main-fund-flow:${date || "latest"}`, CACHE_TTL_MS, () =>
    jget<MainFundFlowResponse>(`${BASE}/api/stocks/market/main-fund-flow${query}`));
}

/** 开盘决策仪表盘：情绪周期四数+趋势 / 题材聚集轮动 / 断板高危名单（本地库聚合）。 */
export function getOpeningDashboard(date?: string): Promise<OpeningDashboard> {
  const d = date ? `?date=${encodeURIComponent(date)}` : "";
  return cached(`opening-dashboard:${date || "latest"}`, CACHE_TTL_MS, () =>
    jget<OpeningDashboard>(`${BASE}/api/stocks/market/opening-dashboard${d}`));
}

/** 明日开仓闸预览（P1-1 上线/P2-3 接入）：与保存同链的只读闸链快照。
 *  被拦时也返回 200（cap_pct=0 + reasons）；前端只渲染不重算任何闸值
 *  （2026-11-03 联审拍板：C1/C2 只展示 /entry-gate 返回值，防两套口径分叉）。 */
export interface EntryGateResponse {
  permission: string;
  base_cap_pct: number | null;
  cap_pct: number;
  reasons: string[];
  sentiment: {
    available: boolean;
    reason?: string;
    trade_date?: string;
    pool?: number | null;
    top_streak?: number | null;
    lianban?: number | null;
    broken_rate?: number | null;
    streak_delta?: number | null;
    factor?: number;
    factor_reasons?: string[];
  };
}

export function getEntryGate(date: string): Promise<EntryGateResponse> {
  return jget<EntryGateResponse>(
    `${BASE}/api/reviews/entry-gate?date=${encodeURIComponent(date)}`);
}

/** 调度链单链心跳（P0-4）：stale=last_ok_at 距今超过预期周期 2 倍。 */
export interface SchedulerChainStatus {
  chain: string;
  expected_period_minutes: number;
  last_ok_at: string | null;
  last_fail_at: string | null;
  consecutive_failures: number;
  last_error: string;
  tracked: boolean;
  stale: boolean | null;
  /** 2026-12-09 P0-2：链调度模式（intraday=仅盘中跑，盘后休眠属正常态）；旧后端缺省 */
  schedule_mode?: "intraday" | "continuous" | string;
  /** 2026-12-09 P0-2：服务端链态（ok/idle/stale/failing/untracked）；旧后端缺省，读侧按 stale+consecutive_failures 推导 */
  state?: "ok" | "idle" | "stale" | "failing" | "untracked" | string;
}

/** 调度链健康（P0-4 上线/P2-3 接入）：stale 名单供 DataTrustBar 邻近展示。 */
export interface SchedulerHealthResponse {
  generated_at: string;
  chains: SchedulerChainStatus[];
  stale: string[];
  /** 2026-12-09 P0-2：盘中链休眠名单（盘后/非交易时段的正常态，不算停摆）；旧后端缺省 */
  idle?: string[];
  /** 2026-12-09 P0-2：连败链名单（服务端已结合交易窗判定）；缺省时前端按 consecutive_failures>0 推导 */
  failing?: string[];
  is_trading_window?: boolean;
}

export function getSchedulerHealth(): Promise<SchedulerHealthResponse> {
  return cached("scheduler-health", 30_000, () =>
    jget<SchedulerHealthResponse>(`${BASE}/api/health/schedulers`));
}

/** 市场GPS：情绪相位罗盘（market_pulse_history 判词列权威源）+ 相似日推演。
 *  纯读本地表 + index_daily 缓存，日级数据，30s 合并缓存足够（后端另有 10min TTL）。 */
export function getMarketGps(date?: string): Promise<MarketGpsResponse> {
  const d = date ? `?date=${encodeURIComponent(date)}` : "";
  return cached(`market-gps:${date || "latest"}`, CACHE_TTL_MS, () =>
    jget<MarketGpsResponse>(`${BASE}/api/stocks/market/gps${d}`));
}

/** 天眼流：全市场异动事件时间线（六类事件本地表 diff/过滤，零上游采集）。
 *  kinds 为逗号分隔的事件类型过滤（后端参数名 kinds，缺省=全部）；
 *  盘中面板拉全量后本地筛选（counts/coverage 同屏一致），30s 合并缓存
 *  与后端模块级 30s TTL 同节拍。 */
export function getSkyeyeFeed(date?: string, kinds?: SkyeyeKind[]): Promise<SkyeyeFeedResponse> {
  const query = new URLSearchParams();
  if (date) query.set("date", date);
  if (kinds && kinds.length > 0) query.set("kinds", kinds.join(","));
  const qs = query.toString();
  return cached(`skyeye:${date || "latest"}:${kinds?.join(",") || "all"}`, CACHE_TTL_MS, () =>
    jget<SkyeyeFeedResponse>(`${BASE}/api/stocks/market/skyeye${qs ? `?${qs}` : ""}`));
}

/** 指数分时条（作战一屏阶段 2 唯一获批新上游）：三指数最近交易时段 1 分钟
 *  分时（上证/深成/创业板，东财 trends2）。后端 60s TTL + 同构降级；前端
 *  30s 合并缓存只去同屏重复请求，60s 轮询节拍与后端缓存对齐。 */
export function getIndexTrends(): Promise<IndexTrendsResponse> {
  return cached("index-trends", CACHE_TTL_MS, () =>
    jget<IndexTrendsResponse>(`${BASE}/api/stocks/market/index-trends`));
}

export function getDecisionWorkbench(date: string): Promise<DecisionWorkbenchResponse> {
  return cached(`decision-workbench:${date}`, CACHE_TTL_MS, () =>
    jget<DecisionWorkbenchResponse>(
      `${BASE}/api/stocks/market/decision-workbench?date=${encodeURIComponent(date)}`,
      VERDICT_TIMEOUT_MS,
    ));
}

export function getSectorBalanceTimeline(date?: string): Promise<SectorBalanceTimelineResponse> {
  const qs = date ? `?date=${encodeURIComponent(date)}` : "";
  return cached(`sector-balance-timeline:${date || "latest"}`, CACHE_TTL_MS, () =>
    jget<SectorBalanceTimelineResponse>(
      `${BASE}/api/stocks/market/sector-balance-timeline${qs}`,
    ));
}

/** 盘中特别版轻量载荷（2026-12-10）：最新有效帧 + 近 10/20/30 分钟边际增量（单次 JSON < 60KB）。
 *  缓存键与主页原版 sector-balance-timeline:* 严格隔离（绝不混用），并按快照版本
 *  latestSnapshotAt 分代——新快照落库即换键重拉；forceRefresh=true 供手动刷新绕过 30s TTL。 */
export function getIntradayBalanceDelta(
  date?: string,
  snapshotVersion?: string | null,
  forceRefresh = false,
): Promise<IntradayBalanceDeltaResponse> {
  const key = `sector-balance-delta:${date || "latest"}:${snapshotVersion || "init"}`;
  const query = new URLSearchParams();
  if (date) query.set("date", date);
  query.set("mode", "intraday_delta");
  if (forceRefresh) invalidate(key);
  return cached(key, CACHE_TTL_MS, () =>
    jget<IntradayBalanceDeltaResponse>(
      `${BASE}/api/stocks/market/sector-balance-timeline?${query.toString()}`,
    ));
}

export function getMarketVerdict(date: string): Promise<MarketVerdictResponse> {
  return cached(`market-verdict:${date}`, CACHE_TTL_MS, () =>
    jget<MarketVerdictResponse>(
      `${BASE}/api/stocks/market/verdict?date=${encodeURIComponent(date)}`,
      VERDICT_TIMEOUT_MS,
    ));
}

export async function getRealtimeNews(params?: {
  range?: string;
  date?: string;
  days?: number;
  limit?: number;
  since_seq?: number;
  force?: boolean;
}): Promise<NewsResponse> {
  // 2026-12-09 L2 进化审 P0-2：按日期/范围在服务端全池过滤后再返回；
  // 2026-12-20 P0：支持 since_seq 增量游标与服务端 force 穿透短缓存
  const qs = new URLSearchParams();
  if (params?.range) qs.set("range", params.range);
  if (params?.date) qs.set("date", params.date);
  if (params?.days) qs.set("days", String(params.days));
  if (params?.limit) qs.set("limit", String(params.limit));
  if (params?.since_seq && params.since_seq > 0) qs.set("since_seq", String(params.since_seq));
  if (params?.force) qs.set("force", "true");
  const queryStr = qs.toString();
  const url = queryStr ? `${BASE}/api/news/realtime?${queryStr}` : `${BASE}/api/news/realtime`;
  // 增量游标或强制刷新直连后端，不读前端缓存
  if ((params?.since_seq && params.since_seq > 0) || params?.force) {
    return jget<NewsResponse>(url);
  }
  const key = queryStr ? `realtime-news:${queryStr}` : "realtime-news";
  return cached(key, 15_000, () => jget<NewsResponse>(url));
}

export async function getStockNews(symbol: string, days = 7, limit = 12): Promise<StockNewsResponse> {
  return jget<StockNewsResponse>(
    `${BASE}/api/news/stock/${encodeURIComponent(symbol)}?days=${days}&limit=${limit}`,
  );
}

export async function getStockDragonTiger(symbol: string): Promise<StockDragonTiger> {
  return jget<StockDragonTiger>(
    `${BASE}/api/stocks/${encodeURIComponent(symbol)}/dragon-tiger`,
  );
}

/** 03 核验矩阵（2026-11-04）：02 参与向 × 四层证据 + 异动发现；描述性，不构成买点 */
export function getVerificationMatrix(date: string): Promise<VerificationMatrixResponse> {
  return cached(`verification-matrix:${date || "latest"}`, CACHE_TTL_MS, () =>
    jget<VerificationMatrixResponse>(
      `${BASE}/api/stocks/market/verification-matrix?date=${encodeURIComponent(date)}`,
      VERDICT_TIMEOUT_MS,
    ));
}

export function getBattlePlan(date: string): Promise<BattlePlanResponse> {
  return cached(`battle-plan:${date}`, CACHE_TTL_MS, () =>
    jget<BattlePlanResponse>(
      `${BASE}/api/stocks/market/battle-plan?date=${encodeURIComponent(date)}`,
    ));
}

export async function getDecisionHistory(date: string, days = 40): Promise<DecisionHistoryResponse> {
  return jget<DecisionHistoryResponse>(
    `${BASE}/api/stocks/market/decision-history?date=${encodeURIComponent(date)}&days=${days}`,
  );
}

export async function captureDecisionStates(
  tradeDate: string,
  items: Array<{ sector: string; decision_state: string; decision_label?: string; camp?: string }>,
): Promise<{ trade_date: string; recorded: number }> {
  assertDemoWritable();
  const response = await fetch(`${BASE}/api/stocks/market/decision-history/capture`, {
    method: "POST",
    headers: { ...LOCAL_WRITE_HEADERS, "Content-Type": "application/json" },
    body: JSON.stringify({ trade_date: tradeDate, items }),
  });
  if (!response.ok) {
    let detail = response.statusText || "板块状态落存失败";
    try {
      const payload = await response.json();
      detail = payload.detail || detail;
    } catch {
      /* ignore malformed error body */
    }
    throw new Error(detail);
  }
  const result = await response.json() as { trade_date: string; recorded: number };
  // 落存会改判词账本与生命周期，作废工作台缓存
  invalidate(`decision-workbench:${result.trade_date || tradeDate}`);
  return result;
}

export async function getMarketBoards(): Promise<MarketBoardListResponse> {
  return jget<MarketBoardListResponse>(`${BASE}/api/stocks/market/boards`);
}

export async function getMarketBoardStocks(boardCode: string, limit = 12): Promise<MarketBoardStocksResponse> {
  return jget<MarketBoardStocksResponse>(
    `${BASE}/api/stocks/market/boards/${encodeURIComponent(boardCode)}/stocks?limit=${limit}`,
  );
}

export async function getMarketLimitPool(
  date: string,
  direction: "up" | "down" | "broken",
  limit = 200,
): Promise<MarketLimitPoolResponse> {
  return jget<MarketLimitPoolResponse>(
    `${BASE}/api/stocks/market/limit-pool?date=${encodeURIComponent(date)}&direction=${direction}&limit=${limit}`,
  );
}

/** 三池＋桶快照打包（2026-09-10 方案3）：三池同源切日一致＋prev_trade_date；
 * 盘中持续变化，禁用前端缓存 */
export async function getMarketLimitPoolsBundle(date: string): Promise<MarketLimitPoolsBundleResponse> {
  return jget<MarketLimitPoolsBundleResponse>(
    `${BASE}/api/stocks/market/limit-pools-bundle?date=${encodeURIComponent(date)}`,
  );
}

/** 盘中5分钟桶快照（全天趋势 + 前一桶 diff 基线）；盘中持续变化，禁用前端缓存 */
export async function getMarketLimitSnapshots(date: string): Promise<MarketLimitSnapshotsResponse> {
  return jget<MarketLimitSnapshotsResponse>(
    `${BASE}/api/stocks/market/limit-snapshots?date=${encodeURIComponent(date)}`,
  );
}

/** 涨停封单衰减榜（仍在池票的封单较全天峰值缩水排行）；盘中持续变化，禁用前端缓存 */
export async function getMarketSealDecay(date: string): Promise<SealDecayResponse> {
  return jget<SealDecayResponse>(
    `${BASE}/api/stocks/market/seal-decay?date=${encodeURIComponent(date)}`,
  );
}

export async function getHotMoneyOverview(date: string, lookback = 6): Promise<HotMoneyOverview> {
  return jget<HotMoneyOverview>(
    `${BASE}/api/stocks/market/hot-money?date=${encodeURIComponent(date)}&lookback=${lookback}`,
  );
}

export async function refreshHotMoneyOverview(date: string, lookback = 6): Promise<HotMoneyOverview> {
  return jpost<HotMoneyOverview>(
    `${BASE}/api/stocks/market/hot-money/refresh?date=${encodeURIComponent(date)}&lookback=${lookback}`,
  );
}

// ---------------- 席位显微镜（seat-scope）：龙虎榜席位级自由查 ----------------
// 全部读本地 dragon_tiger_* / tracked_seats（日级落库数据），30s 合并缓存只
// 去同屏重复请求；写入（加入/移出跟踪）走本地写闸，与自选增删同一语义。

export function getSeatSearch(q: string, days = 120): Promise<SeatSearchResponse> {
  return cached(`seat-scope:search:${days}:${q.trim()}`, CACHE_TTL_MS, () =>
    jget<SeatSearchResponse>(
      `${BASE}/api/stocks/hot-money/seats?q=${encodeURIComponent(q.trim())}&days=${days}`,
    ));
}

export function getSeatProfile(seat: string, days = 120): Promise<SeatProfileResponse> {
  return cached(`seat-scope:profile:${days}:${seat}`, CACHE_TTL_MS, () =>
    jget<SeatProfileResponse>(
      `${BASE}/api/stocks/hot-money/seats/profile?seat=${encodeURIComponent(seat)}&days=${days}`,
    ));
}

export function getStockSeats(code: string, days = 120): Promise<StockSeatsResponse> {
  return cached(`seat-scope:stock:${days}:${code.trim()}`, CACHE_TTL_MS, () =>
    jget<StockSeatsResponse>(
      `${BASE}/api/stocks/hot-money/stocks/${encodeURIComponent(code.trim())}/seats?days=${days}`,
    ));
}

export function getTrackedSeats(recentDays = 5): Promise<TrackedSeatsView> {
  return cached(`seat-scope:tracked:${recentDays}`, CACHE_TTL_MS, () =>
    jget<TrackedSeatsView>(
      `${BASE}/api/stocks/hot-money/tracked-seats?recent_days=${recentDays}`,
    ));
}

/** 写闸错误带 status：403=远程只读（iPad），抽屉据此给只读提示而非普通报错 */
type SeatScopeWriteError = Error & { status?: number };

async function seatScopeWrite<T>(
  url: string,
  method: "POST" | "PATCH" | "DELETE",
  fallbackDetail: string,
  body?: unknown,
): Promise<T> {
  assertDemoWritable();
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), WRITE_TIMEOUT_MS);
  try {
    const r = await fetch(url, {
      method,
      headers: {
        ...LOCAL_WRITE_HEADERS,
        ...(body === undefined ? {} : { "Content-Type": "application/json" }),
      },
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: controller.signal,
    });
    if (!r.ok) {
      let detail = fallbackDetail;
      try {
        const d = await r.json();
        detail = d.detail || detail;
      } catch {
        /* ignore malformed error body */
      }
      const error = new Error(detail) as SeatScopeWriteError;
      error.status = r.status;
      throw error;
    }
    return r.json() as Promise<T>;
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") {
      throw new Error("席位跟踪写入超时，请稍后重试");
    }
    throw error;
  } finally {
    window.clearTimeout(timer);
  }
}

export async function addTrackedSeat(name: string, note = ""): Promise<TrackedSeatWriteResult> {
  const result = await seatScopeWrite<TrackedSeatWriteResult>(
    `${BASE}/api/stocks/hot-money/tracked-seats`,
    "POST",
    "加入跟踪失败",
    { name, note },
  );
  // 跟踪名单变了：搜索候选/档案/速览里的 tracked 标记全部作废重拉
  invalidate("seat-scope:");
  return result;
}

export async function removeTrackedSeat(seat: string): Promise<void> {
  await seatScopeWrite<{ ok: boolean; name: string }>(
    `${BASE}/api/stocks/hot-money/tracked-seats?seat=${encodeURIComponent(seat)}`,
    "DELETE",
    "移出跟踪失败",
  );
  invalidate("seat-scope:");
}

export function getLowPositionEtfs(date: string, limit = 24): Promise<LowPositionEtfOverview> {
  return cached(`low-position-etfs:${date}:${limit}`, CACHE_TTL_MS, () =>
    jget<LowPositionEtfOverview>(
      `${BASE}/api/stocks/market/low-position-etfs?date=${encodeURIComponent(date)}&limit=${limit}`,
    ));
}

export async function captureLowPositionEtfSignals(date?: string, limit = 24): Promise<{ trade_date: string; captured: number }> {
  const dateQuery = date ? `date=${encodeURIComponent(date)}&` : "";
  const result = await jpost<{ trade_date: string; captured: number }>(
    `${BASE}/api/stocks/market/low-position-etfs/capture?${dateQuery}limit=${limit}`,
  );
  // 捕获后信号已入账，作废同源缓存让下一次读取拿到新样本
  invalidate(`low-position-etfs:${date || result.trade_date}:`);
  return result;
}

/** basis="close"：盘面总览复盘口径，有 T 日收盘档就用收盘档（2026-11-03 拍板）。 */
export function getTechnologyFlow7d(date: string, basis?: "close"): Promise<TechnologyFlowOverview> {
  const basisQuery = basis ? `&basis=${basis}` : "";
  return cached(`technology-flow:${date}${basisQuery}`, CACHE_TTL_MS, () =>
    jget<TechnologyFlowOverview>(
      `${BASE}/api/stocks/market/technology-flow-7d?date=${encodeURIComponent(date)}${basisQuery}`,
    ));
}

export function getStyleAudit(date: string, windowDays = 60): Promise<StyleRotationAudit> {
  return cached(`style-audit:${date}:${windowDays}`, CACHE_TTL_MS, () =>
    jget<StyleRotationAudit>(
      `${BASE}/api/stocks/market/style-audit?date=${encodeURIComponent(date)}&window_days=${windowDays}`,
    ));
}

export function getSectorMainlineRadar(date: string, basis?: "close"): Promise<DirectSectorFundSnapshot> {
  const basisQuery = basis ? `&basis=${basis}` : "";
  return cached(`sector-radar:${date}${basisQuery}`, CACHE_TTL_MS, () =>
    jget<DirectSectorFundSnapshot>(
      `${BASE}/api/stocks/market/sector-radar?date=${encodeURIComponent(date)}${basisQuery}`,
    ));
}

export function getLinkageFundRadar(date?: string): Promise<LinkageFundRadarResponse> {
  const qs = date ? `?date=${encodeURIComponent(date)}` : "";
  return cached(`linkage-fund-radar:${date || "latest"}`, CACHE_TTL_MS, () =>
    jget<LinkageFundRadarResponse>(`${BASE}/api/stocks/market/linkage-fund-radar${qs}`));
}

export async function getLinkageFundRadarStocks(
  boardCode: string,
  date?: string,
): Promise<LinkageSectorStocksResponse> {
  const params = new URLSearchParams();
  if (date) params.set("date", date);
  const qs = params.toString();
  return jget<LinkageSectorStocksResponse>(
    `${BASE}/api/stocks/market/linkage-fund-radar/sectors/${encodeURIComponent(boardCode)}/stocks${qs ? `?${qs}` : ""}`,
  );
}

export async function getLinkagePlanCheck(): Promise<LinkagePlanCheckView> {
  return jget<LinkagePlanCheckView>(`${BASE}/api/stocks/market/linkage-plan-check`);
}

export async function getDailyPlanSync(date?: string): Promise<DailyPlanSyncView> {
  const qs = date ? `?date=${encodeURIComponent(date)}` : "";
  return jget<DailyPlanSyncView>(`${BASE}/api/stocks/market/daily-plan-sync${qs}`);
}

export async function getSectorDrilldown(sector: string, limit = 200): Promise<SectorDrilldownResponse> {
  return jget<SectorDrilldownResponse>(
    `${BASE}/api/stocks/market/sector-stocks?sector=${encodeURIComponent(sector)}&limit=${limit}`,
  );
}

export async function getIntradayState(date: string): Promise<IntradayStateMonitor> {
  return jget<IntradayStateMonitor>(
    `${BASE}/api/stocks/market/intraday-state?date=${encodeURIComponent(date)}`,
  );
}


export async function getReview(symbol: string, date: string): Promise<Review | null> {
  // 只把「确实没保存过」（404）当作空；其他错误（500/网络）必须抛出——
  // 一律吞成 null 会让已有复盘显示成空白草稿且无提示，直接保存即覆盖既有记录
  try {
    return await jget<Review>(`${BASE}/api/reviews/by/${symbol}/${date}`);
  } catch (error) {
    if ((error as { status?: number }).status === 404) return null;
    throw error;
  }
}

export async function listReviews(symbol?: string): Promise<Review[]> {
  const s = symbol ? `?symbol=${encodeURIComponent(symbol)}&limit=500` : "?limit=500";
  return jget<Review[]>(`${BASE}/api/reviews${s}`);
}

export async function saveReview(review: Review, versionReason = ""): Promise<Review> {
  assertDemoWritable();
  const query = versionReason ? `?version_reason=${encodeURIComponent(versionReason)}` : "";
  const r = await fetch(`${BASE}/api/reviews${query}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(review),
  });
  if (!r.ok) {
    let detail = "保存失败";
    try {
      const d = await r.json();
      detail = d.detail || detail;
    } catch {
      /* ignore */
    }
    throw new Error(detail);
  }
  return r.json();
}

export async function updateReview(
  id: number,
  patch: Partial<Review>,
  versionReason = "更新复盘",
): Promise<Review> {
  assertDemoWritable();
  const r = await fetch(`${BASE}/api/reviews/${id}?version_reason=${encodeURIComponent(versionReason)}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(patch),
  });
  if (!r.ok) {
    const data = await r.json().catch(() => ({}));
    throw new Error(data.detail || "更新复盘失败");
  }
  return r.json() as Promise<Review>;
}

export async function listReviewVersions(id: number): Promise<ReviewVersion[]> {
  return jget<ReviewVersion[]>(`${BASE}/api/reviews/${id}/versions`);
}

export async function deleteReview(id: number): Promise<void> {
  assertDemoWritable();
  // 2026-12-08 进化审 Wave 1：带本地写头、60s 超时中止并校验 r.ok 透传后端 detail（此前裸 fetch 静默吞 403/500）
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), WRITE_TIMEOUT_MS);
  try {
    const r = await fetch(`${BASE}/api/reviews/${id}`, {
      method: "DELETE",
      headers: LOCAL_WRITE_HEADERS,
      signal: controller.signal,
    });
    if (!r.ok) {
      let detail = "删除复盘失败";
      try {
        const data = await r.json();
        detail = data.detail || detail;
      } catch {
        /* ignore */
      }
      throw new Error(detail);
    }
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") {
      throw new Error("删除复盘超时，请稍后重试");
    }
    throw error;
  } finally {
    window.clearTimeout(timer);
  }
}

export async function listReviewPool(date: string): Promise<ReviewPoolItem[]> {
  return jget<ReviewPoolItem[]>(`${BASE}/api/reviews/pool/${date}`);
}

async function parseErrorDetail(r: Response, fallback: string): Promise<string> {
  try {
    const data = await r.json();
    if (data && typeof data.detail === "string" && data.detail) return data.detail;
  } catch {
    /* ignore */
  }
  return fallback;
}

export async function addReviewPoolItem(item: {
  review_date: string;
  symbol: string;
  name?: string;
  priority?: ReviewPoolItem["priority"];
}): Promise<ReviewPoolItem> {
  assertDemoWritable();
  const r = await fetch(`${BASE}/api/reviews/pool`, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...LOCAL_WRITE_HEADERS },
    body: JSON.stringify(item),
  });
  if (!r.ok) throw new Error(await parseErrorDetail(r, "加入复盘池失败"));
  return r.json() as Promise<ReviewPoolItem>;
}

export async function updateReviewPoolItem(
  id: number,
  patch: Partial<Pick<ReviewPoolItem, "name" | "priority" | "status" | "sort_order" | "stop_order_confirmed">>
): Promise<ReviewPoolItem> {
  assertDemoWritable();
  const r = await fetch(`${BASE}/api/reviews/pool/${id}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json", ...LOCAL_WRITE_HEADERS },
    body: JSON.stringify(patch),
  });
  if (!r.ok) throw new Error(await parseErrorDetail(r, "更新复盘池失败"));
  return r.json() as Promise<ReviewPoolItem>;
}

export async function deleteReviewPoolItem(id: number): Promise<void> {
  assertDemoWritable();
  const r = await fetch(`${BASE}/api/reviews/pool/${id}`, {
    method: "DELETE",
    headers: LOCAL_WRITE_HEADERS,
  });
  if (!r.ok) throw new Error(await parseErrorDetail(r, "移出复盘池失败"));
}

export async function autoReviewPool(date: string, symbols: string[] = []): Promise<ReviewPoolItem[]> {
  assertDemoWritable();
  const r = await fetch(`${BASE}/api/reviews/pool/auto-review`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ review_date: date, symbols }),
  });
  if (!r.ok) {
    let detail = "批量智能复盘失败";
    try {
      const data = await r.json();
      detail = data.detail || detail;
    } catch {
      /* ignore */
    }
    throw new Error(detail);
  }
  return r.json() as Promise<ReviewPoolItem[]>;
}

export async function getRiskSettings(): Promise<RiskSettings> {
  return jget<RiskSettings>(`${BASE}/api/reviews/risk-settings`);
}

export async function saveRiskSettings(settings: RiskSettings): Promise<RiskSettings> {
  assertDemoWritable();
  const r = await fetch(`${BASE}/api/reviews/risk-settings`, {
    method: "PUT",
    headers: { "Content-Type": "application/json", ...LOCAL_WRITE_HEADERS },
    body: JSON.stringify(settings),
  });
  if (!r.ok) throw new Error(await parseErrorDetail(r, "账户风控参数保存失败"));
  return r.json() as Promise<RiskSettings>;
}

export async function getDailyMemo(date: string): Promise<DailyMemo> {
  return jget<DailyMemo>(`${BASE}/api/reviews/daily-memo/${encodeURIComponent(date)}`);
}

export async function saveDailyMemo(memo: DailyMemo): Promise<DailyMemo> {
  assertDemoWritable();
  const r = await fetch(`${BASE}/api/reviews/daily-memo/${encodeURIComponent(memo.review_date)}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(memo),
  });
  if (!r.ok) {
    let detail = "备忘录保存失败";
    try {
      const data = await r.json();
      detail = data.detail || detail;
    } catch {
      /* ignore */
    }
    throw new Error(detail);
  }
  return r.json() as Promise<DailyMemo>;
}

async function themeWrite<T>(url: string, method: string, body?: unknown): Promise<T> {
  assertDemoWritable();
  const r = await fetch(url, {
    method,
    headers: body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!r.ok) {
    let detail = "题材验证操作失败";
    try {
      const data = await r.json();
      detail = data.detail || detail;
    } catch {
      /* ignore */
    }
    throw new Error(detail);
  }
  return r.json() as Promise<T>;
}

export async function suggestThemeSectors(text: string): Promise<ThemeSectorSuggestion> {
  return themeWrite<ThemeSectorSuggestion>(`${BASE}/api/reviews/theme-events/suggest`, "POST", { text });
}

export async function listThemeEvents(date: string): Promise<ThemeEvent[]> {
  return jget<ThemeEvent[]>(`${BASE}/api/reviews/theme-events/${date}`);
}

export async function createThemeEvent(event: {
  review_date: string;
  title: string;
  content: string;
  source_level: ThemeSourceLevel;
  source_name: string;
  source_url: string;
  sector: string;
}): Promise<ThemeEvent> {
  return themeWrite<ThemeEvent>(`${BASE}/api/reviews/theme-events`, "POST", event);
}

export async function updateThemeEvent(
  id: number,
  patch: Partial<Pick<ThemeEvent, "title" | "content" | "source_level" | "source_name" | "source_url" | "sector">>,
): Promise<ThemeEvent> {
  return themeWrite<ThemeEvent>(`${BASE}/api/reviews/theme-events/${id}`, "PATCH", patch);
}

export async function revalidateThemeEvent(id: number): Promise<ThemeEvent> {
  return themeWrite<ThemeEvent>(`${BASE}/api/reviews/theme-events/${id}/revalidate`, "POST");
}

export async function deleteThemeEvent(id: number): Promise<void> {
  await themeWrite<{ deleted: number }>(`${BASE}/api/reviews/theme-events/${id}`, "DELETE");
}

// ---------------- 选股跟踪 ----------------

export async function listScreeners(includeArchived = false): Promise<Screener[]> {
  return jget<Screener[]>(`${BASE}/api/screeners${includeArchived ? "?include_archived=true" : ""}`);
}

/** 盘面路由（10-17：今日姿态 → 推荐/歇菜器分组，v1 只提示不拦截）。 */
export function getRegimeRoute(date?: string): Promise<RegimeRouteResponse> {
  const query = date ? `?date=${encodeURIComponent(date)}` : "";
  return jget<RegimeRouteResponse>(`${BASE}/api/screeners/regime-route${query}`);
}

export interface TodayOverviewEvidence {
  strength: "strong" | "positive" | "weak" | string;
  strength_label: string;
  chip: string;
  regime_tag?: string | null;
  n_regime: number;
  win_regime: number | null;
  med_regime: number | null;
  n_all: number;
  win_all: number | null;
  med_all: number | null;
}

export interface TodayOverviewStrategy {
  screener_id: number;
  screener_name: string;
  note: string;
  risk: string;
  thesis?: { status: string; detail?: string } | null;
  tier?: string;
  tier_label?: string;
  redline?: boolean;
  evidence?: TodayOverviewEvidence | null;
  /** 该器链路状态（scan-status 按器名对齐；10-02 契约3） */
  chain_state?: string;
  /** 该器兑现率（超额胜率%，/attribution 口径；10-02 契约3） */
  win_end_excess?: number | null;
  /** 该器到期超额均值（/attribution 口径） */
  avg_end_excess?: number | null;
}

/** 行级跨器信号富化块（10-02 契约1）：同火检测跨全部器，不限于单一器 */
export interface OverviewSignals {
  same_fire: boolean;
  same_fire_count: number;
}

export interface TodayOverviewItem {
  symbol: string;
  name: string;
  sector: string;
  latest_cum: number | null;
  best_sort: number;
  strategies: TodayOverviewStrategy[];
  evidence_tier?: "strong" | "positive" | "weak" | string;
  evidence_note?: string;
  redline?: boolean;
  /** 行级跨器信号富化块（10-02 契约1，前端纯函数意匠注入） */
  signals?: OverviewSignals;
}

export interface TodayOverview {
  date: string | null;
  count: number;
  items: TodayOverviewItem[];
}

export async function getTodayOverview(): Promise<TodayOverview> {
  return jget<TodayOverview>(`${BASE}/api/screeners/today-overview`);
}

/** 盘面适配榜（2026-10-02）：今日盘面（四档）× 各器证据卡，强→正→弱排序。 */
export interface RegimeFitEvidenceSlice {
  n: number;
  win: number | null;
  med: number | null;
}

export interface RegimeFitItem {
  screener_id: number;
  name: string;
  tier: string;
  tier_label: string;
  strength: string;
  strength_label: string;
  chip: string;
  sort_order: number;
  /** 结构化档切片（10-02 契约2 数据源：盘面感知排序拼 ScreenerRegimeStatsMap） */
  evidence?: {
    regime_tag: string | null;
    regime: RegimeFitEvidenceSlice | null;
    all: RegimeFitEvidenceSlice | null;
    /** 退出口径标注："t1"=T+1（与盘面路由 "end"=T+2 双口径分裂待拍板，先显式标注） */
    exit_basis?: string;
  } | null;
}

export interface RegimeFitResponse {
  date: string | null;
  regime_tag: string | null;
  bench_pct: number | null;
  items: RegimeFitItem[];
  count: number;
}

export async function getScreenerRegimeFit(): Promise<RegimeFitResponse> {
  return jget<RegimeFitResponse>(`${BASE}/api/screeners/regime-fit`);
}

/** 宽度开关·前向验证（2026-11-19）：10日均上涨占比≥50%=开；只标注不拦截。 */
export type BreadthSwitchState = "开" | "关" | "未知";

export interface BreadthSwitchStat {
  n: number;
  days: number;
  win: number;
  avg: number;
  med: number;
}

export type BreadthSwitchBook = Partial<Record<BreadthSwitchState, BreadthSwitchStat>>;

export interface BreadthSwitchResponse {
  date: string | null;
  today: { state: "开" | "关" | null; avg_ratio: number | null; reason: string };
  params: { window?: number; threshold?: number; forward_start?: string; verdict_min_days?: number };
  total: { backtest?: BreadthSwitchBook; forward?: BreadthSwitchBook };
  per_screener: { screener_id: number; name: string; backtest: BreadthSwitchBook; forward: BreadthSwitchBook }[];
  verdict: { status?: "collecting" | "pass" | "fail"; text?: string };
}

export async function getScreenerBreadthSwitch(): Promise<BreadthSwitchResponse> {
  return jget<BreadthSwitchResponse>(`${BASE}/api/screeners/breadth-switch`);
}

/** ① T+1 退出纪律（2026-09-16 拍板）：第2日边际按器现算，建议卡「退出」行数据源 */
export interface FamilyExitDiscipline {
  text: string;
  exceptions: { id: number; name: string; n: number; day2_margin: number }[];
  rule_note: string;
}

export async function getFamilyExitDiscipline(): Promise<FamilyExitDiscipline> {
  return jget<FamilyExitDiscipline>(`${BASE}/api/screeners/family-exit-discipline`);
}

export async function listScreenerPicks(screenerId: number, date?: string): Promise<ScreenerPick[]> {
  const d = date ? `?date=${encodeURIComponent(date)}` : "";
  return jget<ScreenerPick[]>(`${BASE}/api/screeners/${screenerId}/picks${d}`);
}

export async function addScreenerPicks(
  screenerId: number,
  pickDate: string,
  symbols: string[],
  note = "",
): Promise<ScreenerPick[]> {
  return screenerWrite<ScreenerPick[]>(
    `${BASE}/api/screeners/${screenerId}/picks`,
    "POST",
    { pick_date: pickDate, symbols, note },
  );
}

export async function updateScreenerPick(
  pickId: number,
  patch: Partial<Pick<ScreenerPick, "note">>,
): Promise<ScreenerPick> {
  return screenerWrite<ScreenerPick>(`${BASE}/api/screeners/picks/${pickId}`, "PATCH", patch);
}

export async function deleteScreenerPick(pickId: number): Promise<void> {
  await screenerWrite<{ deleted: number }>(`${BASE}/api/screeners/picks/${pickId}`, "DELETE");
}

export async function getScreenerStats(
  screenerId: number,
  window: "7" | "30" | "all" = "all",
): Promise<ScreenerStats> {
  return jget<ScreenerStats>(`${BASE}/api/screeners/${screenerId}/stats?window=${window}`);
}

export async function refreshScreenerStats(
  screenerId: number,
  window: "7" | "30" | "all" = "all",
): Promise<ScreenerStats> {
  return screenerWrite<ScreenerStats>(
    `${BASE}/api/screeners/${screenerId}/stats/refresh?window=${window}`,
    "POST",
  );
}

// 盘后扫描已全自动调度（错峰链+判词链），手动扫描按钮随调度成熟移除；
// 需要补扫历史日期时直接 POST /api/screeners/scan/*（require_local_write）

export async function getScreenersAttribution(
  window: "7" | "30" | "all" = "all",
): Promise<ScreenerAttribution[]> {
  return jget<ScreenerAttribution[]>(`${BASE}/api/screeners/attribution?window=${window}`);
}

// 两条盘后调度链的当日状态：为什么今天还没更新 / 已经扫到哪
export async function getScreenerScanStatus(): Promise<ScreenerScanStatus> {
  return jget<ScreenerScanStatus>(`${BASE}/api/screeners/scan-status`);
}

export async function getScreenerAttributionDetail(
  screenerId: number,
  window: "7" | "30" | "all" = "all",
): Promise<ScreenerAttributionDetail> {
  return jget<ScreenerAttributionDetail>(
    `${BASE}/api/screeners/${screenerId}/attribution?window=${window}`,
  );
}

// ---------------- 选股跟踪 · 单源实证法庭（2026-12-09 深度重构）----------------

export interface ScreenerCourtVerdict {
  code: "strong_edge" | "prelim_edge" | "inconclusive" | "insufficient" | "retire" | string;
  label: string;
  locked: boolean;
  reason: string;
}

export interface ScreenerCourtStats {
  n: number;
  days: number;
  mean: number | null;
  day_mean: number | null;
  median: number | null;
  lo: number | null;
  hi: number | null;
  blo: number | null;
  bhi: number | null;
  block_lo: number | null;
  block_hi: number | null;
  p_value: number | null;
  q_value: number | null;
  dsr: number | null;
  win: number | null;
  avg_win: number | null;
  avg_loss: number | null;
  payoff: number | null;
  trimmed_mean: number | null;
  cvar5: number | null;
  top3_share_pct: number | null;
  skew: number | null;
  needed_days: number | null;
}

export interface ScreenerCourtMicrostructure {
  total_n: number;
  archive_covered_n: number;
  archive_coverage_pct: number;
  archive_max_date: string | null;
  minute_covered_n: number;
  minute_coverage_pct: number;
  minute_note: string;
  mfe_median: number | null;
  mfe_mean: number | null;
  mae_median: number | null;
  mae_mean: number | null;
  stop_hit_rates: Record<string, number | null>;
  waterfall: {
    paper_mean: number | null;
    unbuyable_count: number;
    unbuyable_rate_pct: number;
    high_open_covered_n: number;
    high_open_chase_rate_pct: number | null;
    ex_chase_net_mean: number | null;
    cost_drag: number;
    limit_down_exit_count: number;
    limit_down_exit_rate_pct: number | null;
    stop_loss_pct: number;
    stop_adjusted_net_mean: number | null;
    net_expectancy: number | null;
  };
}

export interface ScreenerCourtCounterfactual {
  basis: string;
  basis_note: string;
  covered_n: number;
  total_n: number;
  coverage_pct: number;
  pick_t0_mean: number | null;
  market_ew_mean: number | null;
  alpha_vs_ew_mean: number | null;
  ci_lo: number | null;
  ci_hi: number | null;
}

export interface ScreenerCourtWalkForward {
  days: number;
  early_half_mean: number | null;
  recent_half_mean: number | null;
  delta_recent_minus_early: number | null;
  decay_status: "stable" | "decaying" | "improving" | "insufficient" | string;
  decay_label: string;
  windows: { start_date: string; end_date: string; days: number; n: number; net_mean: number }[];
}

export interface ScreenerCourtPostureBucket {
  n: number;
  days: number;
  mean: number | null;
  lo: number | null;
  hi: number | null;
  eligible: boolean;
}

export interface ScreenerCourtItem {
  screener_id: number;
  name: string;
  hold_days: number;
  benchmark: string;
  archived: boolean;
  verdict: ScreenerCourtVerdict;
  audit_verdict: string;
  audit_verdict_bonf: string;
  shadow?: { n: number; days: number; mean: number | null; lo: number | null; hi: number | null };
  stats: ScreenerCourtStats;
  microstructure: ScreenerCourtMicrostructure;
  counterfactual: ScreenerCourtCounterfactual;
  overlap: { overlap_rate_pct: number | null; unique_n: number; unique_mean_net: number | null };
  walk_forward: ScreenerCourtWalkForward;
  posture_buckets: Record<string, ScreenerCourtPostureBucket>;
  excluded: Record<string, number>;
}

export interface ScreenerCourtReconciliation {
  total_reviews: number;
  matched_n: number;
  avg_entry_slippage_pct: number | null;
  tolerance_pct: number;
  min_trades: number;
  status: string;
  status_label: string;
}

export interface ScreenerCourtResponse {
  contract_version: string;
  code_hash: string;
  params: {
    cost: number;
    costs_sensitivity: number[];
    min_n: number;
    min_days: number;
    boot: number;
    seed: number;
    stop_loss_pct: number;
    high_open_chase_pct: number;
  };
  trial_space: {
    active_count: number;
    archived_count: number;
    archived_with_live_trials: number;
    total_trials: number;
    archive_max_date: string | null;
    use_live_batches_filter: boolean;
  };
  reconciliation: ScreenerCourtReconciliation;
  items: ScreenerCourtItem[];
}

export interface ScreenerCourtDetailResponse {
  contract_version: string;
  code_hash: string;
  trial_space: ScreenerCourtResponse["trial_space"];
  params: ScreenerCourtResponse["params"];
  reconciliation: ScreenerCourtReconciliation;
  screener_reconciliation?: { matched_n: number; avg_entry_slippage_pct: number; status: string } | null;
  item: ScreenerCourtItem;
  cost_sensitivity: {
    cost: number;
    mean: number | null;
    lo: number | null;
    hi: number | null;
    verdict: ScreenerCourtVerdict;
  }[];
}

export interface ScreenerCourtSnapshot {
  id: number;
  snapshot_date: string;
  contract_version: string;
  code_hash: string;
  total_trials: number;
  sha256_digest: string;
  created_at?: string;
}

export async function getScreenerCourt(
  cost = 0.2,
  includeArchived = false,
  stopLossPct = -5.0,
): Promise<ScreenerCourtResponse> {
  const qs = new URLSearchParams({
    cost: String(cost),
    include_archived: String(includeArchived),
    stop_loss_pct: String(stopLossPct),
  });
  return jget<ScreenerCourtResponse>(`${BASE}/api/screeners/court?${qs.toString()}`);
}

export async function getScreenerCourtDetail(
  screenerId: number,
  cost = 0.2,
  stopLossPct = -5.0,
): Promise<ScreenerCourtDetailResponse> {
  const qs = new URLSearchParams({
    cost: String(cost),
    stop_loss_pct: String(stopLossPct),
  });
  return jget<ScreenerCourtDetailResponse>(`${BASE}/api/screeners/${screenerId}/court-detail?${qs.toString()}`);
}

export async function createScreenerCourtSnapshot(cost = 0.2): Promise<ScreenerCourtSnapshot> {
  return screenerWrite<ScreenerCourtSnapshot>(
    `${BASE}/api/screeners/court/snapshot?cost=${encodeURIComponent(String(cost))}`,
    "POST",
  );
}

export async function listScreenerCourtSnapshots(limit = 10): Promise<{ items: ScreenerCourtSnapshot[] }> {
  return jget<{ items: ScreenerCourtSnapshot[] }>(`${BASE}/api/screeners/court/snapshots?limit=${limit}`);
}

async function screenerWrite<T>(
  url: string,
  method: string,
  body?: unknown,
  timeoutMs = WRITE_TIMEOUT_MS,
): Promise<T> {
  assertDemoWritable();
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), timeoutMs);
  try {
    const r = await fetch(url, {
      method,
      headers: {
        ...LOCAL_WRITE_HEADERS,
        ...(body === undefined ? {} : { "Content-Type": "application/json" }),
      },
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: controller.signal,
    });
    if (!r.ok) {
      let detail = "选股跟踪操作失败";
      try {
        const d = await r.json();
        detail = d.detail || detail;
      } catch {
        /* ignore malformed error body */
      }
      throw new Error(detail);
    }
    return r.json() as Promise<T>;
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") {
      throw new Error("选股跟踪操作超时，请稍后重试");
    }
    throw error;
  } finally {
    window.clearTimeout(timer);
  }
}

// ---------------- 形态猎人（shape-hunter）：全市场形态实验室 ----------------
// 纯读本地 stock_daily_archive（零上游）：目录随代码部署才变，长 TTL 合并缓存；
// 扫描是用户显式动作且后端已按（形态+参数+t+日档最新日）缓存——前端不套
// 30s 合并缓存，避免重复点击时把后端 cached 旗标冻结在首响值。

/** 形态目录（五形态 + 参数 schema + 口径说明，与扫描口径同源） */
export function getShapePatterns(): Promise<ShapePatternsCatalog> {
  return cached("shape-hunter:patterns", 10 * 60_000, () =>
    jget<ShapePatternsCatalog>(`${BASE}/api/stocks/shape-hunter/patterns`));
}

/** 全市场形态扫描：T+N 收盘对收盘收益分布（422 参数错误带后端 detail） */
export function getShapeScan(
  pattern: string,
  t: number,
  params: Record<string, number>,
): Promise<ShapeScanResponse> {
  const query = new URLSearchParams({ pattern, t: String(t) });
  for (const [key, value] of Object.entries(params)) query.set(key, String(value));
  return jget<ShapeScanResponse>(`${BASE}/api/stocks/shape-hunter/scan?${query.toString()}`);
}

// ---------------- 雷达信号账本 ----------------

export async function getRadarLedgerStats(window: "7" | "30" | "all" = "all"): Promise<RadarLedgerStats> {
  return jget<RadarLedgerStats>(`${BASE}/api/radar/ledger/stats?window=${window}`);
}

export async function getRadarLedger(window: "7" | "30" | "all" = "all", limit = 50): Promise<RadarSignal[]> {
  return jget<RadarSignal[]>(`${BASE}/api/radar/ledger?window=${window}&limit=${limit}`);
}

export async function captureSectorMainlineSignals(date?: string): Promise<{
  trade_date: string;
  captured: number;
  persisted_close: boolean;
  status: string;
  coverage: number | null;
}> {
  const query = date ? `?date=${encodeURIComponent(date)}` : "";
  return jpost(`${BASE}/api/radar/sector-mainlines/capture${query}`);
}

export async function refreshRadarLedger(window: "7" | "30" | "all" = "all"): Promise<RadarLedgerStats> {
  return jpost<RadarLedgerStats>(`${BASE}/api/radar/ledger/refresh?window=${window}`);
}

// ---------------- 打新底仓清单（观察清单非指令） ----------------

export async function getDxcBase(): Promise<DxcBaseResponse> {
  return jget<DxcBaseResponse>(`${BASE}/api/screeners/dxc`);
}

export async function refreshDxcBase(): Promise<{ date: string; added: number; total: number; overview: DxcBaseResponse }> {
  return screenerWrite(`${BASE}/api/screeners/dxc/refresh`, "POST", undefined, 360_000);
}

// ---------------- 盘中自选监控 ----------------

// 实时盯单数据：不走 GET 共享缓存（30s 太粗），页面自带 10s 轮询 +
// 后端 5s 快照 TTL 双层兜
export async function getWatchlistSnapshot(): Promise<WatchlistSnapshot> {
  return jget<WatchlistSnapshot>(`${BASE}/api/watchlist/snapshot`);
}

// 板块龙头区（2026-11-03）：后端 30s TTL，前端 30s 轮询
export async function getWatchlistLeaders(): Promise<WatchLeadersResponse> {
  return jget<WatchLeadersResponse>(`${BASE}/api/watchlist/leaders`);
}

// 判词台账战绩（T+1 开盘口径扣往返成本）
export async function getVerdictStats(): Promise<VerdictStatsResponse> {
  return jget<VerdictStatsResponse>(`${BASE}/api/watchlist/verdict-stats`);
}

// 持仓结论战绩（2026-11-11 P3）：体检面板打开时读一次
export async function getPositionVerdictStats(): Promise<PositionVerdictStats> {
  return jget<PositionVerdictStats>(`${BASE}/api/watchlist/position-verdict-stats`);
}

// 体检面板（2026-11-10 P1）：按需打开时读一次，不轮询
export async function getWatchHealth(code: string): Promise<WatchHealth> {
  return jget<WatchHealth>(`${BASE}/api/watchlist/health/${encodeURIComponent(code)}`);
}

// 涨停板块推送：后端 60s 一轮自带 TTL，前端面板级 60s 轮询
export async function getWatchlistPush(): Promise<WatchPushResponse> {
  return jget<WatchPushResponse>(`${BASE}/api/watchlist/push`);
}

// 时段档 T+1 统计（2026-10-13 动态口径）：台账聚合，页面挂载拉一次；
// 失败由页面降级为档位名+时间窗（不挂过期数字）
export async function getPushTierStats(): Promise<PushTierStatsResponse> {
  return jget<PushTierStatsResponse>(`${BASE}/api/watchlist/push/tier-stats`);
}

async function watchlistWrite<T>(
  url: string,
  method: "POST" | "PATCH" | "DELETE",
  timeoutMessage: string,
  body?: unknown,
): Promise<T> {
  assertDemoWritable();
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), WRITE_TIMEOUT_MS);
  try {
    const r = await fetch(url, {
      method,
      headers: {
        ...LOCAL_WRITE_HEADERS,
        ...(body === undefined ? {} : { "Content-Type": "application/json" }),
      },
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: controller.signal,
    });
    if (!r.ok) {
      let detail = timeoutMessage.replace("超时，请稍后重试", "失败");
      try {
        const d = await r.json();
        detail = d.detail || detail;
      } catch {
        /* ignore malformed error body */
      }
      throw new Error(detail);
    }
    return r.json() as Promise<T>;
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") {
      throw new Error(timeoutMessage);
    }
    throw error;
  } finally {
    window.clearTimeout(timer);
  }
}

export async function addWatchlistStock(code: string): Promise<WatchlistStockMeta> {
  return watchlistWrite<WatchlistStockMeta>(`${BASE}/api/watchlist`, "POST", "添加自选超时，请稍后重试", { code });
}

export interface WatchlistBatchResult {
  added: WatchlistStockMeta[];
  duplicated: string[];
  not_found: string[];
  invalid: string[];
  full: string[];
}

export async function addWatchlistStockBatch(codes: string[]): Promise<WatchlistBatchResult> {
  return watchlistWrite<WatchlistBatchResult>(
    `${BASE}/api/watchlist/batch`,
    "POST",
    "批量导入自选超时，请稍后重试",
    { codes },
  );
}

export interface WatchlistRemoveResult {
  ok: boolean;
  code: string;
  pool_date?: string;
  removed_from_pool?: number;
  still_holding_in_reviews?: boolean;
  exited_holding?: boolean;
  removed_from_watchlist?: boolean;
}

export async function removeWatchlistStock(
  code: string,
  opts?: { syncPool?: boolean; exitHolding?: boolean },
): Promise<WatchlistRemoveResult> {
  const qs = new URLSearchParams();
  if (opts?.syncPool === false) qs.set("sync_pool", "false");
  if (opts?.exitHolding) qs.set("exit_holding", "true");
  const suffix = qs.toString() ? `?${qs.toString()}` : "";
  const result = await watchlistWrite<WatchlistRemoveResult | undefined>(
    `${BASE}/api/watchlist/${encodeURIComponent(code)}${suffix}`,
    "DELETE",
    "移出自选超时，请稍后重试",
  );
  return result ?? { ok: true, code };
}

export async function exitHoldingAndClean(
  code: string,
  reason = "盘中同步清仓",
): Promise<WatchlistRemoveResult> {
  return watchlistWrite<WatchlistRemoveResult>(
    `${BASE}/api/watchlist/exit-holding/${encodeURIComponent(code)}`,
    "POST",
    "同步清仓移出超时，请稍后重试",
    { reason },
  );
}

async function ruleOf(payload: WatchRule | { rule: WatchRule }): Promise<WatchRule> {
  return "rule" in payload ? payload.rule : payload;
}

/** 每票规则列表只在规则面板打开/保存后按需 GET，不接入 10s 快照轮询。 */
export async function getWatchlistRules(code?: string): Promise<WatchRule[]> {
  const query = code ? `?code=${encodeURIComponent(code)}` : "";
  const payload = await jget<WatchRule[] | { rules: WatchRule[] }>(
    `${BASE}/api/watchlist/rules${query}`,
  );
  return Array.isArray(payload) ? payload : payload.rules ?? [];
}

export function createWatchlistRule(input: WatchRuleInput): Promise<WatchRule> {
  return watchlistWrite<WatchRule | { rule: WatchRule }>(
    `${BASE}/api/watchlist/rules`,
    "POST",
    "新增盯单规则超时，请稍后重试",
    input,
  ).then(ruleOf);
}

export function updateWatchlistRule(
  ruleId: string,
  patch: WatchRulePatch,
): Promise<WatchRule> {
  return watchlistWrite<WatchRule | { rule: WatchRule }>(
    `${BASE}/api/watchlist/rules/${encodeURIComponent(ruleId)}`,
    "PATCH",
    "保存盯单规则超时，请稍后重试",
    patch,
  ).then(ruleOf);
}

export async function deleteWatchlistRule(ruleId: string): Promise<void> {
  await watchlistWrite<{ ok: boolean }>(
    `${BASE}/api/watchlist/rules/${encodeURIComponent(ruleId)}`,
    "DELETE",
    "删除盯单规则超时，请稍后重试",
  );
}
