"use client";
/**
 * 天眼流（02 天眼流，2026-10-02 立项）：全市场异动事件时间线主舞台模块。
 *
 * - 六类事件（竞价抢筹/新涨跌停/炸板/回封/板块异动/推票首见）全部来自本地表
 *   diff/过滤（零上游采集）；缺档 kind 在 chips 置灰 + coverage 小字显性透出，
 *   不渲染空流冒充（market-source-degradation spec）。
 * - 零渲染期读钟（static-prerender-deploy spec 三禁）：日期/时刻一律来自
 *   响应数据与父级挂载后落定的 date prop，本组件不读时钟不读 URL。
 * - 数据获取：拉全 kind 一次（counts/coverage/events 同屏一致），类型筛选在
 *   前端本地做（切 chips 即时生效零请求）；跟随盘中页既有刷新节奏
 *   （useIntradayMinutePolling 60s + 页面手动刷新 refreshTick）。
 * - 个股事件点击 → 个股复盘深链：PickableStockName 站内唯一口径
 *   （tsCode.split(".")[0] 六位码 + /?view=today&symbol=）——limit/broken/
 *   reseal 的 ts_code 与 push 台账的 6 位码都归一到 6 位。
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { getSkyeyeFeed } from "@/lib/api";
import { stockCode6 } from "@/lib/stockCode";
import type { SkyeyeEvent, SkyeyeFeedResponse, SkyeyeKind, SkyeyeKindCoverage } from "@/types";
import { useIntradayMinutePolling } from "../useIntradayMinutePolling";
import PickableStockName from "../market-heat/PickableStockName";
import { signed } from "../market-heat/shared";

/** 六类事件（展示序=后端 SKYEYE_KINDS；数据就绪前 chips 兜底标签用） */
export const SKYEYE_KINDS: ReadonlyArray<SkyeyeKind> = [
  "auction", "limit", "broken", "reseal", "sector", "push",
];

export const SKYEYE_KIND_LABELS: Record<SkyeyeKind, string> = {
  auction: "竞价抢筹",
  limit: "新涨跌停",
  broken: "炸板",
  reseal: "回封",
  sector: "板块异动",
  push: "推票首见",
};

/** pill 配色（design.md 前端节拍板）：auction 青 / limit 红涨绿跌按
 *  direction / broken 琥珀 / reseal 红浅（描边淡红，白字在浅红上对比不足）/
 *  sector 蓝 / push 灰蓝。pill 必带文字——颜色只是辅助编码不单独承载语义。 */
const PILL_TONE: Record<SkyeyeKind, string> = {
  auction: "skyeye-pill-auction",
  limit: "skyeye-pill-limit-up",
  broken: "skyeye-pill-broken",
  reseal: "skyeye-pill-reseal",
  sector: "skyeye-pill-sector",
  push: "skyeye-pill-push",
};

export function skyeyePillClass(event: Pick<SkyeyeEvent, "kind" | "direction">): string {
  const tone = event.kind === "limit" && event.direction === "down"
    ? "skyeye-pill-limit-down"
    : PILL_TONE[event.kind];
  return `skyeye-pill ${tone}`;
}

/** pill 文字（必带）：limit+down 用「跌停」——kind_label「新涨跌停」是双向
 *  类别名（新晋涨停+新晋跌停共用 kind=limit 按 direction 区分，2026-10-17
 *  改名：旧名「新涨停」会让 chip 筛出的流混着跌停被误读为 bug）；跌停方向
 *  文字口径必须与真实方向一致（红涨绿跌的语义锚点）。 */
export function skyeyePillLabel(event: Pick<SkyeyeEvent, "kind" | "kind_label" | "direction">): string {
  if (event.kind === "limit" && event.direction === "down") return "跌停";
  return event.kind_label || SKYEYE_KIND_LABELS[event.kind];
}

/** coverage 小字条单 kind 文案：可用带桶数（auction 单发/push 行数口径不同），
 *  缺档带 reason_label（缺档显性，不省略成 "--"）。纯函数（测试锁口径）。 */
export function skyeyeCoverageText(entry: SkyeyeKindCoverage): string {
  const label = entry.label || SKYEYE_KIND_LABELS[entry.kind];
  if (!entry.available) {
    return `${label}缺档：${entry.reason_label || entry.reason || "无档"}`;
  }
  if (entry.kind === "auction") return label;
  const unit = entry.kind === "push" ? "行" : "桶";
  return entry.buckets > 0 ? `${label} ${entry.buckets}${unit}` : label;
}

/** 事件次要行：summary 之外把 detail 关键字段融进第二行（封单额/连板数/回封
 *  用时已在后端 summary；这里补聚合明细/首次封板时刻/板块新进名单等）。
 *  纯函数（测试锁口径）。 */
export function skyeyeEventSubline(event: SkyeyeEvent): string {
  const detail = event.detail || {};
  switch (event.kind) {
    case "auction": {
      const items = detail.items ?? [];
      if (items.length === 0) return "";
      const shown = items.slice(0, 4);
      const head = shown
        .map((item) => `${item.name} ${item.amount_yi.toFixed(2)}亿${signed(item.pct_chg, 1)}`)
        .join(" · ");
      const rest = items.length - shown.length;
      return rest > 0 ? `${head} · 另${rest}只` : head;
    }
    case "broken":
      return detail.limit_time ? `首次封板 ${detail.limit_time}` : "";
    case "reseal":
      return detail.broken_time ? `本轮炸板 ${detail.broken_time}` : "";
    case "sector": {
      const names = (detail.new_stocks ?? [])
        .map((stock) => stock.name || stockCode6(stock.code))
        .slice(0, 5)
        .join("、");
      return names ? `新进：${names}` : "";
    }
    case "push":
      return detail.board_code ? `板块码 ${detail.board_code}` : "";
    default:
      return "";
  }
}

/** 类型筛选（纯函数）：all=全量；响应事件已按 ts 倒序，过滤保序。 */
export function filterSkyeyeEvents(
  events: SkyeyeEvent[],
  filter: "all" | SkyeyeKind,
): SkyeyeEvent[] {
  return filter === "all" ? events : events.filter((event) => event.kind === filter);
}

export default function SkyeyeFeedPanel({
  date,
  todayIsTradingDay,
  refreshTick,
  onPickStock,
  onEvents,
}: {
  date: string;
  todayIsTradingDay?: boolean | null;
  /** 页面手动刷新 tick（盘中页 manualTick：顶栏刷新按钮覆盖本模块） */
  refreshTick?: number;
  /** 行内个股直达个股复盘（盘中页跨页通道，未传退化为纯文本） */
  onPickStock?: (symbol: string, name: string) => void;
  /** 2026-12-08 Wave B：上抛事件流供播报引擎消费（零新增请求） */
  onEvents?: (events: SkyeyeEvent[], feedDate: string) => void;
}) {
  const [data, setData] = useState<SkyeyeFeedResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [filter, setFilter] = useState<"all" | SkyeyeKind>("all");
  const generationRef = useRef(0);
  const onEventsRef = useRef(onEvents);
  useEffect(() => {
    onEventsRef.current = onEvents;
  }, [onEvents]);

  const load = useCallback(async (tradeDate: string) => {
    const generation = ++generationRef.current;
    setLoading(true);
    setError("");
    try {
      const result = await getSkyeyeFeed(tradeDate);
      if (generation !== generationRef.current) return;
      setData(result);
      onEventsRef.current?.(result.events ?? [], result.date || tradeDate);
    } catch (loadError) {
      if (generation !== generationRef.current) return;
      setError((loadError as Error).message || "天眼流暂时不可用");
    } finally {
      if (generation === generationRef.current) setLoading(false);
    }
  }, []);

  // date 为空=页面挂载未落定（hydration 对齐）：不发请求，落定后本效应重跑；
  // 换日清残影：旧日事件流加载期间不再渲染
  useEffect(() => {
    if (!date) return;
    setData(null);
    void load(date);
  }, [date, load]);

  // 手动刷新（首跳过：挂载时 date 效应已拉过）
  const tickRef = useRef(refreshTick);
  useEffect(() => {
    if (refreshTick === tickRef.current) return;
    tickRef.current = refreshTick;
    void load(date);
  }, [refreshTick, date, load]);

  // 跟随盘中页既有刷新节奏：交易日今日 60s 轮询（历史页/非交易日不空转）
  useIntradayMinutePolling(() => void load(date), { date, todayIsTradingDay });

  const events = useMemo(
    () => filterSkyeyeEvents(data?.events ?? [], filter),
    [data, filter],
  );
  const filterCoverage = filter !== "all" ? data?.kinds_coverage[filter] : undefined;
  const dateNote = data && data.date !== date ? `档案日 ${data.date}（请求日无档回退）` : "";

  return (
    <div className="skyeye-panel" aria-label="天眼流 全市场异动时间线">
      <div className="ird-card-head">
        <span className="ird-title">天眼流 · 全市场异动时间线</span>
        <span className="ird-card-head-side" title={data?.coverage.source_note}>
          {data
            ? `${data.events.length} 条事件${dateNote ? ` · ${dateNote}` : ""}`
            : "读取中"}
        </span>
      </div>

      {/* 类型筛选 chips：全部 + 六类，counts 徽标（当日全 kind 计数）；
          不可用类型置灰，title 带缺档原因 */}
      <div className="skyeye-chips" role="group" aria-label="事件类型筛选">
        <button
          type="button"
          className={`skyeye-chip${filter === "all" ? " is-active" : ""}`}
          aria-pressed={filter === "all"}
          onClick={() => setFilter("all")}
          title="全部类型事件（时间倒序）"
        >
          全部<b>{data ? data.events.length : "–"}</b>
        </button>
        {SKYEYE_KINDS.map((kind) => {
          const entry = data?.kinds_coverage[kind];
          const label = entry?.label || SKYEYE_KIND_LABELS[kind];
          const unavailable = Boolean(data && entry && !entry.available);
          const title = entry && !entry.available
            ? `${label}：${entry.reason_label || entry.reason || "该日无档"}${entry.note ? `（${entry.note}）` : ""}`
            : `${label}：当日 ${data?.counts[kind] ?? 0} 条`;
          return (
            <button
              key={kind}
              type="button"
              className={`skyeye-chip${filter === kind ? " is-active" : ""}${unavailable ? " is-unavailable" : ""}`}
              aria-pressed={filter === kind}
              title={title}
              onClick={() => setFilter(kind)}
            >
              {label}
              <b>{data ? data.counts[kind] ?? 0 : "–"}</b>
            </button>
          );
        })}
      </div>

      {/* kinds_coverage 小字条：可用桶数与缺档原因显性透出（缺档不渲染空流冒充） */}
      {data && (
        <p className="skyeye-coverage" title={data.coverage.source_note}>
          {SKYEYE_KINDS.map((kind) => data.kinds_coverage[kind])
            .filter((entry): entry is SkyeyeKindCoverage => Boolean(entry))
            .map(skyeyeCoverageText)
            .join(" · ")}
        </p>
      )}

      {/* 流主体：容器内滚动（max-height + overflow-y），整页不横向溢出 */}
      <div className="skyeye-stream">
        {loading && !data && <div className="skyeye-empty">正在读取天眼流...</div>}
        {!loading && !data && error && (
          <div className="skyeye-empty is-error" role="alert">{error}</div>
        )}
        {data && data.degraded && (
          <div className="skyeye-degraded" role="status">
            <b>天眼流降级：该日全部事件源无档</b>
            <p>
              {data.degraded.reasons.map((reason) => {
                const [kind, cause] = reason.split(":");
                const entry = data.kinds_coverage[kind as SkyeyeKind];
                return entry ? `${entry.label}：${entry.reason_label || cause}` : reason;
              }).join("；")}
              。事件由本地表推导，缺档不伪造（详见上方各类型可用性）。
            </p>
          </div>
        )}
        {data && !data.degraded && events.length === 0 && (
          <div className="skyeye-empty">
            {filterCoverage && !filterCoverage.available
              ? `「${filterCoverage.label}」${filterCoverage.reason_label || "该日无档"}${filterCoverage.note ? `（${filterCoverage.note}）` : ""}`
              : filter === "all"
                ? "该日无事件记录"
                : `「${SKYEYE_KIND_LABELS[filter]}」当日无事件`}
          </div>
        )}
        {data && !data.degraded && events.map((event) => {
          const subline = skyeyeEventSubline(event);
          const clickable = Boolean(event.code && onPickStock);
          return (
            <div
              key={`${event.ts}-${event.kind}-${event.code || event.sector || event.summary}`}
              className={`skyeye-row${clickable ? " is-clickable" : ""}`}
            >
              <span className="skyeye-row-time">{event.time}</span>
              <span className={skyeyePillClass(event)}>{skyeyePillLabel(event)}</span>
              <span className="skyeye-row-main">
                {event.name
                  ? <PickableStockName name={event.name} tsCode={event.code} onPickStock={onPickStock} className="skyeye-row-name" />
                  : event.code && <i className="skyeye-row-code">{stockCode6(event.code)}</i>}
                <span className="skyeye-row-summary">{event.summary}</span>
                {subline && <span className="skyeye-row-subline">{subline}</span>}
              </span>
            </div>
          );
        })}
      </div>
    </div>
  );
}
