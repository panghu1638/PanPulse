"use client";

/**
 * 本轮重点变化（盘中节奏升级第 2 步，2026-09-08 拍板）：
 * 每次刷新回答「谁变强/谁变弱/证据是否持续」——打开页面就知道这轮该盯谁。
 *
 * 信号全部来自既有数据，零新增请求：
 * - 板块新增涨停 / 新炸：桶快照逐桶 diff（new_up_symbols / new_broken_symbols）
 * - 最高板晋级：相邻桶 highest_board 抬升
 * - 板块转强/转弱 + 证据持续：检查点 timeline 的 state_changes（后端已带
 *   确认三态 confirmed/reverted/pending——昨晚审查 #5 修复后的严格口径）
 * - 阵营资金窗口方向：monitor.camp_flows 最新窗口净额
 * - 封单明显衰减：封单衰减榜（BreakWarningPanel 加载后经 onDecay 上抛复用）
 *
 * 「同一事件更新一条记录」由纯构造器的 key 归并天然满足：事件以
 * `类型:主体` 为键，从全量桶历史无状态重建，新桶到达即原地刷新时间与文案。
 */
import { useMemo } from "react";
import { TrendingDown, TrendingUp, Zap } from "lucide-react";
import type {
  IntradayCampFlow,
  IntradayStatePoint,
  MarketLimitSnapshotBucket,
  MarketLimitStock,
  SealDecayRow,
} from "@/types";
import DataStatusChip from "./DataStatusChip";
import { moduleStatus, type ModuleDataStatus } from "./moduleStatus";
import { stockCode6 } from "@/lib/stockCode";
import type { RhythmAlertEvent } from "./rhythmAlerts";

/** 阵营资金窗口净额上屏门槛（亿）：低于它是噪声 */
const CAMP_FLOW_MIN_YI = 3;
/** 封单衰减榜取头条数 */
const SEAL_DECAY_TOP = 3;
/** 列表最多条数（其余滚动可见） */
const MAX_EVENTS = 14;

export interface RoundChangeEvent {
  key: string;
  /** HH:mm */
  time: string;
  dir: "strong" | "weak";
  text: string;
  /** 可点击定位个股复盘的行 */
  symbol?: string;
  name?: string;
}

function hhmm(full: string | null | undefined): string {
  const v = String(full || "");
  return v.length >= 16 ? v.slice(11, 16) : v.slice(0, 5);
}

const STRONG_STATE = /strong|reflow|active|inflow|risk_on/i;
const WEAK_STATE = /weak|retreat|outflow|distribution|risk_off/i;

/** 纯构造器：全量输入 → 变化事件列表（时间降序，同键归并）。导出供单测。 */
export function buildRoundChanges(input: {
  buckets?: MarketLimitSnapshotBucket[] | null;
  upStocks?: MarketLimitStock[] | null;
  brokenStocks?: MarketLimitStock[] | null;
  monitorTimeline?: IntradayStatePoint[] | null;
  campFlows?: IntradayCampFlow[] | null;
  monitorLatestAt?: string | null;
  sealDecayItems?: SealDecayRow[] | null;
}): RoundChangeEvent[] {
  const events = new Map<string, RoundChangeEvent>();
  const upStocks = input.upStocks ?? [];
  const brokenStocks = input.brokenStocks ?? [];

  const boardOf = new Map<string, string>();
  const nameOf = new Map<string, string>();
  for (const s of upStocks) {
    const c = stockCode6(s.symbol || s.ts_code || "");
    if (c) {
      boardOf.set(c, s.digest_board || s.board_display || s.industry || "");
      nameOf.set(c, s.name || "");
    }
  }
  for (const s of brokenStocks) {
    const c = stockCode6(s.symbol || s.ts_code || "");
    if (c && !boardOf.has(c)) {
      boardOf.set(c, s.digest_board || s.board_display || s.industry || "");
      nameOf.set(c, s.name || "");
    }
  }

  // ① 桶 diff：板块新增涨停 / 新炸 + 最高板晋级
  let prevHeight: number | null = null;
  for (const b of input.buckets ?? []) {
    const time = hhmm(b.bucket);
    const upByBoard = new Map<string, string[]>();
    for (const sym of b.new_up_symbols ?? []) {
      const c = stockCode6(sym);
      const board = boardOf.get(c) || "未归属";
      if (!upByBoard.has(board)) upByBoard.set(board, []);
      upByBoard.get(board)!.push(c);
    }
    for (const [board, codes] of upByBoard) {
      events.set(`up:${board}`, {
        key: `up:${board}`, time, dir: "strong",
        text: `${board} 新增${codes.length}家涨停（${codes.slice(0, 3).map((c) => nameOf.get(c) || c).join("、")}${codes.length > 3 ? "等" : ""}）`,
        symbol: codes[0], name: nameOf.get(codes[0]) || codes[0],
      });
    }
    const brokenByBoard = new Map<string, string[]>();
    for (const sym of b.new_broken_symbols ?? []) {
      const c = stockCode6(sym);
      const board = boardOf.get(c) || "未归属";
      if (!brokenByBoard.has(board)) brokenByBoard.set(board, []);
      brokenByBoard.get(board)!.push(c);
    }
    for (const [board, codes] of brokenByBoard) {
      events.set(`broken:${board}`, {
        key: `broken:${board}`, time, dir: "weak",
        text: `${board} 新炸${codes.length}家（${codes.slice(0, 2).map((c) => nameOf.get(c) || c).join("、")}${codes.length > 2 ? "等" : ""}）`,
        symbol: codes[0], name: nameOf.get(codes[0]) || codes[0],
      });
    }
    if (b.highest_board != null && prevHeight != null && b.highest_board > prevHeight) {
      events.set("height", {
        key: "height", time, dir: "strong",
        text: `全市场最高板升至 ${b.highest_board} 板`,
      });
    }
    if (b.highest_board != null) prevHeight = b.highest_board;
  }

  // ② 检查点状态切换 + 证据持续（确认三态）
  for (const point of input.monitorTimeline ?? []) {
    if (point.missing) continue;
    const time = hhmm(point.snapshot_at);
    for (const change of point.state_changes ?? []) {
      const sector = change.sector_display || change.sector;
      const dir: "strong" | "weak" = STRONG_STATE.test(change.to_state || change.to_label)
        ? "strong"
        : WEAK_STATE.test(change.to_state || change.to_label) ? "weak" : "strong";
      const evidence = change.confirmation === "confirmed"
        ? "·已维持"
        : change.confirmation === "reverted" ? "·已反复" : "·待确认";
      events.set(`state:${change.sector}`, {
        key: `state:${change.sector}`, time, dir,
        text: `${sector} ${change.from_label}→${change.to_label}${evidence}`,
      });
    }
  }

  // ③ 阵营资金窗口方向（最新检查点）
  const flowTime = input.monitorLatestAt ? hhmm(input.monitorLatestAt) : "";
  for (const flow of input.campFlows ?? []) {
    const value = flow.window_flow_yi;
    if (value == null || Math.abs(value) < CAMP_FLOW_MIN_YI) continue;
    const label = flow.camp_label || flow.camp || "主线";
    events.set(`flow:${label}`, {
      key: `flow:${label}`, time: flowTime, dir: value > 0 ? "strong" : "weak",
      text: `${label} 资金窗口净${value > 0 ? "流入" : "流出"} ${Math.abs(value).toFixed(0)} 亿`,
    });
  }

  // ④ 封单明显衰减（榜内=top 缩水且仍在涨停池）
  for (const row of (input.sealDecayItems ?? []).slice(0, SEAL_DECAY_TOP)) {
    events.set(`seal:${row.ts_code}`, {
      key: `seal:${row.ts_code}`, time: hhmm(row.latest_bucket), dir: "weak",
      text: `${row.name} 封单较峰值缩 ${Math.round(row.shrink_pct)}%·仍涨停`,
      symbol: stockCode6(row.ts_code), name: row.name,
    });
  }

  return [...events.values()].sort((a, b) => (a.time < b.time ? 1 : -1)).slice(0, MAX_EVENTS);
}

export default function RoundChangeDigest({
  date,
  today,
  snapshots,
  snapshotsDate,
  poolsError,
  poolLiveToday,
  upStocks,
  brokenStocks,
  monitorTimeline,
  campFlows,
  monitorLatestAt,
  sealDecayItems,
  onPickStock,
  alerts,
}: {
  date: string;
  today: string;
  snapshots?: MarketLimitSnapshotBucket[] | null;
  /** 桶快照真实归属日（P2-4：盘前/非交易日回退昨日桶时徽章须落「已冻结」，
      不得拿昨日全天事件冒充本轮「实时」） */
  snapshotsDate?: string | null;
  poolsError?: string;
  /** 三池单源直播判定（pools.isLiveToday，2026-09-23 审查 P2#3）：传入时
   * 状态徽章不再自行推断——盘后/盘前回退/历史页统一落「已冻结」，与板块
   * 定格/情绪面板同口径（此前盘后 19:54 本面板仍亮「实时」） */
  poolLiveToday?: boolean;
  upStocks: MarketLimitStock[];
  brokenStocks: MarketLimitStock[];
  monitorTimeline?: IntradayStatePoint[] | null;
  campFlows?: IntradayCampFlow[] | null;
  monitorLatestAt?: string | null;
  sealDecayItems?: SealDecayRow[] | null;
  onPickStock?: (symbol: string, name: string) => void;
  /** 盘中突变告警（2026-09-24 拍板 1a-2）：来自页面级 detectRhythmAlerts 的
   * 当轮事件，置顶横幅高亮（炸板潮/高标炸板），与 Tab 标题联动同源 */
  alerts?: RhythmAlertEvent[];
}) {
  const events = useMemo(
    () => buildRoundChanges({
      buckets: snapshots, upStocks, brokenStocks,
      monitorTimeline, campFlows, monitorLatestAt, sealDecayItems,
    }),
    [snapshots, upStocks, brokenStocks, monitorTimeline, campFlows, monitorLatestAt, sealDecayItems],
  );
  const status: ModuleDataStatus = poolLiveToday == null
    ? moduleStatus({
        date, today,
        dataDate: snapshots && snapshots.length > 0 ? snapshotsDate ?? undefined : null,
        error: poolsError,
      })
    : poolsError
      ? "partial"
      : date === today && poolLiveToday
        ? "live"
        : "frozen";

  return (
    <section id="round-change-digest" className="market-heat-panel round-change-panel" aria-label="本轮重点变化">
      <div className="market-heat-panel-head compact">
        <div>
          <h2>本轮重点变化</h2>
          <p>每次刷新回答：谁变强/谁变弱/证据是否维持——同事件原地更新，点名字直达个股。</p>
        </div>
        <DataStatusChip status={status} />
      </div>
      {(alerts ?? []).length > 0 && (
        <div className="mb-2 space-y-1" aria-live="polite">
          {alerts!.map((a) => (
            <div
              key={`${a.kind}-${a.title}`}
              className={`flex items-center gap-1.5 px-2 py-1.5 rounded-md text-[11px] font-bold border ${
                a.kind === "high-board-broken"
                  ? "bg-rose-50 dark:bg-rose-950/50 border-rose-300 dark:border-rose-800 text-rose-700 dark:text-rose-300"
                  : "bg-amber-50 dark:bg-amber-950/50 border-amber-300 dark:border-amber-800 text-amber-700 dark:text-amber-300"
              }`}
            >
              <Zap className="w-3 h-3 shrink-0" />
              <span className="truncate">{a.title}</span>
              {a.symbols.length > 0 && (
                <span className="ml-auto font-mono text-[10px] opacity-70 shrink-0">{a.symbols.length}标的</span>
              )}
            </div>
          ))}
        </div>
      )}
      {events.length === 0 ? (
        <div className="px-1 py-3 text-[11px] text-slate-400">
          本轮暂无重点变化（桶快照与检查点就绪后自动生成）
        </div>
      ) : (
        <ul className="space-y-px max-h-72 overflow-y-auto pr-1">
          {events.map((e) => {
            const clickable = Boolean(e.symbol && onPickStock);
            const Row = (
              <>
                <span className="font-mono text-[10px] text-slate-400 shrink-0">{e.time}</span>
                <span className={`shrink-0 ${e.dir === "strong" ? "text-rose-500" : "text-emerald-500"}`}>
                  {e.dir === "strong"
                    ? <TrendingUp className="w-3 h-3" />
                    : <TrendingDown className="w-3 h-3" />}
                </span>
                <span className={`truncate text-[11px] ${e.dir === "strong" ? "text-rose-700 dark:text-rose-300" : "text-emerald-700 dark:text-emerald-300"}`}>
                  {e.text}
                </span>
              </>
            );
            return (
              <li key={e.key}>
                {clickable ? (
                  <button
                    type="button"
                    onClick={() => onPickStock?.(e.symbol as string, e.name || e.symbol || "")}
                    className="w-full flex items-center gap-1.5 px-1 py-0.5 rounded hover:bg-slate-100 dark:hover:bg-slate-800 text-left"
                    title={`定位 ${e.name || e.symbol}（个股复盘）`}
                  >
                    {Row}
                  </button>
                ) : (
                  <div className="flex items-center gap-1.5 px-1 py-0.5">{Row}</div>
                )}
              </li>
            );
          })}
        </ul>
      )}
      {events.length === 0 && sealDecayItems && sealDecayItems.length > 0 && (
        <div className="flex items-center gap-1 px-1 pb-1 text-[10px] text-amber-600 dark:text-amber-400">
          <Zap className="w-3 h-3" /> 封单衰减详见下方炸板预警
        </div>
      )}
    </section>
  );
}
