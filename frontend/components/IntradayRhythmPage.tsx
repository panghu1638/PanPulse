"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import dayjs from "dayjs";
import { useRouter } from "next/navigation";
import {
  RefreshCw,
  Download,
  Copy,
  Check,
  LoaderCircle,
  Zap,
  Flame,
  AlertTriangle,
  TrendingUp,
  Clock,
  BarChart3,
  LayoutGrid,
  Scale,
} from "lucide-react";
import AppNav from "./AppNav";
import { useNavigateToReviewStock } from "./useReviewStockNavigation";
import { getIntradayState, getMarketLimitPool } from "@/lib/api";
import type { IntradayStateMonitor, MarketLimitStock, OpeningSignalsResponse, SealDecayRow, SectorFundLifecycle, SkyeyeEvent } from "@/types";
import { useRequestVersionGuard } from "./useRequestVersionGuard";
import { useAnchorNumberKeys } from "./useAnchorNumberKeys";
import { useIntradayMinutePolling } from "./useIntradayMinutePolling";
import { useIntradayClock } from "./useIntradayClock";
import BreakWarningPanel from "./intraday/BreakWarningPanel";
import ConsoleHeaderStrip from "./intraday/ConsoleHeaderStrip";
import OpeningAlertBand from "./intraday/OpeningAlertBand";
import IntradaySentimentPanel from "./intraday/IntradaySentimentPanel";
import IntradaySectorHeatmap from "./intraday/IntradaySectorHeatmap";
import IntradayTierCurve from "./intraday/IntradayTierCurve";
import IntradayBalanceRadar from "./intraday/IntradayBalanceRadar";
import LiveCoreLadder, { useLiveLimitPools } from "./intraday/LiveCoreLadder";
import SectorLimitDigest from "./intraday/SectorLimitDigest";
import SkyeyeFeedPanel from "./intraday/SkyeyeFeedPanel";
import IndexTrendsStrip from "./intraday/IndexTrendsStrip";
import MoodTimeline from "./intraday/MoodTimeline";
import AuctionPreviewPanel from "./intraday/AuctionPreviewPanel";
import AuctionArchiveStrip from "./intraday/AuctionArchiveStrip";
import IntradayDisciplineCard, { disciplineTone } from "./intraday/IntradayDisciplineCard";
import SectorContinuityBar from "./intraday/SectorContinuityBar";
import LinkagePlanCheckBar from "./intraday/LinkagePlanCheckBar";
import OvernightPlanSyncBar from "./intraday/OvernightPlanSyncBar";
import { buildBoardFundMap } from "./intraday/sectorChainGateModel";
import IntradayLiveTickerBar from "./intraday/IntradayLiveTickerBar";
import { listReviewPool } from "@/lib/api";
import {
  buildSkyeyeBroadcastEvents,
  computeUnifiedEnvironment,
  diffFundShiftBroadcastEvent,
  diffOpeningSignalEvents,
  diffUnifiedEnvDefendEvent,
  formatClockLabel,
  fromRhythmAlerts,
  publishBroadcastEvents,
  type OpeningTransitionState,
  type UnifiedEnvironmentSummary,
} from "@/lib/broadcastEngine";
import { liveSentimentNumbers, sentimentGateOpen } from "@/lib/openingDashboard";
import type { ReviewPoolItem } from "@/types";
import { auctionPreviewVisible, isIntradayRefreshWindow, isStaleCurrentSessionResponse, shouldRollToToday } from "@/lib/intradaySession";
import { buildLiveHighRisk } from "@/lib/openingDashboard";
import {
  buildIntradayExportFileName,
  copyPngToClipboard,
  downloadPngBlob,
  renderNodeToPngBlob,
} from "@/lib/exportPng";
import { detectRhythmAlerts, detectSectorLifecycleAlerts, currentBrokenBaseline, latestAlertBucket, type RhythmAlertEvent } from "./intraday/rhythmAlerts";
import { useTabTitleAlerter } from "./intraday/useTabTitleAlerter";
import AlertRail from "./intraday/AlertRail";
import {
  SECTION_ID_OF,
  STAGE_TABS,
  type StageModule,
} from "./intraday/stageMode";

/** 锚点 id 序（= chips 序 = 数字键 1-8）。模块级常量、引用稳定（2026-12-09 瘦身主包）：
 *  原先在 render 里每帧 `.map()` 新建数组，useAnchorNumberKeys 的 keydown 监听逐帧重绑。 */
const STAGE_SECTION_IDS = STAGE_TABS.map(({ value }) => SECTION_ID_OF[value]);

/** 盘后深钻模块（2026-12-08 Wave C）：副屏精简模式下条件卸载，仅 SkyeyeFeedPanel 保活；
 *  数字键/chip 滚入这些模块前必须先展开，等真正 commit 进 DOM 再滚（见 scrollToStage）。
 *  多空制衡盘中特别版（balance）不在其中——2026-12-10 用户拍板：紧跟资金分层，
 *  精简与全览均常驻可见。2026-12-11 方案 A：节奏带（band）挂载下线，不再列入。 */
const DEEP_DIVE_SECTIONS: ReadonlySet<StageModule> = new Set<StageModule>([
  "ladder",
  "skyeye",
  "heatmap",
  "sentiment",
]);

export default function IntradayRhythmPage() {
  // 日期挂载 effect 落定（勿在 useState 初始化读 URL/时钟：/intraday 是静态
  // 预渲染页，服务端 HTML 是构建时刻的日期，客户端水合必错配——2026-09-16
  // 审查 P1-2；空串=未落定，各数据 effect 见空即等）
  const [date, setDate] = useState("");
  // 日期选择器上限挂载后落定：渲染期读钟会把 max 烧进静态预渲染且 React
  // 不修补属性差异，上限钉死在构建日（2026-09-18 二轮 P2-2 同族）
  const [mountedMaxDate, setMountedMaxDate] = useState("");
  useEffect(() => {
    setMountedMaxDate(dayjs().format("YYYY-MM-DD"));
  }, []);
  // 盯单右栏退场清理（2026-10-13 联审）：栏已整体即除，清掉历史会话可能
  // 残留的收起偏好孤 key 与 body 类，避免死状态影响后续样式判断
  useEffect(() => {
    try {
      window.localStorage.removeItem("watch-rail-collapsed");
    } catch {
      /* 隐私模式等不可用：静默 */
    }
    document.body.classList.remove("watch-rail-collapsed");
  }, []);
  const [data, setData] = useState<IntradayStateMonitor | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [todayIsTradingDay, setTodayIsTradingDay] = useState<boolean | null>(null);
  const { begin, isLatest } = useRequestVersionGuard();

  // 下拉式全览布局（2026-10-12 拍板，回改 9/27 主舞台 tab 模型）：八模块
  // 纵向平铺整页滚动，吸顶条 chips/数字键变锚点导航。图钉/时段驱动自动
  // 切换退场——所有模块常驻可见，不再有「此刻盯什么」的互斥选择。
  // activeSection 只驱动吸顶条高亮（滚动跟随），不控制渲染。
  const [activeSection, setActiveSection] = useState<StageModule>("digest");
  // 预警抽屉开合（默认收起=常驻紧凑条，当轮事件已内联可见；展开看炸板预警
  // 全量明细。children 恒挂载只折叠视图（2026-12-09 瘦身主包：RoundChangeDigest
  // 挂载下线，文件保留供单测与回退）。阶段 3 起预警轨挂进顶部常驻条
  // ConsoleHeaderStrip，不再垫在页底）
  const [alertRailOpen, setAlertRailOpen] = useState(false);

  // 三池 + 桶快照单源
  const pools = useLiveLimitPools(date, todayIsTradingDay);

  const load = useCallback(async (requestedDate: string) => {
    const token = begin("intraday-page");
    setLoading(true);
    setError("");
    setData((prev) => (prev && prev.trade_date === requestedDate ? prev : null));
    try {
      const result = await getIntradayState(requestedDate);
      if (!isLatest(token)) return;
      setTodayIsTradingDay(result.today_is_trading_day ?? null);
      if (isStaleCurrentSessionResponse(requestedDate, result.trade_date, dayjs(), result.today_is_trading_day)) {
        setData(null);
        setError("今日盘中数据尚未就绪，未展示上一交易日数据");
        return;
      }
      setData(result);
      // 回退日不回写页面日期：请求今天时日期保持今天（盘前/节假日回退档按
      // frozen 口径展示），此前 setDate(回退日) 会把 URL 钉成 ?date=昨日并让
      // 轮询永久停摆（2026-09-17 实报）；历史请求照旧吸附到解析日
      if (result.trade_date !== requestedDate && requestedDate !== dayjs().format("YYYY-MM-DD")) {
        setDate(result.trade_date);
      }
    } catch (loadError) {
      if (!isLatest(token)) return;
      setError((loadError as Error).message || "盘中节奏暂时不可用");
    } finally {
      if (isLatest(token)) setLoading(false);
    }
  }, [begin, isLatest]);

  // 日期落定（挂载后一次）：?date= 带有效日期则用之，否则今天
  const explicitHistoryRef = useRef(false); // 显式历史查看意图：跨日自动翻页不夺页
  useEffect(() => {
    const fromQuery = new URLSearchParams(window.location.search).get("date");
    const valid = /^\d{4}-\d{2}-\d{2}$/.test(fromQuery || "");
    if (valid) {
      explicitHistoryRef.current = fromQuery! !== dayjs().format("YYYY-MM-DD");
      setDate(fromQuery!);
    } else {
      setDate(dayjs().format("YYYY-MM-DD"));
    }
  }, []);

  useEffect(() => {
    if (!date) return;
    void load(date);
    const today = dayjs().format("YYYY-MM-DD");
    const target = date === today ? "/intraday" : `/intraday?date=${date}`;
    if (`${window.location.pathname}${window.location.search}` !== target) {
      window.history.replaceState(null, "", target);
    }
  }, [date, load]);

  // 联动计划验证条节拍（终审 P1-2）：跟随分钟轮询/手动刷新，通过 tick 驱动子组件重拉
  const [planCheckTick, setPlanCheckTick] = useState(0);
  const refreshCurrentSession = useCallback(() => {
    void load(date);
    setPlanCheckTick((tick) => tick + 1);
  }, [date, load]);

  useIntradayMinutePolling(refreshCurrentSession, {
    date,
    todayIsTradingDay,
    refreshOnVisible: true,
  });

  // 跨日自动翻页（2026-09-17 实报根治：隔夜标签页整个上午停在昨日终态——
  // 轮询闸 date!==今天 直接停摆）：交易日刷新窗口内，非显式历史查看的页面
  // 每分钟检查一次，翻回今天并恢复轮询；显式历史（URL ?date=/手动选日）不夺页
  useEffect(() => {
    const timer = window.setInterval(() => {
      const today = dayjs().format("YYYY-MM-DD");
      if (shouldRollToToday({
        date,
        today,
        inRefreshWindow: isIntradayRefreshWindow(),
        explicitHistory: explicitHistoryRef.current,
      })) {
        setDate(today);
        // 翻页同步上限（2026-10-08 审查 P2-1）：mountedMaxDate 仍是挂载日
        // 会让 isToday 恒 false——时钟停走、主舞台钉死、竞价预演窗丢失、
        // 日期选择器 max 钉死昨日。三池 isLiveToday 走 30s ticker 不受影响，
        // 页面语义必须与之一致：数据实时、页面也实时。
        setMountedMaxDate(today);
      }
    }, 60_000);
    return () => window.clearInterval(timer);
  }, [date]);

  const poolsLatestAt = pools.snapshots?.buckets?.at(-1)?.bucket?.slice(11, 16) || null;
  const latestAt = data?.latest_snapshot_at?.slice(11, 16) ?? poolsLatestAt ?? "--:--";
  const isToday = date !== "" && date === mountedMaxDate;
  // 盘中节奏时钟（2026-09-10 方案5）：分钟戳/竞价窗/交易时段收口成单一钩子，
  // 时段边界常量化（555/570 魔法数退场，14:50-15:00 归尾盘决战）
  const { isAuctionWindow, minutesToOpen, tradingPhase } = useIntradayClock(isToday);

  const brokenRate = pools.upTotal + pools.brokenTotal > 0
    ? ((pools.brokenTotal / (pools.upTotal + pools.brokenTotal)) * 100).toFixed(1)
    : "--";

  const highestStreak = useMemo(() => {
    if (!pools.upStocks || pools.upStocks.length === 0) return 0;
    return Math.max(...pools.upStocks.map((s) => s.streak || 1), 0);
  }, [pools.upStocks]);

  const highRiskCount = useMemo(
    () => (pools.loading ? 0 : buildLiveHighRisk(pools.upStocks).length),
    [pools.upStocks, pools.loading],
  );

  // 盘中突变告警（2026-09-24 拍板 1a）：三池每分钟轮询的数据变化即判定输入，
  // 零新增请求。首轮静默建炸板基线（重开不补响语义）；告警经 useTabTitleAlerter
  // 透出——挂后台标签标题闪烁，回前台恢复。
  // 2026-09-26 审查 P1-1a/b：判定从 useMemo 迁到 useEffect——render 期读写
  // ref 违反 react-hooks/refs，且 StrictMode（dev）下 useMemo 双调：首调已把
  // 基线写为当前池，二调判定时新进炸板票已被吸收，dev 模式永不告警。effect
  // 语义与生产轮询节拍一致，每轮 fetchedAt 变化判一次。
  const brokenBaselineRef = useRef<Set<string> | null>(null);
  const breakSurgeSeenRef = useRef<string | null>(null);
  const [rhythmAlerts, setRhythmAlerts] = useState<RhythmAlertEvent[]>([]);
  useEffect(() => {
    if (!pools.isLiveToday) {
      brokenBaselineRef.current = null;
      breakSurgeSeenRef.current = null;
      setRhythmAlerts([]);
      return;
    }
    const events = detectRhythmAlerts(
      pools.snapshots?.buckets,
      pools.upStocks,
      pools.brokenStocks,
      brokenBaselineRef.current,
      breakSurgeSeenRef.current,
    );
    brokenBaselineRef.current = currentBrokenBaseline(pools.brokenStocks);
    breakSurgeSeenRef.current = latestAlertBucket(pools.snapshots?.buckets);
    setRhythmAlerts(events);
    // fetchSeq/fetchedAt 是轮询节拍器：同分钟双刷也能驱动重判
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pools.fetchedAt, pools.fetchSeq, pools.isLiveToday]);
  // 板块资金生命周期提醒（2026-11-22）：开盘预警带已轮询的 opening-signals 附加块
  // 上抛，零新增请求；新诊断（交易日+板块+诊断去重）进预警轨并闪标题。首轮静默
  // 建基线；非当日/降级档不动基线（避免一次降级把下一轮新诊断当存量吞掉）。
  const sectorSeenRef = useRef<Set<string> | null>(null);
  const [sectorAlerts, setSectorAlerts] = useState<RhythmAlertEvent[]>([]);
  const [openingSignals, setOpeningSignals] = useState<OpeningSignalsResponse | null>(null);
  const openingTransRef = useRef<OpeningTransitionState>({
    primed: false,
    verdict: null,
    severeWave: false,
    reversalStage: null,
    momentumStage: null,
    reversalUnlockStage: null,
    crossZeroBucket: null,
  });
  const onSectorLifecycle = useCallback((payload: SectorFundLifecycle | null) => {
    const { events, seen } = detectSectorLifecycleAlerts(payload, sectorSeenRef.current);
    if (payload?.status === "ok" && payload.is_today_live) sectorSeenRef.current = seen;
    setSectorAlerts(events);
  }, []);
  const lastSpecificDefendAtRef = useRef(0);
  const unifiedEnvLevelRef = useRef<UnifiedEnvironmentSummary["level"] | null>(null);
  const onOpeningSignalsData = useCallback((payload: OpeningSignalsResponse | null) => {
    setOpeningSignals(payload);
    if (!payload) return;
    const nowMs = Date.now();
    const { next, events } = diffOpeningSignalEvents(openingTransRef.current, payload, nowMs);
    openingTransRef.current = next;
    if (events.length > 0) {
      // 2026-12-10 拍板：仅防守闸门（gate=defense）才算「刚播过细分防守急报」；
      // 非 gate 的 reversal-high / momentum 不得误抑制兜底的 unified-env:defend 总令防守闸门
      if (events.some((e) => e.gate === "defense")) {
        lastSpecificDefendAtRef.current = nowMs;
      }
      publishBroadcastEvents(events);
    }
  }, []);
  const railAlerts = useMemo(() => [...sectorAlerts, ...rhythmAlerts], [sectorAlerts, rhythmAlerts]);
  useTabTitleAlerter(railAlerts);

  // 2026-12-08 Wave B：换日时统一清空全部增量播报基线（防止 B 机隔夜长挂产生跨日假跃迁）
  const skyeyeSeenRef = useRef<Set<string>>(new Set());
  const skyeyePrimedRef = useRef(false);
  const prevFundShiftRegimeRef = useRef<NonNullable<IntradayStateMonitor["fund_shift"]>["regime"] | null>(null);
  useEffect(() => {
    sectorSeenRef.current = null;
    openingTransRef.current = {
      primed: false,
      verdict: null,
      severeWave: false,
      reversalStage: null,
      momentumStage: null,
      reversalUnlockStage: null,
      crossZeroBucket: null,
    };
    skyeyeSeenRef.current.clear();
    skyeyePrimedRef.current = false;
    unifiedEnvLevelRef.current = null;
    lastSpecificDefendAtRef.current = 0;
    prevFundShiftRegimeRef.current = null;
  }, [date]);

  // 双机副屏精简模式（2026-12-08 Wave C）：默认收起低频/盘后深钻区，让 B 机首屏零滚动即可看全局+听播报
  const [compactCockpit, setCompactCockpit] = useState(false);
  useEffect(() => {
    try {
      const saved = window.localStorage.getItem("gpgzt-intraday-cockpit");
      setCompactCockpit(saved !== "full");
    } catch {
      setCompactCockpit(true);
    }
  }, []);
  const toggleCockpitMode = useCallback(() => {
    setCompactCockpit((prev) => {
      const next = !prev;
      try {
        window.localStorage.setItem("gpgzt-intraday-cockpit", next ? "compact" : "full");
      } catch {
        /* ignore */
      }
      return next;
    });
  }, []);

  // 2026-12-08：将盘中增量突变事件推送到全局常驻语音播报条（切页不断播）
  useEffect(() => {
    if (!pools.isLiveToday || railAlerts.length === 0) return;
    publishBroadcastEvents(fromRhythmAlerts(railAlerts, Date.now()));
  }, [pools.isLiveToday, railAlerts]);

  // 天眼流增量事件（板块接力起爆 P0 / 核心回封 P1）→ 语音播报（首帧静默建基线）
  const onSkyeyeEvents = useCallback(
    (events: SkyeyeEvent[], feedDate: string) => {
      if (!pools.isLiveToday || !date || feedDate !== date) return;
      if (!skyeyePrimedRef.current) {
        for (const ev of events) {
          skyeyeSeenRef.current.add(`${ev.ts}|${ev.kind}|${ev.code || ev.sector}|${ev.summary}`);
        }
        skyeyePrimedRef.current = true;
        return;
      }
      const nextEvents = buildSkyeyeBroadcastEvents(events, skyeyeSeenRef.current, Date.now());
      if (nextEvents.length > 0) publishBroadcastEvents(nextEvents);
    },
    [date, pools.isLiveToday],
  );

  // 盘面主线格局跃迁播报（首帧静默建基线，仅在格局真正切换时推送）
  const prevMarketStateRef = useRef<string | null>(null);
  useEffect(() => {
    const fs = data?.fund_shift;
    if (!pools.isLiveToday || !fs || fs.status !== "ready") {
      if (!pools.isLiveToday) prevFundShiftRegimeRef.current = null;
      return;
    }
    const ev = diffFundShiftBroadcastEvent(prevFundShiftRegimeRef.current, fs, Date.now());
    prevFundShiftRegimeRef.current = fs.regime;
    if (ev) publishBroadcastEvents([ev]);
  }, [data?.fund_shift, pools.isLiveToday]);
  useEffect(() => {
    const label = data?.market_state_label?.trim() || "";
    if (!pools.isLiveToday || !label) {
      prevMarketStateRef.current = label || null;
      return;
    }
    if (prevMarketStateRef.current && prevMarketStateRef.current !== label) {
      const nowMs = Date.now();
      publishBroadcastEvents([
        {
          id: `market-state-${nowMs}`,
          dedupeKey: `market:state:${label}`,
          ts: nowMs,
          timeLabel: formatClockLabel(nowMs),
          priority: "p1",
          scope: "market",
          title: `盘面主线切换 · ${label}`,
          speech: `盘面节奏切换，当前${label.replace(/[·|]/g, "，")}`,
        },
      ]);
    }
    prevMarketStateRef.current = label;
  }, [data?.market_state_label, pools.isLiveToday]);

  // === 9/4 创新五连（用户拍板 A>C>B>D>F，均新增式落地不动旧形态）===
  // A 竞价预演窗：9:15-9:30 自动顶到 C 位（9:25 出结果后留 5 分钟缓冲看盘），
  // 9:30 条件失效自然收起；「先收起」仅本次会话有效
  const [auctionDismissed, setAuctionDismissed] = useState(false);
  // 竞价槽位互斥闸（2026-12-11 方案 A 提为显式布尔）：竞价窗内未收起且显示闸开 →
  // 竞价预演窗；其余时段（9:30 后 / 收起后 / 历史日）→ 09:25 竞价留档条
  const showAuctionPreview = isAuctionWindow && !auctionDismissed && auctionPreviewVisible({
    todayIsTradingDay,
    stateTradeDate: data?.trade_date ?? null,
    pageDate: date,
  });
  // 盘中节奏升级第 1/2 步（2026-09-08）：手动刷新统一覆盖封单（manualTick）；
  // 封单衰减由子面板上抛复用（变化列表零额外请求；昨日池 9/23 起改页面单源拉取）
  const [manualTick, setManualTick] = useState(0);
  const [sealDecayItems, setSealDecayItems] = useState<SealDecayRow[]>([]);
  const exportAreaRef = useRef<HTMLElement | null>(null);
  const exportTimerRef = useRef<number | null>(null);
  const [exportState, setExportState] = useState<"idle" | "exporting" | "copying" | "done" | "copied" | "error">("idle");
  const [exportHint, setExportHint] = useState("");
  const [exportGeneratedAt, setExportGeneratedAt] = useState("");

  useEffect(() => () => {
    if (exportTimerRef.current != null) window.clearTimeout(exportTimerRef.current);
  }, []);

  // 2026-12-09 拍板：全市场封单衰减仅留下方视觉榜单与变化摘要，不再播报全市场 P0 语音（自选/持仓封单衰减由全局播报条 scope="mine" 独立边沿播报）

  const liveGateOpen = useMemo(() => {
    const empty = pools.upTotal + pools.downTotal + pools.brokenTotal === 0;
    if (empty) return null;
    return sentimentGateOpen(liveSentimentNumbers(pools.upStocks, pools.brokenStocks));
  }, [pools.brokenStocks, pools.brokenTotal, pools.downTotal, pools.upStocks, pools.upTotal]);

  const brokenRateNum = useMemo(() => {
    const total = pools.upTotal + pools.brokenTotal;
    return total > 0 ? (pools.brokenTotal / total) * 100 : null;
  }, [pools.brokenTotal, pools.upTotal]);

  // 2026-12-08 补盲区：统一作战总令由绿/黄/灰切到红灯（defend）时兜底播报 P0 防守急报
  // （如常规非退潮日仅因跌停扩至 ≥15 家转红；若刚播过细分防守急报则自动防重）
  const marketStateLabel = data?.market_state_label ?? null;
  useEffect(() => {
    if (!pools.isLiveToday || pools.loading) {
      if (!pools.isLiveToday) unifiedEnvLevelRef.current = null;
      return;
    }
    const env = computeUnifiedEnvironment({
      opening: openingSignals,
      gateOpen: liveGateOpen,
      brokenRatePct: brokenRateNum,
      downTotal: pools.downTotal,
      marketStateLabel,
    });
    const nowMs = Date.now();
    const fallback = diffUnifiedEnvDefendEvent(unifiedEnvLevelRef.current, env, nowMs, {
      suppressDueToSpecificAlert: nowMs - lastSpecificDefendAtRef.current < 5_000,
    });
    unifiedEnvLevelRef.current = env.level;
    if (fallback) publishBroadcastEvents([fallback]);
  }, [pools.isLiveToday, pools.loading, pools.downTotal, openingSignals, liveGateOpen, brokenRateNum, marketStateLabel]);
  // 第 3 步第四项（2026-09-08 补）：板块级最近有效资金窗口。2026-12-11 方案 A 配套
  // （P0-2 同族盲区修复）：改接后端全板块窗口资金单源 board_window_flows——原
  // camp_flows.members 只含 emerging 阵营的 14 个动态概念，60 个核心行业板块不在档，
  // 定格组头资金窗缺失、三源串联闸被静默拦截。建表规则单源在 buildBoardFundMap
  // （原名+显示名双键；单源为空回退 camp_flows.members，旧口径不丢；断档/新入选
  // 板块 window=null 只给当日净额）——纯函数可直测，页面只接线
  const boardFundMap = useMemo(() => buildBoardFundMap(data), [data]);
  // 定格组头资金第二档（2026-11-10 子任务 C）：全量跟踪板当日主力净额，
  // 组名映射到的东财板块不在上面带窗口的资金档时用它（东财原名/显示名双键）
  const boardNetMap = useMemo(() => {
    const map = new Map<string, number>();
    for (const item of data?.current_snapshot?.items ?? []) {
      if (item.today_net_yi == null) continue;
      for (const key of [item.sector, item.sector_display]) {
        if (key && !map.has(key)) map.set(key, item.today_net_yi);
      }
    }
    return map;
  }, [data?.current_snapshot]);
  // 昨日涨停池单源（2026-09-23 审查 P3#5）：此前竞价预演/新旧对照条/情绪面板
  // 三处各拉一次同参数（prevDate+up+1000）——收口到页面级按打包接口的
  // prevTradeDate（交易日历口径，9:25 切日不跳变，9/10 方案2 语义）统一拉取，
  // 三个消费方共用。失败不锚定，随三池分钟轮询（fetchedAt）重试——保留
  // 9/16 审查 P3 的竞价窗重试语义（失败后高危名单不再整个竞价窗恒空）
  const [prevUpStocks, setPrevUpStocks] = useState<MarketLimitStock[] | null>(null);
  const [prevUpFailed, setPrevUpFailed] = useState(false);
  const prevUpAnchoredRef = useRef("");
  useEffect(() => {
    const prevDate = pools.prevTradeDate;
    if (!date || !prevDate || prevDate >= date) return;
    if (prevUpAnchoredRef.current === prevDate) return; // 成功锚定后不重拉
    setPrevUpStocks(null);
    setPrevUpFailed(false);
    let alive = true;
    void (async () => {
      try {
        const prev = await getMarketLimitPool(prevDate, "up", 1000);
        if (!alive) return;
        // 成功（含口径异常的空结果）即锚定：只有失败才值得重试
        prevUpAnchoredRef.current = prevDate;
        setPrevUpStocks(
          prev.trade_date && prev.trade_date <= prevDate ? prev.stocks ?? [] : [],
        );
      } catch {
        if (!alive) return;
        // 失败不锚定：对照条降级「读取失败不出判词」（9/16 审查 #11）
        setPrevUpFailed(true);
      }
    })();
    return () => { alive = false; };
  }, [date, pools.prevTradeDate, pools.fetchedAt]);

  // 竞价窗「昨日终态池」来源：9:25 前主池本身就是昨日档案（live 池回退语义，
  // 零额外请求直接复用）；9:25 切日后主池变今天，用单源拉取的昨日档案
  // （2026-12-09 瘦身主包：情绪面板右栏「题材聚集·接力对照」下线，原 sharedPrevPool
  // 共享基准随之退场——面板不再自拉任何池，昨日池消费方只剩竞价窗/对照条/定格/串联闸）
  const auctionYesterday =
    pools.poolTradeDate && pools.poolTradeDate < date ? pools.upStocks : (prevUpStocks ?? []);

  // D 复盘池盘中联动：当日池拉一次，与三池交叉出「池内 N 涨停 M 炸」徽标 + 首屏持仓红灯条
  const [reviewPool, setReviewPool] = useState<ReviewPoolItem[]>([]);
  const [poolReloadTick, setPoolReloadTick] = useState(0);
  useEffect(() => {
    if (!date) return; // 挂载落定前不发请求
    let cancelled = false;
    setReviewPool([]);
    listReviewPool(date)
      .then((items) => {
        if (!cancelled) setReviewPool(items);
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [date, poolReloadTick]);

  const poolHits = useMemo(() => {
    if (reviewPool.length === 0) return null;
    const symbols = new Set(reviewPool.map((i) => i.symbol));
    const up = pools.upStocks.filter((s) => symbols.has(s.symbol));
    const broken = pools.brokenStocks.filter((s) => symbols.has(s.symbol));
    return { up, broken };
  }, [reviewPool, pools.upStocks, pools.brokenStocks]);

  const sectorChainInput = useMemo(() => ({
    date,
    poolTradeDate: pools.poolTradeDate,
    poolError: pools.error,
    upStocks: pools.upStocks,
    prevUpStocks,
    prevFailed: prevUpFailed,
    fundTradeDate: data?.trade_date ?? null,
    boardFundMap,
    // 2026-12-11：相邻检查点断档（gap/waiting）时串联闸诚实归因 fund 拦截，不再静默落 intersection
    fundWindowStatus: data?.board_window_flows?.status ?? null,
  }), [date, pools.poolTradeDate, pools.error, pools.upStocks, prevUpStocks, prevUpFailed, data?.trade_date, data?.board_window_flows?.status, boardFundMap]);

  // 行内 ↗ 直达个股复盘（9/6 补齐全站直达缺口）：全站统一跳转收口到
  // useNavigateToReviewStock（2026-10-02 阶段 1 去整页刷新）——客户端导航，
  // 主页挂载 effect 落地切 today 视图并装载个股（读取逻辑不变）
  const router = useRouter();
  const onPickReviewStock = useNavigateToReviewStock();

  // 热力行名下钻（2026-12-11 方案 A：自节奏带迁入）：板块下钻深链形态不变
  // （/?sector=…&family=…#decision-workbench），改客户端导航——主页挂载 effect
  // 读参选中判词板块，useDeferredHashScroll 按 hash 滚到工作台锚点。useCallback
  // 保引用稳定：热力面板 memo 化，分钟轮询换 data 不至于因回调换引用而失效
  const onSelectHeatmapSector = useCallback((sector: string, family?: string) => {
    const params = new URLSearchParams({ sector });
    if (family) params.set("family", family);
    router.push(`/?${params.toString()}#decision-workbench`);
  }, [router]);

  // 模块锚点 chips（stageMode 单源：STAGE_TABS 顺序即数字键 1-8 与纵向
  // 排列顺序；2026-12-11 方案 A 节奏带下线后为八锚）。2026-09-24 设计系统的共享 tab 样式沿用（ird-tabs/ird-tab
  // 单源不漂移）；下拉式全览布局下 chips=锚点导航，滚动跟随高亮。
  // 2026-12-10（九 chip 配套）：新增「制衡」后按字宽估算，约 720~770px 的分屏视口里
  // chips 组 + 右侧模式钮/快照时间会超出吸顶条、把右缘顶出视口触发整页横向滚动（审查 P2-1
  // 同族）。chips 组改为可收缩、组内横向可滚：宽屏下宽度=内容宽，渲染零变化；仅窄屏时
  // 在组内滚动，右侧模式钮与快照时间恒可见。py-1/-my-1 给 :focus-visible 的 2px+2px
  // 焦点环留位（负外边距抵消），吸顶条高度与锚点 scroll-mt-40 落点不变。
  const renderStageTabs = (hint?: string) => (
    <div className="ird-tabs min-w-0 overflow-x-auto py-1 -my-1">
      {STAGE_TABS.map(({ value, label }, index) => (
        <button
          key={value}
          type="button"
          onClick={() => scrollToStage(value)}
          title={`快捷键 ${index + 1}`}
          aria-current={activeSection === value ? "true" : undefined}
          className="ird-tab"
        >
          {label}
        </button>
      ))}
      {hint && <span className="ird-tab-hint">{hint}</span>}
    </div>
  );

  // 待滚目标（2026-12-09 瘦身主包）：深钻区块在精简模式下被条件卸载，展开前的
  // getElementById 拿不到节点——先登记目标并展开，等下方 effect 在 commit 之后再补滚
  const pendingScrollTargetRef = useRef<StageModule | null>(null);
  // 锚点即达：点 chip 平滑滚到对应模块区块（区块带 scroll-mt-40 停在吸顶
  // 条下方不被遮；若目标在盘后深钻区且当前处于副屏精简模式，自动展开、commit 后再滚）
  const scrollToStage = useCallback((next: StageModule) => {
    if (compactCockpit && DEEP_DIVE_SECTIONS.has(next)) {
      pendingScrollTargetRef.current = next;
      setCompactCockpit(false);
      return;
    }
    requestAnimationFrame(() => {
      document.getElementById(SECTION_ID_OF[next])?.scrollIntoView({ behavior: "smooth", block: "start" });
    });
  }, [compactCockpit]);

  // 精简 → 全览 commit 之后的补滚：条件卸载的深钻区块此刻已真正进 DOM，100% 滚到位。
  // 不随 cleanup 取消 rAF——StrictMode 开发态 effect 双调：首跑已取走待滚目标，
  // 若 cleanup 又取消首跑的 rAF，二跑无目标可滚会丢滚
  useEffect(() => {
    if (compactCockpit) return;
    const target = pendingScrollTargetRef.current;
    if (!target) return;
    pendingScrollTargetRef.current = null;
    const targetId = SECTION_ID_OF[target];
    requestAnimationFrame(() => {
      document.getElementById(targetId)?.scrollIntoView({ behavior: "smooth", block: "start" });
    });
  }, [compactCockpit]);

  // 滚动跟随高亮：视口顶缘所在区块点亮对应 chip（jsdom 无 IO 时静默跳过，
  // 高亮只是导航反馈不是功能门）。rootMargin 上段缩小判定带避开吸顶条。
  // 依赖 [compactCockpit]（2026-12-09 瘦身主包）：精简切全览后新挂载的区块也要重新
  // observe，否则深钻区区块滚到也不高亮
  useEffect(() => {
    if (typeof IntersectionObserver === "undefined") return;
    const sections = STAGE_TABS
      .map(({ value }) => document.getElementById(SECTION_ID_OF[value]))
      .filter((el): el is HTMLElement => Boolean(el));
    if (!sections.length) return;
    const observer = new IntersectionObserver(
      (entries) => {
        const visible = entries
          .filter((e) => e.isIntersecting)
          .sort((a, b) => a.boundingClientRect.top - b.boundingClientRect.top)[0];
        if (visible?.target.id) {
          const hit = STAGE_TABS.find(
            ({ value }) => SECTION_ID_OF[value] === visible.target.id,
          );
          if (hit) setActiveSection(hit.value);
        }
      },
      { rootMargin: "-144px 0px -55% 0px", threshold: 0 },
    );
    sections.forEach((el) => observer.observe(el));
    return () => observer.disconnect();
  }, [compactCockpit]);

  // 数字键直滚（2026-10-17 共享 useAnchorNumberKeys；2026-12-09 瘦身主包改为 onNavigate
  // 接管并复用 scrollToStage）：键位由 STAGE_TABS 序推导、与 chips 同源同径——精简模式下
  // 按数字键 5-8 也会先自动展开深钻区、commit 后再滚到位（此前深钻区是 display:none
  // 隐藏态，scrollIntoView 落空，按键静默失灵）。输入框聚焦不抢键/修饰键不拦截在 hook 内
  const handleAnchorKey = (id: string) => {
    const hit = STAGE_TABS.find(({ value }) => SECTION_ID_OF[value] === id);
    if (!hit) return false;
    scrollToStage(hit.value);
    return true;
  };
  useAnchorNumberKeys(STAGE_SECTION_IDS, handleAnchorKey);

  const exportBusy = exportState === "exporting" || exportState === "copying";
  const exportDisabled = exportBusy || !date || (loading && !data);

  const scheduleExportReset = useCallback((delayMs: number) => {
    if (exportTimerRef.current != null) window.clearTimeout(exportTimerRef.current);
    exportTimerRef.current = window.setTimeout(() => {
      exportTimerRef.current = null;
      setExportState("idle");
      setExportHint("");
    }, delayMs);
  }, []);

  const renderIntradayPng = useCallback(async () => {
    const node = exportAreaRef.current;
    if (!node) throw new Error("未找到导出内容区域");
    setExportGeneratedAt(dayjs().format("YYYY-MM-DD HH:mm:ss"));
    return renderNodeToPngBlob(node);
  }, []);

  const exportTradeDate = data?.trade_date || date;

  const handleExportPng = useCallback(async () => {
    if (exportDisabled) return;
    if (exportTimerRef.current != null) window.clearTimeout(exportTimerRef.current);
    setExportState("exporting");
    setExportHint("");
    try {
      const blob = await renderIntradayPng();
      const fileName = buildIntradayExportFileName({
        compact: compactCockpit,
        tradeDate: exportTradeDate,
        latestAt,
      });
      downloadPngBlob(blob, fileName);
      setExportState("done");
      setExportHint("PNG 已下载，可直接发微信");
      scheduleExportReset(2800);
    } catch (exportError) {
      console.error("导出盘中节奏 PNG 失败", exportError);
      setExportState("error");
      setExportHint("导出失败，请重试");
      scheduleExportReset(3600);
    }
  }, [compactCockpit, exportDisabled, exportTradeDate, latestAt, renderIntradayPng, scheduleExportReset]);

  const handleCopyPng = useCallback(async () => {
    if (exportDisabled) return;
    if (exportTimerRef.current != null) window.clearTimeout(exportTimerRef.current);
    setExportState("copying");
    setExportHint("");
    try {
      await copyPngToClipboard(() => renderIntradayPng());
      setExportState("copied");
      setExportHint("已复制图片，可直接到微信 ⌘V 粘贴");
      scheduleExportReset(3000);
    } catch (copyError) {
      console.error("复制盘中节奏图片失败", copyError);
      setExportState("error");
      const msg = copyError instanceof Error && copyError.message.includes("导出 PNG")
        ? copyError.message
        : "复制失败，请改点导出 PNG";
      setExportHint(msg);
      scheduleExportReset(3800);
    }
  }, [exportDisabled, renderIntradayPng, scheduleExportReset]);

  return (
    <div className="min-h-screen bg-slate-50/70 dark:bg-slate-950 text-slate-900 dark:text-slate-100 flex flex-col font-sans">
      {/* 1. 顶栏导航与全局中枢 */}
      <header className="app-header">
        <div className="app-shell header-inner intraday-page-header">
          <div className="brand-block">
            <span className="brand-mark">张</span>
            <div className="brand-copy">
              <div className="brand-title-row">
                <h1 className="intraday-page-brand-title">盘中节奏全景</h1>
                {/* 实时/冻结与各模块徽章同源：只有三池真属今日且在刷新窗口才脉动 */}
                <span
                  className={`w-2.5 h-2.5 rounded-full bg-rose-500 ${pools.isLiveToday ? "animate-pulse" : "opacity-40"}`}
                  title={pools.isLiveToday ? "实时数据" : "冻结/历史数据"}
                />
              </div>
            </div>
          </div>
          {/* 全局统一导航：与主页同一深色条和右侧落位，/?view=xxx 由主页落地切视图 */}
          <AppNav active="intraday" variant="dark" />
        </div>
        <div className="intraday-header-strip bg-white/95 dark:bg-slate-900/95 backdrop-blur-md border-b border-slate-200/80 dark:border-slate-800">
          <div className="app-shell min-h-12 py-2 flex items-center justify-between gap-4">
          {/* 中部核心微胶囊状态条 */}
          <div className="hidden lg:flex items-center gap-2">
            {/* D 复盘池盘中联动：池内票涨停/炸板亮徽标（拍板创新D），点击回总览工作台 */}
            {poolHits && (poolHits.up.length > 0 || poolHits.broken.length > 0) && (
              <button
                type="button"
                onClick={() => router.push("/#stock-workspace")}
                title={`复盘池盘中动态：涨停 ${poolHits.up.map((s) => s.name).join("、") || "无"}；炸板 ${poolHits.broken.map((s) => s.name).join("、") || "无"}——点击回总览工作台`}
                className="flex items-center gap-1 px-2.5 py-1 rounded-md bg-indigo-100 dark:bg-indigo-950/60 border border-indigo-300 dark:border-indigo-800 text-xs font-bold hover:bg-indigo-200 dark:hover:bg-indigo-900/60 transition"
              >
                <BarChart3 className="w-3.5 h-3.5 text-indigo-500" />
                <span className="text-slate-600 dark:text-slate-300">我的池</span>
                {poolHits.up.length > 0 && <span className="font-mono text-rose-600">{poolHits.up.length}涨</span>}
                {poolHits.broken.length > 0 && <span className="font-mono text-amber-600">{poolHits.broken.length}炸</span>}
              </button>
            )}

            {/* 顶栏微胶囊（2026-09-24 设计系统：中性数据去底色，状态色只上
                数字——6 胶囊 5 底色的糖果感退场，信息密度不变噪音降半） */}
            <span className="ird-chip">
              <Zap className="text-rose-500" />
              涨停<b className="is-up">{pools.upTotal}</b>
            </span>

            <span className="ird-chip">
              <AlertTriangle className="text-amber-500" />
              炸板率<b className={Number(brokenRate) > 30 ? "is-up" : "is-warn"}>{brokenRate}%</b>
              <span className="opacity-70">({pools.brokenTotal}炸)</span>
            </span>

            <span className="ird-chip">
              <Flame className="text-emerald-500" />
              跌停<b className="is-down">{pools.downTotal}</b>
            </span>

            <span className="ird-chip">
              <TrendingUp className="text-indigo-500" />
              最高板<b className="is-accent">{highestStreak > 0 ? `${highestStreak}板` : "--"}</b>
            </span>

            {/* 交易时段指示（盘中=红边点明，仅边框变化不再整块底色） */}
            <span className={`ird-chip ${tradingPhase.tone === "active" ? "!border-rose-300 dark:!border-rose-800 font-semibold" : tradingPhase.tone === "warn" ? "!border-amber-300 dark:!border-amber-800 font-semibold" : ""}`}>
              <Clock />
              {tradingPhase.phase}
              <span className="opacity-80">({latestAt})</span>
            </span>
          </div>

          {/* 顶栏右侧：日期选择 + 刷新（2026-09-27 主舞台模型：两栏/聚焦
              布局分段控件退场——布局由时段驱动，钉住/直切在主舞台 tab 行） */}
          <div className="flex items-center gap-2.5">
            <div className="flex items-center gap-1.5 text-xs">
              <input
                id="intraday-date"
                type="date"
                aria-label="选择盘中节奏查看日期"
                max={mountedMaxDate || undefined}
                value={date}
                onChange={(e) => {
                  // 清空选择时 e.target.value 为空串：dayjs("") 无效，直接忽略
                  if (e.target.value) {
                    explicitHistoryRef.current = e.target.value !== mountedMaxDate;
                    setDate(e.target.value);
                  }
                }}
                className="bg-slate-100 dark:bg-slate-800 border border-slate-200/80 dark:border-slate-700 rounded-lg px-2.5 py-1 text-xs font-mono font-medium focus:ring-1 focus:ring-indigo-500"
              />
            </div>

            <button
              type="button"
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium bg-indigo-600 hover:bg-indigo-700 text-white disabled:opacity-50 transition shadow-xs"
              onClick={() => {
                void load(date);
                pools.refresh?.();
                setManualTick((t) => t + 1);
                setPlanCheckTick((t) => t + 1);
                setPoolReloadTick((t) => t + 1);
              }}
              disabled={loading || pools.loading}
              title="点击刷新盘中数据（含三池打包接口）"
            >
              <RefreshCw className={`w-3.5 h-3.5 ${loading || pools.loading ? "animate-spin" : ""}`} />
              <span>{loading || pools.loading ? "更新中" : "刷新"}</span>
            </button>

            <button
              type="button"
              className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-xs font-medium border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 hover:bg-slate-100 dark:hover:bg-slate-700 text-slate-700 dark:text-slate-100 disabled:opacity-50 transition shadow-xs"
              onClick={() => void handleExportPng()}
              disabled={exportDisabled}
              title={`将当前盘中节奏（${compactCockpit ? "核心精简" : "完整全览"}）导出为 PNG 图片`}
            >
              {exportState === "exporting" ? (
                <LoaderCircle className="w-3.5 h-3.5 animate-spin" aria-hidden="true" />
              ) : exportState === "done" ? (
                <Check className="w-3.5 h-3.5 text-emerald-600 dark:text-emerald-400" aria-hidden="true" />
              ) : (
                <Download className="w-3.5 h-3.5" aria-hidden="true" />
              )}
              <span>
                {exportState === "exporting"
                  ? "生成中"
                  : exportState === "done"
                    ? "已导出"
                    : "导出 PNG"}
              </span>
            </button>

            <button
              type="button"
              className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-xs font-medium border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 hover:bg-slate-100 dark:hover:bg-slate-700 text-slate-700 dark:text-slate-100 disabled:opacity-50 transition shadow-xs"
              onClick={() => void handleCopyPng()}
              disabled={exportDisabled}
              title={`复制当前盘中节奏（${compactCockpit ? "核心精简" : "完整全览"}）PNG 到剪贴板，可直接到微信 ⌘V 粘贴`}
            >
              {exportState === "copying" ? (
                <LoaderCircle className="w-3.5 h-3.5 animate-spin" aria-hidden="true" />
              ) : exportState === "copied" ? (
                <Check className="w-3.5 h-3.5 text-emerald-600 dark:text-emerald-400" aria-hidden="true" />
              ) : (
                <Copy className="w-3.5 h-3.5" aria-hidden="true" />
              )}
              <span>
                {exportState === "copying"
                  ? "复制中"
                  : exportState === "copied"
                    ? "已复制"
                    : "复制图片"}
              </span>
            </button>

            {exportHint && (
              <span
                className={`text-[11px] font-medium whitespace-nowrap ${
                  exportState === "error"
                    ? "text-rose-600 dark:text-rose-400"
                    : "text-emerald-700 dark:text-emerald-400"
                }`}
                role={exportState === "error" ? "alert" : "status"}
                aria-live="polite"
              >
                {exportHint}
              </span>
            )}
          </div>
          </div>
        </div>
      </header>

      {/* 2. 核心战术工作区（全宽适应 2K 高清屏；盯单右栏已退场 2026-10-13
          联审拍板，主内容回全宽，自选盯单走顶部导航 /watch 独立页） */}
      <main id="intraday-export-area" ref={exportAreaRef} className="mission-console-main flex-1 w-full px-3 xl:px-5 py-3 space-y-3">
        <div className="intraday-export-heading" aria-hidden="true">
          <div>
            <strong>复盘工作台 · 盘中节奏全景</strong>
            <span>
              {data?.trade_date || date || "--"} · {compactCockpit ? "核心精简" : "完整全览"} · {tradingPhase.phase}（快照 {latestAt}）
            </span>
          </div>
          <div className="intraday-export-heading-meta">
            <span>
              涨停 {pools.upTotal} · 炸板率 {brokenRate}%（{pools.brokenTotal}炸）· 跌停 {pools.downTotal} · 最高板 {highestStreak > 0 ? `${highestStreak}板` : "--"}
            </span>
            <small>生成于 {exportGeneratedAt}</small>
          </div>
        </div>
        {error && (
          <div className="p-3 rounded-lg bg-amber-50 dark:bg-amber-950/40 border border-amber-200 dark:border-amber-800 text-xs text-amber-700 dark:text-amber-300">
            {error}
          </div>
        )}

        {/* 作战一屏常驻条（阶段 3）：指数分时 + 情绪门 + 三池计数 + 预警轨
            一屏可见。指数条/预警轨以节点槽注入（接线与展开状态仍在本页：
            IndexTrendsStrip 自取数+60s 轮询闸由本页透传；AlertRail 的
            children 恒挂载语义不变，从页底移入常驻条只是重排位置） */}
        <ConsoleHeaderStrip
          pools={pools}
          indexTrends={<IndexTrendsStrip date={date} todayIsTradingDay={todayIsTradingDay} />}
          alertRail={
            <AlertRail
              highRiskCount={highRiskCount}
              alerts={railAlerts}
              sealDecayCount={sealDecayItems.length}
              expanded={alertRailOpen}
              live={pools.isLiveToday}
              onToggle={() => setAlertRailOpen((v) => !v)}
            >
              {/* 2026-12-09 瘦身主包：RoundChangeDigest 挂载下线（文件保留供单测与回退），
                  抽屉内全宽只留炸板预警面板；封单衰减 onDecay → sealDecayItems → 高危/衰减
                  计数的数据流不变（children 仍恒挂载只折叠，轮询/上抛/标题联动不断流） */}
              {/* 缩进保持自页底移入前的原样：intradayPickStock 文件锁断言
                  「poolsLoading={pools.loading}\n<14空格>onPickStock=…」 */}
              <BreakWarningPanel
              date={date}
              todayIsTradingDay={todayIsTradingDay}
              poolTradeDate={pools.poolTradeDate}
              upStocks={pools.upStocks}
              poolsLoading={pools.loading}
              onPickStock={onPickReviewStock}
              refreshTick={manualTick}
              onDecay={(d) => setSealDecayItems(d?.items ?? [])}
                />
            </AlertRail>
          }
        />

        {/* 盘中纪律卡（9/6 拍板方案一；2026-12-23 拍板方案 A：提到 ConsoleHeaderStrip 正下方、
            总令条与开盘预警带之前，避免完整全览展开时被上方高卡挤到首屏底；
            副屏精简模式仍条件卸载，2026-12-09 瘦身主包契约不变，「今日竞价偏弱」由总令条琥珀胶囊承接） */}
        {!compactCockpit && (
          <IntradayDisciplineCard auction={data?.auction_snapshot} pageDate={date} />
        )}

        {/* 双机副屏统一作战环境 + 大字实时播报带（2026-12-08 Wave B/C：替代错位的个人持仓卡，
            A 机同花顺下单时 B 机余光 1 秒扫清环境并自动语音播报全市场突发事件） */}
        <IntradayLiveTickerBar
          openingSignals={openingSignals}
          gateOpen={liveGateOpen}
          brokenRatePct={brokenRateNum}
          downTotal={pools.downTotal}
          marketStateLabel={data?.market_state_label ?? null}
          marketBreadth={data?.market_breadth ?? null}
          fundShift={data?.fund_shift ?? null}
          auctionWeak={disciplineTone(data?.auction_snapshot, date).weak}
          onPickStock={onPickReviewStock}
        />

        {/* 开盘预警带（10-17 下杀蒸馏 #2/#3/#4）：盟主低开+补跌潮+强趋红开
            三信号同屏，盘中 60s 自轮询——空空龙四次开盘定性退潮的信号族 */}
        <OpeningAlertBand date={date} todayIsTradingDay={todayIsTradingDay} onSectorLifecycle={onSectorLifecycle} refreshTick={manualTick} onData={onOpeningSignalsData} />

        {/* 竞价槽位（纪律卡与开盘预警带之后、时间轴之前；精简/全览均常驻，不加 intraday-sec-* 锚点 id）：
            9:15-9:30 竞价窗内由「竞价预演」值守（拍板创新A：三榜 + 昨日断板高危，可手动收起）；
            其余时段——9:30 后 / 预演收起后 / 历史日回看——由「09:25 竞价留档条」接管同一槽位
            （2026-12-11 方案 A：节奏带挂载下线后保留的唯一资产①），二者互斥。
            显示闸（2026-09-23 审查 P2）：节假日/周末后端回退上一交易日，
            auction_snapshot 是昨日 ready 档案——须交易日且 intraday-state 属
            今日才出完整三榜；状态未就绪只剩高危名单降级档（auctionPreviewVisible
            纯函数单测锁四场景，勿用三池 poolTradeDate 判：盘前主池本就是昨日档） */}
        {showAuctionPreview ? (
          <AuctionPreviewPanel
            auction={data?.auction_snapshot}
            yesterdayPools={auctionYesterday}
            minutesToOpen={minutesToOpen}
            onDismiss={() => setAuctionDismissed(true)}
            onPickStock={onPickReviewStock}
          />
        ) : (
          <AuctionArchiveStrip
            auction={data?.auction_snapshot}
            stateTradeDate={data?.trade_date ?? null}
            pageDate={date}
            onPickStock={onPickReviewStock}
          />
        )}

        {/* 全天情绪心跳时间轴：桶快照压成横贯柱带，时间维度一眼定调（9/4 创新） */}
        <MoodTimeline buckets={pools.snapshots?.buckets} isLive={pools.isLiveToday} upStocks={pools.upStocks} brokenStocks={pools.brokenStocks} downStocks={pools.downStocks} onPickStock={onPickReviewStock} />

        {/* 主舞台模块切换条（2026-10-09 拍板）：独立吸顶条贴主 header 下方，
            滚到页底也常驻可点（推翻 9/24「粘头只留主 header」旧规——tab 触达
            优先于视口高度，数字键之外补鼠标触达）。定格快照时间随条常驻，
            其余模块的快照时间仍在舞台卡头。flex+justify-between 复刻原
            card-head 单行布局：tabs 组靠左、快照时间靠右（ird-tabs 是块级
            div，裸贴 span 会掉行且 margin-left:auto 失效——改后自查发现）。
            只用左负边距：右缘收在 main 内容区边缘。若右侧也 -mx，
            吸顶条右溢视口触发整页横向滚动（审查 P2-1；右栏退场前曾因
            收起态 padding 归零而必现，退场后仍保持只左不右的保守形） */}
        <div
          data-export-ignore="true"
          className="sticky top-28 z-30 flex items-center justify-between gap-2 -ml-3 xl:-ml-5 px-3 xl:px-5 py-1.5 bg-slate-50/95 dark:bg-slate-950/95 backdrop-blur-md border-b border-slate-200/80 dark:border-slate-800"
        >
          {renderStageTabs(tradingPhase.phase)}
          <div className="flex items-center gap-2 shrink-0">
            <button
              type="button"
              onClick={toggleCockpitMode}
              className="px-2.5 py-0.5 rounded-md border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-900 text-[11px] font-semibold text-slate-700 dark:text-slate-200 hover:border-indigo-400 transition"
              title="切换双机副屏精简模式（盘中免滚只看核心）与完整盘后全览"
            >
              {compactCockpit ? "副屏精简 · 展开全部" : "完整全览 · 切副屏精简"}
            </button>
            <span className="ird-tab-hint">快照时间 {latestAt}</span>
          </div>
        </div>

        {/* 下拉式全览（2026-10-12 拍板，回改 9/27 主舞台 tab 模型）：八模块
            纵向平铺、整页自然滚动——找回 21bc11a 确立的全览手感，模块不再
            互斥隐藏。区块顺序=STAGE_TABS=数字键 1-8；scroll-mt-40 让锚点
            滚动落点停在吸顶条下方不被遮 */}
        <div id={SECTION_ID_OF.digest} className="ird-card w-full scroll-mt-40">
          <div className="ird-card-head">
            <span className="ird-title">
              <LayoutGrid className="text-rose-600 dark:text-rose-400" />
              板块涨停定格 · 盘中主战场
            </span>
            <span className="ird-card-head-side">快照时间 {latestAt}</span>
          </div>

          {/* 盘中联动计划验证条：联动雷达盘后六态计划（进攻态前 10）× 实时板块快照
              四态判决（2026-11-03 统一口径并提到卡首——盘后计划先入眼；组件自带
              一次性拉取，不建定时器） */}
          <LinkagePlanCheckBar
            refreshTick={planCheckTick}
            chain={sectorChainInput}
          />

          {/* 昨夜规划实时对照与 Plan A/B1/B2/C 应对条（2026-12-14 Shape B：默认折叠一行，共享 planCheckTick） */}
          <OvernightPlanSyncBar
            refreshTick={planCheckTick}
            onPickStock={onPickReviewStock}
          />

          {/* C 新旧板块对照条：续/新/消三色统计+接力率判词（拍板创新C，默认一行可展开）；
              昨日池由页面单源供给（9/23 审查 P3#5），组件自身零请求 */}
          <SectorContinuityBar todayUp={pools.upStocks} date={date} poolTradeDate={pools.poolTradeDate} prevUp={prevUpStocks} prevFailed={prevUpFailed} />

          {/* 板块涨停定格：整页自然滚动（2026-10-09 拍板回改下拉式——
              9/27 主舞台上线时加的卡片内滚壳退场，鼠标滚轮滚整页） */}
          <div>
            <SectorLimitDigest
              upStocks={pools.upStocks}
              downStocks={pools.downStocks}
              brokenStocks={pools.brokenStocks}
              snapshots={pools.snapshots}
              prevUpStocks={prevUpStocks}
              boardFundMap={boardFundMap}
              boardNetMap={boardNetMap}
              fundWindowAt={data?.latest_snapshot_at ?? null}
              loading={pools.loading}
              error={pools.error}
              poolFetchedAt={pools.fetchedAt}
              poolMode={pools.isLiveToday ? "live" : "archive"}
              onPickStock={onPickReviewStock}
              poolTradeDate={pools.poolTradeDate}
            />
          </div>
        </div>

        {/* 2026-11-12 用户拍板：资金分层紧跟定格，先锁定主战场，再看全日
            主力/散户分层确认环境；数字键与锚点顺序由 STAGE_TABS 同步。 */}
        <div id={SECTION_ID_OF.curve} className="ird-card w-full scroll-mt-40">
          <IntradayTierCurve
            data={data}
            amount={data?.market_amount ?? null}
            reversalUnlock={openingSignals?.intraday_reversal_unlock ?? null}
            loading={loading}
          />
        </div>

        {/* 2026-12-10 用户拍板：多空制衡盘中特别版从深钻区「板块轮动热力」里独立出来，紧跟
            资金分层常驻——副屏精简与完整全览均默认直接可见（不进 DEEP_DIVE_SECTIONS，
            零点击零展开）；热力卡同日还原为纯热力矩阵，同页不再出现两份制衡雷达。
            只读防守透镜：组件自带轻量数据管道（仅随 tradeDate / latestSnapshotAt 重拉），
            不参与任何买卖/仓位/情绪闸链。chip「制衡」/数字键 4 直达 */}
        <div id={SECTION_ID_OF.balance} className="ird-card w-full scroll-mt-40">
          <div className="ird-card-head">
            <span className="ird-title shrink-0">
              <Scale className="text-rose-600 dark:text-rose-400" />
              多空制衡 · 盘中特别版
            </span>
            <span className="ird-card-head-side text-right">只读防守透镜 · 近 20m 边际拉锯 / 峰值回落（不构成买点）</span>
          </div>
          <IntradayBalanceRadar
            tradeDate={data?.trade_date}
            latestSnapshotAt={data?.latest_snapshot_at}
            isLive={Boolean(data?.is_intraday_session)}
          />
        </div>

        {/* 2026-12-08 Wave C / 2026-12-09 瘦身主包：盘后深钻区在副屏精简模式下默认折叠。
            仅 SkyeyeFeedPanel 保后台挂载（外层 className="hidden"），持续把天眼异动喂给
            publishBroadcastEvents 不断播；天梯 / 热力 / 12日情绪三个深钻区改为条件
            卸载——彻底消除精简模式隐藏态下的无效渲染与情绪面板 getOpeningDashboard(date)
            重请求（数字键/chip 滚入时由 scrollToStage 先展开再滚）。块序不变：
            天梯 → 天眼 → 热力 → 情绪（= STAGE_TABS 序 = 数字键 5-8）。
            2026-12-11 方案 A：节奏带挂载下线（竞价留档 → AuctionArchiveStrip，
            rhythm_summary 导读与板块下钻 → IntradaySectorHeatmap） */}
        {compactCockpit && (
          <button
            type="button"
            data-export-ignore="true"
            onClick={toggleCockpitMode}
            className="w-full py-2.5 px-4 rounded-xl border border-dashed border-slate-300 dark:border-slate-700 bg-white/70 dark:bg-slate-900/60 hover:border-indigo-400 text-xs font-semibold text-slate-600 dark:text-slate-300 transition text-center"
          >
            副屏精简模式 · 已折叠盘后深钻区（天梯 / 天眼全量 / 热力 / 12日情绪，天眼与播报仍在后台实时运行）——点击展开全部
          </button>
        )}

        {!compactCockpit && (
          <div id={SECTION_ID_OF.ladder} className="ird-card w-full scroll-mt-40">
            <LiveCoreLadder pools={pools} date={date} onPickStock={onPickReviewStock} />
          </div>
        )}

        {/* 天眼流（02 天眼流，2026-10-02）：全市场异动事件时间线（数字键 6）；
            零上游纯读本地表，数据获取跟随本页刷新节奏（60s 轮询 + 手动刷新
            manualTick）；数字键与渲染序由 STAGE_TABS 同步。精简模式下仅隐藏不卸载（保活喂播报） */}
        <div id={SECTION_ID_OF.skyeye} className={compactCockpit ? "hidden" : "ird-card w-full scroll-mt-40"}>
          <SkyeyeFeedPanel
            date={date}
            todayIsTradingDay={todayIsTradingDay}
            refreshTick={manualTick}
            onPickStock={onPickReviewStock}
            onEvents={onSkyeyeEvents}
          />
        </div>

        {!compactCockpit && (
          <>
            {/* 板块轮动热力（2026-10-14 C案）：天眼之后、情绪之前；chip「热力」/数字键 7
                直达。2026-12-11 方案 A：承接节奏带两项唯一资产——rhythm_summary「全天节奏」
                导读（与 10m 网格矩阵同吃 timeline）与行名点击下钻判词工作台 */}
            <div id={SECTION_ID_OF.heatmap} className="ird-card w-full scroll-mt-40">
              <IntradaySectorHeatmap data={data} loading={loading} onSelect={onSelectHeatmapSector} />
            </div>

            <div id={SECTION_ID_OF.sentiment} className="ird-card w-full scroll-mt-40">
              <IntradaySentimentPanel date={date} pools={pools} />
            </div>
          </>
        )}
      </main>
    </div>
  );
}
