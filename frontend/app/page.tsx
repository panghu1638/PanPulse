"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import dayjs from "dayjs";
import AppNav from "@/components/AppNav";
import SearchBar from "@/components/SearchBar";
import MarketHeatDashboard from "@/components/MarketHeatDashboard";
import ReviewLibrary from "@/components/ReviewLibrary";
import ScreenerTracker from "@/components/ScreenerTracker";
import DxcBaseView from "@/components/DxcBaseView";
import HotMoneyView from "@/components/market-heat/seats/HotMoneyView";
import BackToTop from "@/components/BackToTop";
import RealtimeNewsPanel from "@/components/RealtimeNewsPanel";
import DualReviewWorkbench from "@/components/DualReviewWorkbench";
import { navigateToPageAnchor } from "@/components/useDeferredHashScroll";
import {
  getQuote, getKline, getMoneyflow, getReview, getMarketOverview, getStockStrength,
  getStockIndicators, getStockIntraday, getSectorRank,
  addReviewPoolItem, autoReviewPool, deleteReviewPoolItem, listReviewPool, listReviews,
  saveReview, searchStocks, updateReviewPoolItem, getRiskSettings,
  getDailyMemo, saveDailyMemo, getMarketVerdict, getRealtimeNews,
  getEntryGate, type EntryGateResponse,
} from "@/lib/api";
import type {
  Stock, Quote, KlineItem, MoneyflowItem, NextAction, Review, MarketOverview, ReviewPoolItem, DailyMemo,
  RiskSettings, StockStrength, MarketVerdictResponse, MacroEventSummary, HoldingSectorAlert,
  StockIndicators, StockIntraday, SectorRankResponse,
} from "@/types";
import { buildPositionHealth } from "@/lib/positionHealth";
import {
  buildDisciplineAssessment, calculateResultR,
} from "@/lib/discipline";
import { calculatePortfolioRisk } from "@/lib/portfolioRisk";
import { reviewDraftMismatch } from "@/lib/reviewWorkspace";
import { useRequestVersionGuard } from "@/components/useRequestVersionGuard";
import { sortActionItems } from "@/components/DailyDecisionBriefing";

const emptyReview = (symbol = "", name = "", date = ""): Review => ({
  symbol,
  name,
  review_date: date,
  position_status: "watch",
  confidence: 50,
  counter_status: "none",
  strong_index_min: 0.5,
  neutral_index_range: 0.5,
  weak_index_max: -0.5,
  weak_limit_down_min: 10,
  next_action: "observe",
  logic_status: "valid",
  max_holding_days: 2,
  risk_budget_pct: 0.5,
  exit_reason: "",
  position_unit_amount: 100000,
});

type AppView = "market" | "today" | "screener" | "hotmoney" | "news" | "dxc";
type ReviewMode = "workspace" | "archive";

const NEXT_ACTION_LABEL: Record<NextAction, string> = {
  buy: "买入",
  add: "加仓",
  hold: "持有",
  reduce: "减仓",
  sell: "清仓",
  observe: "观察",
};

const defaultRiskSettings: RiskSettings = {
  id: 1,
  account_equity_yuan: 0,
  available_cash_yuan: 0,
  daily_pnl_yuan: 0,
  weekly_drawdown_pct: 0,
  daily_loss_limit_pct: 2,
  weekly_drawdown_limit_pct: 5,
  max_portfolio_stop_loss_pct: 2,
  status_date: "",
};

const emptyDailyMemo = (date = ""): DailyMemo => ({ review_date: date, content: "" });

// 2026-12-09 Wave 0（fail-closed）：服务端开仓闸接口失败时不得置 null（会导致 DisciplineCard fail-open），
// 必须显式落为 unavailable/cap=0，使顶部 HUD 与单票纪律卡双端同源拦截
function unavailableEntryGate(reason = "服务端开仓闸暂不可用（按不可开仓处理）"): EntryGateResponse {
  return {
    permission: "unavailable",
    base_cap_pct: null,
    cap_pct: 0,
    reasons: [reason],
    sentiment: { available: false, reason },
  };
}

function carryLatestHolding(items: Review[], symbol: string, name: string, date: string): Review | null {
  const latest = items
    .filter((item) => item.symbol === symbol && item.review_date < date)
    .sort((a, b) => `${b.review_date}|${b.id || 0}`.localeCompare(`${a.review_date}|${a.id || 0}`))[0];
  if (!latest || latest.position_status !== "holding") return null;
  return {
    ...emptyReview(symbol, name || latest.name || "", date),
    position_status: "holding",
    setup_type: latest.setup_type || "",
    thesis: latest.thesis || "",
    holding_cost: latest.holding_cost,
    current_position: latest.current_position,
    position_unit_amount: latest.position_unit_amount || 100000,
    holding_shares: latest.holding_shares,
    entry_date: latest.entry_date,
    initial_stop_price: latest.initial_stop_price,
    stop_price: latest.stop_price,
    target_price: latest.target_price,
    max_holding_days: latest.max_holding_days ?? 2,
    risk_budget_pct: latest.risk_budget_pct ?? 0.5,
    logic_status: latest.logic_status || "valid",
    invalidation: latest.invalidation || "",
    next_action: "observe",
    quick_summary: "",
    execution_plan: "",
    discipline_override_reason: "",
  };
}

function applyAutoDraft(base: Review, draft: ReviewPoolItem): Review {
  const unitAmount = base.position_unit_amount && base.position_unit_amount > 0
    ? base.position_unit_amount
    : 100000;
  const plannedPosition = draft.latest_position_status === "holding"
    ? base.current_position
    : draft.auto_max_shares != null && draft.auto_current_price != null
      ? Math.min(draft.auto_max_shares * draft.auto_current_price / unitAmount * 100, 100)
      : base.planned_position;
  return {
    ...base,
    stop_price: draft.auto_stop_price ?? base.stop_price,
    target_price: draft.auto_action === "sell" ? base.target_price : draft.auto_target_1r ?? base.target_price,
    planned_position: plannedPosition,
    sector_name: draft.auto_sector || base.sector_name || "",
    next_action: (draft.auto_action || "observe") as Review["next_action"],
    quick_summary: draft.auto_summary || base.quick_summary || "",
    smart_summary: draft.auto_summary || base.smart_summary || "",
    trigger_condition: draft.auto_trigger_condition || base.trigger_condition || "",
    invalidation: draft.auto_stop_price != null && draft.auto_stop_price > 0
      ? `收盘或盘中有效跌破 ${draft.auto_stop_price}，机械退出，不得下调防守价`
      : base.invalidation || "",
    execution_plan: draft.auto_execution_plan || base.execution_plan || "",
  };
}

export default function Home() {
  const [appView, setAppView] = useState<AppView>("market");
  // 盘中页下钻入口：/?sector=…&family=…#decision-workbench 跨页落地，挂载时
  // 读一次（2026-10-02 驾驶舱阶段 1）：跳转改客户端导航后快讯板块片在本页
  // 直达也走这两个 state（onPickNewsSector），故从一次性初始化器升级为可更新
  const [drilledSector, setDrilledSector] = useState(() => {
    if (typeof window === "undefined") return "";
    return new URLSearchParams(window.location.search).get("sector") || "";
  });
  const [drilledFamily, setDrilledFamily] = useState(() => {
    if (typeof window === "undefined") return "";
    return new URLSearchParams(window.location.search).get("family") || "";
  });
  const { begin: beginRequest, isLatest: isRequestLatest, current: currentRequest, invalidate: invalidateRequest } = useRequestVersionGuard();
  const [reviewMode, setReviewMode] = useState<ReviewMode>("workspace");
  const [symbol, setSymbol] = useState("");
  const [name, setName] = useState("");
  // 渲染期读日=静态预渲染烧构建时刻（2026-09-18 P2-2）：构建次日起每次
  // 加载首帧文本/日期选择器 value 必 hydration 错配。初值空串占位，挂载后
  // 由 refreshMarket 落定到最新已发布交易日（pool/memo effect 均有 if(date)
  // 门，空串期不发起请求）；行情失败兜底客户端今天——池日期已有后端交易日
  // 归一闸（P2-7），周末兜底也不会写出幽灵行
  const [date, setDate] = useState("");
  // 异步回调判断「当前日期」必须读 ref：闭包里的 date 是发起请求那一刻的
  // 快照，响应回来时页面可能已经换日，旧响应按版本号拦不住的要按日期拦
  const dateRef = useRef(date);
  const applyDate = useCallback((nextDate: string) => {
    dateRef.current = nextDate;
    setDate(nextDate);
  }, []);
  // 最新已发布交易日（挂载时从总览落档）：后端只允许为它生成智能复盘
  // （409 冻结），前端用它提前禁掉历史日的批量按钮
  const [latestTradeDate, setLatestTradeDate] = useState("");
  const [quote, setQuote] = useState<Quote | null>(null);
  const [kline, setKline] = useState<KlineItem[]>([]);
  const [moneyflow, setMoneyflow] = useState<MoneyflowItem[]>([]);
  const [stockStrength, setStockStrength] = useState<StockStrength | null>(null);
  const [stockStrengthLoading, setStockStrengthLoading] = useState(false);
  const [stockIndicators, setStockIndicators] = useState<StockIndicators | null>(null);
  const [stockIntraday, setStockIntraday] = useState<StockIntraday | null>(null);
  const [stockIntradayLoading, setStockIntradayLoading] = useState(false);
  const [sectorRank, setSectorRank] = useState<SectorRankResponse | null>(null);
  const [market, setMarket] = useState<MarketOverview | null>(null);
  const [marketVerdict, setMarketVerdict] = useState<MarketVerdictResponse | null>(null);
  const [entryGate, setEntryGate] = useState<EntryGateResponse | null>(null);
  const [entryGateLoading, setEntryGateLoading] = useState(true);
  const [entryGateError, setEntryGateError] = useState("");
  const intradayLoadedKeyRef = useRef("");
  const autoPickedDateRef = useRef("");
  const [macroEvents, setMacroEvents] = useState<MacroEventSummary | null>(null);
  const [dailyMemo, setDailyMemo] = useState<DailyMemo>(emptyDailyMemo());
  const [review, setReview] = useState<Review>(emptyReview());
  // P1-D（2026-09-23 全板块审查）：换股后 getReview 读取失败时，工作区留的是
  // beginStockSwitch 的空白草稿——库中该股同日可能存有读取失败前的那条记录，
  // 直接保存会 ON CONFLICT 整单覆盖（holding_cost/结论/计划全灭）。空白草稿
  // 标记为「未验证」，仅当成功读到已存复盘或确认无记录（404）时清除；未验证
  // 态禁止保存，先刷新重读
  const [draftUnverified, setDraftUnverified] = useState(false);
  // 当日触发判定的「当时生效防守价」：本次编辑前已保存的口径（结转持仓
  // stop 优先于本日已存 stop——本日盘后上调不追溯审判当日走势，次日生效）
  const [sessionStopPrice, setSessionStopPrice] = useState<number | null>(null);
  // 日期选择器上限挂载后落定：渲染期读钟会把 max 烧进静态预渲染产物且
  // React 不修补属性差异，上限钉死在构建日（2026-09-18 二轮 P2-2 同族）
  const [mountedMaxDate, setMountedMaxDate] = useState("");
  useEffect(() => {
    setMountedMaxDate(dayjs().format("YYYY-MM-DD"));
  }, []);
  const [history, setHistory] = useState<Review[]>([]);
  const [pool, setPool] = useState<ReviewPoolItem[]>([]);
  const [riskSettings, setRiskSettings] = useState<RiskSettings>(defaultRiskSettings);
  const [loading, setLoading] = useState(false);
  const [marketLoading, setMarketLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [poolAdding, setPoolAdding] = useState(false);
  const [dailyMemoSaving, setDailyMemoSaving] = useState(false);
  const [dailyMemoMsg, setDailyMemoMsg] = useState("");
  const [msg, setMsg] = useState("");
  const [err, setErr] = useState("");
  // 保存新版本后递增，驱动 ReviewForm 重拉版本列表（draft.id 不变，effect 不会自己触发）
  const [versionRevision, setVersionRevision] = useState(0);
  const [marketErr, setMarketErr] = useState("");
  const positionHealth = useMemo(
    () => buildPositionHealth(quote, kline, moneyflow, review),
    [quote, kline, moneyflow, review],
  );
  const portfolioRisk = useMemo(
    () => calculatePortfolioRisk({ reviews: history, current: review, pool, settings: riskSettings, market, date, quote }),
    [history, review, pool, riskSettings, market, date, quote],
  );
  // 持仓板块 × 资金验证榜：板块名做双向包含匹配，容忍"半导体"与"半导体及元件"类命名差异。
  const holdingSectorAlerts = useMemo<HoldingSectorAlert[]>(() => {
    if (!market || portfolioRisk.holdings.length === 0) return [];
    const alerts: HoldingSectorAlert[] = [];
    for (const holding of portfolioRisk.holdings) {
      const sector = (holding.sector || "").trim();
      if (!sector) continue;
      // 精确相等必须先于包含匹配：持仓"电力"不能被榜单靠前的"电力设备"
      // 抢先命中——先全表扫 ===，找不到再做双向包含
      const hit = market.sector_flow_validation.find((item) => item.sector === sector)
        ?? market.sector_flow_validation.find(
          (item) => item.sector.includes(sector)
            || (sector.length >= 3 && sector.includes(item.sector)),
        );
      if (!hit) continue;
      alerts.push({
        symbol: holding.symbol,
        name: holding.name,
        sector: hit.sector,
        signal_label: hit.signal_label,
        validation_group: hit.validation_group,
        etf_net_inflow_yi: hit.etf_net_inflow_yi,
        flow_trend_label: hit.flow_trend_label,
      });
    }
    return alerts;
  }, [market, portfolioRisk.holdings]);
  const disciplineAssessment = useMemo(
    () => buildDisciplineAssessment({ review, quote, kline, market, totalCapitalYuan: portfolioRisk.investedCapitalYuan, portfolioRisk, sessionStopPrice, entryGate }),
    [review, quote, kline, market, portfolioRisk, sessionStopPrice, entryGate],
  );
  const appendErr = useCallback((message: string) => {
    setErr((current) => !current
      ? message
      : current.includes(message) ? current : `${current}；${message}`);
  }, []);

  const refreshHistory = useCallback(async () => {
    try {
      setHistory(await listReviews());
    } catch {
      appendErr("历史记录暂时无法读取");
    }
  }, [appendErr]);

  const refreshPool = useCallback(async (requestedDate: string) => {
    // 双重守卫：版本号拦「更新请求已发出」，当前日期比对拦「保存流里的
    // 旧日期刷新恰是 pool 键上最新一次 begin」的漏网序（8/22 审计 P1#3）
    const token = beginRequest("pool");
    try {
      const items = await listReviewPool(requestedDate);
      if (!isRequestLatest(token) || dateRef.current !== requestedDate) return items;
      setPool(items);
      return items;
    } catch {
      if (isRequestLatest(token) && dateRef.current === requestedDate) appendErr("今日复盘池暂时无法读取");
      return [];
    }
  }, [appendErr, beginRequest, isRequestLatest]);

  const refreshMarket = useCallback(async (requestedDate?: string) => {
    const token = beginRequest("market");
    setMarketLoading(true);
    setMarketErr("");
    try {
      const result = await getMarketOverview(requestedDate);
      // 换日期间旧总览/旧判词不得回写（版本号拦 refreshMarket 之间的乱序）；
      // 不能再比对 dateRef：挂载用自然日发起、响应回来时页面可能已被盘面
      // 总览对齐到解析后的交易日，比对会把合法挂载响应误拦成陈旧。
      // 跨写入方（loadStock 直写 market）由 loadStock 侧 invalidate 作废
      if (!isRequestLatest(token)) return null;
      setMarket(result);
      // 判词与总览同源同日：跟随实际解析出的交易日拉取，失败时总览自行降级；
      // then 回调同样过守卫，慢的旧判词不得盖掉新日期的相位
      getMarketVerdict(result.trade_date)
        .then((verdict) => { if (isRequestLatest(token)) setMarketVerdict(verdict); })
        .catch(() => { if (isRequestLatest(token)) setMarketVerdict(null); });
      // 2026-12-08 进化审 Wave 2 + 2026-12-09 Wave 0 fail-closed：同步拉取服务端开仓闸，
      // 失败显式置 unavailableEntryGate（cap=0），确保 HUD 与 DisciplineCard 双端同源拦截
      setEntryGateLoading(true);
      setEntryGateError("");
      getEntryGate(result.trade_date)
        .then((gate) => {
          if (!isRequestLatest(token)) return;
          setEntryGate(gate);
          setEntryGateError("");
          setEntryGateLoading(false);
        })
        .catch(() => {
          if (!isRequestLatest(token)) return;
          const reason = "服务端开仓闸暂不可用（按不可开仓处理）";
          setEntryGate(unavailableEntryGate(reason));
          setEntryGateError(reason);
          setEntryGateLoading(false);
        });
      return result;
    } catch (error) {
      if (isRequestLatest(token)) setMarketErr((error as Error).message || "市场概览暂不可用");
      return null;
    } finally {
      if (isRequestLatest(token)) setMarketLoading(false);
    }
  }, [beginRequest, isRequestLatest]);

  const refreshDailyMemo = useCallback(async (requestedDate: string) => {
    const token = beginRequest("daily-memo");
    setDailyMemoMsg("");
    try {
      const memo = await getDailyMemo(requestedDate);
      if (!isRequestLatest(token) || dateRef.current !== requestedDate) return;
      setDailyMemo(memo);
    } catch {
      if (!isRequestLatest(token) || dateRef.current !== requestedDate) return;
      setDailyMemo(emptyDailyMemo(requestedDate));
      appendErr("今日备忘录暂时无法读取");
    }
  }, [appendErr, beginRequest, isRequestLatest]);

  useEffect(() => {
    void refreshHistory();
    void getRiskSettings().then(setRiskSettings).catch(() => appendErr("账户风控参数暂时无法读取"));
    // 复盘池/备忘录必须挂在「已发布交易日」上：初始 date 是自然日，周末/盘中
    // 行情未发布时若不先对齐，点池内个股会被行情日拉回，整个池换成另一天的池。
    // 不传日期（latest 缓存 key）：与总览 Dashboard 挂载首帧的 load("") 同 key
    // 30s TTL 内 inflight 合并只发一次（审查 P2-1：此前传今天走
    // market-overview:日期 key，同刻两条全量总览请求互不合并）
    void refreshMarket().then((result) => {
      if (!result || !result.trade_date) {
        // 总览拉取失败兜底客户端今天（date 初值空串，不兜底会全天空串）
        if (!dateRef.current) applyDate(dayjs().format("YYYY-MM-DD"));
        return;
      }
      setLatestTradeDate(result.trade_date);
      if (result.trade_date !== dateRef.current) applyDate(result.trade_date);
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    if (date) void refreshPool(date);
  }, [date, refreshPool]);

  useEffect(() => {
    if (date) void refreshDailyMemo(date);
  }, [date, refreshDailyMemo]);

  // 宏观级快讯事件在总览留痕：复用快讯接口的60秒服务端缓存，只取当日宏观命中。
  // 指数利率汇率/大宗商品随 two_layer_v4 词表扩容加入（纳指/美债/金价属宏观级事件）
  const macroCategories = useMemo(
    () => new Set(["海外宏观", "宏观政策", "地缘贸易", "指数利率汇率", "大宗商品"]),
    [],
  );
  useEffect(() => {
    let cancelled = false;
    getRealtimeNews({ date })
      .then((result) => {
        if (cancelled) return;
        // 按页面复盘日（已解析交易日）过滤：复盘历史日时展示的是那一日的宏观
        // 事件；此前用浏览器自然日，与页面日期脱节
        const macro = result.items.filter(
          (item) => (item.pub_date || "").startsWith(date) && macroCategories.has(item.category),
        );
        setMacroEvents({
          count: macro.length,
          latest: macro.slice(0, 3).map((item) => item.title),
          updated_at: result.updated_at,
        });
      })
      .catch(() => setMacroEvents(null));
    return () => { cancelled = true; };
  }, [date, macroCategories]);

  const loadStock = useCallback(async (
    nextSymbol = symbol,
    nextName = name,
    requestedDate = date,
    initialStatus?: Review["position_status"],
    autoDraft?: ReviewPoolItem,
  ) => {
    if (!nextSymbol || !requestedDate) return;
    // 版本守卫：快速切股/切日时旧响应必须作废，否则 A 股的九路结果会覆盖
    // B 的工作区，onSave 把 A 的复盘字段写进 B 的记录
    const token = beginRequest("load-stock");
    setLoading(true);
    setErr("");
    setStockStrength(null);
    setStockStrengthLoading(true);
    setStockIndicators(null);
    setStockIntraday(null);
    setStockIntradayLoading(false);
    intradayLoadedKeyRef.current = "";
    invalidateRequest("stock-intraday");
    setSectorRank(null);
    try {
      const q = await getQuote(nextSymbol, requestedDate);
      if (!isRequestLatest(token)) return;
      const actualDate = q.trade_date;
      setQuote(q);
      applyDate(actualDate);
      // 2026-12-09 Wave 1 懒加载优化：移出 getStockIntraday（默认单图日K不拉分时，切分时/对照按需加载）
      const results = await Promise.allSettled([
        getKline(nextSymbol, 160, actualDate),
        getMoneyflow(nextSymbol, 20, actualDate),
        getReview(nextSymbol, actualDate),
        market && market.trade_date === actualDate ? Promise.resolve(market) : getMarketOverview(actualDate),
        listReviews(nextSymbol),
        getStockStrength(nextSymbol, actualDate),
        getStockIndicators(nextSymbol, 160, actualDate),
        getSectorRank(nextSymbol, actualDate),
      ]);
      if (!isRequestLatest(token)) return;
      const [k, mf, rv, mv, previousReviews, stgh, ind, srank] = results;
      setStockStrength(stgh.status === "fulfilled" ? stgh.value : null);
      if (stgh.status === "rejected") appendErr("个股强度暂不可用，其余仍可使用");
      setStockIndicators(ind.status === "fulfilled" ? ind.value : null);
      if (ind.status === "rejected") appendErr("X_44 指标暂不可用，K线仍可使用");
      setSectorRank(srank.status === "fulfilled" ? srank.value : null);
      if (srank.status === "rejected") appendErr("板块排名暂不可用，其余仍可使用");
      setKline(k.status === "fulfilled" ? k.value : []);
      setMoneyflow(mf.status === "fulfilled" ? mf.value : []);
      const marketValue = mv.status === "fulfilled" ? mv.value : null;
      if (mv.status === "rejected") appendErr("市场概览暂不可用，仓位帽字段留空");
      // 已保存复盘读取失败必须显式报错：静默当"没保存过"会让空白草稿覆盖既有记录
      if (rv.status === "rejected") appendErr("已有复盘读取失败，为防误覆盖未载入草稿，请重试");
      if (previousReviews.status === "rejected") appendErr("历史复盘读取失败，持仓结转不可用");
      const savedReview = rv.status === "fulfilled" ? rv.value : null;
      const rvFailed = rv.status === "rejected";
      // 读取成功=已确认「有记录载入」或「无记录」两种确定态，解除未验证锁
      if (!rvFailed) setDraftUnverified(false);
      const carriedReview = previousReviews.status === "fulfilled"
        ? carryLatestHolding(previousReviews.value, nextSymbol, nextName || q.name, actualDate)
        : null;
      const nextReview = savedReview
        ? {
            ...savedReview,
            quick_summary: savedReview.quick_summary || savedReview.thesis || savedReview.reason || "",
            execution_plan: savedReview.execution_plan || savedReview.next_day_plan || [
              savedReview.trigger_condition,
              savedReview.invalidation ? `放弃条件：${savedReview.invalidation}` : "",
            ].filter(Boolean).join("；"),
          }
        : carriedReview || { ...emptyReview(nextSymbol, nextName || q.name, actualDate), position_status: initialStatus || "watch" };
      // 当时生效防守价（P2-7）：结转持仓（更早日期）的 stop 优先于本日已存
      // stop——本日盘后刚上调的防守价不该回头审判当日 low/open
      const sessionBase = carriedReview || savedReview || null;
      const sessionStop = sessionBase
        ? (sessionBase.stop_price && sessionBase.stop_price > 0
            ? sessionBase.stop_price
            : sessionBase.initial_stop_price && sessionBase.initial_stop_price > 0
              ? sessionBase.initial_stop_price
              : null)
        : null;
      setSessionStopPrice(sessionStop ?? null);
      if (marketValue) {
        nextReview.emotion_cycle = marketValue.suggested_emotion;
        nextReview.volume_environment = marketValue.volume_environment;
        nextReview.operation_score = marketValue.operation_score;
        nextReview.tomorrow_permission = marketValue.tomorrow_plan.permission;
        nextReview.tomorrow_action = marketValue.tomorrow_plan.primary_action;
        nextReview.tomorrow_max_position = marketValue.tomorrow_plan.max_position_pct;
        nextReview.tomorrow_plan_reasons = marketValue.tomorrow_plan.reasons.join("\n");
        // loadStock 直写 market 绕过 market 键：先作废在飞的 refreshMarket，
        // 防其慢响应回头盖掉本工作区日期的总览
        invalidateRequest("market");
        setMarket(marketValue);
        // 工作区换日时判词与开仓闸同步跟日（2026-12-09 Wave 0 修复：此前换日不重拉 entryGate）
        getMarketVerdict(actualDate)
          .then((result) => { if (isRequestLatest(token)) setMarketVerdict(result); })
          .catch(() => {});
        if (!market || market.trade_date !== actualDate || !entryGate) {
          setEntryGateLoading(true);
          setEntryGateError("");
          getEntryGate(actualDate)
            .then((gate) => {
              if (!isRequestLatest(token)) return;
              setEntryGate(gate);
              setEntryGateError("");
              setEntryGateLoading(false);
            })
            .catch(() => {
              if (!isRequestLatest(token)) return;
              const reason = "服务端开仓闸暂不可用（按不可开仓处理）";
              setEntryGate(unavailableEntryGate(reason));
              setEntryGateError(reason);
              setEntryGateLoading(false);
            });
        }
      }
      // 已保存复盘读取失败：同股刷新保住正在编辑的内容；换股时绝不保留
      // 上一只的草稿（那正是要在保存时防住的串写），给空白草稿+报错提示
      setReview((prev) => {
        if (!rvFailed) return autoDraft ? applyAutoDraft(nextReview, autoDraft) : nextReview;
        if (prev.symbol === nextSymbol) return prev;
        return { ...emptyReview(nextSymbol, nextName || q.name, actualDate), position_status: initialStatus || "watch" };
      });
      const tushareTips = [k, mf, mv, stgh, srank]
        .filter((item): item is PromiseRejectedResult => item.status === "rejected")
        .map((item) => (item.reason instanceof Error ? item.reason.message : String(item.reason || "")))
        .filter((msg) => msg.includes("TUSHARE_TOKEN") || msg.includes("Tushare"));
      const nonTushareMissing = [k, mf].filter(
        (item) =>
          item.status === "rejected"
          && !(item.reason instanceof Error && (item.reason.message.includes("TUSHARE_TOKEN") || item.reason.message.includes("Tushare"))),
      ).length;
      if (tushareTips.length > 0) appendErr(tushareTips[0]);
      if (nonTushareMissing > 0) appendErr(`${nonTushareMissing} 项辅助数据暂不可用，行情和复盘仍可使用`);
    } catch (error) {
      if (!isRequestLatest(token)) return;
      setErr((error as Error).message);
      setQuote(null);
      setKline([]);
      setMoneyflow([]);
      setStockStrength(null);
      setStockIndicators(null);
      setStockIntraday(null);
      setSectorRank(null);
      // 行情失败：换股时仍必须清掉上一只股票的复盘草稿（表单仍无条件渲染，
      // 残留旧内容时点保存会以后者的代码覆盖同日记录）；同股刷新失败保留
      // 正在编辑的内容（对齐上方 rvFailed 分支的既有语义，2026-09-18 二轮
      // 审查：此前同股刷新失败也被空白草稿顶掉，一键保存即覆盖原记录）
      setSessionStopPrice(null);
      setReview((prev) => {
        if (prev.symbol === nextSymbol) return prev;
        return {
          ...emptyReview(nextSymbol, nextName, requestedDate),
          emotion_cycle: market?.suggested_emotion || prev.emotion_cycle || "",
          volume_environment: market?.volume_environment || prev.volume_environment || "",
        };
      });
    } finally {
      if (isRequestLatest(token)) {
        setLoading(false);
        setMarketLoading(false);
        setStockStrengthLoading(false);
      }
    }
  }, [symbol, name, date, market, entryGate, appendErr, beginRequest, isRequestLatest, applyDate, invalidateRequest]);

  // 2026-12-09 Wave 1：分时图按需懒加载（独立版本守卫 + 同票同日去重）
  const requestStockIntraday = useCallback(() => {
    const targetSymbol = symbol;
    const targetDate = quote?.trade_date || date;
    if (!targetSymbol || !targetDate) return;
    const key = `${targetSymbol}|${targetDate}`;
    if (intradayLoadedKeyRef.current === key) return;
    intradayLoadedKeyRef.current = key;
    const token = beginRequest("stock-intraday");
    setStockIntradayLoading(true);
    getStockIntraday(targetSymbol, targetDate)
      .then((result) => {
        if (!isRequestLatest(token)) return;
        setStockIntraday(result);
      })
      .catch(() => {
        if (!isRequestLatest(token)) return;
        intradayLoadedKeyRef.current = "";
        setStockIntraday(null);
        appendErr("分时图暂不可用，其余仍可使用");
      })
      .finally(() => {
        if (isRequestLatest(token)) setStockIntradayLoading(false);
      });
  }, [symbol, quote?.trade_date, date, beginRequest, isRequestLatest, appendErr]);

  // 换标的/换日的第一步：同步清掉旧工作区的行情与草稿。若等异步加载完成
  // 才清，中间窗口内 A 的草稿仍挂在表单里，点保存会把 A 的判断盖进 B 的
  // 记录（8/22 审计 P1#1）；同标的「刷新」不走这里，保住 rvFailed 时
  // 「同股刷新保住正在编辑的内容」的既有语义
  const beginStockSwitch = useCallback((nextSymbol: string, nextName: string, nextDate: string) => {
    setSymbol(nextSymbol);
    setName(nextName);
    setQuote(null);
    setKline([]);
    setMoneyflow([]);
    setStockIntraday(null);
    setStockIntradayLoading(false);
    intradayLoadedKeyRef.current = "";
    invalidateRequest("stock-intraday");
    setSessionStopPrice(null);
    // 新标的的草稿在读取确认前一律视为未验证（P1-D）
    setDraftUnverified(true);
    setReview({
      ...emptyReview(nextSymbol, nextName, nextDate),
      emotion_cycle: market?.suggested_emotion || "",
      volume_environment: market?.volume_environment || "",
      operation_score: market?.operation_score ?? null,
      tomorrow_permission: market?.tomorrow_plan.permission || "",
      tomorrow_action: market?.tomorrow_plan.primary_action || "",
      tomorrow_max_position: market?.tomorrow_plan.max_position_pct ?? null,
      tomorrow_plan_reasons: market?.tomorrow_plan.reasons.join("\n") || "",
    });
  }, [market, invalidateRequest]);

  const onSelectStock = (stock: Stock) => {
    beginStockSwitch(stock.symbol, stock.name, date);
    void loadStock(stock.symbol, stock.name, date);
  };

  // 个股判词验收行点击：只切换工作区标的，不重复入池（昨日池内标的本就在池里）
  const onPickAuditStock = (symbolCode: string, stockName = "") => {
    beginStockSwitch(symbolCode, stockName, date);
    void loadStock(symbolCode, stockName, date);
  };

  // 快讯标的片：切回个股复盘并装载标的（不入池，想入池在工作区里手动加）
  const onPickNewsStock = (tsCode: string, stockName: string) => {
    changeAppView("today");
    onPickAuditStock(tsCode.split(".")[0], stockName);
  };

  // 快讯板块片：同页直达判词工作台（2026-10-02 驾驶舱阶段 1）。原为整页刷新
  // /?sector=…&family=…#decision-workbench——改客户端导航后本页不重挂载、
  // 挂载期读参不会重跑，故由 state 落地下钻选中，navigateToPageAnchor 触发
  // useDeferredHashScroll 的 hashchange 滚动（与跨页深链同一落点）。不经
  // changeAppView：已在总览时它会走「同视图回顶部」早退，与锚点滚动打架
  const onPickNewsSector = (sector: string, family?: string | null) => {
    if (appView !== "market") setAppView("market");
    setDrilledSector(sector);
    setDrilledFamily(family || "");
    navigateToPageAnchor("decision-workbench");
  };

  const onAddPoolCodes = async (codes: string[]) => {
    setPoolAdding(true);
    setErr("");
    try {
      const searches = await Promise.allSettled(codes.map((code) => searchStocks(code)));
      const matched = searches.flatMap((result, index) => {
        if (result.status !== "fulfilled") return [];
        const exact = result.value.find((stock) => stock.symbol === codes[index]);
        return exact ? [exact] : [];
      });
      // allSettled：个别失败不拖垮整批，已成功的照常入池+生成草稿
      const adds = await Promise.allSettled(matched.map((stock) => addReviewPoolItem({
        review_date: date,
        symbol: stock.symbol,
        name: stock.name,
      })));
      const addedSymbols = matched.filter((_, index) => adds[index].status === "fulfilled").map((stock) => stock.symbol);
      if (addedSymbols.length > 0) {
        await autoReviewPool(date, addedSymbols);
        // 池结果不得直写 state：无版本/日期守卫，加池后立刻点个股
        // （loadStock 侧 invalidate 作废 pool 键后无号可拦）或切日窗口都会
        // 把旧日池盖进当前视图（2026-10-14 联审 M1）。改走 refreshPool
        // 复用三重守卫（版本号+当前日期），陈旧响应天然不落地
        await refreshPool(date);
        setMsg(`已生成 ${addedSymbols.length} 只智能复盘草稿`);
      } else {
        await refreshPool(date);
      }
      const failedCount = (codes.length - matched.length) + (matched.length - addedSymbols.length);
      if (failedCount > 0) {
        appendErr(`${failedCount} 个代码加入复盘池失败，其余已加入`);
      }
    } catch (error) {
      setErr((error as Error).message);
    } finally {
      setPoolAdding(false);
    }
  };

  const onAutoReviewAll = async () => {
    setPoolAdding(true);
    setErr("");
    setMsg("");
    try {
      const items = await autoReviewPool(date);
      // 同 M1：批量结果同样不得直写 state，走 refreshPool 三重守卫；
      // 计数读守卫后的最新列表，守卫返回空（极罕见的读取失败）时回退
      // 本次批量结果计数
      const refreshed = await refreshPool(date);
      const counted = refreshed.length > 0 ? refreshed : items;
      const ready = counted.filter((item) => item.auto_review_status === "ready").length;
      setMsg(`智能复盘完成：${ready} / ${counted.length} 只已生成草稿`);
    } catch (error) {
      setErr((error as Error).message);
    } finally {
      setPoolAdding(false);
    }
  };

  const onPickPool = (item: ReviewPoolItem) => {
    beginStockSwitch(item.symbol, item.name, item.review_date);
    if (item.status === "pending") {
      setPool((current) => current.map((row) => row.id === item.id ? { ...row, status: "in_progress" } : row));
      void updateReviewPoolItem(item.id, { status: "in_progress" }).catch(() => void refreshPool(item.review_date));
    }
    void loadStock(
      item.symbol,
      item.name,
      item.review_date,
      item.priority === "holding" ? "holding" : "watch",
    );
  };

  const onApplyAutoDraft = async (item: ReviewPoolItem) => {
    beginStockSwitch(item.symbol, item.name, item.review_date);
    try {
      if (item.status === "pending") {
        setPool((current) => current.map((row) => row.id === item.id ? { ...row, status: "in_progress" } : row));
        await updateReviewPoolItem(item.id, { status: "in_progress" });
      }
      await loadStock(
        item.symbol,
        item.name,
        item.review_date,
        item.priority === "holding" ? "holding" : "watch",
        item,
      );
      setMsg("已载入智能复盘草稿，请逐项确认后保存");
    } catch (error) {
      setErr(`草稿载入失败：${(error as Error).message}`);
    }
  };

  const onPoolPriorityChange = (item: ReviewPoolItem, priority: ReviewPoolItem["priority"]) => {
    setPool((current) => current.map((row) => row.id === item.id ? { ...row, priority } : row));
    void updateReviewPoolItem(item.id, { priority })
      .then(() => refreshPool(item.review_date))
      .catch(() => setErr("优先级更新失败"));
  };

  const onStopOrderConfirm = (item: ReviewPoolItem, confirmed: boolean) => {
    setPool((current) => current.map((row) => row.id === item.id ? { ...row, stop_order_confirmed: confirmed } : row));
    void updateReviewPoolItem(item.id, { stop_order_confirmed: confirmed })
      .then(() => refreshPool(item.review_date))
      .catch(() => {
        setErr("止损条件单确认失败");
        void refreshPool(item.review_date);
      });
  };

  const onDailyMemoChange = (nextMemo: DailyMemo) => {
    setDailyMemo(nextMemo);
    setDailyMemoMsg("");
  };

  const onSaveDailyMemo = async () => {
    if (!date) return;
    setDailyMemoSaving(true);
    setErr("");
    try {
      const saved = await saveDailyMemo({ ...dailyMemo, review_date: date });
      setDailyMemo(saved);
      // 空内容保存是合法动作，但显示时会穿透沿用最近一条非空历史备忘
      // （后端 2026-10-14 修复）：明说清楚，避免用户以为空保存=彻底清空
      setDailyMemoMsg(
        saved.content.trim()
          ? "已保存"
          : "已保存空备忘：页面显示时将沿用最近一条历史备忘",
      );
    } catch (error) {
      setErr((error as Error).message);
      // 备忘录脚注同步报错：只靠顶部横幅容易被滚动位置挡住，用户会误以为已保存
      setDailyMemoMsg("保存失败，请重试");
    } finally {
      setDailyMemoSaving(false);
    }
  };

  const onRemovePoolItem = (item: ReviewPoolItem) => {
    setPool((current) => current.filter((row) => row.id !== item.id));
    void deleteReviewPoolItem(item.id).catch(() => {
      setErr("移出复盘池失败");
      void refreshPool(item.review_date);
    });
  };

  const onSave = async (versionReason = "", draftReview?: Review) => {
    const reviewToSave = draftReview ?? review;
    // 保存前先给工作区拍快照：等响应期间用户切了标的/日期，快照即作废——
    // 服务端结果保留，但不再回写 UI、不抢跳下一条（8/22 审计 P1#2）
    const wsToken = currentRequest("load-stock");
    setSaving(true);
    setMsg("");
    setErr("");
    try {
      // 身份闸：草稿必须仍属于当前工作区（标的+复盘日），防止换股/换日
      // 加载窗口把旧判断盖进新记录（8/22 审计 P1#1）
      const mismatch = reviewDraftMismatch(reviewToSave, symbol, date);
      if (mismatch) {
        setErr(mismatch);
        return;
      }
      // 未验证闸（P1-D）：读取失败过的空白草稿禁止保存——库中可能已有
      // 该股同日记录，保存即整单覆盖；先刷新重读确认后再保存
      if (draftUnverified) {
        setErr("该股当日复盘读取失败过，无法确认是否已有记录——请先点「刷新」重试读取后再保存，防止空白草稿覆盖已有复盘");
        return;
      }
      // 用「要保存的这份」现算健康快照、组合风险与纪律评估：渲染闭包里的
      // memo 是旧 state 算的（300ms 输入防抖窗口内点保存时与保存内容自相
      // 矛盾）；portfolioRisk 一并按 reviewToSave 重算（联审 C2）——闭包
      // memo 里的 current 还是本帧渲染的旧草稿
      const healthNow = buildPositionHealth(quote, kline, moneyflow, reviewToSave);
      const riskNow = calculatePortfolioRisk({
        reviews: history, current: reviewToSave, pool, settings: riskSettings, market, date, quote,
      });
      const disciplineNow = buildDisciplineAssessment({
        review: reviewToSave, quote, kline, market,
        totalCapitalYuan: riskNow.investedCapitalYuan, portfolioRisk: riskNow,
        sessionStopPrice,
        entryGate,
      });
      const selectedAction = reviewToSave.next_action || "observe";
      if (disciplineNow.blockedActions.includes(selectedAction)) {
        setErr(`“${NEXT_ACTION_LABEL[selectedAction]}”已被当前风控禁止，请修正参数或改为减仓/清仓`);
        return;
      }
      const autoResultR = reviewToSave.position_status === "exited" ? calculateResultR(reviewToSave) : null;
      // 持仓口径的摘要与风险分只对持仓生成：观察/已了结票不该带"现价 vs 成本"
      // 的浮盈亏风险分——它会流进复盘池 risk_score 排序与减清仓建议
      const isHoldingNow = reviewToSave.position_status === "holding";
      const saved = await saveReview({
        ...reviewToSave,
        ...(autoResultR != null ? { result_r: autoResultR } : {}),
        symbol,
        name,
        review_date: date,
        smart_summary: isHoldingNow ? healthNow.summary : "",
        smart_risk_score: isHoldingNow ? healthNow.riskScore : null,
        discipline_violations: disciplineNow.issues.map((item) => item.code).join(","),
        tomorrow_permission: market?.tomorrow_plan.permission || reviewToSave.tomorrow_permission || "",
        tomorrow_action: market?.tomorrow_plan.primary_action || reviewToSave.tomorrow_action || "",
        tomorrow_max_position: market?.tomorrow_plan.max_position_pct ?? reviewToSave.tomorrow_max_position ?? null,
        tomorrow_plan_reasons: market?.tomorrow_plan.reasons.join("\n") || reviewToSave.tomorrow_plan_reasons || "",
      }, versionReason);
      // 历史列表无日期作用域可直接刷；复盘池写入由 refreshPool 内部守卫
      // （版本号+当前日期）决定，同日切股时仍会刷新、跨日自动拦下
      const [, nextPool] = await Promise.all([refreshHistory(), refreshPool(date)]);
      if (!isRequestLatest(wsToken)) return;
      setReview(saved);
      setMsg("已保存");
      // 保存新版本后版本列表要重拉：draft.id 不变，ReviewForm 的 effect 不会自己触发
      setVersionRevision((v) => v + 1);
      // 与复盘池 UI 同一套排序（动作优先级→风险分→次序）：保存后跳到的
      // "下一条"必须是屏幕上看到的下一条，而不是 SQL 顺序的下一条
      const orderedPool = sortActionItems(nextPool);
      const currentIndex = orderedPool.findIndex((item) => item.symbol === symbol);
      const rotated = currentIndex >= 0
        ? [...orderedPool.slice(currentIndex + 1), ...orderedPool.slice(0, currentIndex)]
        : orderedPool;
      const nextItem = rotated.find((item) => item.status !== "done");
      if (nextItem) onPickPool(nextItem);
    } catch (error) {
      setErr((error as Error).message);
    } finally {
      setSaving(false);
    }
  };

  const onPickHistory = useCallback((item: Review) => {
    setAppView("today");
    setReviewMode("workspace");
    applyDate(item.review_date);
    beginStockSwitch(item.symbol, item.name || "", item.review_date);
    void loadStock(item.symbol, item.name || "", item.review_date);
  }, [loadStock, beginStockSwitch, applyDate]);

  const onRetryMarket = useCallback(() => {
    void refreshMarket(date);
  }, [refreshMarket, date]);

  const onDashboardDateChange = useCallback((nextDate: string) => {
    applyDate(nextDate);
    // 总览改日后工作区若已装着标的，行情/表单也要跟日——否则切回个股复盘时
    // 表单日期与K线行情停留在旧日期
    if (symbol) void loadStock(symbol, name, nextDate);
  }, [symbol, name, loadStock, applyDate]);

  const changeAppView = (nextView: AppView) => {
    // 已在当前视图再点（如盘面总览里点盘面总览）：平滑回顶部（=大盘判词/各视图头部）
    if (nextView === appView) {
      window.scrollTo({ top: 0, behavior: "smooth" });
      return;
    }
    setAppView(nextView);
    if (nextView === "today" && date) {
      // 其他板块（总览/选股）可能已入池，切回复盘视图时重拉队列。
      void refreshPool(date);
      if (market?.trade_date !== date) {
        void refreshMarket(date).then((result) => result && applyDate(result.trade_date));
      }
    }
  };

  // 跨页导航落地（9/6）：盘中页等外部入口带 /?view=today 跳入时切到对应视图；
  // 9/6 扩展：&symbol=&name= 同时装载个股直达个股复盘工作区。
  // 挂载后读一次并清参——不走 useState 初始值，避免 SSR(market) 与 client(view) hydration 错配
  // 2026-09-18 二轮 P2-2 回归修复：date 初值改空串后，直达入口在挂载瞬间
  // 拿空日期调 loadStock 会早退落地成空工作区——等总览解析出已发布交易日
  // 再装载（ref 暂存一次，装载后即清）
  const pendingEntryRef = useRef<{ symbol: string; name: string } | null>(null);
  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const target = params.get("view");
    const symbolParam = params.get("symbol");
    const nameParam = params.get("name");
    window.history.replaceState(null, "", window.location.pathname);
    if (target === "today" || target === "screener" || target === "hotmoney" || target === "news" || target === "market" || target === "dxc") {
      changeAppView(target as AppView);
    }
    if (target === "today" && symbolParam) {
      pendingEntryRef.current = { symbol: symbolParam, name: nameParam || symbolParam };
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  useEffect(() => {
    const entry = pendingEntryRef.current;
    if (!entry || !date) return;
    pendingEntryRef.current = null;
    onPickAuditStock(entry.symbol, entry.name);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [date]);

  // 2026-12-09 Wave 1：进入个股复盘工作区且尚无选中标的时，只读自动载入队列优先级首只
  // （不调 onPickPool，避免无故发起写请求把 pending 改为 in_progress；让位深链 pendingEntryRef）
  useEffect(() => {
    if (appView !== "today" || reviewMode !== "workspace") return;
    if (!date || symbol || pendingEntryRef.current || pool.length === 0) return;
    if (autoPickedDateRef.current === date) return;
    const first = sortActionItems(pool)[0];
    if (!first) return;
    autoPickedDateRef.current = date;
    beginStockSwitch(first.symbol, first.name, first.review_date || date);
    void loadStock(
      first.symbol,
      first.name,
      first.review_date || date,
      first.priority === "holding" ? "holding" : "watch",
    );
  }, [appView, reviewMode, date, symbol, pool, beginStockSwitch, loadStock]);

  const onDateChange = (nextDate: string) => {
    applyDate(nextDate);
    if (symbol) void loadStock(symbol, name, nextDate);
    else void refreshMarket(nextDate).then((result) => result && applyDate(result.trade_date));
  };

  return (
    <div className="min-h-screen">
      <header className="app-header">
        <div className="app-shell header-inner">
          <div className="brand-block">
            <span className="brand-mark">张</span>
            <div className="brand-copy">
              <div className="brand-title-row">
                <h1>复盘工作台</h1>
                <span className="brand-positioning">情绪 · 主线 · 资金 · 风险传导</span>
              </div>

            </div>
          </div>
          {/* 全局统一导航（2026-10-02 导航收敛）：删除手抄的 8 项清单，与
              盘中/盯单/图谱页同源渲染 AppNav（dark=主页深色条外观），条目
              单一事实源在 AppNav.NAV_ITEMS；五视图走 onNavigate 回调保留
              同视图点击回顶部等语义 */}
          <AppNav active={appView} onNavigate={changeAppView} variant="dark" />
          {appView === "today" && (
            <div className="header-tools">
              <div className="segmented compact review-mode-tabs" aria-label="个股复盘视图">
                <button type="button" className={reviewMode === "workspace" ? "active" : ""} onClick={() => setReviewMode("workspace")}>复盘工作区</button>
                <button type="button" className={reviewMode === "archive" ? "active" : ""} onClick={() => setReviewMode("archive")}>复盘库</button>
              </div>
              {reviewMode === "workspace" && (
                <>
                  <SearchBar onSelect={onSelectStock} />
                  <input
                    type="date"
                    aria-label="复盘日期"
                    className="date-input"
                    max={mountedMaxDate || undefined}
                    value={date}
                    onChange={(event) => onDateChange(event.target.value)}
                  />
                  <button className="btn btn-light" onClick={() => void loadStock()} disabled={!symbol || loading}>
                    {loading ? "加载中" : "刷新"}
                  </button>
                </>
              )}
            </div>
          )}
        </div>
      </header>

      <main className={appView === "market" ? "unified-market-view" : "app-shell py-5 md:py-7"}>
        {marketErr && (
          <div className="notice" role="alert">
            <span>{marketErr}</span>
            <button type="button" className="btn btn-light" onClick={onRetryMarket} disabled={marketLoading}>
              {marketLoading ? "重试中..." : "重新加载"}
            </button>
          </div>
        )}
        {appView !== "market" && err && <div className="notice" role="alert">{err}</div>}

        {appView === "market" ? (
          <MarketHeatDashboard embedded date={date} latestTradeDate={latestTradeDate} onDateChange={onDashboardDateChange} initialSelectedSector={drilledSector} initialSelectedFamily={drilledFamily} verdictOverride={marketVerdict} onPickStock={onPickNewsStock} holdingSectorAlerts={holdingSectorAlerts} macroEvents={macroEvents} onOpenHotMoney={() => changeAppView("hotmoney")} />
        ) : appView === "screener" ? (
         <ScreenerTracker reviewDate={date} onPickStock={onPickNewsStock} />
        ) : appView === "hotmoney" ? (
          <HotMoneyView reviewDate={date} onPickStock={onPickNewsStock} onSelectSector={onPickNewsSector} />
        ) : appView === "dxc" ? (
          <DxcBaseView onPickStock={onPickNewsStock} />
        ) : appView === "news" ? (
          <RealtimeNewsPanel onPickStock={onPickNewsStock} onPickSector={onPickNewsSector} />
        ) : reviewMode === "archive" ? (
          <ReviewLibrary items={history} onOpen={onPickHistory} />
        ) : (
          <DualReviewWorkbench
            date={date}
            market={market}
            marketVerdict={marketVerdict}
            entryGate={entryGate}
            entryGateLoading={entryGateLoading}
            entryGateError={entryGateError}
            holdingSectorAlerts={holdingSectorAlerts}
            macroEvents={macroEvents}
            riskSettings={riskSettings}
            dailyMemo={dailyMemo}
            onDailyMemoChange={onDailyMemoChange}
            onDailyMemoSave={onSaveDailyMemo}
            dailyMemoSaving={dailyMemoSaving}
            dailyMemoMsg={dailyMemoMsg}
            portfolioRisk={portfolioRisk}
            pool={pool}
            poolAdding={poolAdding}
            latestTradeDate={latestTradeDate}
            history={history}
            onAddPoolCodes={onAddPoolCodes}
            onAutoReviewAll={onAutoReviewAll}
            onApplyAutoDraft={onApplyAutoDraft}
            onPickPool={onPickPool}
            onPoolPriorityChange={onPoolPriorityChange}
            onStopOrderConfirm={onStopOrderConfirm}
            onRemovePoolItem={onRemovePoolItem}
            symbol={symbol}
            name={name}
            quote={quote}
            loading={loading}
            stockStrength={stockStrength}
            stockStrengthLoading={stockStrengthLoading}
            sectorRank={sectorRank}
            positionHealth={positionHealth}
            disciplineAssessment={disciplineAssessment}
            kline={kline}
            stockIndicators={stockIndicators}
            stockIntraday={stockIntraday}
            stockIntradayLoading={stockIntradayLoading}
            onRequestIntraday={requestStockIntraday}
            review={review}
            setReview={setReview}
            onSave={onSave}
            saving={saving}
            versionRevision={versionRevision}
            msg={msg}
            onSelectStock={onSelectStock}
          />
        )}
      </main>

      {/* 整页回到顶部（9/5 拍板）：滚动超过一屏后右下角出现，覆盖所有视图 */}
      <BackToTop />
    </div>
  );
}
