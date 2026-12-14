"use client";

/**
 * 盘中盯单台（/watch，2026-09-17 拍板更名自「盘中自选」）。
 *
 * 手动自选表（主体）：一票一行盯单（行情/盘口/板块超额/近几日资金流/信号灯），
 *   /api/watchlist/snapshot（5s TTL），交易时段 10s 轮询三道闸。
 *   2026-10-22 用户拍板：「涨停板块·主力推送」与「联动传导·明日盯板」两区块
 *   下线（后端 API 保留静默，前端不再拉取）。
 * 名称行=代码·所属板块+主线徽标（行业属当前成线板块时点亮），板块列只留纯数字
 * （2026-09-17 拍板瘦身）；信号灯含封单衰减盯防（封板票较当日峰值缩水≥40%）。
 * 增删自选只允许 Mac 本机（后端本地写防护），iPad 只读盯盘。
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import dayjs from "dayjs";
import { Check, Copy, Download, LoaderCircle, RefreshCw, SlidersHorizontal, Stethoscope, Volume2, VolumeX, X } from "lucide-react";
import AppNav from "../AppNav";
import { useNavigateToReviewStock } from "../useReviewStockNavigation";

import WatchTable, { SORT_LABELS, WatchGridHead, sortWatchRows, type SortKey } from "./WatchTable";
import AuctionPreviewStrip from "./AuctionPreviewStrip";
import WatchRulesPanel from "./WatchRulesPanel";
import WatchHealthPanel from "./WatchHealthPanel";
import { playAlert, unlockAudio } from "./alertSound";
import {
  advanceAlertTracker, aggregateRuleEvents, alertSignalsOf, attachRuleSignals, emptyAlertTracker,
  isSqueezeBlocked, newFiredRuleEvents, ruleSeveritySound, signalAlertSound, type AlertTracker,
} from "./watchAlerts";
import { useBroadcastStore } from "@/lib/broadcastStore";
import { watchStatusLabel } from "./watchFormat";
import { WATCH_POLL_INTERVAL_MS, useWatchSnapshot } from "./useWatchSnapshot";
import { useIntradayClock } from "../useIntradayClock";
import {
  addWatchlistStockBatch, exitHoldingAndClean, getDailyPlanSync, removeWatchlistStock,
} from "@/lib/api";
import {
  buildWatchExportFileName,
  copyPngToClipboard,
  downloadPngBlob,
  renderNodeToPngBlob,
} from "@/lib/exportPng";
import type { WatchRow } from "@/types";

const SOURCE_GAP_LABELS: Record<string, string> = {
  order_book: "盘口/委比",
  board_index: "板块对照",
  // 东财 ulist 五域全挂降级腾讯兜底：f62/f184/f11 东财专有（2026-10-22），
  // 主力今/占盘/涨速整列 --，行情价量不受影响，恢复自动回填
  fund_flow: "主力资金",
  // 分时T0（v3.1 实验，2026-12-09）依赖的分钟分时缺源：均差列轨标签不显示，行情不受影响
  minute_data: "分钟分时",
};

/** 粘贴文本里抓全部 6 位代码（与复盘池批量输入同款口径）：汉字/点号/空白
 *  都是边界，8 位数字串（如日期）不会被截一半误认。 */
function extractCodes(text: string): string[] {
  return Array.from(new Set(text.match(/\b\d{6}\b/g) ?? []));
}

export default function WatchlistMonitorPage() {
  // 自选快照走共享单一数据源（2026-10-02 驾驶舱阶段 3）：与驾驶舱右栏
  // （WatchRail）共用 useWatchSnapshot 的同一条 10s 轮询（PRD R4
  // 「轮询不翻倍」），本页不再自持快照状态与轮询
  const { snapshot, loading, error, refresh } = useWatchSnapshot();
  // 全局播报档位（broadcastStore 单例，默认 core）：非 off 时本页提示音静默防双响（见下）
  const broadcastMode = useBroadcastStore().mode;
  const [addInput, setAddInput] = useState("");
  const [addBusy, setAddBusy] = useState(false);
  const [syncPlanBusy, setSyncPlanBusy] = useState(false);
  const [removingCode, setRemovingCode] = useState<string | null>(null);
  const [pendingExitHolding, setPendingExitHolding] = useState<{ code: string; name: string } | null>(null);
  const [exitingHolding, setExitingHolding] = useState(false);
  const [rulesStock, setRulesStock] = useState<WatchRow | null>(null);
  const [healthStock, setHealthStock] = useState<WatchRow | null>(null);
  const [actionMsg, setActionMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [sortKey, setSortKey] = useState<SortKey>("signals");
  const [sortDir, setSortDir] = useState<"desc" | "asc">("desc");
  const [soundOn, setSoundOn] = useState(false);
  const exportAreaRef = useRef<HTMLElement | null>(null);
  const exportTimerRef = useRef<number | null>(null);
  const [exportState, setExportState] = useState<"idle" | "exporting" | "copying" | "done" | "copied" | "error">("idle");
  const [exportHint, setExportHint] = useState("");
  const [exportGeneratedAt, setExportGeneratedAt] = useState("");
  useEffect(() => () => {
    if (exportTimerRef.current != null) window.clearTimeout(exportTimerRef.current);
  }, []);
  // 时段标签挂载后落定：静态预渲染页渲染期读钟会把构建时刻的标签烧进 HTML，
  // 客户端水合必错配（9/17 12:14 /watch 实报 React #418，与 /intraday P1-2 同类）
  const [clockReady, setClockReady] = useState(false);
  useEffect(() => { setClockReady(true); }, []);
  // 分钟 ticker（2026-09-17 复审 P3）：午休/收盘后轮询停了，没有新快照驱动
  // 重渲染，状态条会整午休挂着旧 in_session——每分钟供一次时钟给时段标签
  const [clockTick, setClockTick] = useState<{ date: string; minute: number; weekday: number } | null>(null);
  useEffect(() => {
    const update = () => {
      const now = dayjs();
      setClockTick({ date: now.format("YYYY-MM-DD"), minute: now.hour() * 60 + now.minute(), weekday: now.day() });
    };
    update();
    const timer = window.setInterval(update, 60_000);
    return () => window.clearInterval(timer);
  }, []);
  // 竞价窗自选预演（2026-09-17 第二批）：9:15-9:30 决策窗。数据通道=既有
  // snapshot 轮询（窗口闸 9:15 即开，ulist 竞价阶段返回撮合价），零钩子改动
  const { isAuctionWindow, minutesToOpen } = useIntradayClock(true);
  // 进个股复盘：全站统一跳转收口 useNavigateToReviewStock（2026-10-02 驾驶舱
  // 阶段 1 去整页刷新）——客户端导航，view=today 切个股复盘视图，symbol 用
  // 6 位码（主页 onPickAuditStock 按 6 位装载，hook 内与 PickableStockName 同款归一）
  const navigateToReviewStock = useNavigateToReviewStock();
  const goReview = useCallback(
    (row: WatchRow) => navigateToReviewStock(row.code, row.name),
    [navigateToReviewStock],
  );


  // 声音开关：localStorage 持久；打开即 unlock（浏览器要求用户手势）+ 试播
  useEffect(() => {
    setSoundOn(window.localStorage.getItem("watch-sound") === "1");
  }, []);
  const toggleSound = useCallback(() => {
    const next = !soundOn;
    setSoundOn(next);
    window.localStorage.setItem("watch-sound", next ? "1" : "0");
    if (next) {
      void unlockAudio().then(() => playAlert("light"));
    }
  }, [soundOn]);

  // 音频提前解锁（2026-09-17 审查整改）：soundOn 可能从 localStorage 恢复为开，
  // 该会话还没发生过任何手势 → AudioContext 未建/挂起，提醒音全程静默。
  // 首次任意交互（点击/按键）即解锁，之后的提醒音才真正出声（Chrome/Safari 手势策略）
  useEffect(() => {
    const unlock = () => {
      void unlockAudio();
      document.removeEventListener("click", unlock);
      document.removeEventListener("keydown", unlock);
    };
    document.addEventListener("click", unlock, { once: true });
    document.addEventListener("keydown", unlock, { once: true });
    return () => {
      document.removeEventListener("click", unlock);
      document.removeEventListener("keydown", unlock);
    };
  }, []);

  // 提醒音（每轮数据最多响一声，按最高严重级）。快照流首次成功只建基线；
  // 失败保留旧基线，恢复成功后的第一帧仍不把存量信号当新增补响。
  // （2026-10-22 推送区块下线：原推送流基线/新面孔边沿随区块一并移除）
  const snapshotBaselineRef = useRef<Map<string, AlertTracker>>(new Map());
  const alertStreamPrimedRef = useRef({ snapshot: false });
  const lastRuleEventMaxIdRef = useRef<number | null>(null);
  useEffect(() => {
    const snapshotRows = snapshot?.stocks ?? null;
    const shouldPrimeSnapshot = snapshotRows != null && !alertStreamPrimedRef.current.snapshot;
    if (shouldPrimeSnapshot) {
      snapshotBaselineRef.current = alertSignalsOf(snapshotRows!);
      alertStreamPrimedRef.current.snapshot = true;
    }

    const freshSignals: string[] = [];
    if (snapshotRows != null) {
      const nowMs = Date.now();
      const nextBaseline = new Map<string, AlertTracker>();
      for (const row of snapshotRows) {
        const step = advanceAlertTracker(
          snapshotBaselineRef.current.get(row.code) ?? emptyAlertTracker(), row, nowMs,
        );
        nextBaseline.set(row.code, step.tracker);
        freshSignals.push(...step.fresh);
      }
      snapshotBaselineRef.current = nextBaseline;
    }
    const signalSound = signalAlertSound(freshSignals);

    // 规则事件由后端 rule_events 权威去重，前端只按 id 做边沿；首帧建基线不补响。
    // info 级在纯函数里返回 null，只进 feed 不出声；与既有信号合并后仍一轮一声。
    const ruleEvents = snapshot?.rule_events ?? null;
    const freshRuleEvents = ruleEvents == null
      ? []
      : newFiredRuleEvents(lastRuleEventMaxIdRef.current, ruleEvents);
    if (ruleEvents && ruleEvents.length > 0) {
      lastRuleEventMaxIdRef.current = Math.max(...ruleEvents.map((event) => event.id));
    }
    const ruleSound = ruleSeveritySound(freshRuleEvents);

    if (!soundOn) return;
    // 防双响（2026-12-09）：全局播报条（IntradayBroadcastDock，默认 core 档开启）已把同一份
    // 自选信号边沿转成三色提示音 + 语音，本页再 playAlert 就是同一信号响两声。全局播报
    // 非 off 时本页只推进基线（上面已做）不出声；用户显式把播报条静音后本页才接管提示音。
    if (broadcastMode !== "off") return;
    if (signalSound === "attack" || ruleSound === "attack") playAlert("attack");
    else if (signalSound === "defense" || ruleSound === "defense") playAlert("defense");
    else if (signalSound === "light" || ruleSound === "light") playAlert("light");
  }, [snapshot, soundOn, broadcastMode]);

  const submitAdd = useCallback(async () => {
    const codes = extractCodes(addInput);
    if (codes.length === 0) {
      setActionMsg({ ok: false, text: "未识别到 6 位代码" });
      return;
    }
    setAddBusy(true);
    try {
      const result = await addWatchlistStockBatch(codes);
      setAddInput("");
      const summary: string[] = [];
      if (result.added.length > 0) {
        const names = result.added.map((item) => item.name).slice(0, 6).join(" ");
        summary.push(`已加${result.added.length}只：${names}${result.added.length > 6 ? "…" : ""}`);
      }
      if (result.duplicated.length > 0) summary.push(`已存在${result.duplicated.length}`);
      if (result.not_found.length > 0) summary.push(`未找到${result.not_found.length}（${result.not_found.slice(0, 3).join(" ")}）`);
      if (result.invalid.length > 0) summary.push(`无效${result.invalid.length}`);
      if (result.full.length > 0) summary.push(`超上限${result.full.length}`);
      const ok = result.added.length > 0 || result.duplicated.length > 0;
      setActionMsg({ ok, text: summary.length > 0 ? summary.join(" · ") : "未新增" });
      await refresh();
    } catch (addError) {
      setActionMsg({ ok: false, text: (addError as Error).message });
    } finally {
      setAddBusy(false);
    }
  }, [addInput, refresh]);

  const syncOvernightPlan = useCallback(async () => {
    if (syncPlanBusy || addBusy) return;
    setSyncPlanBusy(true);
    try {
      const plan = await getDailyPlanSync();
      const codes = plan.watch_sync_codes || [];
      if (codes.length === 0) {
        setActionMsg({ ok: false, text: plan.status === "no_plan" ? "暂无已入库的昨夜规划" : "昨夜规划无可导入标的（均证伪或回避）" });
        return;
      }
      const result = await addWatchlistStockBatch(codes);
      const tag = plan.route?.label ? `（${plan.plan_date}·${plan.route.label}）` : "";
      const parts: string[] = [];
      if (result.added.length > 0) parts.push(`新增${result.added.length}只`);
      if (result.duplicated.length > 0) parts.push(`已在自选${result.duplicated.length}只`);
      if (result.full.length > 0) parts.push(`超上限${result.full.length}只`);
      setActionMsg({
        ok: result.added.length > 0 || result.duplicated.length > 0,
        text: `昨夜规划同步${tag}：${parts.join(" · ") || "无变更"}`,
      });
      await refresh();
    } catch (syncError) {
      setActionMsg({ ok: false, text: (syncError as Error).message || "同步昨夜计划失败" });
    } finally {
      setSyncPlanBusy(false);
    }
  }, [addBusy, refresh, syncPlanBusy]);

  const removeStock = useCallback(async (row: WatchRow) => {
    if (removingCode) return;
    setRemovingCode(row.code);
    try {
      const res = await removeWatchlistStock(row.code, { syncPool: true });
      if (res.still_holding_in_reviews) {
        setPendingExitHolding({ code: row.code, name: row.name });
        setActionMsg({
          ok: true,
          text: `已移出自选 ${row.name}（个股复盘仍是持仓，见下方一键清仓移出）`,
        });
      } else {
        setPendingExitHolding((prev) => (prev?.code === row.code ? null : prev));
        setActionMsg({
          ok: true,
          text: res.removed_from_pool && res.removed_from_pool > 0
            ? `已移出 ${row.name}（已同步移出今日复盘池）`
            : `已移出 ${row.name}`,
        });
      }
      await refresh();
    } catch (removeError) {
      setActionMsg({ ok: false, text: (removeError as Error).message });
    } finally {
      setRemovingCode(null);
    }
  }, [refresh, removingCode]);

  const confirmExitHolding = useCallback(async () => {
    if (!pendingExitHolding || exitingHolding) return;
    setExitingHolding(true);
    try {
      await exitHoldingAndClean(pendingExitHolding.code, "盘中盯单同步清仓");
      setActionMsg({
        ok: true,
        text: `已将 ${pendingExitHolding.name} 标记为已清仓并同步移出今日复盘池`,
      });
      setPendingExitHolding(null);
      await refresh();
    } catch (err) {
      setActionMsg({ ok: false, text: (err as Error).message });
    } finally {
      setExitingHolding(false);
    }
  }, [exitingHolding, pendingExitHolding, refresh]);

  // 规则事件只做展示层派生：不修改 snapshot.stocks，旧后端缺 rule_events 时原路径零回归。
  // 行内 chip 的「现在」取快照 generated_at（渲染期不读钟，静态预渲染三禁）；分钟流出灯
  // 15 分钟过期、断供提醒不挂行，口径收口 attachRuleSignals（WatchRail 同款）
  const ruleEvents = useMemo(() => snapshot?.rule_events ?? [], [snapshot]);
  const ruleFeedItems = useMemo(() => aggregateRuleEvents(ruleEvents), [ruleEvents]);
  const snapshotTimeMs = useMemo<number | undefined>(() => {
    if (!snapshot?.generated_at) return undefined;
    const parsed = Date.parse(snapshot.generated_at);
    return Number.isFinite(parsed) ? parsed : undefined;
  }, [snapshot]);
  const rowsWithRuleSignals = useMemo(
    () => attachRuleSignals(snapshot?.stocks ?? [], ruleEvents, snapshotTimeMs),
    [ruleEvents, snapshot, snapshotTimeMs],
  );
  // 排序口径收口共享纯函数（sortWatchRows，与驾驶舱右栏全表同款；
  // 次键恒按涨跌幅降序：空值/并列时红盘靠前，盯单动线稳定）
  const sorted = useMemo(
    () => ruleEvents.length > 0
      ? sortWatchRows(rowsWithRuleSignals, sortKey, sortDir)
      : sortWatchRows(snapshot?.stocks ?? [], sortKey, sortDir),
    [rowsWithRuleSignals, ruleEvents.length, snapshot, sortDir, sortKey],
  );

  const toggleSort = (key: SortKey) => {
    if (key === sortKey) {
      setSortDir((dir) => (dir === "desc" ? "asc" : "desc"));
    } else {
      setSortKey(key);
      setSortDir("desc");
    }
  };

  // 数字键排序切换（2026-09-17 第二批，盘中页 1-4 键同款）：1=信号 2=涨幅
  // 3=涨速；同键再按翻转方向。输入框聚焦不抢键（添加自选框常驻页头）
  useEffect(() => {
    const KEY_SORT: Record<string, SortKey> = { 1: "signals", 2: "pct_chg", 3: "speed_5m" };
    const handler = (event: KeyboardEvent) => {
      const tag = document.activeElement?.tagName.toLowerCase();
      if (tag === "input" || tag === "textarea" || tag === "select") return;
      if (event.altKey || event.ctrlKey || event.metaKey) return;
      const key = KEY_SORT[event.key];
      if (!key) return;
      if (key === sortKey) {
        setSortDir((dir) => (dir === "desc" ? "asc" : "desc"));
      } else {
        setSortKey(key);
        setSortDir("desc");
      }
    };
    window.addEventListener("keydown", handler);
    return () => window.removeEventListener("keydown", handler);
  }, [sortKey]);

  // 主状态条（2026-09-17 复审 P3）：时钟窗口优先于快照 in_session（停轮询时段
  // 旧值不得整午休挂着「盘中」）；推送 meta 的分支链仍是旧口径（快照驱动）
  const status = watchStatusLabel({
    inSession: snapshot?.in_session,
    isTradingDay: snapshot?.is_trading_day,
    clockReady,
    minuteOfDay: clockTick?.minute ?? null,
    weekday: clockTick?.weekday ?? null,
    pollSeconds: WATCH_POLL_INTERVAL_MS / 1000,
  });

  const sortBtn = (key: SortKey) => (
    <button
      type="button"
      className={`watch-sort ${sortKey === key ? "active" : ""}`}
      aria-pressed={sortKey === key}
      onClick={() => toggleSort(key)}
      title={`按${SORT_LABELS[key]}排序`}
    >
      {SORT_LABELS[key]}{sortKey === key ? (sortDir === "desc" ? "↓" : "↑") : ""}
    </button>
  );

  // 13 列表头结构收口共享组件（WatchGridHead）：列序/列名/悬停口径单源，
  // 驾驶舱右栏全表与推送表头共用；排序钮仍由本页渲染（排序状态在此）
  const gridHead = (sortable: boolean) => (
    <WatchGridHead sortable={sortable} sortButton={sortBtn} />
  );

  const refreshBusy = loading;
  const exportBusy = exportState === "exporting" || exportState === "copying";
  const exportDisabled = exportBusy || !snapshot;
  const exportToday = snapshot?.today || clockTick?.date || "";
  const exportSnapshotAt = snapshot?.generated_at || "";

  const scheduleExportReset = useCallback((delayMs: number) => {
    if (exportTimerRef.current != null) window.clearTimeout(exportTimerRef.current);
    exportTimerRef.current = window.setTimeout(() => {
      exportTimerRef.current = null;
      setExportState("idle");
      setExportHint("");
    }, delayMs);
  }, []);

  const renderWatchPng = useCallback(async () => {
    const node = exportAreaRef.current;
    if (!node) throw new Error("未找到导出内容区域");
    setExportGeneratedAt(dayjs().format("YYYY-MM-DD HH:mm:ss"));
    return renderNodeToPngBlob(node);
  }, []);

  const handleExportPng = useCallback(async () => {
    if (exportDisabled) return;
    if (exportTimerRef.current != null) window.clearTimeout(exportTimerRef.current);
    setExportState("exporting");
    setExportHint("");
    try {
      const blob = await renderWatchPng();
      const fileName = buildWatchExportFileName({
        today: exportToday,
        generatedAt: exportSnapshotAt,
      });
      downloadPngBlob(blob, fileName);
      setExportState("done");
      setExportHint("PNG 已下载，可直接发微信");
      scheduleExportReset(2800);
    } catch (exportError) {
      console.error("导出盘中盯单 PNG 失败", exportError);
      setExportState("error");
      setExportHint("导出失败，请重试");
      scheduleExportReset(3600);
    }
  }, [exportDisabled, exportSnapshotAt, exportToday, renderWatchPng, scheduleExportReset]);

  const handleCopyPng = useCallback(async () => {
    if (exportDisabled) return;
    if (exportTimerRef.current != null) window.clearTimeout(exportTimerRef.current);
    setExportState("copying");
    setExportHint("");
    try {
      await copyPngToClipboard(() => renderWatchPng());
      setExportState("copied");
      setExportHint("已复制图片，可直接到微信 ⌘V 粘贴");
      scheduleExportReset(3000);
    } catch (copyError) {
      console.error("复制盘中盯单图片失败", copyError);
      setExportState("error");
      const msg = copyError instanceof Error && copyError.message.includes("导出 PNG")
        ? copyError.message
        : "复制失败，请改点导出 PNG";
      setExportHint(msg);
      scheduleExportReset(3800);
    }
  }, [exportDisabled, renderWatchPng, scheduleExportReset]);
  const sourceGapLabels = (snapshot?.source_gaps ?? [])
    .map((gap) => SOURCE_GAP_LABELS[gap] ?? gap);
  // 板块源断供旗（2026-10-03 复查）：EM 板块池断供与休市无关（交易日同样
  // 发生，9/30 实锤）——行级「板块缺源」与「无板块对照」正常缺省的区分信号
  const boardSourceDown = (snapshot?.source_gaps ?? []).includes("board_index");
  // 逼空护筹闸（分时T0 v3.1 实验，2026-12-09）：红盘占比 >62% 或涨幅中位数 >0.5%
  // → 逼空日免早卖（后端 t0 引擎同口径不再出高抛）；判定收口 isSqueezeBlocked
  const marketBreadth = snapshot?.market_breadth ?? null;
  const squeezeBlocked = isSqueezeBlocked(marketBreadth);
  const squeezeUpRatio = marketBreadth?.up_ratio_pct ?? null;
  const squeezeBrokenReason = snapshot?.squeeze_broken_reason ?? null;

  return (
    <div className="watch-page">
      <header className="app-header">
        <div className="app-shell header-inner intraday-page-header">
          <div className="brand-block">
            <span className="brand-mark">张</span>
            <div className="brand-copy">
              <div className="brand-title-row"><h1 className="intraday-page-brand-title">盘中盯单</h1></div>
            </div>
          </div>
          <AppNav active="watch" variant="dark" />
        </div>
      </header>

      <main id="watch-export-area" ref={exportAreaRef} className="market-heat-shell watch-page-main">
        <div className="watch-export-heading" aria-hidden="true">
          <div>
            <strong>复盘工作台 · 盘中盯单</strong>
            <span>
              {exportToday || "--"} · {status.label} · {sorted.length} 只自选
              {snapshot ? ` · 快照 ${dayjs(snapshot.generated_at).format("HH:mm:ss")}` : ""}
            </span>
          </div>
          <div className="watch-export-heading-meta">
            {squeezeBlocked && (
              <span className="is-squeeze">
                {squeezeBrokenReason
                  ? `护盾已破（${squeezeBrokenReason} · 允许止盈）`
                  : `逼空护筹（红盘${squeezeUpRatio != null ? `${squeezeUpRatio.toFixed(0)}%` : "--"} · 免早卖）`}
              </span>
            )}
            {sourceGapLabels.length > 0 && (
              <span className="is-gap">部分数据源缺失：{sourceGapLabels.join("、")}</span>
            )}
            <small>生成于 {exportGeneratedAt}</small>
          </div>
        </div>

        <div className="watch-toolbar" data-export-ignore="true">
          <div className="watch-toolbar-group watch-toolbar-status">
            <div className="watch-status">
              <span className="watch-status-live">
                <span className={`watch-status-dot ${status.live ? "live" : ""}`} />
                <span className="watch-status-label">{status.label}</span>
              </span>
              {snapshot && <span className="watch-status-time">更新 {dayjs(snapshot.generated_at).format("HH:mm:ss")}</span>}
              {sourceGapLabels.length > 0 && (
                <span
                  className="watch-source-gaps"
                  title="局部数据源断供：主快照仍可用，缺失列显示 --，不冒充无数据"
                >
                  部分数据源缺失：{sourceGapLabels.join("、")}
                </span>
              )}
              {squeezeBlocked && (
                <span
                  className="watch-squeeze-badge"
                  title={
                    squeezeBrokenReason
                      ? `全市场红盘占比${squeezeUpRatio != null ? ` ${squeezeUpRatio.toFixed(0)}%` : ""}，但触发破盾（${squeezeBrokenReason}）：已解除逼空免卖，按分类止盈播报生效`
                      : `逼空护筹闸已触发：全市场红盘占比${squeezeUpRatio != null ? ` ${squeezeUpRatio.toFixed(0)}%` : ""}（>62%）或涨幅中位数 >0.5%——逼空日早盘不卖（分时T0 高抛信号暂停），免早卖后再追`
                  }
                >
                  {squeezeBrokenReason
                    ? `护盾已破（${squeezeBrokenReason} · 允许止盈）`
                    : `逼空护筹（红盘${squeezeUpRatio != null ? `${squeezeUpRatio.toFixed(0)}%` : "--"} · 免早卖）`}
                </span>
              )}
            </div>
          </div>
          <div className="watch-toolbar-group watch-toolbar-actions">
            <button type="button" className="btn btn-light watch-refresh" onClick={() => { void refresh(); }} disabled={refreshBusy}>
              <RefreshCw aria-hidden="true" className={refreshBusy ? "is-spinning" : ""} />
              {refreshBusy ? "刷新中" : "刷新"}
            </button>
            <button
              type="button"
              className="btn btn-light watch-export-btn"
              onClick={() => void handleExportPng()}
              disabled={exportDisabled}
              title="将当前盘中盯单表导出为 PNG 图片"
            >
              {exportState === "exporting" ? (
                <LoaderCircle aria-hidden="true" className="is-spinning" />
              ) : exportState === "done" ? (
                <Check aria-hidden="true" className="watch-export-check" />
              ) : (
                <Download aria-hidden="true" />
              )}
              {exportState === "exporting" ? "生成中" : exportState === "done" ? "已导出" : "导出 PNG"}
            </button>
            <button
              type="button"
              className="btn btn-light watch-export-btn"
              onClick={() => void handleCopyPng()}
              disabled={exportDisabled}
              title="复制当前盘中盯单 PNG 到剪贴板，可直接到微信 ⌘V 粘贴"
            >
              {exportState === "copying" ? (
                <LoaderCircle aria-hidden="true" className="is-spinning" />
              ) : exportState === "copied" ? (
                <Check aria-hidden="true" className="watch-export-check" />
              ) : (
                <Copy aria-hidden="true" />
              )}
              {exportState === "copying" ? "复制中" : exportState === "copied" ? "已复制" : "复制图片"}
            </button>
            <button
              type="button"
              className={`btn btn-light watch-sound-btn${soundOn ? " is-on" : ""}`}
              onClick={toggleSound}
              aria-pressed={soundOn}
              title={soundOn
                ? broadcastMode !== "off"
                  ? "提醒音已开，但全局语音播报条开启中：本页提示音自动静默防双响（同一信号只由播报条响一次）；播报条静音后本页恢复：进攻音=封板/急拉/回补 · 防守音=跳水/炸板/跌停/高抛 · 轻音=规则触发"
                  : "提醒音已开：进攻音=封板/急拉/回补 · 防守音=跳水/炸板/跌停/高抛 · 轻音=规则触发（每轮最多一声）；开启全局语音播报条后本页自动静音防双响"
                : "开启盯单提醒音（点击即开，需浏览器允许声音）"}
            >
              {soundOn ? <Volume2 aria-hidden="true" /> : <VolumeX aria-hidden="true" />}
            </button>
            {exportHint && (
              <span
                className={`watch-export-hint${exportState === "error" ? " is-error" : ""}`}
                role={exportState === "error" ? "alert" : "status"}
                aria-live="polite"
              >
                {exportHint}
              </span>
            )}
          </div>
          <div className="watch-toolbar-group watch-add watch-toolbar-entry">
            <input
              value={addInput}
              onChange={(event) => setAddInput(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Enter") void submitAdd();
              }}
              placeholder="代码或批量粘贴（空格/换行分隔）"
              aria-label="添加自选股票代码，支持批量粘贴"
            />
            <button type="button" className="btn btn-light" onClick={() => void submitAdd()} disabled={addBusy}>
              {addBusy ? "导入中" : "导入"}
            </button>
            <button
              type="button"
              className="btn btn-light"
              onClick={() => void syncOvernightPlan()}
              disabled={syncPlanBusy || addBusy}
              title="从昨夜作战计划唯一真源一键导入 Plan A 有效标的与 #31 守住 MA5 核心至盘中盯单（自动剔除证伪与硬回避名单）"
            >
              {syncPlanBusy ? "同步中" : "同步昨夜计划"}
            </button>
            {actionMsg && <span className={actionMsg.ok ? "watch-msg ok" : "watch-msg err"}>{actionMsg.text}</span>}
          </div>
        </div>

        {error && <div className="notice intraday-page-notice" role="alert">{error}</div>}
        {snapshot?.reason && <div className="notice intraday-page-notice" role="status">{snapshot.reason}</div>}
        {pendingExitHolding && (
          <div
            data-export-ignore="true"
            className="notice intraday-page-notice flex flex-wrap items-center justify-between gap-2"
            role="status"
          >
            <span>
              <b>{pendingExitHolding.name}（{pendingExitHolding.code}）</b>
              已从盘中盯单移出，但在个股复盘里仍是<b>「持仓」</b>状态（刷新复盘页会自动回灌）。若已卖出，可一键合规记为已清仓并移出复盘池：
            </span>
            <span className="flex items-center gap-2">
              <button
                type="button"
                className="btn btn-light"
                disabled={exitingHolding}
                onClick={() => void confirmExitHolding()}
              >
                {exitingHolding ? "处理中..." : "已清仓并同步移出"}
              </button>
              <button
                type="button"
                className="btn btn-light"
                disabled={exitingHolding}
                onClick={() => setPendingExitHolding(null)}
              >
                保留持仓记录
              </button>
            </span>
          </div>
        )}


        {/* 竞价窗自选预演（9:15-9:30 自动出现，9:30 条件失效自然收起）：
            每票竞价涨幅+高低开分类+纪律口诀点亮——盘前死窗变「今天盯谁」决策窗。
            非交易日 9:15-9:30 不显：snapshot 照回上一交易日收盘满表，
            会把上周五收盘涨幅当竞价涨幅展示（2026-09-18 二轮审查） */}
        {isAuctionWindow && snapshot && snapshot.is_trading_day !== false && snapshot.stocks.length > 0 && (
          <AuctionPreviewStrip
            stocks={snapshot.stocks}
            minutesToOpen={minutesToOpen}
            onGoReview={goReview}
          />
        )}


        {/* 手动自选表（2026-10-02 抽取共享）：表体/表头/排序口径收口
            components/watch/WatchTable（驾驶舱右栏「展开全表」共用同一份），
            排序状态、空态文案与操作列按钮仍在本页（写闸语义不变） */}
        <WatchTable
          header={gridHead(true)}
          rows={sorted}
          loading={loading && !snapshot}
          isTradingDay={snapshot?.is_trading_day}
          boardSourceDown={boardSourceDown}
          emptyText={snapshot?.reason ? snapshot.reason : error ? "自选快照暂不可用，请稍后重试" : "空表起步：右上角输入 6 位股票代码（支持一次粘贴多只批量导入），盘中信号灯自动盯。"}
          onGoReview={goReview}
          renderActions={(row) => (
            <>
              <button
                type="button"
                onClick={(event) => { event.stopPropagation(); goReview(row); }}
                title="进个股复盘工作区"
              >复盘</button>
              <button
                type="button"
                onClick={(event) => { event.stopPropagation(); setHealthStock(row); }}
                title={`${row.name}体检：持仓/资金三日/分时/板块/大盘`}
                aria-label={`${row.name}体检`}
              ><Stethoscope aria-hidden="true" /></button>
              <button
                type="button"
                onClick={(event) => { event.stopPropagation(); setRulesStock(row); }}
                title={`${row.name}盯单规则（增删/启停/编辑）`}
                aria-label={`${row.name}盯单规则`}
              ><SlidersHorizontal aria-hidden="true" /></button>
              <button
                type="button"
                onClick={(event) => { event.stopPropagation(); void removeStock(row); }}
                title={`移出自选 ${row.name}`}
                aria-label={`移出自选 ${row.name}`}
                disabled={removingCode === row.code}
              ><X aria-hidden="true" /></button>
            </>
          )}
        />

        {/* 板块龙头区（2026-11-03 上线 → 2026-12-09 下线）：成线板块龙头 + 判词区不再在
            本页渲染与轮询（面板组件与其数据 hook 文件保留，判词战绩与龙头标签纯函数
            仍有测试锁）；自选行自身判词 chip 不受影响 */}

        {snapshot?.rule_events && ruleFeedItems.length > 0 && (
          <section className="watch-panel watch-rule-feed" aria-label="自选规则提醒流">
            <header>
              <h2>规则提醒</h2>
              <span>
                {snapshot.rules_status
                  ? `启用${snapshot.rules_status.enabled} · 今日触发${snapshot.rules_status.fired_today}`
                  : `今日触发${ruleEvents.length}`}
              </span>
            </header>
            <div className="watch-rule-feed-list">
              {ruleFeedItems.map((item) =>
                item.kind === "group" ? (
                  <div key={`group-${item.rule_id}`} className={`watch-rule-feed-item group ${item.severity}`}>
                    <b>{item.rule_name} ×{item.count}</b>
                    <span>{item.codes.join(" · ")}</span>
                  </div>
                ) : (
                  <div key={`event-${item.event.id}`} className={`watch-rule-feed-item ${item.event.severity}`}>
                    <b>{item.event.name}</b>
                    <span>{item.event.rule_name}</span>
                    <small className="watch-rule-time">{dayjs(item.event.ts).format("HH:mm:ss")}</small>
                    {item.event.detail && <i>{item.event.detail}</i>}
                  </div>
                ),
              )}
            </div>
          </section>
        )}

        {healthStock && (
          <div data-export-ignore="true">
            <WatchHealthPanel stock={healthStock} onClose={() => setHealthStock(null)} />
          </div>
        )}

        {rulesStock && (
          <div data-export-ignore="true">
            <WatchRulesPanel
              stock={rulesStock}
              onClose={() => setRulesStock(null)}
              onSaved={() => {
                void refresh();
              }}
            />
          </div>
        )}

        <footer className="watch-footnote">
          <p>
            净入强度：占盘=主力净额÷流通市值（大小票可比）；占额=÷当日成交额。主力今二行为分钟级增量（新加自选先显示「采集中」攒 5/10 分钟基线）；超额=个股涨跌幅−所属板块涨跌幅。信号档：急拉/跳水=5分钟涨速±1%；封板票较当日峰值缩水≥40%提示防守（峰值≥0.5亿才盯）。
          </p>
          <p>
            均差列下方为分时T0(v3.1实验)：早盘三格局高抛/回补/深补 + 红盘&gt;62%逼空护筹免卖，全局播报条在盘中节奏页自动口播（播报开启时本页提示音自动静音防双响）；分钟流出灯只亮 15 分钟，资金流断供提醒只记在下方规则提醒流。
          </p>
          <p>
            名称行上为主名，下为代码与所属板块；板块列只留涨幅/超额。主线徽标表示该票行业属当前成线板块；「窗±X亿」为板块资金窗。规则提醒记录盯单规则触发，info 级只进流不出声。
          </p>
          <p>
            排序快捷键 1=信号、2=涨幅、3=涨速；竞价预演覆盖 9:15-9:30，9:25 后定型，口诀随环境点亮。增删自选仅限 Mac 本机，iPad 只读盯盘。
          </p>
        </footer>
      </main>
    </div>
  );
}
