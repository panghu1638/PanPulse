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
import { RefreshCw, SlidersHorizontal, Stethoscope, Volume2, VolumeX, X } from "lucide-react";
import AppNav from "../AppNav";
import { useNavigateToReviewStock } from "../useReviewStockNavigation";

import WatchTable, { SORT_LABELS, WatchGridHead, sortWatchRows, type SortKey } from "./WatchTable";
import WatchLeadersPanel from "./WatchLeadersPanel";
import AuctionPreviewStrip from "./AuctionPreviewStrip";
import WatchRulesPanel from "./WatchRulesPanel";
import WatchHealthPanel from "./WatchHealthPanel";
import { playAlert, unlockAudio } from "./alertSound";
import {
  advanceAlertTracker, aggregateRuleEvents, alertSignalsOf, attachRuleSignals, emptyAlertTracker,
  newFiredRuleEvents, ruleSeveritySound, signalAlertSound, type AlertTracker,
} from "./watchAlerts";
import { watchStatusLabel } from "./watchFormat";
import { WATCH_POLL_INTERVAL_MS, useWatchSnapshot } from "./useWatchSnapshot";
import { useIntradayClock } from "../useIntradayClock";
import {
  addWatchlistStockBatch, removeWatchlistStock,
} from "@/lib/api";
import type { WatchRow } from "@/types";

const SOURCE_GAP_LABELS: Record<string, string> = {
  order_book: "盘口/委比",
  board_index: "板块对照",
  // 东财 ulist 五域全挂降级腾讯兜底：f62/f184/f11 东财专有（2026-10-22），
  // 主力今/占盘/涨速整列 --，行情价量不受影响，恢复自动回填
  fund_flow: "主力资金",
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
  const [addInput, setAddInput] = useState("");
  const [addBusy, setAddBusy] = useState(false);
  const [removingCode, setRemovingCode] = useState<string | null>(null);
  const [rulesStock, setRulesStock] = useState<WatchRow | null>(null);
  const [healthStock, setHealthStock] = useState<WatchRow | null>(null);
  const [actionMsg, setActionMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [sortKey, setSortKey] = useState<SortKey>("signals");
  const [sortDir, setSortDir] = useState<"desc" | "asc">("desc");
  const [soundOn, setSoundOn] = useState(false);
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
    if (signalSound === "attack" || ruleSound === "attack") playAlert("attack");
    else if (signalSound === "defense" || ruleSound === "defense") playAlert("defense");
    else if (signalSound === "light" || ruleSound === "light") playAlert("light");
  }, [snapshot, soundOn]);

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

  const removeStock = useCallback(async (row: WatchRow) => {
    if (removingCode) return;
    setRemovingCode(row.code);
    try {
      await removeWatchlistStock(row.code);
      setActionMsg({ ok: true, text: `已移出 ${row.name}` });
      await refresh();
    } catch (removeError) {
      setActionMsg({ ok: false, text: (removeError as Error).message });
    } finally {
      setRemovingCode(null);
    }
  }, [refresh, removingCode]);

  // 规则事件只做展示层派生：不修改 snapshot.stocks，旧后端缺 rule_events 时原路径零回归。
  const ruleEvents = useMemo(() => snapshot?.rule_events ?? [], [snapshot]);
  const ruleFeedItems = useMemo(() => aggregateRuleEvents(ruleEvents), [ruleEvents]);
  const rowsWithRuleSignals = useMemo(
    () => attachRuleSignals(snapshot?.stocks ?? [], ruleEvents),
    [ruleEvents, snapshot],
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
  const sourceGapLabels = (snapshot?.source_gaps ?? [])
    .map((gap) => SOURCE_GAP_LABELS[gap] ?? gap);
  // 板块源断供旗（2026-10-03 复查）：EM 板块池断供与休市无关（交易日同样
  // 发生，9/30 实锤）——行级「板块缺源」与「无板块对照」正常缺省的区分信号
  const boardSourceDown = (snapshot?.source_gaps ?? []).includes("board_index");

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

      <main className="market-heat-shell watch-page-main">
        <div className="watch-toolbar">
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
            </div>
          </div>
          <div className="watch-toolbar-group watch-toolbar-actions">
            <button type="button" className="btn btn-light watch-refresh" onClick={() => { void refresh(); }} disabled={refreshBusy}>
              <RefreshCw aria-hidden="true" className={refreshBusy ? "is-spinning" : ""} />
              {refreshBusy ? "刷新中" : "刷新"}
            </button>
            <button
              type="button"
              className={`btn btn-light watch-sound-btn${soundOn ? " is-on" : ""}`}
              onClick={toggleSound}
              aria-pressed={soundOn}
              title={soundOn
                ? "提醒音已开：进攻音=封板/急拉 · 防守音=跳水/炸板/跌停 · 轻音=新推送上榜（每轮最多一声）"
                : "开启盯单提醒音（点击即开，需浏览器允许声音）"}
            >
              {soundOn ? <Volume2 aria-hidden="true" /> : <VolumeX aria-hidden="true" />}
            </button>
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
            {actionMsg && <span className={actionMsg.ok ? "watch-msg ok" : "watch-msg err"}>{actionMsg.text}</span>}
          </div>
        </div>

        {error && <div className="notice intraday-page-notice" role="alert">{error}</div>}
        {snapshot?.reason && <div className="notice intraday-page-notice" role="status">{snapshot.reason}</div>}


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

        {/* 板块龙头区（2026-11-03）：成线板块各一只龙头 + 真拉/疑似诱多判词 */}
        <WatchLeadersPanel
          header={gridHead(false)}
          boardSourceDown={boardSourceDown}
          onGoReview={goReview}
        />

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
          <WatchHealthPanel stock={healthStock} onClose={() => setHealthStock(null)} />
        )}

        {rulesStock && (
          <WatchRulesPanel
            stock={rulesStock}
            onClose={() => setRulesStock(null)}
            onSaved={() => {
              void refresh();
            }}
          />
        )}

        <footer className="watch-footnote">
          <p>
            净入强度：占盘=主力净额÷流通市值（大小票可比）；占额=÷当日成交额。主力今二行为分钟级增量；超额=个股涨跌幅−所属板块涨跌幅。信号档：急拉/跳水±1%、委比±40%、超额±2pp、量比≥2；封板票较当日峰值缩水≥40%提示防守（峰值≥0.5亿才盯）。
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
