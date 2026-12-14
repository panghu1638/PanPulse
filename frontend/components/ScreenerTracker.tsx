"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useRequestVersionGuard } from "./useRequestVersionGuard";
import dynamic from "next/dynamic";
import dayjs from "dayjs";
import RegimeRouteBand from "./market-heat/RegimeRouteBand";
import { Check, ChevronRight, Copy, Download, Plus } from "lucide-react";
import {
  listScreeners,
  listScreenerPicks, addScreenerPicks, deleteScreenerPick,
  getScreenerStats, refreshScreenerStats, addReviewPoolItem,
  getScreenersAttribution, getScreenerAttributionDetail,
  getScreenerScanStatus, getTodayOverview, getScreenerRegimeFit,
  type TodayOverviewItem, type RegimeFitItem,
} from "@/lib/api";
import type {
  Screener, ScreenerPick, ScreenerStats,
  ScreenerAttribution, ScreenerAttributionDetail, ScreenerChainStatus,
  ScreenerScanStatus,
} from "@/types";
import { buildScreenerText, buildDayCodesText, buildOverviewCodesText, sanitizeExportFileName } from "@/components/screenerExport";
import ShapeHunterPanel from "@/components/ShapeHunterPanel";
import BreadthSwitchPanel from "@/components/BreadthSwitchPanel";
import ScreenerCourtPanel from "@/components/ScreenerCourtPanel";
import { copyText } from "@/lib/clipboard";
import {
  pickStatus, buildDayGroups, STATUS_META, bestDayOf,
  sameFireSectors, sortPicksSameFireFirst, scanRunsSignature, staleScreeners,
  sortOverviewSmart, EVIDENCE_TIER_META,
  annotateOverviewSameFire, marketRegimeOfBenchPct, rankOverviewByRegime,
  bindChainStates, bindAttributionToStrategies,
  type ScreenerRegimeStatsMap,
  type PickStatus,
} from "@/components/screenerTrackerModel";

const ReactECharts = dynamic(
  () => import("echarts-for-react").then((mod) => mod.default),
  { ssr: false, loading: () => null },
);
import echartsCore, { CHART_THEME } from "@/lib/echartsCore";

type WindowKey = "7" | "30" | "all";

const WINDOWS: { key: WindowKey; label: string }[] = [
  { key: "30", label: "近 30 日" },
  { key: "all", label: "全部" },
];

const BENCHMARKS: { code: string; label: string }[] = [
  { code: "000300.SH", label: "沪深300" },
  { code: "000001.SH", label: "上证指数" },
  { code: "000905.SH", label: "中证500" },
  { code: "399006.SZ", label: "创业板指" },
  { code: "000852.SH", label: "中证1000" },
  { code: "399303.SZ", label: "国证2000" },
];

// 盘后调度链状态文案：错峰链(#2/#8/#11)与判词链(#12/#13/#17/#18)各自一句话
const CHAIN_STATE_TEXT: Record<string, string> = {
  starting: "调度器启动中",
  before_window: "未到调度窗口",
  waiting_bar: "等数据发布",
  probe_fallback: "指数晚到·降级先行",
  scanning: "扫描进行中",
  done: "今日已完成",
};

function chainTone(state: string): "ok" | "wait" | "info" | "idle" {
  if (state === "done" || state === "scanning") return "ok";
  if (state === "waiting_bar") return "wait";
  if (state === "probe_fallback") return "info";
  return "idle";
}

function chainText(chain: ScreenerChainStatus): string {
  const base = CHAIN_STATE_TEXT[chain.state] ?? chain.state;
  if (chain.state === "waiting_bar" && chain.probe_date) {
    return `${base}（最新到 ${chain.probe_date}）`;
  }
  return base;
}

const pct = (v: number | null | undefined, digits = 1) =>
  v == null ? "--" : `${v.toFixed(digits)}%`;
import { signed, toneClass as _toneClass } from "@/lib/format";

const toneClass = (v: number | null | undefined) => _toneClass(v) || "text-gray-600";

// 写剪贴板走共享 copyText（lib/clipboard：非安全上下文 execCommand 兜底）

// 行业筛选胶囊收纳线：超过先显 10 个，其余收进「更多」再展开（行业多的选股器不爆行）
const SECTOR_CAPSULE_LIMIT = 10;

export default function ScreenerTracker({
  reviewDate,
  onPickStock,
}: {
  reviewDate?: string;
  // 点击代码联动个股复盘（与财经快讯标的片同款通道；不传则代码不可点）
  onPickStock?: (tsCode: string, name: string) => void;
}) {
  const [screeners, setScreeners] = useState<Screener[]>([]);
  const [selectedId, setSelectedId] = useState<number | null>(null);
  const [date, setDate] = useState<string>(reviewDate || dayjs().format("YYYY-MM-DD"));
  const dateTouchedRef = useRef(Boolean(reviewDate));
  const [windowKey, setWindowKey] = useState<WindowKey>("all");
  const [relative, setRelative] = useState(true);
  const [picks, setPicks] = useState<ScreenerPick[]>([]);
  const [stats, setStats] = useState<ScreenerStats | null>(null);
  const [attributions, setAttributions] = useState<ScreenerAttribution[]>([]);
  const [attribDetail, setAttribDetail] = useState<ScreenerAttributionDetail | null>(null);
  const [rawCodes, setRawCodes] = useState("");
  const [note, setNote] = useState("");
  const [loading, setLoading] = useState(false);
  const [picksLoading, setPicksLoading] = useState(false);
  const [statsLoading, setStatsLoading] = useState(false);
  const [adding, setAdding] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [err, setErr] = useState("");
  const [msg, setMsg] = useState("");
  const [pooled, setPooled] = useState<Record<string, boolean>>({});
  const [sectorFilter, setSectorFilter] = useState("");
  const [sectorExpanded, setSectorExpanded] = useState(false);
  const [statusFilter, setStatusFilter] = useState<"" | "break" | "hit" | "active" | "settled">("");
  const [collapsedDays, setCollapsedDays] = useState<Record<string, boolean>>({});
  const [scanStatus, setScanStatus] = useState<ScreenerScanStatus | null>(null);
  const [scanTick, setScanTick] = useState(0);
  const scanRunsRef = useRef<string | null>(null);
  // 归因数据版本号：扫描/录入/删除/重算/增删选股器后 +1 触发两张归因表重拉。
  // 只靠 selectedId/windowKey 依赖不够——对「当前已选中」选股器的操作不换 id，
  // React 状态归并后 effect 不重跑，行业/策略分组表会一直显示旧数据
  const [attribTick, setAttribTick] = useState(0);
  // 今日候选总览（块4）：跨器按股票合并；多命中只作线索（策略可能共用数据源）
  const [overview, setOverview] = useState<TodayOverviewItem[] | null>(null);
  const [overviewLoading, setOverviewLoading] = useState(true);
  const [overviewDate, setOverviewDate] = useState<string | null>(null);
  const [overviewOpen, setOverviewOpen] = useState(false);
  const [overviewExpanded, setOverviewExpanded] = useState<Record<string, boolean>>({});
  // 证据分层排序（2026-10-02）：默认开——候选按「器分级×档位契合×已结算T+1战绩」
  // 分层靠前，纯呈现层不改出票；关掉即回到盘面感知序（10-02 契约2）
  const [smartSort, setSmartSort] = useState(true);
  const [attribLoading, setAttribLoading] = useState(true);
  const [attribDetailLoading, setAttribDetailLoading] = useState(false);
  const [poolAddingId, setPoolAddingId] = useState<string | null>(null);
  // 盘面适配榜（2026-10-02）：今日盘面×器证据卡——回答「今天该优先看哪些器」；
  // 与总览同批刷新（attribTick/scanTick），点击行即切器
  const [regimeFit, setRegimeFit] = useState<RegimeFitItem[] | null>(null);
  const [regimeFitMeta, setRegimeFitMeta] = useState<{ date: string | null; tag: string | null; benchPct: number | null }>({ date: null, tag: null, benchPct: null });
  const [regimeFitLoading, setRegimeFitLoading] = useState(true);
  const [regimeFitOpen, setRegimeFitOpen] = useState(false);
  // 2026-12-09 深度重构（做深不做大）：辅助观测与旧分叉口径面板统一收纳至底部折叠抽屉，首屏只留单源实证法庭
  const [auxLabOpen, setAuxLabOpen] = useState(false);

  // 跨器能力互通（10-02）：overview 统一富化与盘面感知排序。同火标记（跨全部
  // 器聚合）→ 链路状态对齐（scan-status 暂无每器 state 字段，字段就绪即生效）
  // → 器级兑现率绑定（/attribution 口径按 screener_id 对齐）→ 盘面感知排序
  // （regime_stats 四档口径，数据源=regime-fit 响应的结构化档切片）。
  // 证据排序开关（默认开）在其上再按证据分层重排，两层互不覆盖语义。
  const overviewRegimeStats = useMemo<ScreenerRegimeStatsMap>(() => {
    const stats: ScreenerRegimeStatsMap = {};
    const pct = regimeFitMeta.benchPct;
    if (pct == null) return stats;
    const regime = marketRegimeOfBenchPct(pct);
    for (const fit of regimeFit || []) {
      const slice = fit.evidence?.regime;
      if (!slice || slice.n <= 0 || slice.win == null) continue;
      // 后端 _stats_of 无均值列：avg 以中位数近似，仅作并列裁决
      stats[fit.screener_id] = { [regime]: { n: slice.n, win: slice.win, avg: slice.med ?? 0, med: slice.med ?? 0 } };
    }
    return stats;
  }, [regimeFit, regimeFitMeta.benchPct]);
  const overviewEnriched = useMemo(() => {
    let items = annotateOverviewSameFire(overview ?? []);
    if (scanStatus) {
      const chainRows = (scanStatus.screeners ?? [])
        .map((row) => ({ id: row.id, name: row.name, state: (row as { state?: string }).state ?? "" }))
        .filter((row) => row.state !== "");
      items = bindChainStates(items, { screeners: chainRows });
    }
    if (attributions.length > 0) items = bindAttributionToStrategies(items, attributions);
    const pct = regimeFitMeta.benchPct;
    if (pct != null) items = rankOverviewByRegime(items, marketRegimeOfBenchPct(pct), overviewRegimeStats);
    return items;
  }, [overview, scanStatus, attributions, regimeFitMeta.benchPct, overviewRegimeStats]);
  const overviewSorted = useMemo(
    () => (smartSort ? sortOverviewSmart(overviewEnriched) : overviewEnriched),
    [overviewEnriched, smartSort],
  );

  // 父页面行情日期异步落定后同步录入日；用户一旦手选日期，后续父日期变化不夺页。
  useEffect(() => {
    if (!dateTouchedRef.current && reviewDate) setDate(reviewDate);
  }, [reviewDate]);

  const activeScreeners = useMemo(() => screeners.filter((s) => !s.archived), [screeners]);
  const selected = useMemo(
    () => screeners.find((s) => s.id === selectedId) || null,
    [screeners, selectedId],
  );
  // 兜底对齐后端 ensure 默认 target_pct=10（曾写 5，与平台默认口径不一致）
  const target = selected?.target_pct ?? 10;
  const sectorOptions = useMemo(
    () => Array.from(new Set(picks.map((pick) => pick.sector).filter(Boolean))).sort(),
    [picks],
  );
  const statusCounts = useMemo(() => {
    const c: Record<PickStatus, number> = { pending: 0, break: 0, hit: 0, gain: 0, loss: 0, void: 0, nodata: 0 };
    for (const p of picks) c[pickStatus(p, target)] += 1;
    return c;
  }, [picks, target]);
  const visiblePicks = useMemo(() => {
    let list = sectorFilter ? picks.filter((pick) => pick.sector === sectorFilter) : picks;
    if (statusFilter === "break") list = list.filter((p) => pickStatus(p, target) === "break");
    else if (statusFilter === "hit") list = list.filter((p) => pickStatus(p, target) === "hit");
    else if (statusFilter === "active") list = list.filter((p) => !p.settled);
    else if (statusFilter === "settled") list = list.filter((p) => p.settled);
    return list;
  }, [picks, sectorFilter, statusFilter, target]);

  // 日批次分组：默认只展开最新一日，旧批次折叠；筛选激活时默认全展开（便于看到命中结果）
  const filtersActive = sectorFilter !== "" || statusFilter !== "";
  const pickGroups = useMemo(() => buildDayGroups(visiblePicks, target), [visiblePicks, target]);
  const latestPickDate = useMemo(
    () => pickGroups.reduce((max, g) => (g.date > max ? g.date : max), ""),
    [pickGroups],
  );
  const dayDefaultCollapsed = useCallback(
    (d: string) => (filtersActive ? false : d !== latestPickDate),
    [filtersActive, latestPickDate],
  );
  const allCollapsed = pickGroups.every((g) => collapsedDays[g.date] ?? dayDefaultCollapsed(g.date));
  const toggleDay = (d: string) =>
    setCollapsedDays((cur) => ({ ...cur, [d]: !(cur[d] ?? dayDefaultCollapsed(d)) }));
  const setAllDays = (collapsed: boolean) =>
    setCollapsedDays(Object.fromEntries(pickGroups.map((g) => [g.date, collapsed])));

  const reloadScreeners = useCallback(async () => {
    try {
      const list = await listScreeners(true);
      setScreeners(list);
      return list;
    } catch {
      setErr("选股器列表读取失败");
      return [];
    }
  }, []);

  const { begin, current, isLatest, invalidate } = useRequestVersionGuard();

  const reloadPicks = useCallback(async (sid: number) => {
    const context = current("screener");
    const request = begin("picks");
    setPicksLoading(true);
    try {
      const data = await listScreenerPicks(sid);
      if (!isLatest(context) || !isLatest(request)) return;
      setPicks(data);
    } catch {
      if (!isLatest(context) || !isLatest(request)) return;
      setErr("入选记录读取失败");
    } finally {
      if (isLatest(context) && isLatest(request)) setPicksLoading(false);
    }
  }, [begin, current, isLatest]);

  const reloadStats = useCallback(async (sid: number, w: WindowKey) => {
    const context = current("window");
    const request = begin("stats");
    setStatsLoading(true);
    try {
      const data = await getScreenerStats(sid, w);
      if (!isLatest(context) || !isLatest(request)) return;
      setStats(data);
    } catch (error) {
      if (!isLatest(context) || !isLatest(request)) return;
      setErr(error instanceof Error ? error.message : "强弱统计读取失败");
    } finally {
      if (isLatest(context) && isLatest(request)) setStatsLoading(false);
    }
  }, [begin, current, isLatest]);

  // 今日候选总览：用户操作（attribTick）与调度完成（scanTick）都重拉。
  useEffect(() => {
    const request = begin("overview");
    setOverviewLoading(true);
    void getTodayOverview()
      .then((data) => {
        if (!isLatest(request)) return;
        setOverview(data.items || []);
        setOverviewDate(data.date);
      })
      .catch(() => {
        if (!isLatest(request)) return;
        setOverview(null);
        setOverviewDate(null);
      })
      .finally(() => {
        if (isLatest(request)) setOverviewLoading(false);
      });
    return () => invalidate("overview");
  }, [attribTick, scanTick, begin, isLatest, invalidate]);

  useEffect(() => {
    void (async () => {
      setLoading(true);
      const list = await reloadScreeners();
      const first = list.find((s) => !s.archived);
      if (first) setSelectedId(first.id);
      setLoading(false);
    })();
  }, [reloadScreeners]);

  // 名单归属选股器，统计归属选股器及窗口；窗口切换不作废名单请求。
  useEffect(() => {
    begin("screener");
    setAdding(false);
    setErr("");
    setMsg("");
    return () => invalidate("screener");
  }, [selectedId, begin, invalidate]);

  useEffect(() => {
    begin("window");
    setRefreshing(false);
    return () => invalidate("window");
  }, [selectedId, windowKey, begin, invalidate]);

  // 换选股器才清筛选与旧名单；调度完成触发的重拉保留旧数据，只亮读取态。
  useEffect(() => {
    setSectorFilter("");
    setStatusFilter("");
    setSectorExpanded(false);
    setCollapsedDays({});
    setPoolAddingId(null);
    setPicks([]);
    setStats(null);
    if (!selectedId) {
      setPicksLoading(false);
      setStatsLoading(false);
    }
  }, [selectedId]);

  useEffect(() => {
    if (selectedId) void reloadPicks(selectedId);
  }, [selectedId, scanTick, reloadPicks]);

  useEffect(() => {
    if (selectedId) void reloadStats(selectedId, windowKey);
  }, [selectedId, windowKey, scanTick, reloadStats]);

  useEffect(() => {
    const request = begin("attribDetail");
    setAttribDetail(null);
    if (selectedId) {
      setAttribDetailLoading(true);
      void getScreenerAttributionDetail(selectedId, windowKey)
        .then((d) => {
          if (isLatest(request)) setAttribDetail(d);
        })
        .catch(() => {
          if (isLatest(request)) setAttribDetail(null);
        })
        .finally(() => {
          if (isLatest(request)) setAttribDetailLoading(false);
        });
    } else {
      setAttribDetail(null);
      setAttribDetailLoading(false);
    }
    return () => invalidate("attribDetail");
  }, [selectedId, windowKey, attribTick, scanTick, begin, isLatest, invalidate]);

  useEffect(() => {
    const request = begin("attributions");
    setAttribLoading(true);
    void getScreenersAttribution(windowKey)
      .then((data) => { if (isLatest(request)) setAttributions(data); })
      .catch(() => { if (isLatest(request)) setAttributions([]); })
      .finally(() => { if (isLatest(request)) setAttribLoading(false); });
    return () => invalidate("attributions");
  }, [windowKey, attribTick, scanTick, begin, isLatest, invalidate]);

  // 盘后调度链状态：60s轮询；last_runs 完成集合变化时提高 scanTick，
  // 让长开页面的候选/名单/统计/归因/适配榜同步跟进，而状态文案抖动不重复重拉。
  const reloadScanStatus = useCallback(async () => {
    const request = begin("scanStatus");
    try {
      const next = await getScreenerScanStatus();
      if (!isLatest(request)) return;
      const signature = scanRunsSignature(next);
      const previous = scanRunsRef.current;
      setScanStatus(next);
      if (previous !== null && previous !== signature) setScanTick((v) => v + 1);
      scanRunsRef.current = signature;
    } catch {
      if (!isLatest(request)) return;
      setScanStatus(null);
    }
  }, [begin, isLatest]);
  useEffect(() => {
    void reloadScanStatus();
    const timer = window.setInterval(() => void reloadScanStatus(), 60_000);
    const onVisibilityChange = () => {
      if (window.document.visibilityState === "visible") void reloadScanStatus();
    };
    window.document.addEventListener("visibilitychange", onVisibilityChange);
    return () => {
      window.clearInterval(timer);
      window.document.removeEventListener("visibilitychange", onVisibilityChange);
    };
  }, [reloadScanStatus]);

  // 盘面适配榜：与归因同批刷新（用户操作 attribTick + 调度完成 scanTick）
  useEffect(() => {
    const request = begin("regimeFit");
    setRegimeFitLoading(true);
    void getScreenerRegimeFit()
      .then((data) => {
        if (!isLatest(request)) return;
        setRegimeFit(data.items || []);
        setRegimeFitMeta({ date: data.date, tag: data.regime_tag, benchPct: data.bench_pct });
      })
      .catch(() => {
        if (!isLatest(request)) return;
        setRegimeFit(null);
      })
      .finally(() => {
        if (isLatest(request)) setRegimeFitLoading(false);
      });
    return () => invalidate("regimeFit");
  }, [attribTick, scanTick, begin, isLatest, invalidate]);

  // 成功提示条 4.5s 自动消退（错误常驻直到下一次操作）
  useEffect(() => {
    if (!msg) return;
    const t = window.setTimeout(() => setMsg(""), 4500);
    return () => window.clearTimeout(t);
  }, [msg]);

  const onAdd = async () => {
    if (!selectedId) return;
    const context = current("screener");
    const windowContext = current("window");
    const codes = Array.from(new Set((rawCodes.match(/\d{6}/g) || [])));
    if (codes.length === 0) {
      setErr("请输入六位股票代码");
      return;
    }
    setAdding(true);
    setErr("");
    setMsg("");
    try {
      await addScreenerPicks(selectedId, date, codes, note.trim());
      if (!isLatest(context)) return;
      setRawCodes("");
      setNote("");
      setCollapsedDays((cur) => ({ ...cur, [date]: false })); // 录入后自动展开该日批次
      await reloadPicks(selectedId);
      if (!isLatest(context)) return;
      if (isLatest(windowContext)) await reloadStats(selectedId, windowKey);
      if (!isLatest(context)) return;
      void reloadScreeners();          // chips 上的 pick_count 跟着变
      setAttribTick((v) => v + 1);     // 归因表重拉
      setMsg(`已录入 ${codes.length} 只入选`);
    } catch (error) {
      if (isLatest(context)) setErr((error as Error).message);
    } finally {
      if (isLatest(context)) setAdding(false);
    }
  };

  const onRemovePick = async (pick: ScreenerPick) => {
    if (!selectedId) return;
    const context = current("screener");
    const windowContext = current("window");
    invalidate("picks");
    setPicksLoading(false);
    setPicks((cur) => cur.filter((p) => p.id !== pick.id));
    try {
      await deleteScreenerPick(pick.id);
      if (!isLatest(context)) return;
      if (isLatest(windowContext)) await reloadStats(selectedId, windowKey);
      if (!isLatest(context)) return;
      void reloadScreeners();          // chips 上的 pick_count 跟着变
      setAttribTick((v) => v + 1);     // 归因表重拉
    } catch (error) {
      if (!isLatest(context)) return;
      setErr((error as Error).message);
      void reloadPicks(selectedId);
    }
  };

  const onAddToPool = async (pick: ScreenerPick) => {
    const context = current("screener");
    const symbol = pick.symbol.slice(0, 6);
    const poolDate = reviewDate || dayjs().format("YYYY-MM-DD");
    const pickId = String(pick.id);
    setPoolAddingId(pickId);
    setErr("");
    try {
      await addReviewPoolItem({ review_date: poolDate, symbol, name: pick.name || "" });
      if (!isLatest(context)) return;
      setPooled((cur) => ({ ...cur, [pickId]: true }));
      setMsg(`已把 ${pick.name || symbol} 加入 ${poolDate} 复盘池`);
    } catch (error) {
      if (isLatest(context)) setErr((error as Error).message);
    } finally {
      if (isLatest(context)) setPoolAddingId(null);
    }
  };

  const onRefresh = async () => {
    if (!selectedId) return;
    const context = current("window");
    const request = begin("stats");
    setRefreshing(true);
    setErr("");
    try {
      const fresh = await refreshScreenerStats(selectedId, windowKey);
      if (!isLatest(context) || !isLatest(request)) return;
      setStats(fresh);
      await reloadPicks(selectedId);
      if (!isLatest(context)) return;
      setAttribTick((v) => v + 1); // 重算改写结算数据，归因表同步重拉
      setMsg("已用最新行情重算");
    } catch (error) {
      if (isLatest(context) && isLatest(request)) setErr((error as Error).message);
    } finally {
      if (isLatest(context)) {
        setRefreshing(false);
        setStatsLoading(false);
      }
    }
  };

  const onExportText = () => {
    if (!selected) return;
    const content = buildScreenerText(visiblePicks);
    const blob = new Blob([`\uFEFF${content}`], { type: "text/plain;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = `选股跟踪_${sanitizeExportFileName(selected.name)}_${dayjs().format("YYYYMMDD_HHmm")}.txt`;
    document.body.appendChild(link);
    link.click();
    link.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 0);
    setMsg("股票数据 TXT 已导出");
  };

  // 复制最新批次全部六位代码（每行一个）：不受行业/状态筛选影响，「全部」指当日整批
  const dayCodes = useMemo(() => buildDayCodesText(picks), [picks]);
  const onCopyDayCodes = async () => {
    if (!dayCodes.count) return;
    setErr("");
    if (!(await copyText(dayCodes.codes))) {
      setErr("复制失败：浏览器未授权剪贴板，请手动选择复制");
      return;
    }
    setMsg(`已复制 ${dayCodes.date} 批次 ${dayCodes.count} 只代码（每行一个）`);
  };

  // 今日候选总览「复制代码」：跨器合并后的全部候选六位代码（每行一个）
  const overviewCodes = useMemo(() => buildOverviewCodesText(overview ?? []), [overview]);
  const onCopyOverviewCodes = async () => {
    if (!overviewCodes.count) return;
    setErr("");
    if (!(await copyText(overviewCodes.codes))) {
      setErr("复制失败：浏览器未授权剪贴板，请手动选择复制");
      return;
    }
    setMsg(`已复制 ${overviewDate || "今日"} 候选 ${overviewCodes.count} 只代码（每行一个）`);
  };

  const chartOption = useMemo(() => {
    const curve = relative ? stats?.curve_excess : stats?.curve;
    if (!curve || curve.length === 0) return null;
    const labels = curve.map((p) => `T+${p.day}(${p.sample})`);
    const retName = relative ? "平均超额%" : "平均涨幅%";
    const hasDisper = curve.some((p) => p.sample >= 2);
    const legendData = hasDisper ? [retName, "P75", "P25", "逐日胜率%"] : [retName, "逐日胜率%"];
    return {
      tooltip: { trigger: "axis" },
      legend: { data: legendData, top: 0, textStyle: { fontSize: 11 } },
      grid: { left: 52, right: 56, top: 36, bottom: 28 },
      xAxis: { type: "category", data: labels, boundaryGap: false },
      yAxis: [
        { type: "value", name: relative ? "超额%" : "涨幅%", axisLabel: { formatter: (v: number) => `${v}%` } },
        { type: "value", name: "胜率%", min: 0, max: 100, axisLabel: { formatter: (v: number) => `${v}%` } },
      ],
      series: [
        ...(hasDisper ? [{
          name: "P75",
          type: "line",
          smooth: true,
          symbol: "none",
          data: curve.map((p) => p.p75),
          lineStyle: { width: 1, type: "dotted", color: "#d1d5db" },
          itemStyle: { color: "#d1d5db" },
        }] : []),
        ...(hasDisper ? [{
          name: "P25",
          type: "line",
          smooth: true,
          symbol: "none",
          data: curve.map((p) => p.p25),
          lineStyle: { width: 1, type: "dotted", color: "#d1d5db" },
          areaStyle: { color: "rgba(209,213,219,0.12)", opacity: 0.5 },
          itemStyle: { color: "#d1d5db" },
        }] : []),
        {
          name: retName,
          type: "line",
          smooth: true,
          symbol: "circle",
          symbolSize: 6,
          data: curve.map((p) => p.avg_ret),
          lineStyle: { width: 2, color: "#0f766e" },
          itemStyle: { color: "#0f766e" },
          markLine: { silent: true, symbol: "none", data: [{ yAxis: 0 }] },
        },
        {
          name: "逐日胜率%",
          type: "line",
          yAxisIndex: 1,
          smooth: true,
          symbol: "circle",
          symbolSize: 6,
          data: curve.map((p) => p.win_rate),
          lineStyle: { width: 2, type: "dashed", color: "#b7791f" },
          itemStyle: { color: "#b7791f" },
        },
      ],
    };
  }, [stats, relative]);

  const benchName = stats?.benchmark_name
    || BENCHMARKS.find((b) => b.code === selected?.benchmark)?.label
    || "沪深300";
  const avgMax = relative ? stats?.avg_max_excess : stats?.avg_max_return;
  const avgEnd = relative ? stats?.avg_end_excess : stats?.avg_end_return;
  const avgNext = relative ? stats?.avg_next_excess : stats?.avg_next_day_return;
  // 胜率固定按超额>0（跑赢大盘），不受相对/绝对切换影响
  const winEnd = stats?.win_end_excess;
  const winMax = stats?.win_max_excess;
  const winNext = stats?.win_next_excess;
  // 达标率固定按绝对涨幅>=目标，因为 10% 就是涨 10%
  const hitEnd = stats?.hit_end;
  const hitMax = stats?.hit_max;
  const hitNext = stats?.hit_next;

  // 调度链状态条：盘中静默（未到窗口没信息量），盘后或等待期常驻
  const showChainStatus = useMemo(() => {
    if (!scanStatus) return false;
    const states = [scanStatus.signal_chain.state, scanStatus.decision_chain.state];
    if (states.some((s) => s === "waiting_bar" || s === "probe_fallback" || s === "scanning")) {
      return true;
    }
    return dayjs().hour() >= 15;
  }, [scanStatus]);
  const staleToday = useMemo(
    () => (scanStatus ? staleScreeners(scanStatus.screeners, scanStatus.today) : []),
    [scanStatus],
  );

  return (
    <div className="stk">
      {/* 顶部提示：成功为品牌色 toast（自动消退），错误为琥珀常驻条 */}
      {msg && !err && <div className="stk-toast" role="status">{msg}</div>}
      {err && <div className="stk-alert" role="alert">{err}</div>}

      {/* ── ① 顶部总控：标题 + 选股器chips + 调度状态 ── */}
      <section className="stk-panel stk-hero">
        <div className="stk-hero-head">
          <div className="stk-hero-copy">

            <h2 className="stk-title">选股跟踪 · 实证法庭</h2>
            <p className="stk-desc">单源统计内核裁判（扣成本 · 交易日聚类 · 多重检验 · 盘中路径损耗），样本未满硬锁结论</p>
          </div>
          <div className="stk-seg" role="tablist" aria-label="统计窗口">
            {WINDOWS.map((w) => (
              <button
                key={w.key}
                type="button"
                role="tab"
                aria-selected={windowKey === w.key}
                className={`stk-seg-btn ${windowKey === w.key ? "is-active" : ""}`}
                onClick={() => setWindowKey(w.key)}
              >
                {w.label}
              </button>
            ))}
          </div>
        </div>

        <div className="stk-chips" role="tablist" aria-label="选股器">
          {activeScreeners.map((s) => (
            <button
              key={s.id}
              type="button"
              role="tab"
              aria-selected={selectedId === s.id}
              className={`stk-chip ${selectedId === s.id ? "is-active" : ""}`}
              onClick={() => setSelectedId(s.id)}
              title={s.description || s.name}
            >
              <span className="stk-chip-no">{s.id}</span>
              <span className="stk-chip-name">{s.name}</span>
              {s.tier && (
                <span
                  className={`stk-chip-warn ${s.tier === "A" ? "text-red-700" : "text-gray-500"}`}
                  title={`准入分级（预注册）：A现役/B观察/C退役——${s.tier_label ?? ""}。晋降规则见 screener_tiers`}
                >
                  {s.tier}
                </span>
              )}
              {s.id === 14 && (
                <span className="stk-chip-warn" title="警示观察池（连板>2溢流）：反向指标，胜率越低越有效，不计入买入战绩">
                  警示·反向
                </span>
              )}
              <span className="stk-chip-count">{s.pick_count}</span>
            </button>
          ))}
          {activeScreeners.length === 0 && !loading && (
            <span className="stk-chip is-empty">暂无选股器</span>
          )}
        </div>

        {/* 盘后扫描已全自动：错峰链+判词链按日调度（下方状态条解释今天扫到哪），
            手动扫描按钮与调度重复，已移除；补扫历史日期走后端 /api/screeners/scan/* 端点 */}

        {showChainStatus && scanStatus && (
          <div className="stk-chain-status" role="status" aria-label="盘后调度链状态">
            {[
              { name: "错峰链", chain: scanStatus.signal_chain },
              { name: "判词链", chain: scanStatus.decision_chain },
            ].map(({ name, chain }) => (
              <span
                key={name}
                className={`stk-chain is-${chainTone(chain.state)}`}
                title={chain.reason || chain.state}
              >
                <i className="stk-chain-dot" aria-hidden />
                {name}：{chainText(chain)}
              </span>
            ))}
            {staleToday.length > 0 && (
              <span
                className="stk-chain-stale"
                title="今日还没有批次：等数据发布后自动补扫；门控拦截日零批次属正常设计"
              >
                今日尚无批次：{staleToday.map((s) => `#${s.id} ${s.name.split("·")[0]}`).join("　")}
              </span>
            )}
          </div>
        )}

      </section>

      {/* ── ② 单源实证法庭 & 当前器交易可执行性显微镜（2026-12-09 深度重构核心） ── */}
      <ScreenerCourtPanel
        selectedId={selectedId}
        onSelectScreener={setSelectedId}
        refreshKey={attribTick}
      />

      {/* ── 今日候选总览（块4）：跨器按股票合并，默认收起 ── */}
      <section className="stk-panel">
        <div className="stk-ov-head">
          <button
            type="button"
            className="stk-day-head"
            aria-expanded={overviewOpen}
            onClick={() => setOverviewOpen((v) => !v)}
            title="全部选股器当日候选按股票合并：减少来回切换；多策略命中只作线索"
          >
            <ChevronRight size={14} className={`stk-day-chevron ${overviewOpen ? "is-open" : ""}`} aria-hidden="true" />
            <span className="stk-day-head-date"><span>今日候选总览</span></span>
            <span className="stk-day-head-stats">
              <span><b>{overviewLoading ? "—" : overview?.length ?? 0}</b> 只</span>
              <span>{overviewDate || "—"}</span>
              <span className="stk-cap-meta">跨器合并 · 未结算可买票</span>
            </span>
          </button>
          <button
            type="button"
            className={`stk-btn-ghost stk-ov-copy`}
            aria-pressed={smartSort}
            onClick={() => setSmartSort((v) => !v)}
            title={smartSort
              ? "当前按证据分层排序（强→正→弱；层内按器分级、多器命中线索）——只排证据不构成买卖指令，点按回到注册序"
              : "当前按选股器注册序排列，点开启证据分层排序（强→正→弱）"}
          >
            {smartSort ? "证据排序 开" : "证据排序 关"}
          </button>
          <button
            type="button"
            className="stk-btn-ghost stk-ov-copy"
            onClick={() => void onCopyOverviewCodes()}
            disabled={overviewLoading || overviewCodes.count === 0}
            title={overviewCodes.count === 0
              ? "当日暂无候选"
              : `复制 ${overviewDate || "今日"} 全部 ${overviewCodes.count} 只候选六位代码（每行一个，跨器合并去重后）`}
          >
            <Copy size={13} aria-hidden="true" />
            复制代码
          </button>
        </div>
        {overviewOpen && (
          <div className="stk-overview">
            <p className="stk-footnote">
              多策略命中只作线索——几套策略可能使用同一份资金或板块数据，不能简单理解为「命中越多，胜率越高」；证据分层=器分级×信号日行情档×已结算 T+1 战绩（n&lt;30 明示样本不足），仅排序观察非买卖指令；点击代码进个股复盘。
            </p>
            {overviewLoading || (overviewSorted?.length ?? 0) === 0 ? (
              <div className="stk-empty">{overviewLoading ? "正在读取今日候选..." : "暂无候选（当日各器未出票或均已了结）"}</div>
            ) : (
              overviewSorted!.map((it) => {
                const thesis = it.strategies.find((x) => x.thesis?.status)?.thesis ?? null;
                const multi = it.strategies.length > 1;
                const open = !!overviewExpanded[it.symbol];
                return (
                  <div key={it.symbol} className="stk-ov-row">
                    <div className="stk-ov-line">
                      {onPickStock ? (
                        <button type="button" className="stk-mono stk-pick-symbol stk-pick-link" onClick={() => onPickStock(it.symbol, it.name)}>
                          {it.symbol} ↗
                        </button>
                      ) : (
                        <span className="stk-mono">{it.symbol}</span>
                      )}
                      <span className="stk-pick-name">{it.name}</span>
                      {it.evidence_tier && (
                        <span
                          className={`stk-tag ${EVIDENCE_TIER_META[it.evidence_tier as "strong" | "positive" | "weak"]?.cls ?? ""}`}
                          title={`证据分层：${it.evidence_note || "—"}。口径：器分级×信号档切片×现行代 T+1 超额战绩（与盘面路由 T+2 终局口径分裂待拍板，已各自标注）；多器命中不加分；仅排序非指令`}
                        >
                          {EVIDENCE_TIER_META[it.evidence_tier as "strong" | "positive" | "weak"]?.label ?? it.evidence_tier}·T+1
                        </span>
                      )}
                      {it.redline && (
                        <span className="stk-tag text-red-700 font-semibold" title="红线风险：累计涨幅距调控红线≤15%（10日100%/30日200%）——流动性风险信号，证据层已降层">
                          红线⚠
                        </span>
                      )}
                      {it.sector && <span className="stk-tag">{it.sector}</span>}
                      {it.signals?.same_fire && (
                        <span
                          className="stk-tag text-amber-700 font-semibold"
                          title={`跨器同火：同行业（${it.sector}）今日候选 ≥${it.signals.same_fire_count} 只——跨全部选股器聚合（9/16 实证 同火50% vs 独火32% 胜率）；仅呈现分层不构成买卖指令`}
                        >
                          同火{it.signals.same_fire_count > 2 ? `×${it.signals.same_fire_count}` : ""}
                        </span>
                      )}
                      <span className={`stk-ov-strats ${multi ? "is-multi" : ""}`}>
                        {it.strategies.map((st) => (
                          <span
                            key={st.screener_id}
                            className={`stk-tag ${st.tier === "A" ? "text-red-700 font-semibold" : ""}`}
                            title={[
                              st.note,
                              st.evidence ? `${st.evidence.strength_label}·${st.evidence.chip}` : "",
                              st.win_end_excess != null ? `兑现率（到期超额胜率）${st.win_end_excess}% · 到期超额均值 ${st.avg_end_excess ?? "--"}%——/attribution 口径与本器同源，仅观察非指令` : "",
                            ].filter(Boolean).join("\n")}
                          >
                            {st.tier ? `${st.tier}·` : ""}{st.screener_name}
                          </span>
                        ))}
                      </span>
                      {thesis && (
                        <span className={`stk-tag ${
                          thesis.status === "条件失效" ? "text-red-600"
                          : thesis.status === "走弱" ? "text-amber-700"
                          : thesis.status === "符合预期" ? "text-green-700" : ""
                        }`} title={`入选条件跟踪：${thesis.detail || thesis.status}（仅观察非指令）`}>
                          {thesis.status}
                        </span>
                      )}
                      {it.latest_cum != null && (
                        <span className={`stk-mono ${toneClass(it.latest_cum)}`}>{signed(it.latest_cum)}</span>
                      )}
                      {multi && (
                        <button type="button" className="stk-btn-ghost" onClick={() => setOverviewExpanded((cur) => ({ ...cur, [it.symbol]: !cur[it.symbol] }))}>
                          {open ? "收起证据" : `证据 ×${it.strategies.length}`}
                        </button>
                      )}
                    </div>
                    {open && (
                      <div className="stk-ov-evidence">
                        {it.strategies.map((st) => (
                          <div key={st.screener_id} className="stk-ov-ev">
                            <span className={`stk-tag ${st.tier === "A" ? "text-red-700 font-semibold" : ""}`}>
                              {st.tier ? `${st.tier}·` : ""}{st.screener_name}
                            </span>
                            {st.evidence && (
                              <span className={`stk-cap-meta ${EVIDENCE_TIER_META[st.evidence.strength as "strong" | "positive" | "weak"]?.cls ?? ""}`}>
                                {st.evidence.strength_label} · {st.evidence.chip}
                              </span>
                            )}
                            {st.redline && <span className="stk-tag text-red-700">红线⚠</span>}
                            <span className="stk-cap-meta">{st.note}</span>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                );
              })
            )}
          </div>
        )}
      </section>

      {!selected ? (
        <section className="stk-panel">
          <div className="stk-empty stk-empty-lg">
            {loading ? "加载中..." : "请先选择一个选股器，再开始录入每日入选。"}
          </div>
        </section>
      ) : (
        <>
          {/* ── ② 当前选股器说明书条 ── */}
          <div className="stk-cap">
            <span className="stk-cap-no">{selected.id}</span>
            <div className="stk-cap-body">
              <div className="stk-cap-name">
                {selected.name}
                <span className="stk-cap-meta">观察{selected.hold_days}天 · 达标{selected.target_pct}% · 基准{benchName} · {date}</span>
                <button
                  type="button"
                  className="stk-btn-ghost stk-cap-export"
                  onClick={onExportText}
                  disabled={picksLoading || visiblePicks.length === 0}
                  title={picksLoading ? "正在读取入选记录..." : visiblePicks.length === 0 ? "当前没有股票数据" : "导出当前股票数据为 TXT"}
                >
                  <Download size={13} aria-hidden="true" />
                  导出 TXT
                </button>
                <button
                  type="button"
                  className="stk-btn-ghost"
                  onClick={() => void onCopyDayCodes()}
                  disabled={picksLoading || dayCodes.count === 0}
                  title={picksLoading || dayCodes.count === 0
                    ? picksLoading ? "正在读取入选记录..." : "还没有入选记录"
                    : `复制 ${dayCodes.date} 批次全部 ${dayCodes.count} 只六位代码（每行一个，不受筛选影响）`}
                >
                  <Copy size={13} aria-hidden="true" />
                  复制当日代码
                </button>
              </div>
              {selected.description && (
                <p className="stk-cap-text">{selected.description}</p>
              )}
            </div>
          </div>

          {/* ── ③ 战绩统计（≥1281px 收进右侧 sticky 侧栏，窄屏排在每日入选之后） ── */}
          <section className="stk-panel stk-panel-stats">
            <div className="stk-panel-head">
              <div>

                <h3 className="stk-subtitle">入选后几天强弱</h3>
              </div>
              <div className="stk-panel-tools">
                <div className="stk-seg" role="tablist" aria-label="收益口径">
                  <button type="button" role="tab" aria-selected={relative} className={`stk-seg-btn ${relative ? "is-active" : ""}`} onClick={() => setRelative(true)}>
                    相对（扣{benchName}）
                  </button>
                  <button type="button" role="tab" aria-selected={!relative} className={`stk-seg-btn ${!relative ? "is-active" : ""}`} onClick={() => setRelative(false)}>
                    绝对涨幅
                  </button>
                </div>
                <button
                  type="button"
                  className="stk-btn-ghost"
                  onClick={() => void onRefresh()}
                  disabled={!selectedId || refreshing}
                  title="对全部入选用最新行情强制重算（含已结算）；「数据缺失」的票靠它治愈"
                >
                  {refreshing ? "重算中" : "刷新统计"}
                </button>
              </div>
            </div>

            <div className="stk-panel-body">
              <div className="stk-metrics">
                <Metric label={relative ? "平均最大超额" : "平均最大涨幅"} value={signed(avgMax)} tone={toneClass(avgMax)} />
                <Metric label={relative ? `平均到期(T+${selected.hold_days})` : `到期涨幅(T+${selected.hold_days})`} value={signed(avgEnd)} tone={toneClass(avgEnd)} />
                {relative && stats?.avg_end_excess_by_day != null && (
                  <Metric
                    label={`日均到期(${stats.days_in_day_avg ?? "—"}日)`}
                    value={signed(stats.avg_end_excess_by_day)}
                    tone={toneClass(stats.avg_end_excess_by_day)}
                  />
                )}
                {stats?.avg_max_drawdown != null && (
                  <Metric label="平均最大回撤" value={signed(stats.avg_max_drawdown)} tone={stats.avg_max_drawdown < -5 ? "text-red-600" : ""} />
                )}
                <Metric label={relative ? "中位数到期" : "中位到期涨幅"} value={signed(relative ? stats?.median_end_excess : stats?.median_end_return)} tone={toneClass(relative ? stats?.median_end_excess : stats?.median_end_return)} />
                <Metric label={relative ? "平均次日(T+1)" : "次日涨幅(T+1)"} value={signed(avgNext)} tone={toneClass(avgNext)} />
                <Metric label="最佳退出" value={stats?.best_exit_day ? `T+${stats.best_exit_day}` : "—"} tone="text-gray-600" />
                {stats?.avg_day2_margin != null && (
                  <Metric
                    label="第2日边际(T+2−T+1)"
                    value={signed(stats.avg_day2_margin)}
                    tone={toneClass(stats.avg_day2_margin)}
                  />
                )}
              </div>

              <div className="stk-rates">
                <RateBar label="次日 T+1" desc="反馈最快" win={winNext} hit={hitNext} />
                <RateBar label="期内最高" desc="持有期间摸到过的最高" win={winMax} hit={hitMax} />
                <RateBar label={`到期 T+${selected.hold_days}`} desc="持有到观察终点" win={winEnd} hit={hitEnd} />
              </div>

              {chartOption ? (
                <div className="stk-chart">
                  <ReactECharts echarts={echartsCore} theme={CHART_THEME} option={chartOption} style={{ height: "100%", width: "100%" }} notMerge lazyUpdate />
                </div>
              ) : (
                <div className="stk-empty">{statsLoading ? "正在读取统计..." : "还没有可统计的入选，录入后次日开始出强弱曲线"}</div>
              )}

              {(stats?.by_regime?.length ?? 0) > 0 && (
                <div className="stk-regime-row" title="信号日市场姿态（判词 posture_class）分组：回答「这套策略适合什么行情」——上涨/震荡/退潮阶段分别看">
                  <span className="lbl">环境分组</span>
                  {stats!.by_regime!.map((g) => (
                    <span key={g.regime} className="stk-regime-cell">
                      {g.regime} <b>{g.n}</b>只
                      {g.win_rate != null && <span className={g.win_rate >= 50 ? "text-green-700" : "text-red-600"}> {g.win_rate}%</span>}
                      {g.avg_end != null && <span className={toneClass(g.avg_end)}> {signed(g.avg_end)}</span>}
                    </span>
                  ))}
                </div>
              )}
              <p className="stk-footnote">
                胜率=跑赢{benchName}（超额&gt;0）；达标率=绝对涨幅≥{selected.target_pct}%；口径：T+1开盘买入 → T+N收盘卖出；已结算 {stats?.settled_picks ?? 0} / {stats?.total_picks ?? 0}{stats?.legacy_excluded ? `；旧参数样本 ${stats.legacy_excluded} 只已剔除（批次明细仍可见）` : ""}{stats?.shadow_excluded ? `；影子票 ${stats.shadow_excluded} 只已剔除（防守日冻结段样本，批次明细带「影子票」标记）` : ""}
              </p>
            </div>
          </section>

          {/* ── ④ 每日入选（主工作区，紧跟说明书条） ── */}
          <section className="stk-panel stk-panel-picks">
            <div className="stk-panel-head">
              <div>

                <h3 className="stk-subtitle">每日入选</h3>
              </div>
              <div className="stk-panel-tools">
                <div className="stk-chiprow" aria-label="按状态筛选">
                  {([
                    ["", "全部"],
                    ["break", `破位 ${statusCounts.break}`],
                    ["hit", `达标 ${statusCounts.hit}`],
                    ["active", "进行中"],
                    ["settled", "已结算"],
                  ] as const).map(([key, label]) => (
                    <button
                      key={key || "all"}
                      type="button"
                      className={`stk-filter ${statusFilter === key ? "is-active" : ""}`}
                      aria-pressed={statusFilter === key}
                      onClick={() => { setStatusFilter(key as typeof statusFilter); setCollapsedDays({}); }}
                    >
                      {label}
                    </button>
                  ))}
                </div>
              </div>
            </div>

            {/* 行业筛选点击胶囊（原 select 下拉按点击非下拉规则移除）：
                超过收纳线先显前 N 个，其余收进「更多」，防几十个行业爆行 */}
            {sectorOptions.length > 0 && (
              <div className="stk-chiprow stk-sector-row" aria-label="按行业筛选">
                <button
                  type="button"
                  className={`stk-filter ${sectorFilter === "" ? "is-active" : ""}`}
                  aria-pressed={sectorFilter === ""}
                  onClick={() => { setSectorFilter(""); setCollapsedDays({}); }}
                >
                  全部行业
                </button>
                {(sectorExpanded ? sectorOptions : sectorOptions.slice(0, SECTOR_CAPSULE_LIMIT)).map((sector) => (
                  <button
                    key={sector}
                    type="button"
                    className={`stk-filter ${sectorFilter === sector ? "is-active" : ""}`}
                    aria-pressed={sectorFilter === sector}
                    onClick={() => { setSectorFilter(sector); setCollapsedDays({}); }}
                  >
                    {sector}
                  </button>
                ))}
                {sectorOptions.length > SECTOR_CAPSULE_LIMIT && (
                  <button
                    type="button"
                    className="stk-filter stk-sector-more"
                    aria-expanded={sectorExpanded}
                    onClick={() => setSectorExpanded((v) => !v)}
                  >
                    {sectorExpanded ? "收起" : `更多 ${sectorOptions.length - SECTOR_CAPSULE_LIMIT}`}
                  </button>
                )}
              </div>
            )}

            <div className="stk-entry">
              <input
                type="date"
                aria-label="录入选股交易日"
                max={dayjs().format("YYYY-MM-DD")}
                className="date-input stk-entry-date"
                value={date}
                onChange={(e) => {
                  dateTouchedRef.current = true;
                  setDate(e.target.value);
                }}
              />
              <input
                className="input stk-entry-codes"
                value={rawCodes}
                onChange={(e) => setRawCodes(e.target.value)}
                onKeyDown={(e) => e.key === "Enter" && void onAdd()}
                placeholder="输入多个六位股票代码，空格/换行分隔"
                aria-label="批量录入选股代码"
              />
              <input
                className="input stk-entry-note"
                value={note}
                onChange={(e) => setNote(e.target.value)}
                onKeyDown={(e) => e.key === "Enter" && void onAdd()}
                placeholder="备注（可选，例如：分歧日 / 弱转强）"
              />
              <button type="button" className="stk-btn-primary stk-entry-add" onClick={() => void onAdd()} disabled={adding}>
                {adding ? "录入中..." : "录入"}
              </button>
            </div>

            <div>
              {picks.length > 0 && (
                <div className="stk-pick-summary">
                  <span>共 <b>{picks.length}</b> 只</span>
                  <span>破位 <b className="text-red-600">{statusCounts.break}</b> · {pct((statusCounts.break / picks.length) * 100)}</span>
                  <span>已达标 <b className="text-amber-700">{statusCounts.hit}</b></span>
                  <span>浮盈 <b className="text-red-600">{statusCounts.gain}</b></span>
                  <span>浮亏 <b className="text-green-600">{statusCounts.loss}</b></span>
                  <span>待次日 {statusCounts.pending}</span>
                  {statusCounts.void > 0 && (
                    <span className="text-purple-700" title="T+1 一字封死买不进，按铁律作废不计战绩">一字未买 {statusCounts.void}</span>
                  )}
                  {statusCounts.nodata > 0 && (
                    <span className="text-gray-700" title="已满观察期但逐日收益缺失（评估未落库），点「刷新统计」强制重算">数据缺失 {statusCounts.nodata}</span>
                  )}
                  {pickGroups.length > 0 && (
                    <button
                      type="button"
                      className="stk-btn-ghost stk-day-toggle-all"
                      onClick={() => setAllDays(!allCollapsed)}
                    >
                      {allCollapsed ? "展开全部" : "收起全部"}
                    </button>
                  )}
                </div>
              )}
              {visiblePicks.length === 0 ? (
                <div className="stk-empty">{picksLoading ? "正在读取入选记录..." : picks.length === 0 ? "还没有入选记录" : "当前筛选无记录"}</div>
              ) : (
                <div className="stk-picks">
                  {pickGroups.map((g) => {
                    const open = !(collapsedDays[g.date] ?? dayDefaultCollapsed(g.date));
                    return (
                      <div key={g.date} className="stk-day-group">
                        <button
                          type="button"
                          className="stk-day-head"
                          aria-expanded={open}
                          title={open ? "收起当日明细" : "展开当日明细"}
                          onClick={() => toggleDay(g.date)}
                        >
                          <ChevronRight size={14} className={`stk-day-chevron ${open ? "is-open" : ""}`} aria-hidden="true" />
                          <span className="stk-day-head-date">
                            <span className="stk-mono">{g.date}</span>
                            <span className="stk-day-head-week">{g.week}</span>
                          </span>
                          <span className="stk-day-head-stats">
                            <span><b>{g.items.length}</b> 只</span>
                            {g.items[0]?.regime_badge && (
                              <span
                                className="stk-regime-badge"
                                title="信号日行情档（沪深300四档）×本器该档现行代战绩——信息层标注，n<30明示样本不足不据此弃票"
                              >
                                {g.items[0].regime_badge}
                              </span>
                            )}
                            {g.items.some((i) => (i as { sample_kind?: string }).sample_kind === "rebuilt") && (
                              <span className="text-purple-700" title="补扫/周末重放历史日的重建样本——非实时扫描，战绩解读须独立看待">重建样本</span>
                            )}
                            {g.counts.break > 0 && <span className="text-red-600">破位 <b>{g.counts.break}</b></span>}
                            {g.counts.hit > 0 && <span className="text-amber-700">达标 <b>{g.counts.hit}</b> · {pct((g.counts.hit / g.countableCount) * 100)}</span>}
                            {g.counts.gain > 0 && <span className="text-red-600">浮盈 <b>{g.counts.gain}</b></span>}
                            {g.counts.loss > 0 && <span className="text-green-600">浮亏 <b>{g.counts.loss}</b></span>}
                            {g.counts.pending > 0 && <span>待次日 <b>{g.counts.pending}</b></span>}
                            {g.counts.void > 0 && (
                              <span className="text-purple-700" title="T+1 一字封死买不进，按铁律作废不计战绩">
                                一字未买 <b>{g.counts.void}</b>
                              </span>
                            )}
                            {g.counts.nodata > 0 && (
                              <span className="text-gray-700" title="已满观察期但逐日收益缺失，点「刷新统计」强制重算">
                                数据缺失 <b>{g.counts.nodata}</b>
                              </span>
                            )}
                          </span>
                          <span className="stk-day-head-result">
                            <span className="lbl">已结算 {g.settledCount}/{g.countableCount}</span>
                            {g.avgEnd != null && (
                              <span><span className="lbl">平均累计</span> <span className={toneClass(g.avgEnd)}>{signed(g.avgEnd)}</span></span>
                            )}
                            {g.avgExcess != null && (
                              <span><span className="lbl">平均超额</span> <span className={toneClass(g.avgExcess)}>{signed(g.avgExcess)}</span></span>
                            )}
                            {g.avgNextExcess != null && (
                              <span title="T+1 退出对照：次日收盘卖出的批次平均超额。家族普遍第 2 持有日吐回（9/22 审查：除#17外 T+1 均值全好于终局），两数并列摆桌面供「拿到次日就走」自行权衡">
                                <span className="lbl">T+1超额</span> <span className={toneClass(g.avgNextExcess)}>{signed(g.avgNextExcess)}</span>
                              </span>
                            )}
                          </span>
                        </button>
                        {open && (() => {
                          // 行业同火（B2，2026-09-22；10-02 契约拆 #23 硬门全器生效）：
                          // 同行业当日确认≥2 只置顶+徽标，仅呈现分层不改出票
                          const fire = sameFireSectors(g.items);
                          const ordered = fire ? sortPicksSameFireFirst(g.items) : g.items;
                          return (
                        <div className="stk-day-body">
                            {ordered.map((p) => {
                              const st = pickStatus(p, target);
                              const meta = STATUS_META[st];
                              const best = bestDayOf(p);
                              const days = p.day_returns || [];
                              return (
                                <div key={p.id} className={`stk-pick ${p.unbuyable ? "is-void" : ""}`}>
                                  <div className="stk-pick-date">
                                    {onPickStock ? (
                                      <button
                                        type="button"
                                        className="stk-mono stk-pick-symbol stk-pick-link"
                                        onClick={() => onPickStock(p.symbol, p.name || "")}
                                        title={`${p.name || p.symbol}（${p.symbol}）· 点击进个股复盘工作区`}
                                      >
                                        {p.symbol} ↗
                                      </button>
                                    ) : (
                                      <span className="stk-mono stk-pick-symbol">{p.symbol}</span>
                                    )}
                                  </div>
                                  <div className="stk-pick-main">
                                    <div className="stk-pick-titlerow">
                                      <span className="stk-pick-name">{p.name || p.symbol}</span>
                                      <span className={`stk-status ${meta.text}`}>
                                        <span className="stk-status-dot" style={{ background: meta.dot }} />
                                        {meta.label}
                                      </span>
                                      {p.thesis && (
                                        <span
                                          className={`stk-tag ${
                                            p.thesis.status === "条件失效" ? "text-red-600"
                                            : p.thesis.status === "走弱" ? "text-amber-700"
                                            : p.thesis.status === "符合预期" ? "text-green-700" : ""
                                          }`}
                                          title={`入选条件跟踪（入选时预注册，盘后判定）：${p.thesis.detail || p.thesis.status}——仅观察不构成买卖指令`}
                                        >
                                          {p.thesis.status}
                                        </span>
                                      )}
                                      {p.sector && (
                                        <span className={`stk-tag ${fire?.has(p.sector.trim()) ? "text-amber-700 font-semibold" : ""}`}>
                                          {p.sector}
                                        </span>
                                      )}
                                      {fire?.has((p.sector ?? "").trim()) && (
                                        <span
                                          className="stk-tag text-amber-700"
                                          title="行业同火：同行业当日确认≥2只（9/16 实证 同火50% vs 独火32% 胜率）——仅呈现分层，不构成买卖指令"
                                        >
                                          同火
                                        </span>
                                      )}
                                      {(p.note || "").startsWith("影子·") && (
                                        <span
                                          className="stk-tag text-purple-700"
                                          title="影子票：防守日姿态闸冻结段照常出票攒样本——结算照常、主口径战绩剔除，不构成买入建议"
                                        >
                                          影子票
                                        </span>
                                      )}
                                      {(p.cross_hits?.length ?? 0) > 0 && (
                                        <span
                                          className="stk-tag text-blue-700"
                                          title={`同票当日他器命中（器间交互线索，不加分）：${p.cross_hits!.map((h) => `${h.tier}·${h.name}${h.shadow ? "（影子）" : ""}`).join("、")}`}
                                        >
                                          亦中 {p.cross_hits!.map((h) => `#${h.screener_id}`).join(" ")}
                                        </span>
                                      )}
                                      {p.redline && (
                                        <span
                                          className="stk-tag text-red-700 font-semibold"
                                          title="红线预警：累计涨幅距调控红线≤15%（10日100%/30日200%）——重点监控组合拳风险，看高标必算红线距离"
                                        >
                                          红线⚠
                                        </span>
                                      )}
                                      {p.settled && <span className="stk-tag-muted">已结算</span>}
                                      <span
                                        className="stk-mono stk-pick-entry"
                                        title="基准价口径：录入时=信号日收盘；首次评估后自动更新为 T+1 开盘买入价（战绩统计按此口径）"
                                      >
                                        基准 {p.entry_close ?? "--"}
                                      </span>
                                    </div>
                                    <div className="stk-pick-days">
                                      {days.length === 0 ? (
                                        p.unbuyable ? (
                                          <span className="stk-day-chip is-void">T+1 一字封死 · 买不进 · 不计战绩</span>
                                        ) : st === "nodata" ? (
                                          <span className="stk-day-chip is-empty" title="已满观察期但逐日收益缺失，点「刷新统计」强制重算可治愈">已结算 · 收益数据缺失</span>
                                        ) : (
                                          <span className="stk-day-chip is-pending">待次日行情</span>
                                        )
                                      ) : (
                                        days.map((r, i) => (
                                          r == null ? (
                                            <span
                                              key={i}
                                              className="stk-day-chip is-empty"
                                              title="该交易日停牌/缺行情：位置保留不压缩，后续日不顺延顶替"
                                            >
                                              T+{i + 1} 缺价
                                            </span>
                                          ) : (
                                            <span key={i} className={`stk-day-chip ${r > 0 ? "is-up" : r < 0 ? "is-down" : "is-flat"}`}>
                                              T+{i + 1} {signed(r)}
                                            </span>
                                          )
                                        ))
                                      )}
                                      {st !== "void" && st !== "nodata" && Array.from({ length: Math.max(0, selected.hold_days - days.length) }, (_, i) => (
                                        <span key={`empty${i}`} className="stk-day-chip is-empty">
                                          T+{days.length + i + 1}
                                        </span>
                                      ))}
                                      {p.available_days > 0 && (
                                        <span className={`stk-pick-cum ${toneClass(p.end_return_pct)}`}>
                                          累计 {signed(p.end_return_pct)}
                                          <em>最大 {signed(p.max_return_pct)}</em>
                                          {best != null && best > 0 && <em>最佳 T+{best}</em>}
                                        </span>
                                      )}
                                    </div>
                                    {p.note && <div className="stk-pick-note">{p.note}</div>}
                                  </div>
                                  <div className="stk-pick-actions">
                                    <button
                                      type="button"
                                      className={`stk-icon-btn ${pooled[String(p.id)] ? "is-done" : ""}`}
                                      onClick={() => void onAddToPool(p)}
                                      disabled={!!pooled[String(p.id)] || poolAddingId === String(p.id)}
                                      title={pooled[String(p.id)] ? "已加入今日复盘池" : poolAddingId === String(p.id) ? "正在加入复盘池..." : "加入复盘池（个股复盘页）"}
                                      aria-label={`${p.name || p.symbol}加入复盘池`}
                                    >
                                      {pooled[String(p.id)] ? <Check size={13} aria-hidden="true" /> : <Plus size={13} aria-hidden="true" />}
                                    </button>
                                    <button type="button" className="stk-icon-btn is-danger" onClick={() => void onRemovePick(p)} aria-label={`删除${p.name || p.symbol}`} title="删除该入选">
                                      ×
                                    </button>
                                  </div>
                                </div>
                              );
                            })}
                          </div>
                          );
                        })()}
                      </div>
                    );
                  })}
                </div>
              )}
            </div>
          </section>

          {/* ── ⑤ 辅助观测与实验室（默认折叠收纳，避免多套旧口径与主法庭打架） ── */}
          <section className="stk-panel stk-panel-lab-drawer">
            <div className="stk-ov-head">
              <button
                type="button"
                className="stk-day-head"
                aria-expanded={auxLabOpen}
                onClick={() => setAuxLabOpen((v) => !v)}
                title="收纳盘面路由、沪深300四档适配、宽度开关、行业/策略归因与形态猎人实验面板（仅辅助观测，裁决以上方单源实证法庭为准）"
              >
                <ChevronRight size={14} className={`stk-day-chevron ${auxLabOpen ? "is-open" : ""}`} aria-hidden="true" />
                <span className="stk-day-head-date"><span>辅助观测与实验室</span></span>
                <span className="stk-day-head-stats">
                  <span className="stk-cap-meta">盘面路由 · 器适配 · 宽度开关 · 行业归因 · 形态猎人（非单源裁决）</span>
                </span>
              </button>
            </div>
            {auxLabOpen && (
              <div className="stk-lab-body">
                <RegimeRouteBand date={date} />

                <div className="stk-lab-subpanel">
                  <button
                    type="button"
                    className="stk-day-head"
                    aria-expanded={regimeFitOpen}
                    onClick={() => setRegimeFitOpen((v) => !v)}
                  >
                    <ChevronRight size={14} className={`stk-day-chevron ${regimeFitOpen ? "is-open" : ""}`} aria-hidden="true" />
                    <span className="stk-day-head-date"><span>今日盘面 · 器适配（T+1 沪深300四档参考）</span></span>
                    <span className="stk-day-head-stats">
                      {regimeFitMeta.tag ? (
                        <span className="stk-regime-badge">{regimeFitMeta.tag}档{regimeFitMeta.benchPct != null ? `（沪深300 ${signed(regimeFitMeta.benchPct)}）` : ""}</span>
                      ) : (
                        <span className="stk-cap-meta">行情档未知（基准缺失）</span>
                      )}
                      <span>{regimeFitMeta.date || "—"}</span>
                    </span>
                  </button>
                  {regimeFitOpen && (
                    <div className="stk-overview">
                      {regimeFitLoading && !regimeFit ? (
                        <div className="stk-empty">正在读取器适配榜...</div>
                      ) : (regimeFit?.length ?? 0) === 0 ? (
                        <div className="stk-empty">暂无现役选股器</div>
                      ) : (
                        regimeFit!.map((it) => (
                          <div key={it.screener_id} className="stk-ov-row">
                            <div className="stk-ov-line">
                              <button
                                type="button"
                                className="stk-table-link"
                                onClick={() => setSelectedId(it.screener_id)}
                                title={`切换到 #${it.screener_id} ${it.name}——${it.chip}`}
                              >
                                <span className="stk-table-no">{it.screener_id}</span>
                                {it.name}
                              </button>
                              <span className={`stk-tag ${EVIDENCE_TIER_META[it.strength as "strong" | "positive" | "weak"]?.cls ?? ""}`}>
                                {it.strength_label}
                              </span>
                              <span className={`stk-tag ${it.tier === "A" ? "text-red-700 font-semibold" : "text-gray-500"}`}>
                                {it.tier}·{it.tier_label}
                              </span>
                              <span className="stk-cap-meta">{it.chip}</span>
                              {selectedId === it.screener_id && <span className="stk-tag stk-table-current-tag">当前</span>}
                            </div>
                          </div>
                        ))
                      )}
                    </div>
                  )}
                </div>

                <BreadthSwitchPanel />

                <div className="stk-panel-body stk-attrib">
                  <div>
                    <div className="stk-table-title">跨选股器对比（旧超额口径参考）</div>
                    <p className="stk-table-note">样本=已结算/全部；超额=扣{benchName}同期涨幅；达标=绝对涨幅≥{selected.target_pct}%</p>
                    <div className="stk-table-wrap">
                      <table className="stk-table">
                        <thead>
                          <tr>
                            <th>选股器</th>
                            <th>样本</th>
                            <th>平均到期超额</th>
                            <th>胜率(超额)</th>
                            <th>平均最大超额</th>
                            <th>达标率(到期)</th>
                          </tr>
                        </thead>
                        <tbody>
                          {attributions.map((a) => (
                            <tr key={a.id} className={a.id === selected.id ? "is-current" : ""}>
                              <td>
                                <button type="button" className="stk-table-link" onClick={() => setSelectedId(a.id)}>
                                  <span className="stk-table-no">{a.id}</span>
                                  {a.name}
                                </button>
                                {a.tier && (
                                  <span className={`stk-tag ${a.tier === "A" ? "text-red-700 font-semibold" : "text-gray-500"}`}>
                                    {a.tier}
                                  </span>
                                )}
                                {a.id === selected.id && <span className="stk-tag stk-table-current-tag">当前</span>}
                              </td>
                              <td className="stk-mono">{a.settled_picks}/{a.total_picks}</td>
                              <td className={`stk-mono ${toneClass(a.avg_end_excess)}`}>{signed(a.avg_end_excess)}</td>
                              <td className="stk-mono">{pct(a.win_end_excess)}</td>
                              <td className={`stk-mono ${toneClass(a.avg_max_excess)}`}>{signed(a.avg_max_excess)}</td>
                              <td className="stk-mono">{pct(a.hit_end)}</td>
                            </tr>
                          ))}
                          {attributions.length === 0 && (
                            <tr><td colSpan={6} className="stk-empty">{attribLoading ? "统计加载中..." : "还没有足够的已结算样本，跑几天后再看"}</td></tr>
                          )}
                        </tbody>
                      </table>
                    </div>
                  </div>

                  <div className="stk-attrib-grid">
                    <div>
                      <div className="stk-table-title">行业归因（已结算）</div>
                      <p className="stk-table-note">样本≥2 才展示——哪个行业的入选后续走得好</p>
                      <div className="stk-table-wrap">
                        <table className="stk-table">
                          <thead>
                            <tr>
                              <th>行业</th>
                              <th>样本</th>
                              <th>平均到期超额</th>
                              <th>胜率</th>
                              <th>平均到期涨幅</th>
                            </tr>
                          </thead>
                          <tbody>
                            {attribDetail?.sector.map((g) => (
                              <tr key={g.key}>
                                <td className="stk-table-plain">{g.key}</td>
                                <td className="stk-mono">{g.count}</td>
                                <td className={`stk-mono ${toneClass(g.avg_end_excess)}`}>{signed(g.avg_end_excess)}</td>
                                <td className="stk-mono">{pct(g.win_rate_excess)}</td>
                                <td className={`stk-mono ${toneClass(g.avg_end_return)}`}>{signed(g.avg_end_return)}</td>
                              </tr>
                            ))}
                            {(attribDetail?.sector.length ?? 0) === 0 && (
                              <tr><td colSpan={5} className="stk-empty">{attribDetailLoading ? "统计加载中..." : "暂无已结算行业样本"}</td></tr>
                            )}
                          </tbody>
                        </table>
                      </div>
                    </div>

                    <div>
                      <div className="stk-table-title">策略分组对比</div>
                      <p className="stk-table-note">按入选时策略标签分组——同类信号里哪类后续走得强</p>
                      <div className="stk-table-wrap">
                        <table className="stk-table">
                          <thead>
                            <tr>
                              <th>分组</th>
                              <th>样本</th>
                              <th>平均到期超额</th>
                              <th>胜率</th>
                              <th>平均到期涨幅</th>
                            </tr>
                          </thead>
                          <tbody>
                            {attribDetail?.risk.map((g) => (
                              <tr key={g.key}>
                                <td className="stk-table-plain">{g.key}</td>
                                <td className="stk-mono">{g.count}</td>
                                <td className={`stk-mono ${toneClass(g.avg_end_excess)}`}>{signed(g.avg_end_excess)}</td>
                                <td className="stk-mono">{pct(g.win_rate_excess)}</td>
                                <td className={`stk-mono ${toneClass(g.avg_end_return)}`}>{signed(g.avg_end_return)}</td>
                              </tr>
                            ))}
                            {(attribDetail?.risk.length ?? 0) === 0 && (
                              <tr><td colSpan={5} className="stk-empty">{attribDetailLoading ? "统计加载中..." : "暂无已结算的策略分组样本"}</td></tr>
                            )}
                          </tbody>
                        </table>
                      </div>
                    </div>
                  </div>
                </div>

                <ShapeHunterPanel />
              </div>
            )}
          </section>
        </>
      )}
    </div>
  );
}

function Metric({ label, value, tone }: { label: string; value: string; tone: string }) {
  return (
    <div className="stk-metric">
      <div className="stk-metric-label">{label}</div>
      <div className={`stk-metric-value ${tone}`}>{value}</div>
    </div>
  );
}

function RateBar({ label, win, hit, desc }: { label: string; win: number | null | undefined; hit: number | null | undefined; desc: string }) {
  return (
    <div className="stk-rate">
      <div className="stk-rate-label">
        {label}
        <span>{desc}</span>
      </div>
      <div className="stk-rate-meters">
        <div className="stk-meter">
          <span className="stk-meter-head">
            <span>跑赢大盘</span>
            <b className={win == null ? "text-gray-600" : win >= 50 ? "text-red-600" : "text-gray-700"}>{pct(win)}</b>
          </span>
          <div className="stk-meter-track">
            <div className="stk-meter-fill" style={{ width: `${Math.max(0, Math.min(100, win ?? 0))}%` }} />
          </div>
        </div>
        <div className="stk-meter">
          <span className="stk-meter-head">
            <span>达标率</span>
            <b className={hit == null ? "text-gray-600" : hit >= 50 ? "text-amber-700" : "text-gray-700"}>{pct(hit)}</b>
          </span>
          <div className="stk-meter-track">
            <div className="stk-meter-fill is-amber" style={{ width: `${Math.max(0, Math.min(100, hit ?? 0))}%` }} />
          </div>
        </div>
      </div>
    </div>
  );
}
