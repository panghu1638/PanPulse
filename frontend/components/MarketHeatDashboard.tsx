"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import dayjs from "dayjs";
import type { BattlePlanItem, BattlePlanResponse, DecisionWorkbenchResponse, DirectSectorFundItem, HotMoneyOverview, HoldingSectorAlert, LowPositionEtfOverview, MacroEventSummary, MarketBoard, MarketBoardStock, MarketLimitStock, MarketOverview, MarketGpsResponse, MarketPulseResponse, MarketVerdictResponse, OpeningDashboard, TechnologyFlowOverview, TurningPointPoolResponse, VerificationMatrixResponse } from "@/types";
import { getBattlePlan, getDecisionWorkbench, getEntryGate, getHotMoneyOverview, getLowPositionEtfs, getMarketBoards, getMarketBoardStocks, getMarketGps, getMarketLimitPool, getMarketOverview, getMarketPulse, getMarketVerdict, getOpeningDashboard, invalidateMarketHeatCache, refreshHotMoneyOverview, getSectorMainlineRadar, getTechnologyFlow7d, getTurningPointPool, getVerificationMatrix } from "@/lib/api";
import type { EntryGateResponse } from "@/lib/api";
import { SectorMainlineRadarDetails } from "./SectorMainlineRadar";
import LinkageEvidenceBar, { useLinkageFundRadar, type LinkageBoardContext } from "./linkage/LinkageDrillPanel";
import TurningPointPoolPanel from "./market-heat/TurningPointPoolPanel";
import { navigateToPageAnchor, useDeferredHashScroll, useNearViewport } from "./useDeferredHashScroll";
import { useRequestVersionGuard, type RequestToken } from "./useRequestVersionGuard";
import { useResource } from "./useResource";
import BattlePlanStrip from "./market-heat/BattlePlanStrip";
import EntryGatePreviewCard from "./market-heat/trust/EntryGatePreviewCard";
import SchedulerTrustChip from "./market-heat/trust/SchedulerTrustChip";
import DataTrustBar from "./market-heat/DataTrustBar";
import DecisionWorkbench from "./market-heat/DecisionWorkbench";
import HotMoneyPanel from "./market-heat/seats/HotMoneyPanel";
import Kpi from "./market-heat/Kpi";
import MarketCoreLadder from "./market-heat/MarketCoreLadder";
import MarketGpsPanel from "./market-heat/MarketGpsPanel";
import MarketHeatHeader from "./market-heat/MarketHeatHeader";
import MarketPulseStrip from "./market-heat/MarketPulseStrip";
import MainlineBattleMap from "./market-heat/MainlineBattleMap";
import MarketReadout from "./market-heat/MarketReadout";
import VerdictAuditCard from "./market-heat/VerdictAuditCard";
import MarketSectionNav from "./market-heat/MarketSectionNav";
import TechnologyFlowPanel from "./market-heat/TechnologyFlowPanel";
import EtfShareReviewPanel from "./market-heat/today/EtfShareReviewPanel";
import MainFundFlowPanel from "./market-heat/today/MainFundFlowPanel";
import VerdictHeroStrip from "./market-heat/VerdictHeroStrip";
import { PoolAdderProvider } from "./market-heat/usePoolAdder";
import VerificationMatrixPanel from "./market-heat/evidence/VerificationMatrixPanel";
import StyleIndexesStrip from "./market-heat/StyleIndexesStrip";
import HoldingExposureCard from "./market-heat/today/HoldingExposureCard";
import DayDeltaStrip from "./market-heat/today/DayDeltaStrip";
import { buildMarginLeverageKpi } from "./market-heat/today/marginLeverageKpi";
import { buildBroadEtfKpi } from "./market-heat/today/broadEtfKpi";
import { MacroEventBadge } from "./MarketOverviewPanel";
import { HighRiskPanel, SentimentCyclePanel } from "./OpeningDashboardPanels";

import {
  buildMainlineBattleCards,
} from "./market-heat/mainlineBattleModel";
import {
  buildDecisionItems,
  buildMarketReadout,
  isDecisionRepair,
  signed,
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
  "hot-money",
] as const;
const EVIDENCE_ANCHORS = new Set(["evidence", "rotation-monitor", "sector-radar-evidence", "market-leaders", "hot-money", "decision-workbench", "sector-mainline-radar"]);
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
  const opening = useResource<OpeningDashboard>(
    "opening-dashboard", getOpeningDashboard,
    { initialLoading: true, errorFallback: "开盘仪表盘暂时不可用" },
  );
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
  // 03 核验矩阵（2026-11-04 子任务 5）：随证据懒加载，换日清空
  const verificationMatrix = useResource<VerificationMatrixResponse>(
    "verification-matrix", getVerificationMatrix,
    { errorFallback: "核验矩阵暂时不可用" },
  );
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
  const lowEtf = useResource<LowPositionEtfOverview>(
    "low-etfs", (d) => getLowPositionEtfs(d, 24),
    { errorFallback: "低位ETF观察池暂时不可用" },
  );
  const [technologyFlowData, setTechnologyFlowData] = useState<TechnologyFlowOverview | null>(null);
  const [technologyFlowLoading, setTechnologyFlowLoading] = useState(false);
  const [technologyFlowError, setTechnologyFlowError] = useState("");
  const [radarLoading, setRadarLoading] = useState(true);
  const [radarError, setRadarError] = useState("");
  // 板块表合并（2026-11-03 R2）：联动六态/个股共振并入雷达明细表，同一收盘档
  const linkage = useLinkageFundRadar(date);
  const { rowsByCode: linkageRowsByCode, loadStocks: loadLinkageStocks } = linkage;
  const linkageStockDrillAvailable = linkage.data?.source_time.stock_fund != null;
  const linkageBoard = useMemo<LinkageBoardContext>(() => ({
    rowsByCode: linkageRowsByCode,
    loadStocks: loadLinkageStocks,
    onOpenStock: onPickStock ?? (() => {}),
  }), [linkageRowsByCode, loadLinkageStocks, onPickStock]);
  // 盘中态（intraday-state 覆盖 + 分钟轮询）随 2026-11-03 拍板整体退出总览：
  // 总览是复盘页，全部用收盘后数据（basis=close 收盘档），盘中看盘中两页
  // 「明日只验证三件事」默认展开（2026-11-04 用户拍板），仍可手动收起
  const [verdictDetailOpen, setVerdictDetailOpen] = useState(true);
  const [exporting, setExporting] = useState(false);
  const [exportStatus, setExportStatus] = useState<"idle" | "done" | "error">("idle");
  const [exportGeneratedAt, setExportGeneratedAt] = useState("");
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
  const { ref: evidenceRef, isNear: evidenceActivated, activate: activateEvidence } = useNearViewport<HTMLElement>();
  const boardsRef = useRef<MarketBoard[]>([]);
  const boardsLoadedRef = useRef(false);
  const evidenceLoadedDateRef = useRef("");
  const evidenceLoadPromiseRef = useRef<{ tradeDate: string; promise: Promise<void> } | null>(null);
  const isRequestActive = useCallback((token: RequestToken, parentToken?: RequestToken) => (
    isLatestRequest(token) && (!parentToken || isLatestRequest(parentToken))
  ), [isLatestRequest]);
  useDeferredHashScroll(Boolean(data), MARKET_PAGE_ANCHORS);

  useEffect(() => {
    const activateFromHash = () => {
      const id = decodeURIComponent(window.location.hash.replace(/^#/, ""));
      if (EVIDENCE_ANCHORS.has(id)) activateEvidence();
    };
    window.addEventListener("hashchange", activateFromHash);
    activateFromHash();
    return () => window.removeEventListener("hashchange", activateFromHash);
  }, [activateEvidence]);

  const loadLimitPools = useCallback(async (tradeDate: string, parentToken?: RequestToken) => {
    const token = beginRequest("limit-pools");
    setLimitPoolLoading(true);
    setLimitPoolError("");
    try {
      const [upPool, downPool, brokenPool] = await Promise.all([
        // 400 与盘中页对齐：池徽章 diff 要和全量落库基线可比，200 截断会漏票
        getMarketLimitPool(tradeDate, "up", 400),
        getMarketLimitPool(tradeDate, "down", 400),
        getMarketLimitPool(tradeDate, "broken", 400),
      ]);
      if (!isRequestActive(token, parentToken)) return;
      setLimitUpStocks(upPool.stocks);
      setLimitDownStocks(downPool.stocks);
      setLimitBrokenStocks(brokenPool.stocks);
      setLimitUpTotal(upPool.total);
      setLimitDownTotal(downPool.total);
      setLimitBrokenTotal(brokenPool.total);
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


  const loadSectorRadar = useCallback(async (tradeDate: string, parentToken?: RequestToken) => {
    const token = beginRequest("sector-radar");
    setRadarLoading(true);
    setRadarError("");
    try {
      const result = await getSectorMainlineRadar(tradeDate, "close");
      if (!isRequestActive(token, parentToken)) return null;
      return result;
    } catch (loadError) {
      if (!isRequestActive(token, parentToken)) return null;
      setRadarError((loadError as Error).message || "板块主线雷达暂时不可用");
      return null;
    } finally {
      if (isRequestActive(token, parentToken)) setRadarLoading(false);
    }
  }, [beginRequest, isRequestActive]);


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
    opening.setData(null);
    opening.setError("");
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
    lowEtf.setData(null);
    lowEtf.setError("");
    verificationMatrix.setData(null);
    verificationMatrix.setError("");
    setHotMoneyData(null);
    setHotMoneyError("");
    setRadarError("");
    setRadarLoading(true);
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
        opening.load(result.trade_date, parentGuard),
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
        loadSectorRadar(result.trade_date, token),
      ]);
    } catch (loadError) {
      if (!isLatestRequest(token)) return;
      setError((loadError as Error).message || "市场概览暂时不可用");
    } finally {
      if (isLatestRequest(token)) setLoading(false);
    }
  }, [beginRequest, battlePlanRes, controlledDate, entryGate, gps, isLatestRequest, loadLimitPools, loadSectorRadar, lowEtf, onDateChange, opening, pulse, setHotMoneyData, setHotMoneyError, turningPointPool, verdictRes, verificationMatrix, workbench]);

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
    const promise = Promise.all([
      loadBoards(),
      loadHotMoney(tradeDate),
      lowEtf.load(tradeDate),
      verificationMatrix.load(tradeDate),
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
  }, [activateEvidence, loadBoards, loadHotMoney, lowEtf, verificationMatrix, loadTechnologyFlow]);

  const observeRadarSector = useCallback((sector: string) => {
    setSelectedSector(sector);
  }, []);

  const workbenchBySector = useMemo(() => {
    const map: Record<string, DecisionWorkbenchResponse["items"][number]> = {};
    for (const item of workbench.data?.items || []) map[item.sector] = item;
    return map;
  }, [workbench.data]);
  const decisionItems = useMemo(
    () => buildDecisionItems(
      data?.sector_flow_validation || [], technologyFlowData, lowEtf.data, null, workbenchBySector,
    ),
    [data, lowEtf.data, technologyFlowData, workbenchBySector],
  );

  const openRadarLeaders = useCallback(async (item: DirectSectorFundItem) => {
    setSelectedSector(item.sector);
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

  const openRadarEtf = useCallback((item: DirectSectorFundItem) => {
    setSelectedSector(item.sector);
    activateEvidence();
    navigateToPageAnchor("decision-workbench");
  }, [activateEvidence]);

  useEffect(() => {
    if (data?.trade_date === date) return;
    void load(date);
  }, [data?.trade_date, date, load]);

  useEffect(() => {
    if (!evidenceActivated || !data) return;
    void loadEvidence(data.trade_date);
  }, [data, evidenceActivated, loadEvidence]);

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
    || (decisionItems.length === 0 && technologyFlowLoading)
    || (decisionItems.length === 0 && radarLoading);
  const mainlineBattleError = workbench.error
    || limitPoolError
    || (decisionItems.length === 0 ? technologyFlowError || radarError : "");
  const etfSectors = useMemo(
    () => new Set((lowEtf.data?.items || []).map((item) => item.sector)),
    [lowEtf.data],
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
    if (boards.length === 0) return;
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
  }, [selectedItem, boards, selectedBoardCode, selectBoard]);
  const readout = useMemo(
    () => data ? buildMarketReadout(data, decisionItems, limitUpStocks, limitDownStocks) : null,
    [data, decisionItems, limitUpStocks, limitDownStocks],
  );
  // M3（2026-11-04）：两融杠杆 KPI（KPI 行第 6 格）——只展示，不参与任何判定
  const marginLeverageKpi = data ? buildMarginLeverageKpi(data.margin_leverage_risk) : null;
  const broadEtfKpi = data?.market_fund_behavior ? buildBroadEtfKpi(data.market_fund_behavior) : null;
  const selectedBoard = boards.find((item) => item.code === selectedBoardCode) || null;
  const displayedBattlePlan = data?.trade_date === date && battlePlanRes.data?.trade_date === data.trade_date
    ? battlePlanRes.data
    : null;
  const lowVolumeStrongBreadth = data != null
    && data.amount_trend === "缩量"
    && data.amount_percentile != null
    && data.amount_percentile <= 20
    && (data.breadth_state === "strong" || data.breadth_state === "positive");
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
    || radarLoading
    || lowEtf.loading
    || verificationMatrix.loading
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
  }, [date, evidenceActivated, load, loadBoards, loadEvidence]);
  const exportPng = useCallback(async () => {
    const target = document.getElementById("market-heat-export-area");
    if (!target || exporting || pageLoading) return;
    setExporting(true);
    setExportStatus("idle");
    setExportGeneratedAt(dayjs().format("YYYY-MM-DD HH:mm:ss"));
    target.setAttribute("data-exporting", "true");
    try {
      await loadEvidence(date, true);
      await document.fonts.ready;
      await new Promise<void>((resolve) => requestAnimationFrame(() => requestAnimationFrame(() => resolve())));
      const { toBlob } = await import("html-to-image");
      const width = Math.ceil(target.scrollWidth);
      const height = Math.ceil(target.scrollHeight);
      const maxCanvasArea = 64_000_000;
      const maxCanvasDimension = 15_800;
      const pixelRatio = Math.max(0.75, Math.min(
        2,
        maxCanvasDimension / Math.max(1, width),
        maxCanvasDimension / Math.max(1, height),
        Math.sqrt(maxCanvasArea / Math.max(1, width * height)),
      ));
      const blob = await toBlob(target, {
        backgroundColor: "#eef1f3",
        cacheBust: true,
        pixelRatio,
        width,
        height,
        style: {
          margin: "0",
          transform: "none",
        },
      });
      if (!blob) throw new Error("PNG generation returned no data");
      const href = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = href;
      link.download = `养家盘面_${data?.trade_date || date}.png`;
      document.body.appendChild(link);
      link.click();
      link.remove();
      window.setTimeout(() => URL.revokeObjectURL(href), 1000);
      setExportStatus("done");
      window.setTimeout(() => setExportStatus("idle"), 2400);
    } catch (exportError) {
      console.error("导出PNG失败", exportError);
      setExportStatus("error");
      window.setTimeout(() => setExportStatus("idle"), 3200);
    } finally {
      target.removeAttribute("data-exporting");
      setExporting(false);
    }
  }, [data, date, exporting, loadEvidence, pageLoading]);
  const handleExport = useCallback(() => {
    void exportPng();
  }, [exportPng]);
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
        exporting={exporting}
        exportStatus={exportStatus}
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
            <MarketSectionNav />

            {/* P2-3/C3：调度链心跳紧邻数据信任条——后台链停摆也是数据可信度的一部分 */}
            <div className="market-trust-strip"><SchedulerTrustChip /></div>

            <DataTrustBar
              data={data}
              items={decisionItems}
              deferred={!evidenceActivated}
              technologyData={technologyFlowData}
              lowEtfData={lowEtf.data}
              technologyLoading={technologyFlowLoading}
              lowEtfLoading={lowEtf.loading}
              technologyError={technologyFlowError}
              lowEtfError={lowEtf.error}
            />

            <section id="market-verdict" className="market-layer">
              <div className="market-layer-head"><span>01</span><h2>大盘判词</h2><em>今日结论 · 当下打法 · 盘面数据 · 情绪罗盘</em></div>
              {/* M4（2026-11-04）：今日 vs 昨日变化摘要——只用已加载数据零新增请求；
                  gps/verdict 均在加载中时整条不渲染，不拿空态谎报无变化 */}
              <DayDeltaStrip gps={gps.data} verdict={effectiveVerdict} cards={mainlineBattleCards} />
              {/* 先结论与执行，再看盘面数据与情绪罗盘，最后进入验证/历史 */}
              <VerdictHeroStrip verdict={effectiveVerdict} readout={readout!} volumePriceState={data.volume_price_state || null} />
              {battlePlanRes.error && (
                <div className="notice" role="alert">作战单暂时不可用：{battlePlanRes.error}</div>
              )}
              <BattlePlanStrip plan={displayedBattlePlan} onSelectSector={setSelectedSector} onOpenHotMoney={onOpenHotMoney} />
              {/* P2-3/C1：作战单（明日计划）之后紧跟闸预览——明天能买吗/能买多少 */}
              <EntryGatePreviewCard
                date={date}
                data={entryGate.data}
                loading={entryGate.loading}
                error={entryGate.error}
              />
              {/* M1+M2（2026-11-04）：闸卡之后、KPI 之前——持仓×盘面对照与当日宏观；
                  alerts 由 page.tsx 算好直传（空态卡内自归零不渲染），零新增请求 */}
              <HoldingExposureCard alerts={holdingSectorAlerts} cards={mainlineBattleCards} />
              {macroEvents && macroEvents.count > 0 ? <MacroEventBadge events={macroEvents} /> : null}
              <div className="market-heat-kpis">
                <Kpi
                  label="全市场赚钱效应"
                  value={data.breadth_state_label}
                  detail={`上涨${data.up} · 下跌${data.down} · 下跌占比${data.down_ratio.toFixed(1)}%${lowVolumeStrongBreadth ? ` · 缩量${data.amount_percentile == null ? "" : `（近${data.amount_reference_days || 20}日${data.amount_percentile.toFixed(0)}%分位）`}` : ""}`}
                  tone={lowVolumeStrongBreadth ? "warn" : data.breadth_state === "extremely_weak" || data.breadth_state === "weak" ? "down" : data.breadth_state === "strong" || data.breadth_state === "positive" ? "up" : "neutral"}
                  source={data.breadth_source_label}
                />
                <Kpi
                  label="涨停与接力（局部）"
                  value={`涨停池 ${data.limit_up}`}
                  detail={`${data.short_term_relay.previous_limit_up_count == null ? "昨日池缺失" : `昨${data.short_term_relay.previous_limit_up_count}→今${data.limit_up}（${signed((data.limit_up / Math.max(data.short_term_relay.previous_limit_up_count, 1) - 1) * 100, 1)}）`} · 连板${data.short_term_relay.promoted_count ?? "--"} · 晋级${data.short_term_relay.promotion_rate == null ? "--" : `${data.short_term_relay.promotion_rate.toFixed(1)}%`}`}
                  tone={data.short_term_relay.previous_limit_up_count != null && data.limit_up < data.short_term_relay.previous_limit_up_count * 0.6 ? "down" : "neutral"}
                  source={data.limit_source_label}
                />
                <Kpi
                  label="亏钱效应"
                  value={`跌停 ${data.limit_down}`}
                  detail={`${data.short_term_relay.previous_limit_down_count == null ? "昨日池缺失" : `昨${data.short_term_relay.previous_limit_down_count}→今${data.limit_down}`} · ${data.short_term_relay.previous_limit_down_count == null ? "趋势待确认" : data.limit_down > data.short_term_relay.previous_limit_down_count ? "持续扩散" : data.limit_down < data.short_term_relay.previous_limit_down_count ? "正在收敛" : "总量持平"}`}
                  tone={data.limit_down >= 20 || (data.short_term_relay.previous_limit_down_count != null && data.limit_down > data.short_term_relay.previous_limit_down_count) ? "down" : "neutral"}
                  source={data.limit_source_label}
                />
                <Kpi
                  label="连板溢价"
                  value={data.short_term_relay.next_day_premium_pct == null ? "--" : `${signed(data.short_term_relay.next_day_premium_pct)}`}
                  detail={`${data.short_term_relay.lianban_premium_pct == null ? "连板股细分待积累" : `连板股 ${signed(data.short_term_relay.lianban_premium_pct)}（${data.short_term_relay.lianban_sample_count ?? 0}只）`} · 样本${data.short_term_relay.premium_sample_count}只 · 近5日 ${premiumTrend5d.length > 0 ? premiumTrend5d.map((v) => v == null ? "--" : signed(v, 1)).join(" / ") : "待积累"}`}
                  tone={data.short_term_relay.next_day_premium_pct == null ? "neutral" : data.short_term_relay.next_day_premium_pct < -2 ? "down" : data.short_term_relay.next_day_premium_pct < 0 ? "warn" : "up"}
                  source={data.short_term_relay.next_day_premium_pct != null && data.short_term_relay.next_day_premium_pct < 0 ? "昨涨停今平均负收益：打板生态冰点" : "昨涨停股今日平均涨幅"}
                />
                <Kpi
                  label="量能环境"
                  value={`${data.amount_yi.toFixed(0)}亿`}
                  detail={`${data.amount_percentile == null ? "历史分位待确认" : `近${data.amount_reference_days || 20}日 ${data.amount_percentile.toFixed(0)}%分位`} · ${data.amount_change_pct == null ? "前日对比缺失" : `较前日 ${signed(data.amount_change_pct)}`}`}
                />
                {marginLeverageKpi && (
                  <Kpi
                    label="杠杆环境"
                    value={marginLeverageKpi.value}
                    detail={marginLeverageKpi.detail}
                    tone={marginLeverageKpi.tone}
                    source={marginLeverageKpi.source}
                  />
                )}
                {broadEtfKpi && (
                  <Kpi
                    label="宽基ETF资金"
                    value={broadEtfKpi.value}
                    detail={broadEtfKpi.detail}
                    tone={broadEtfKpi.tone}
                    source={broadEtfKpi.source}
                  />
                )}
              </div>
              <StyleIndexesStrip indexes={data.style_indexes || []} />
              {/* 市场GPS（2026-10-01 立项）：情绪相位权威源罗盘 + 相似日推演，
                  置于情绪周期上方——先对账（相位+历史相似日）再读局部情绪 */}
              <MarketGpsPanel data={gps.data} loading={gps.loading} error={gps.error} />
              {/* 全市场主力资金 7/20/60 日（2026-11-13）：大盘级资金环境，紧跟 GPS 罗盘；
                  Tushare 盘后口径，只展示、不入闸，自取 /market/main-fund-flow */}
              <MainFundFlowPanel date={data?.trade_date || date} />
              <div className="od-opening-grid">
                <SentimentCyclePanel data={opening.data} loading={opening.loading} error={opening.error} />
                <HighRiskPanel data={opening.data} loading={opening.loading} error={opening.error} onPickStock={onPickStock} />
              </div>
              {/* 2026-11-04 03 重做（D2）：涨停梯队并入 01 情绪罗盘——空间高度/晋级率/亏钱效应
                  本是情绪数据，与板块证据无逐行对应；涨停池随总览 load 加载，挪位不改加载时机 */}
              <MarketCoreLadder
                upStocks={limitUpStocks}
                downStocks={limitDownStocks}
                brokenStocks={limitBrokenStocks}
                upTotal={limitUpTotal || data.limit_up}
                downTotal={limitDownTotal || data.limit_down}
                brokenTotal={limitBrokenTotal}
                loading={limitPoolLoading}
                error={limitPoolError}
                relay={data.short_term_relay}
                reviewDate={data?.trade_date || date}
                maxRows={15}
                multiMaxRows={16}
                summaryMode="lean"
                onPickStock={onPickStock}
              />
              <details className="verdict-detail-drawer" open={verdictDetailOpen} onToggle={(event) => setVerdictDetailOpen(event.currentTarget.open)}>
                <summary>风险与明日验证</summary>
                <MarketReadout
                  data={data}
                  items={decisionItems}
                  upStocks={limitUpStocks}
                  downStocks={limitDownStocks}
                />
              </details>
              <details className="market-heat-history-drawer">
                <summary>历史检验 · 近20日脉搏与判词验收</summary>
                <div className="market-heat-history-content">
                  <MarketPulseStrip
                    days={pulse.data?.days ?? []}
                    loading={pulse.loading}
                    error={pulse.error}
                    currentDate={data.trade_date}
                    onSelectDate={changeDate}
                  />
                  <VerdictAuditCard days={pulse.data?.days ?? []} loading={pulse.loading} error={pulse.error} />
                </div>
              </details>
            </section>

            <section id="decision-workbench" className="market-layer decision-layer" aria-label="主线决策">
              <div className="market-layer-head"><span>02</span><h2>主线决策</h2><em>执行层 · 看参与、等待、撤退与失效条件</em></div>
              <MainlineBattleMap
                cards={mainlineBattleCards}
                loading={mainlineBattleLoading}
                error={mainlineBattleError}
                selectedSector={selectedSector}
                onSelectSector={setSelectedSector}
                onPickStock={onPickStock}
              />
              <TurningPointPoolPanel
                data={turningPointPool.data}
                loading={turningPointPool.loading}
                error={turningPointPool.error}
                limitUpStocks={limitUpStocks}
                onPickStock={onPickStock}
              />
              <DecisionWorkbench
                loading={workbench.loading || (decisionItems.length === 0 && (technologyFlowLoading || lowEtf.loading))}
                workbenchError={workbench.error}
                workbench={workbenchBySector}
                decisionItems={decisionItems}
                visibleItems={visibleItems}
                selectedItem={selectedItem}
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
                onGroupChange={setGroup}
                onSelect={setSelectedSector}
              />
            </section>

            <section id="evidence" ref={evidenceRef} className="market-layer">
              <div className="market-layer-head"><span>03</span><h2>证据与筛选</h2><em>核验 02 · 核验矩阵 → 异动发现 → 风格轮动 → 板块明细</em></div>
              <VerificationMatrixPanel
                data={verificationMatrix.data}
                loading={verificationMatrix.loading}
                error={verificationMatrix.error}
                onSelectSector={setSelectedSector}
              />
              {/* 题材聚集轮动面板（opening-dashboard 的 industry_rotation 视图）
                  随 2026-10-11 总览精简 R2 卸载：主线家族视图与板块雷达继续
                  承担主线证据；opening-dashboard 数据链保留（组件文件未删） */}
              <TechnologyFlowPanel
                data={technologyFlowData}
                loading={technologyFlowLoading}
                error={technologyFlowError}
                onSelectDate={changeDate}
              />
              {/* ETF 份额复盘（2026-11-05 P1）：只展示、不入闸，自取 /market/etf-share-review */}
              <EtfShareReviewPanel date={data?.trade_date || date} />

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
                      随明细抽屉折叠；03 区头的数据健康只由核验矩阵披露一次 */}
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
                    onSelectSector={setSelectedSector}
                    onObserveSector={observeRadarSector}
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

              <HotMoneyPanel
                data={hotMoneyData}
                loading={hotMoneyLoading}
                refreshing={hotMoneyRefreshing}
                error={hotMoneyError}
                mainlinePicks={mainlinePickBySymbol}
                onSelectSector={setSelectedSector}
                onRefresh={refreshHotMoney}
                reviewDate={data?.trade_date || date}
                onPickStock={onPickStock}
              />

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
