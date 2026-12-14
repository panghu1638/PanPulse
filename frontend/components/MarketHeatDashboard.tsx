"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import dayjs from "dayjs";
import { copyPngToClipboard, downloadPngBlob, renderNodeToPngBlob } from "@/lib/exportPng";
import type { BattlePlanItem, BattlePlanResponse, DecisionWorkbenchResponse, DirectSectorFundItem, HotMoneyOverview, HoldingSectorAlert, MacroEventSummary, MarketBoard, MarketBoardStock, MarketLimitStock, MarketOverview, MarketGpsResponse, MarketPulseResponse, MarketVerdictResponse, TechnologyFlowOverview, TurningPointPoolResponse } from "@/types";
import { getBattlePlan, getDecisionWorkbench, getEntryGate, getHotMoneyOverview, getMarketBoards, getMarketBoardStocks, getMarketGps, getMarketLimitPoolsBundle, getMarketOverview, getMarketPulse, getMarketVerdict, invalidateMarketHeatCache, refreshHotMoneyOverview, getTechnologyFlow7d, getTurningPointPool } from "@/lib/api";
import type { EntryGateResponse } from "@/lib/api";
import { SectorMainlineRadarDetails } from "./SectorMainlineRadar";
import LinkageEvidenceBar, { useLinkageFundRadar, type LinkageBoardContext } from "./linkage/LinkageDrillPanel";
import { navigateToPageAnchor, useDeferredHashScroll, useNearViewport } from "./useDeferredHashScroll";
import { useRequestVersionGuard, type RequestToken } from "./useRequestVersionGuard";
import { useResource } from "./useResource";
import SchedulerTrustChip from "./market-heat/trust/SchedulerTrustChip";
import DataTrustBar from "./market-heat/DataTrustBar";
import HotMoneyPanel from "./market-heat/seats/HotMoneyPanel";
import MarketHeatHeader from "./market-heat/MarketHeatHeader";
import MarketSectionNav from "./market-heat/MarketSectionNav";
import TechnologyFlowPanel from "./market-heat/TechnologyFlowPanel";
import EtfShareReviewPanel from "./market-heat/today/EtfShareReviewPanel";
import MainFundFlowPanel from "./market-heat/today/MainFundFlowPanel";
import MarketTacticalHud from "./market-heat/today/MarketTacticalHud";
import OverviewCockpitWorkspace from "./market-heat/cockpit/OverviewCockpitWorkspace";
import { resolveCockpitTabFromHash, type CockpitTabId } from "./market-heat/cockpit/cockpitTabs";
import { PoolAdderProvider } from "./market-heat/usePoolAdder";

import {
  buildMainlineBattleCards,
} from "./market-heat/mainlineBattleModel";
import {
  buildDecisionItems,
  buildMarketReadout,
  isDecisionRepair,
  sortByMode,
  type Group,
} from "./market-heat/shared";

const MARKET_PAGE_ANCHORS = [
  "market-verdict",
  "decision-workbench",
  // 主线战图「看判词」落点（DecisionWorkbench 内容容器 id）：不在白名单时
  // hash 滚动被静默忽略，懒加载展开后的六拍校正全部失效（审查 P3-3，
  // 与下方 decision-sector-detail 同族漏网）
  "decision-workbench-content",
  // 下钻面板与全量证据锚点：不在白名单时 hash 滚动会被静默忽略，
  // 「看领涨成分股」按钮点完毫无视觉反馈
  "decision-sector-detail",
  // 转折窗口首板观察池（10-17）：hash 直达白名单——遵循 2026-08-22
  // 「板块雷达」拍板先例：低频折叠面板不加导航 chip，只留深链入口
  "turning-point-pool",
  "sector-radar-evidence",
  "sector-mainline-radar",
  "evidence",
  "rotation-monitor",
  "market-leaders",
  "market-gps",
  "hot-money",
] as const;
const EVIDENCE_ANCHORS = new Set(["evidence", "rotation-monitor", "sector-radar-evidence", "hot-money"]);
const fetchHotMoneyOverview = (tradeDate: string) => getHotMoneyOverview(tradeDate, 6);

export default function MarketHeatDashboard({
  embedded = false,
  date: controlledDate,
  onDateChange,
  initialSelectedSector,
  initialSelectedFamily,
  verdictOverride,
  onPickStock,
  holdingSectorAlerts,
  macroEvents,
  onOpenHotMoney,
}: {
  embedded?: boolean;
  date?: string;
  /** 最新已发布交易日：2026-11-03 总览改全收盘口径后不再消费（原用于锚今日盘中态），
   *  保留签名兼容父组件传参 */
  latestTradeDate?: string;
  onDateChange?: (value: string) => void;
  /** 盘中页下钻入口：落地后直接选中的判词板块（/?sector=…&family=…#decision-workbench） */
  initialSelectedSector?: string;
  initialSelectedFamily?: string;
  /** 判词注入（2026-08-30 单源化）：工作台视图已持有一份跟日的 marketVerdict，
   *  嵌入时传入即可停掉本组件的 getMarketVerdict 自拉（同页双请求）。
   *  undefined=自拉（独立使用兼容）；注入后日期未跟上的过渡窗显示判词 fallback。 */
  verdictOverride?: MarketVerdictResponse | null;
  /** ↗ 直达个股复盘（9/5 拍板全站铺开）：梯队列/龙虎榜模块/断板高危行内；
   *  不传零视觉变化（盘中页等嵌入方不受影响） */
  onPickStock?: (symbol: string, name: string) => void;
  /** 我的持仓 × 资金验证榜命中（M1，2026-11-04）：page.tsx 已算好直传，
   *  Dashboard 不重算；不传（盘中页等嵌入方）整卡不渲染 */
  holdingSectorAlerts?: HoldingSectorAlert[];
  /** 当日宏观事件摘要（M2，2026-11-04）：复用 page.tsx 已有状态，零新增请求 */
  macroEvents?: MacroEventSummary | null;
  /** 作战单「打什么」→ 游资龙虎榜主页视图（2026-11-04 迁出 03）；不传则链接落地 /?view=hotmoney */
  onOpenHotMoney?: () => void;
}) {
  // 渲染期读日=烧构建时刻（2026-09-18 P2-2）：受控空串时初值也空串，
  // 挂载后首轮 load 的交易日落定 internalDate；非受控嵌入方（盘中页等传
  // undefined）保持旧即时行为——那些页面自身已做挂载落定
  const [internalDate, setInternalDate] = useState(
    controlledDate === undefined ? dayjs().format("YYYY-MM-DD") : controlledDate,
  );
  const date = controlledDate || internalDate;
  const [data, setData] = useState<MarketOverview | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [group, setGroup] = useState<Group>("all");
  const [selectedSector, setSelectedSector] = useState(initialSelectedSector || "");
  const [cockpitTab, setCockpitTab] = useState<CockpitTabId>("balance");
  const [boards, setBoards] = useState<MarketBoard[]>([]);
  const [selectedBoardCode, setSelectedBoardCode] = useState("");
  const [boardStocks, setBoardStocks] = useState<MarketBoardStock[]>([]);
  const [boardStockTotal, setBoardStockTotal] = useState(0);
  const [boardLoading, setBoardLoading] = useState(false);
  const [boardError, setBoardError] = useState("");
  const [limitUpStocks, setLimitUpStocks] = useState<MarketLimitStock[]>([]);
  const [limitDownStocks, setLimitDownStocks] = useState<MarketLimitStock[]>([]);
  const [limitUpTotal, setLimitUpTotal] = useState(0);
  const [limitDownTotal, setLimitDownTotal] = useState(0);
  const [limitBrokenStocks, setLimitBrokenStocks] = useState<MarketLimitStock[]>([]);
  const [limitBrokenTotal, setLimitBrokenTotal] = useState(0);
  const [limitPoolLoading, setLimitPoolLoading] = useState(true);
  const [limitPoolError, setLimitPoolError] = useState("");
  const pulse = useResource<MarketPulseResponse>(
    "market-pulse", (d) => getMarketPulse(d, 20),
    { initialLoading: true, errorFallback: "市场脉搏暂时不可用" },
  );
  // 2026-12-09 方案 B：总览 01 撤掉 SentimentCyclePanel / HighRiskPanel（与 GPS + 判词 KPI
  // 东财/Tushare 同屏双口径打架），断板高危由 MarketCoreLadder 从已有 upStocks 同源派生，停拉 opening-dashboard
  // 市场GPS（相位权威源+相似日推演）：日级数据，跟总览换日/刷新走，无轮询
  const gps = useResource<MarketGpsResponse>(
    "market-gps", getMarketGps,
    { initialLoading: true, errorFallback: "市场GPS暂时不可用" },
  );
  // P2-3/C1（2026-11-03 联审拍板）：明日开仓闸预览，只读 /entry-gate
  // 返回值渲染，前端不重算闸值；fail-closed 展示由卡片内部处理
  const entryGate = useResource<EntryGateResponse>(
    "entry-gate", getEntryGate,
    { initialLoading: true, errorFallback: "闸状态不可用（按不可开仓处理）" },
  );
  const workbench = useResource<DecisionWorkbenchResponse>(
    "decision-workbench", getDecisionWorkbench,
    { initialLoading: true, errorFallback: "判词工作台请求失败" },
  );
  const verdictRes = useResource<MarketVerdictResponse>(
    "market-verdict", getMarketVerdict, { initialLoading: true },
  );
  const battlePlanRes = useResource<BattlePlanResponse>(
    "battle-plan", getBattlePlan,
    { initialLoading: true, errorFallback: "作战单请求失败" },
  );
  // 转折窗口首板观察池（10-17 MVP）：日级懒判定数据，非核心面板失败静默
  const turningPointPool = useResource<TurningPointPoolResponse>(
    "turning-point-pool", getTurningPointPool,
    { initialLoading: true },
  );
  // 2026-12-10 进化审：03「02 参与向核验」面板下线（其「异动发现」并入 SectorMainlineRadarDetails），
  // 总览不再声明/请求核验矩阵；核验矩阵组件、客户端与后端路由原样保留（最小回滚契约：挂载加回来即可）。
  // 2026-11-04 用户拍板：龙虎榜除独立视图外，也恢复总览常驻挂载；随 03 证据区懒加载
  const hotMoney = useResource<HotMoneyOverview>("hot-money", fetchHotMoneyOverview, {
    errorFallback: "游资龙虎榜暂时不可用",
  });
  const {
    load: loadHotMoney,
    data: hotMoneyData,
    loading: hotMoneyLoading,
    error: hotMoneyError,
    setData: setHotMoneyData,
    setError: setHotMoneyError,
  } = hotMoney;
  const [hotMoneyRefreshing, setHotMoneyRefreshing] = useState(false);
  // 2026-12-10 进化审：低位ETF修复雷达（/low-etfs）停拉——判词工作台已自带
  // etf_code / recent_etf_flow_yi（实测 12-08 工作台 58/58 而 /low-etfs 返回 0 条），
  // 该请求在总览里既拖慢 03 证据区又贡献不了任何 ETF 映射；对应 API client 保留
  const [technologyFlowData, setTechnologyFlowData] = useState<TechnologyFlowOverview | null>(null);
  const [technologyFlowLoading, setTechnologyFlowLoading] = useState(false);
  const [technologyFlowError, setTechnologyFlowError] = useState("");
  // 03 证据区懒加载门控前置，供 useLinkageFundRadar 共享（2026-12-09 方案 B：消除首屏绕过懒加载的并发请求）
  // 2026-12-09 P1-2：阈值 450px→120px——01 HUD 压缩后首屏下沿距 03 更近，450px 会一进页就穿透激活 03 证据区（伪懒加载）
  const { ref: evidenceRef, isNear: evidenceActivated, activate: activateEvidence } = useNearViewport<HTMLElement>("120px 0px");
  // 2026-12-10：02 参与向核验下线后，03 主力资金 / ETF 份额 / 龙虎榜改为默认摊开（可随时折叠），
  // 但挂载与请求仍受 evidenceActivated 门控，不拖慢首屏、滚到 03 自动懒加载
  const [mainFundFlowOpen, setMainFundFlowOpen] = useState(true);
  const [etfShareOpen, setEtfShareOpen] = useState(true);
  const [hotMoneyOpen, setHotMoneyOpen] = useState(true);
  // 2026-12-10 盲审 P1：记录子面板是否已完成当日请求，避免未滚到 03 直接「导出 PNG」把加载占位拍进长图
  const [mainFundSettledDate, setMainFundSettledDate] = useState("");
  const [etfShareSettledDate, setEtfShareSettledDate] = useState("");
  // 板块表合并（2026-11-03 R2）：联动六态/个股共振并入雷达明细表，同一收盘档；随 03 证据区真懒加载
  const linkage = useLinkageFundRadar(date, evidenceActivated);
  const { rowsByCode: linkageRowsByCode, loadStocks: loadLinkageStocks } = linkage;
  const linkageStockDrillAvailable = linkage.data?.source_time.stock_fund != null;
  const linkageBoard = useMemo<LinkageBoardContext>(() => ({
    rowsByCode: linkageRowsByCode,
    loadStocks: loadLinkageStocks,
    onOpenStock: onPickStock ?? (() => {}),
  }), [linkageRowsByCode, loadLinkageStocks, onPickStock]);
  // 盘中态（intraday-state 覆盖 + 分钟轮询）随 2026-11-03 拍板整体退出总览：
  // 总览是复盘页，全部用收盘后数据（basis=close 收盘档），盘中看盘中两页
  const [exporting, setExporting] = useState(false);
  const [exportMode, setExportMode] = useState<"download" | "copy">("download");
  const [exportStatus, setExportStatus] = useState<"idle" | "done" | "copied" | "error">("idle");
  const [exportHint, setExportHint] = useState("");
  const [exportGeneratedAt, setExportGeneratedAt] = useState("");
  const exportTimerRef = useRef<number | null>(null);
  useEffect(() => () => {
    if (exportTimerRef.current != null) window.clearTimeout(exportTimerRef.current);
  }, []);
  const { begin: beginRequest, isLatest: isLatestRequest } = useRequestVersionGuard();
  // 注入模式判定走 ref：load 的 useCallback 依赖不随 prop 变化而抖动
  // （effect 同步而非 render 期写 ref——react-hooks/refs 规则）
  const verdictOverrideRef = useRef<MarketVerdictResponse | null | undefined>(verdictOverride);
  useEffect(() => {
    verdictOverrideRef.current = verdictOverride;
  }, [verdictOverride]);
  // 注入优先级：日期跟上才用注入值；注入但日期没跟上（切历史日后父级判词
  // 未重拉）回落自拉数据——历史日浏览大盘判词不再永久「引擎暂不可用」
  // （2026-09-18 二轮 P2：自拉在注入模式下跳过的条件同步放开）
  const effectiveVerdict = verdictOverride === undefined
    ? verdictRes.data
    : (verdictOverride && data && verdictOverride.trade_date === data.trade_date
        ? verdictOverride
        : verdictRes.data);
  const verdictLoading = verdictOverride !== undefined ? false : verdictRes.loading;
  const boardsRef = useRef<MarketBoard[]>([]);
  const boardsLoadedRef = useRef(false);
  const evidenceLoadedDateRef = useRef("");
  const evidenceLoadPromiseRef = useRef<{ tradeDate: string; promise: Promise<void> } | null>(null);
  const isRequestActive = useCallback((token: RequestToken, parentToken?: RequestToken) => (
    isLatestRequest(token) && (!parentToken || isLatestRequest(parentToken))
  ), [isLatestRequest]);
  useDeferredHashScroll(Boolean(data), MARKET_PAGE_ANCHORS);

  const handleNavigateAnchor = useCallback((id: string) => {
    const targetTab = resolveCockpitTabFromHash(id);
    if (targetTab) setCockpitTab(targetTab);
    if (EVIDENCE_ANCHORS.has(id)) activateEvidence();
    if (id === "hot-money") setHotMoneyOpen(true);
  }, [activateEvidence]);

  useEffect(() => {
    const activateFromHash = () => {
      const id = decodeURIComponent(window.location.hash.replace(/^#/, ""));
      if (!id) return;
      handleNavigateAnchor(id);
    };
    window.addEventListener("hashchange", activateFromHash);
    activateFromHash();
    return () => window.removeEventListener("hashchange", activateFromHash);
  }, [handleNavigateAnchor]);

  const loadLimitPools = useCallback(async (tradeDate: string, parentToken?: RequestToken) => {
    const token = beginRequest("limit-pools");
    setLimitPoolLoading(true);
    setLimitPoolError("");
    try {
      // 2026-12-09 P1-2：三池收敛为单次 limit-pools-bundle（首屏少 2 个并发请求）；
      // 后端 bundle 单池上限 1000 ≥ 原 400（池徽章 diff 与全量落库基线可比，不回退截断），
      // 且三池共用同一次交易日解析（9:25 切日不错配）
      const bundle = await getMarketLimitPoolsBundle(tradeDate);
      if (!isRequestActive(token, parentToken)) return;
      setLimitUpStocks(bundle.up.stocks);
      setLimitDownStocks(bundle.down.stocks);
      setLimitBrokenStocks(bundle.broken.stocks);
      setLimitUpTotal(bundle.up.total);
      setLimitDownTotal(bundle.down.total);
      setLimitBrokenTotal(bundle.broken.total);
    } catch (loadError) {
      if (!isRequestActive(token, parentToken)) return;
      setLimitUpStocks([]);
      setLimitDownStocks([]);
      setLimitBrokenStocks([]);
      setLimitUpTotal(0);
      setLimitDownTotal(0);
      setLimitBrokenTotal(0);
      setLimitPoolError((loadError as Error).message || "涨跌停个股池暂时不可用");
    } finally {
      if (isRequestActive(token, parentToken)) setLimitPoolLoading(false);
    }
  }, [beginRequest, isRequestActive]);


  // 2026-12-09 方案 B：移除原空转板块雷达请求（返回值从未写入 state，
  // 03 板块资金核验实际消费 technologyFlowData.direct_sector_funds）

  const loadTechnologyFlow = useCallback(async (tradeDate: string, parentToken?: RequestToken) => {
    const token = beginRequest("technology-flow");
    setTechnologyFlowLoading(true);
    setTechnologyFlowError("");
    try {
      const result = await getTechnologyFlow7d(tradeDate, "close");
      if (!isRequestActive(token, parentToken)) return;
      setTechnologyFlowData(result);
    } catch (loadError) {
      if (!isRequestActive(token, parentToken)) return;
      setTechnologyFlowData(null);
      setTechnologyFlowError((loadError as Error).message || "科技7日资金监控暂时不可用");
    } finally {
      if (isRequestActive(token, parentToken)) setTechnologyFlowLoading(false);
    }
    // style-audit（风格引擎验收）随 2026-10-11 总览精简 R5 停拉：历史命中
    // 率/逐笔验收不再出现在日常盘面路径；后端 API 与 lib/api client 保留
  }, [beginRequest, isRequestActive]);

  const refreshHotMoney = useCallback(async () => {
    if (!hotMoneyData) return;
    const requestedDate = hotMoneyData.trade_date;
    setHotMoneyRefreshing(true);
    setHotMoneyError("");
    try {
      const result = await refreshHotMoneyOverview(requestedDate, 6);
      setHotMoneyData((current) => current && current.trade_date === requestedDate ? result : current);
    } catch (refreshError) {
      setHotMoneyError((refreshError as Error).message || "重新核验失败，请稍后重试");
    } finally {
      setHotMoneyRefreshing(false);
    }
  }, [hotMoneyData, setHotMoneyData, setHotMoneyError]);

  const load = useCallback(async (requestedDate: string) => {
    const token = beginRequest("market-overview");
    setLoading(true);
    setError("");
    setLimitUpStocks([]);
    setLimitDownStocks([]);
    setLimitBrokenStocks([]);
    setLimitUpTotal(0);
    setLimitDownTotal(0);
    setLimitBrokenTotal(0);
    setLimitPoolError("");
    pulse.setData(null);
    pulse.setError("");
    gps.setData(null);
    gps.setError("");
    workbench.setData(null);
    workbench.setError("");
    verdictRes.setData(null);
    battlePlanRes.setData(null);
    battlePlanRes.setError("");
    setTechnologyFlowData(null);
    setTechnologyFlowError("");
    setTechnologyFlowLoading(false);
    setHotMoneyData(null);
    setHotMoneyError("");
    // 同步重置证据防重入标记：loadEvidence 按日期去重，清了数据不清标记会让
    // 同日刷新（refresh/重选同一天）后的 effect 早退，03 证据区永久空白
    evidenceLoadedDateRef.current = "";
    try {
      const result = await getMarketOverview(requestedDate);
      if (!isLatestRequest(token)) return;
      setData(result);
      if (controlledDate) {
        if (onDateChange) onDateChange(result.trade_date);
        else setInternalDate(result.trade_date);
      } else {
        setInternalDate(result.trade_date);
      }
      // 父流程校验必须传父自己的 isLatest（token 跨 tracker 恒过期，见 useResource 注释）
      const parentGuard = { token, isLatest: isLatestRequest };
      await Promise.all([
        loadLimitPools(result.trade_date, token),
        pulse.load(result.trade_date, parentGuard),
        gps.load(result.trade_date, parentGuard),
        workbench.load(result.trade_date, parentGuard),
        // P2-3/C1：明日开仓闸预览（与保存同链的只读快照，跟总览换日）
        entryGate.load(result.trade_date, parentGuard),
        // 判词：注入且日期跟上=单源复用；注入但日期没跟上（切历史日）自拉
        // 兜底，与 effectiveVerdict 的回落分支配套
        verdictOverrideRef.current !== undefined
          && verdictOverrideRef.current
          && verdictOverrideRef.current.trade_date === result.trade_date
          ? Promise.resolve()
          : verdictRes.load(result.trade_date, parentGuard),
        battlePlanRes.load(result.trade_date, parentGuard),
        turningPointPool.load(result.trade_date, parentGuard),
      ]);
    } catch (loadError) {
      if (!isLatestRequest(token)) return;
      setError((loadError as Error).message || "市场概览暂时不可用");
    } finally {
      if (isLatestRequest(token)) setLoading(false);
    }
  }, [beginRequest, battlePlanRes, controlledDate, entryGate, gps, isLatestRequest, loadLimitPools, onDateChange, pulse, setHotMoneyData, setHotMoneyError, turningPointPool, verdictRes, workbench]);

  const selectBoard = useCallback(async (board: MarketBoard) => {
    const token = beginRequest("board-stocks");
    setSelectedBoardCode(board.code);
    setBoardLoading(true);
    setBoardError("");
    try {
      const result = await getMarketBoardStocks(board.code, 12);
      if (!isLatestRequest(token)) return;
      setBoardStocks(result.stocks);
      setBoardStockTotal(result.total);
      if (result.degraded && result.stocks.length === 0 && result.detail) {
        setBoardError(result.detail);
      }
    } catch (loadError) {
      if (!isLatestRequest(token)) return;
      setBoardStocks([]);
      setBoardStockTotal(0);
      setBoardError((loadError as Error).message || "板块个股暂时不可用");
    } finally {
      if (isLatestRequest(token)) setBoardLoading(false);
    }
  }, [beginRequest, isLatestRequest]);

  const loadBoards = useCallback(async (force = false) => {
    if (!force && boardsLoadedRef.current) return boardsRef.current;
    const token = beginRequest("boards");
    setBoardLoading(true);
    setBoardError("");
    try {
      const result = await getMarketBoards();
      if (!isLatestRequest(token)) return boardsRef.current;
      boardsRef.current = result.boards;
      boardsLoadedRef.current = true;
      setBoards(result.boards);
      setBoardLoading(false);
      return result.boards;
    } catch (loadError) {
      if (!isLatestRequest(token)) return boardsRef.current;
      boardsRef.current = [];
      boardsLoadedRef.current = false;
      setBoards([]);
      setBoardLoading(false);
      setBoardError((loadError as Error).message || "细分板块暂时不可用");
      return [];
    }
  }, [beginRequest, isLatestRequest]);

  const loadEvidence = useCallback((tradeDate: string, force = false) => {
    activateEvidence();
    if (!force && evidenceLoadedDateRef.current === tradeDate) return Promise.resolve();
    if (!force && evidenceLoadPromiseRef.current?.tradeDate === tradeDate) {
      return evidenceLoadPromiseRef.current.promise;
    }
    // 2026-12-10 进化审：03 证据懒加载只剩「板块列表 + technology-flow-7d(close)」两项
    // （核验矩阵随 02 参与向核验面板下线、修复雷达停拉），导出 PNG 等待面更短
    const promise = Promise.all([
      loadBoards(),
      loadTechnologyFlow(tradeDate),
    ])
      .then(() => {
        if (evidenceLoadPromiseRef.current?.promise === promise) {
          evidenceLoadedDateRef.current = tradeDate;
        }
      })
      .finally(() => {
        if (evidenceLoadPromiseRef.current?.promise === promise) evidenceLoadPromiseRef.current = null;
      });
    evidenceLoadPromiseRef.current = { tradeDate, promise };
    return promise;
  }, [activateEvidence, loadBoards, loadTechnologyFlow]);

  // 2026-12-10 进化审：修复 03 选板回跳断层——此前明细表点板块名/「观察」只写 selectedSector，
  // 不切 Tab 也不滚动，人还停在 03 看不到任何反馈。统一回调：选中 → 切回多空制衡 Tab →
  // 滚到 02 终端工作区（哈希与 MarketSectionNav/深链同一落点，六拍校正由 useDeferredHashScroll 承接）
  const handleSelectSectorFromEvidence = useCallback((sector: string) => {
    setSelectedSector(sector);
    // 分组必须一起复位为「全部」：02 的右侧检查器取 selectedItem = visibleItems.find(...)，而
    // visibleItems 是分组过滤后的子集——用户若在 02 切了「确认主线」等非全部分组，被点名的板块
    // （03 异动板多为观望/无判词态，几乎必中）不在其中，检查器会落成「动态概念板块」空壳
    setGroup("all");
    setCockpitTab("balance");
    navigateToPageAnchor("decision-workbench");
  }, []);

  const workbenchBySector = useMemo(() => {
    const map: Record<string, DecisionWorkbenchResponse["items"][number]> = {};
    for (const item of workbench.data?.items || []) map[item.sector] = item;
    return map;
  }, [workbench.data]);
  const decisionItems = useMemo(
    () => buildDecisionItems(
      // 第 3 参（修复雷达 /low-etfs）2026-12-10 起恒为 null：ETF 映射改由 workbench 的 etf_code 承接
      data?.sector_flow_validation || [], technologyFlowData, null, null, workbenchBySector,
    ),
    [data, technologyFlowData, workbenchBySector],
  );

  const openRadarLeaders = useCallback(async (item: DirectSectorFundItem) => {
    setSelectedSector(item.sector);
    // 同 handleSelectSectorFromEvidence：分组不复位则下钻面板拿不到 selectedItem（同文件内跨区选板同一缺陷类）
    setGroup("all");
    setCockpitTab("balance");
    activateEvidence();
    // boards 就绪后由 selectedSector 联动 effect 匹配并拉取成分股
    await loadBoards();
    // 动态概念板不在 02 判词表格宇宙（点过去也没有行可高亮）：
    // 落到 03 全量证据表——它的板块级资金证据在那里
    if (decisionItems.length > 0 && !decisionItems.some((row) => row.sector === item.sector)) {
      navigateToPageAnchor("sector-radar-evidence");
      return;
    }
    // 直达下钻面板本体（成分股就在标题下方）：此前滚到表格顶，
    // 面板在四象限图后数屏之外，用户点完看不到成分股，按钮形同虚设
    navigateToPageAnchor("decision-sector-detail");
  }, [activateEvidence, decisionItems, loadBoards]);

  // 03 表内「ETF」入口与统一回跳回调同路（复用，免得两处各写一套选中/复位/切 Tab 再次分叉）
  const openRadarEtf = useCallback((item: DirectSectorFundItem) => {
    handleSelectSectorFromEvidence(item.sector);
  }, [handleSelectSectorFromEvidence]);

  useEffect(() => {
    if (data?.trade_date === date) return;
    void load(date);
  }, [data?.trade_date, date, load]);

  useEffect(() => {
    if (!evidenceActivated || !data) return;
    void loadEvidence(data.trade_date);
  }, [data, evidenceActivated, loadEvidence]);

  // 2026-12-10：总览底部龙虎榜默认摊开，但仍受 evidenceActivated 门控（滚到 03 或 #hot-money 跳转才触发请求，不拖慢首屏）
  useEffect(() => {
    if (!evidenceActivated || !hotMoneyOpen || !data) return;
    if (hotMoneyData?.trade_date === data.trade_date) return;
    void loadHotMoney(data.trade_date);
  }, [data, evidenceActivated, hotMoneyData?.trade_date, hotMoneyOpen, loadHotMoney]);

  const battleBySector = useMemo(() => {
    const map: Record<string, BattlePlanItem> = {};
    // 执行档标签只挂固定板块：动态概念板不在执行池（不可下单挂档位），
    // 给它挂「执行观望·盖帽」是无意义的口径混淆
    for (const item of battlePlanRes.data?.items || []) {
      if (item.is_dynamic) continue;
      map[item.sector] = item;
    }
    return map;
  }, [battlePlanRes.data]);
  const mainlinePickBySymbol = useMemo(() => {
    const map: Record<string, { sector: string; sector_display?: string; contrarian: boolean }> = {};
    for (const pick of battlePlanRes.data?.picks || []) map[pick.ts_code] = { sector: pick.sector, sector_display: pick.sector_display, contrarian: pick.contrarian };
    return map;
  }, [battlePlanRes.data]);
  const mainlineBattleCards = useMemo(
    () => buildMainlineBattleCards({
      items: decisionItems,
      workbench: workbenchBySector,
      battle: battleBySector,
      limitUpStocks,
      brokenStocks: limitBrokenStocks,
    }),
    [battleBySector, decisionItems, limitBrokenStocks, limitUpStocks, workbenchBySector],
  );
  const mainlineBattleLoading = workbench.loading
    || limitPoolLoading
    || (decisionItems.length === 0 && technologyFlowLoading);
  const mainlineBattleError = workbench.error
    || limitPoolError
    || (decisionItems.length === 0 ? technologyFlowError : "");
  // 2026-12-10 进化审：ETF 入口集合改从 decisionItems 派生（workbench 的 etf_code 非空才算有对应 ETF），
  // 不再依赖已停拉的 /low-etfs 修复雷达
  const etfSectors = useMemo(
    () => new Set(decisionItems.filter((item) => item.etfCode).map((item) => item.sector)),
    [decisionItems],
  );
  const visibleItems = useMemo(() => {
    const filtered = decisionItems
      .filter((item) => {
        if (group === "all") return true;
        if (group === "repair") return isDecisionRepair(item);
        if (group === "confirmed") return item.decisionState === "mainline";
        if (group === "avoid") return item.decisionState === "retreat" || item.decisionState === "distribution";
        return item.decisionState === "watch" || item.decisionState === "reflow";
      });
    return sortByMode(filtered, group);
  }, [decisionItems, group]);
  // 雷达/证据区可点进动态概念板（不在判词表格宇宙）：找不到时保持 null 让
  // 下钻面板显示占位提示，绝不静默回退到首行——否则成分股/高亮全指向另一个板块
  const selectedItem = selectedSector
    ? visibleItems.find((item) => item.sector === selectedSector) || null
    : visibleItems[0] || null;
  // 运行时下钻同步（2026-10-02 驾驶舱阶段 1）：initialSelectedSector 原为挂载
  // 一次性口径（跨页深链 /?sector=… 整页刷新落地）；快讯板块片改同页直达后
  // prop 会在运行时更新——同步进 selectedSector，随后的板块匹配/成分股联动
  // effect 照常接管（与挂载路径同一套逻辑）
  useEffect(() => {
    if (!initialSelectedSector) return;
    setSelectedSector(initialSelectedSector);
    // 快讯板块片等同页直达属跨区点名看板：与 03/HUD 入口同理复位分组，避免检查器被分组过滤成空壳
    setGroup("all");
    setCockpitTab("balance");
  }, [initialSelectedSector]);
  // 盘中下钻的板块可能不在判词宇宙（细分行业板/别名折叠）：
  // 精确 → 子串 → 最长公共片段 → 主题家族代表板，逐级回退
  useEffect(() => {
    if (!initialSelectedSector || selectedSector !== initialSelectedSector || decisionItems.length === 0) return;
    if (decisionItems.some((item) => item.sector === initialSelectedSector)) return;
    const target = initialSelectedSector.toLowerCase();
    let best: { sector: string; score: number } | null = null;
    for (const item of decisionItems) {
      const name = item.sector.toLowerCase();
      if (name.includes(target) || target.includes(name)) {
        best = { sector: item.sector, score: Number.POSITIVE_INFINITY };
        break;
      }
      let run = 0;
      for (let i = 0; i < target.length; i += 1) {
        for (let j = i + 2; j <= target.length; j += 1) {
          if (name.includes(target.slice(i, j))) run = Math.max(run, j - i);
        }
      }
      if (run >= 2 && (!best || run > best.score)) best = { sector: item.sector, score: run };
    }
    if (best) {
      setSelectedSector(best.sector);
      return;
    }
    if (initialSelectedFamily) {
      // 默认表格按家族去重只露代表板：选表格实际展示的那个成员，
      // 否则选中的行不在表里、高亮落空
      const pick = visibleItems.find((item) => item.family === initialSelectedFamily)
        || decisionItems.find((item) => item.family === initialSelectedFamily && item.decisionState === "mainline")
        || decisionItems.find((item) => item.family === initialSelectedFamily);
      if (pick) setSelectedSector(pick.sector);
    }
  }, [decisionItems, initialSelectedFamily, initialSelectedSector, selectedSector, visibleItems]);
  // 成分股联动：选中判词板块 → 按代码/名称匹配实时板块 → 拉成分股（原热点细分面板的下钻功能并入 SelectedSector）
  useEffect(() => {
    // 选中动态概念板时 selectedItem 为 null：清掉上一板块的成分股残留
    if (!selectedItem) {
      if (selectedBoardCode) {
        setSelectedBoardCode("");
        setBoardStocks([]);
        setBoardStockTotal(0);
      }
      return;
    }
    if (boards.length === 0) {
      if (!boardsLoadedRef.current) void loadBoards();
      return;
    }
    const byCode = boards.find((board) => board.code === selectedItem.boardCode);
    const target = selectedItem.sector.trim();
    const board = byCode || boards.find((candidate) => {
      const name = candidate.name.trim();
      return target === name || (target.length >= 3 && (target.includes(name) || name.includes(target)));
    }) || null;
    if (board) {
      if (board.code !== selectedBoardCode) void selectBoard(board);
    } else if (selectedBoardCode) {
      setSelectedBoardCode("");
      setBoardStocks([]);
      setBoardStockTotal(0);
    }
  }, [selectedItem, boards, selectedBoardCode, selectBoard, loadBoards]);
  const readout = useMemo(
    () => data ? buildMarketReadout(data, decisionItems, limitUpStocks, limitDownStocks) : null,
    [data, decisionItems, limitUpStocks, limitDownStocks],
  );
  const selectedBoard = boards.find((item) => item.code === selectedBoardCode) || null;
  const displayedBattlePlan = data?.trade_date === date && battlePlanRes.data?.trade_date === data.trade_date
    ? battlePlanRes.data
    : null;
  const handleSelectSectorToBalance = useCallback((sector: string) => {
    setSelectedSector(sector);
    // 01 HUD 点名看板同理：分组过滤会让该板不在 visibleItems，检查器变空
    setGroup("all");
    setCockpitTab("balance");
  }, []);
  const handleOpenLadderTab = useCallback(() => {
    setCockpitTab("ladder");
    navigateToPageAnchor("market-leaders");
  }, []);
  // 连板溢价近5日趋势（10-17 #1 增量）：取当日之前5个交易日的昨涨停今溢价，
  // 与 KPI 主值（当日 relay 口径）不重复；连续负值=打板生态持续冰点
  const premiumTrend5d = useMemo(() => {
    const days = (pulse.data?.days || [])
      .filter((d) => data && d.trade_date < data.trade_date)
      .slice(-5);
    return days.map((d) => d.next_day_premium_pct);
  }, [data, pulse.data]);
  const pageLoading = loading
    || boardLoading
    || limitPoolLoading
    || pulse.loading
    || workbench.loading
    || verdictLoading
    || battlePlanRes.loading
    || hotMoneyLoading
    || technologyFlowLoading;

  const changeDate = useCallback((value: string) => {
    if (controlledDate) {
      if (onDateChange) {
        onDateChange(value);
        return;
      }
      setInternalDate(value);
      return;
    }
    setInternalDate(value);
    void load(value);
  }, [controlledDate, load, onDateChange]);
  const refresh = useCallback(() => {
    invalidateMarketHeatCache(date);
    evidenceLoadedDateRef.current = "";
    void load(date);
    void loadBoards(true);
    if (evidenceActivated) void loadEvidence(date, true);
    if (evidenceActivated && hotMoneyOpen) void loadHotMoney(date);
  }, [date, evidenceActivated, hotMoneyOpen, load, loadBoards, loadEvidence, loadHotMoney]);
  const exportTradeDate = data?.trade_date || date;
  const hotMoneyTradeDate = hotMoneyData?.trade_date || "";

  const scheduleExportReset = useCallback((delayMs: number) => {
    if (exportTimerRef.current != null) window.clearTimeout(exportTimerRef.current);
    exportTimerRef.current = window.setTimeout(() => {
      exportTimerRef.current = null;
      setExportStatus("idle");
      setExportHint("");
    }, delayMs);
  }, []);

  const renderMarketHeatPng = useCallback(async (target: HTMLElement) => {
    setExportGeneratedAt(dayjs().format("YYYY-MM-DD HH:mm:ss"));
    return renderNodeToPngBlob(target, {
      backgroundColor: "#eef1f3",
      maxArea: 64_000_000,
      maxDimension: 15_800,
      onBeforeCapture: async () => {
        await Promise.all([
          loadEvidence(date, true),
          hotMoneyOpen && hotMoneyTradeDate !== exportTradeDate
            ? loadHotMoney(exportTradeDate)
            : Promise.resolve(),
        ]);
      },
    });
  }, [date, exportTradeDate, hotMoneyOpen, hotMoneyTradeDate, loadEvidence, loadHotMoney]);

  const exportPng = useCallback(async () => {
    const target = document.getElementById("market-heat-export-area");
    if (!target || exporting || pageLoading) return;
    if (exportTimerRef.current != null) window.clearTimeout(exportTimerRef.current);
    setExporting(true);
    setExportMode("download");
    setExportStatus("idle");
    setExportHint("");
    try {
      const blob = await renderMarketHeatPng(target);
      downloadPngBlob(blob, `养家盘面_${exportTradeDate}`);
      setExportStatus("done");
      setExportHint("PNG 已下载，可直接发微信");
      scheduleExportReset(2800);
    } catch (exportError) {
      console.error("导出PNG失败", exportError);
      setExportStatus("error");
      setExportHint("导出失败，请重试");
      scheduleExportReset(3400);
    } finally {
      setExporting(false);
    }
  }, [exportTradeDate, exporting, pageLoading, renderMarketHeatPng, scheduleExportReset]);

  const copyPng = useCallback(async () => {
    const target = document.getElementById("market-heat-export-area");
    if (!target || exporting || pageLoading) return;
    if (exportTimerRef.current != null) window.clearTimeout(exportTimerRef.current);
    setExporting(true);
    setExportMode("copy");
    setExportStatus("idle");
    setExportHint("");
    try {
      await copyPngToClipboard(() => renderMarketHeatPng(target));
      setExportStatus("copied");
      setExportHint("已复制图片，可直接到微信 ⌘V 粘贴");
      scheduleExportReset(3000);
    } catch (copyError) {
      console.error("复制盘面PNG失败", copyError);
      setExportStatus("error");
      const msg = copyError instanceof Error && copyError.message.includes("导出 PNG")
        ? copyError.message
        : "复制失败，请改点导出 PNG";
      setExportHint(msg);
      scheduleExportReset(3800);
    } finally {
      setExporting(false);
    }
  }, [exporting, pageLoading, renderMarketHeatPng, scheduleExportReset]);

  const handleExport = useCallback(() => {
    void exportPng();
  }, [exportPng]);
  const handleCopy = useCallback(() => {
    void copyPng();
  }, [copyPng]);
  const handleOpenLeaders = useCallback((item: DirectSectorFundItem) => {
    void openRadarLeaders(item);
  }, [openRadarLeaders]);
  const ContentTag = embedded ? "div" : "main";

  return (
    <div className={`market-heat-page ${embedded ? "is-embedded" : ""}`}>
      <MarketHeatHeader
        date={date}
        loading={pageLoading}
        onDateChange={changeDate}
        embedded={embedded}
        onExport={handleExport}
        onCopy={handleCopy}
        exporting={exporting}
        exportMode={exportMode}
        exportStatus={exportStatus}
        exportHint={exportHint}
        onRefresh={refresh}
      />
      <ContentTag id="market-heat-export-area" className="market-heat-shell market-heat-main">
        <div className="market-heat-export-heading" aria-hidden="true">
          <div><strong>复盘工作台 · A股盘面总览</strong><span>{data?.trade_date || date}</span></div>
          <small>生成于 {exportGeneratedAt}</small>
        </div>
        {error && <div className="notice" role="alert">{error}</div>}
        {loading && (!data || data.trade_date !== date) ? (
          <section className="market-heat-empty">正在读取板块资金数据...</section>
        ) : !data || data.trade_date !== date || !readout ? (
          <section className="market-heat-empty"><strong>市场概览暂不可用</strong><button type="button" className="btn" onClick={() => void load(date)}>重新加载</button></section>
        ) : (
          <PoolAdderProvider reviewDate={data.trade_date}>
            <MarketSectionNav activeTab={cockpitTab} onNavigateAnchor={handleNavigateAnchor} />

            {/* 2026-12-09 方案 B：调度链心跳与数据信任条合并为同行单条，消除顶部叠床架屋 */}
            <DataTrustBar
              data={data}
              items={decisionItems}
              deferred={!evidenceActivated}
              technologyData={technologyFlowData}
              technologyLoading={technologyFlowLoading}
              technologyError={technologyFlowError}
              schedulerChip={<SchedulerTrustChip />}
            />

            {/* 2026-12-09 Wave 1：01 区压缩为紧凑战术 HUD（~175px，高危红线 fail-closed 自动撑开） */}
            <section id="market-verdict" className="market-layer market-hud-layer" aria-label="大盘战术 HUD">
              <MarketTacticalHud
                date={date}
                data={data}
                verdict={effectiveVerdict}
                readout={readout}
                gps={gps.data}
                battlePlan={displayedBattlePlan}
                battlePlanError={battlePlanRes.error}
                entryGate={entryGate.data}
                entryGateLoading={entryGate.loading}
                entryGateError={entryGate.error}
                holdingSectorAlerts={holdingSectorAlerts}
                macroEvents={macroEvents}
                mainlineBattleCards={mainlineBattleCards}
                upStocks={limitUpStocks}
                premiumTrend5d={premiumTrend5d}
                pulseDays={pulse.data?.days ?? []}
                pulseLoading={pulse.loading}
                pulseError={pulse.error}
                exporting={exporting}
                onSelectDate={changeDate}
                onSelectSector={handleSelectSectorToBalance}
                onOpenHotMoney={onOpenHotMoney}
                onOpenLadder={handleOpenLadderTab}
              />
            </section>

            {/* 2026-12-09 Wave 2：02 一屏终端驾驶舱（多空制衡 / 梯队图谱 / 大盘GPS / 主线沙盘 + 右侧常驻检查器） */}
            <section id="decision-workbench" className="market-layer decision-layer ov-terminal-layer" aria-label="一屏终端驾驶舱">
              <OverviewCockpitWorkspace
                activeTab={cockpitTab}
                onTabChange={setCockpitTab}
                loading={workbench.loading || (decisionItems.length === 0 && technologyFlowLoading)}
                workbenchError={workbench.error}
                workbench={workbenchBySector}
                decisionItems={decisionItems}
                visibleItems={visibleItems}
                selectedItem={selectedItem}
                selectedSectorName={selectedSector || selectedItem?.sector || ""}
                stocks={boardStocks}
                stockTotal={boardStockTotal}
                stockLoading={boardLoading}
                stockError={boardError}
                stockBoardName={selectedBoard?.name}
                selectedEmptyHint={selectedSector && !selectedItem
                  ? `「${selectedSector}」为动态概念板块，暂无判词行；资金证据见下方「板块资金核验 · 可用性自适应」。`
                  : undefined}
                group={group}
                reviewDate={data?.trade_date || date}
                marketAmountYi={data?.amount_yi ?? null}
                marketAmountChangePct={data?.amount_change_pct ?? null}
                styleIndexes={data?.style_indexes}
                onGroupChange={setGroup}
                onSelectSector={setSelectedSector}
                onPickStock={onPickStock}
                upStocks={limitUpStocks}
                downStocks={limitDownStocks}
                brokenStocks={limitBrokenStocks}
                upTotal={limitUpTotal || data.limit_up}
                downTotal={limitDownTotal || data.limit_down}
                brokenTotal={limitBrokenTotal}
                limitPoolLoading={limitPoolLoading}
                limitPoolError={limitPoolError}
                relay={data.short_term_relay}
                gpsData={gps.data}
                gpsLoading={gps.loading}
                gpsError={gps.error}
                mainlineBattleCards={mainlineBattleCards}
                mainlineBattleLoading={mainlineBattleLoading}
                mainlineBattleError={mainlineBattleError}
                turningPointData={turningPointPool.data}
                turningPointLoading={turningPointPool.loading}
                turningPointError={turningPointPool.error}
                exporting={exporting}
              />
            </section>

            <section id="evidence" ref={evidenceRef} className="market-layer">
              <div className="market-layer-head"><span>03</span><h2>证据与筛选</h2><em>九类行业去向 → 板块全量明细与异动 → 主力资金 → ETF 份额 → 游资龙虎榜</em></div>
              {/* 2026-12-10 进化审：「02 参与向核验」面板在此下线——其「异动发现」并入下方
                  SectorMainlineRadarDetails（pickUncoveredAnomalies 纯前端派生）；
                  核验矩阵组件文件与后端接口保留，回滚=把挂载加回来 */}
              {/* 题材聚集轮动面板（opening-dashboard 的 industry_rotation 视图）
                  随 2026-10-11 总览精简 R2 卸载：主线家族视图与板块雷达继续
                  承担主线证据；opening-dashboard 数据链保留（组件文件未删） */}
              <TechnologyFlowPanel
                data={technologyFlowData}
                loading={technologyFlowLoading}
                error={technologyFlowError}
              />
              {/* 2026-12-10：全市场主力资金与 ETF 份额复盘均属「只展示不入闸」盘后参考，
                  默认摊开但受 evidenceActivated 门控（滚到 03 自动加载、可随时收起，不拖慢首屏）；
                  抽屉内组件一律 embedded——标题由外层 <summary> 统一承接，消除双标题/双边框套娃 */}
              <details
                className="market-heat-panel market-heat-collapsible overview-lazy-drawer"
                open={evidenceActivated && mainFundFlowOpen && (!exporting || mainFundSettledDate === (data?.trade_date || date))}
                onToggle={(event) => {
                  if (exporting) return;
                  if (event.currentTarget.open && !evidenceActivated) activateEvidence();
                  setMainFundFlowOpen(event.currentTarget.open);
                }}
              >
                <summary className="market-heat-panel-head compact market-heat-collapsible-summary">
                  <div>
                    <h2>全市场主力资金 · 7/20/60日</h2>
                    <p>Tushare 盘后口径 · 只展示、不入闸 · 滚到本区自动加载（可折叠）</p>
                  </div>
                </summary>
                {evidenceActivated && mainFundFlowOpen && (
                  <div className="overview-lazy-drawer-body">
                    <MainFundFlowPanel
                      date={data?.trade_date || date}
                      embedded
                      onSettled={setMainFundSettledDate}
                    />
                  </div>
                )}
              </details>

              <details
                className="market-heat-panel market-heat-collapsible overview-lazy-drawer"
                open={evidenceActivated && etfShareOpen && (!exporting || etfShareSettledDate === (data?.trade_date || date))}
                onToggle={(event) => {
                  if (exporting) return;
                  if (event.currentTarget.open && !evidenceActivated) activateEvidence();
                  setEtfShareOpen(event.currentTarget.open);
                }}
              >
                <summary className="market-heat-panel-head compact market-heat-collapsible-summary">
                  <div>
                    <h2>ETF 份额复盘 · 宽基与主题申赎</h2>
                    <p>T+1 交易所/Tushare 份额口径 · 只展示、不入闸 · 滚到本区自动加载（可折叠）</p>
                  </div>
                </summary>
                {evidenceActivated && etfShareOpen && (
                  <div className="overview-lazy-drawer-body">
                    <EtfShareReviewPanel
                      date={data?.trade_date || date}
                      embedded
                      onSettled={setEtfShareSettledDate}
                    />
                  </div>
                )}
              </details>

              <section id="sector-radar-evidence" className="market-heat-panel radar-evidence-panel" aria-label="板块主线雷达全量证据">
                  <div className="market-heat-panel-head compact">
                    <div>

                      <h2>板块资金核验 · 可用性自适应</h2>
                      <p>保留可用板块级资金证据；个股层有档才允许展开。</p>
                    </div>
                  </div>
                  {/* 今日热点线已删（2026-08-30 R2）：与板块明细表消费同一份
                      direct_sector_funds.items，top5 概念板的 名称+净额+状态
                      在下方全量表逐行重现，速览价值抵不过同屏双显 */}
                  {/* P2-3/A 联动钻探（2026-11-03 联审拍板3）R2 并表：独立钻探抽屉删除，
                      六态列+个股展开进下方明细表。2026-11-04 03 重做：风险条属明细表口径，
                      随明细抽屉折叠；2026-12-10 核验矩阵下线后，「02 未覆盖异动」也并入本明细抽屉 */}
                  {/* key={date}：换日重挂，展开态与旧日个股档随旧组件销毁（DS 挑刺守卫） */}
                  <SectorMainlineRadarDetails
                    key={date}
                    header={<LinkageEvidenceBar data={linkage.data} loading={linkage.loading} error={linkage.error} />}
                    snapshot={technologyFlowData?.direct_sector_funds}
                    sourceRouting={technologyFlowData?.source_routing}
                    workbench={workbenchBySector}
                    linkage={linkageBoard}
                    stockDrillAvailable={linkageStockDrillAvailable}
                    selectedSector={selectedSector}
                    etfSectors={etfSectors}
                    onSelectSector={handleSelectSectorFromEvidence}
                    onObserveSector={handleSelectSectorFromEvidence}
                    onOpenLeaders={handleOpenLeaders}
                    onOpenEtf={openRadarEtf}
                  />
                  {/* 兜底条件按 items 判（审查 P2-3）：快照存在但 items 空
                      （如 unavailable）时 Details 组件 return null，若只判
                      快照存在则该分支不触发，面板只剩标题壳无任何状态说明 */}
                  {(technologyFlowData?.direct_sector_funds?.items ?? []).length === 0 && (
                    <div className="market-core-loading">{technologyFlowLoading ? "正在读取板块直连资金证据..." : "暂无板块雷达全量证据"}</div>
                  )}
                </section>

              {/* 主题雷达入口卡随 2026-10-11 总览精简 R3 卸载：与顶部主导航重复；
                  /linkage 独立页不变，入口收敛到 AppNav */}

              {/* 2026-12-10：总览底部龙虎榜默认摊开，但受 evidenceActivated 门控（滚到 03 或 #hot-money 跳转自动拉取，可随时折叠）；
                  完整全屏视图仍由顶部作战单「打什么」一键直达 /?view=hotmoney */}
              <details
                id="hot-money"
                className="market-heat-panel market-heat-collapsible overview-lazy-drawer"
                open={evidenceActivated && hotMoneyOpen}
                onToggle={(event) => {
                  if (event.currentTarget.open && !evidenceActivated) activateEvidence();
                  setHotMoneyOpen(event.currentTarget.open);
                }}
              >
                <summary className="market-heat-panel-head compact market-heat-collapsible-summary">
                  <div>
                    <h2>游资龙虎榜核验 · 席位战绩与明日清单</h2>
                    <p>滚到本区自动加载原始席位与超额战绩（可折叠）；也可从顶部作战单「打什么」直达独立龙虎榜视图。</p>
                  </div>
                </summary>
                {evidenceActivated && hotMoneyOpen && (
                  <div className="overview-lazy-drawer-body">
                    <HotMoneyPanel
                      sectionId={undefined}
                      embedded
                      data={hotMoneyData}
                      loading={hotMoneyLoading}
                      refreshing={hotMoneyRefreshing}
                      error={hotMoneyError}
                      mainlinePicks={mainlinePickBySymbol}
                      onSelectSector={handleSelectSectorFromEvidence}
                      onRefresh={refreshHotMoney}
                      reviewDate={data?.trade_date || date}
                      onPickStock={onPickStock}
                    />
                  </div>
                )}
              </details>

              {/* 盘中节奏入口卡随 2026-10-11 总览精简 R4 卸载：与顶部主导航重复
                  （接受快照日期跳历史回放的快捷方式退出）；intraday-state
                  请求与实时数据链全部保留 */}
            </section>

          </PoolAdderProvider>
        )}
      </ContentTag>
    </div>
  );
}
