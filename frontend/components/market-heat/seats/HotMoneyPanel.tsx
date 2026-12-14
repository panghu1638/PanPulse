"use client";

import { memo, useEffect, useMemo, useRef, useState } from "react";
import { Check, Plus, RefreshCw, Search } from "lucide-react";
import type { HotMoneyCaptureStatus, HotMoneyOverview, HotMoneySeat, HotMoneySeatStats, HotMoneyWatchItem, HotMoneyWatchStat } from "@/types";
import { usePoolAdder } from "../usePoolAdder";
import { useTrackedSeats } from "./useTrackedSeats";
import { flow, signed } from "../shared";
import PickableStockName from "../PickableStockName";
import SeatScopeDrawer from "./SeatScopeDrawer";
import TrackedSeatsStrip from "./TrackedSeatsStrip";

const WATCH_KIND_LABEL: Record<HotMoneyWatchItem["kind"], string> = {
  focus: "明日关注",
  caution: "冲高谨慎",
  avoid: "回避追高",
};

/** 概念修正后的展示板块：壳行业票（电气设备壳跟光纤概念）显示实际跟涨概念 */
function boardTag(item: { industry: string; board_display?: string }) {
  const diverted = Boolean(item.board_display && item.board_display !== item.industry);
  const label = item.board_display || item.industry;
  return diverted ? (
    <em
      className="concept-board-tag"
      title={`行业壳：${item.industry} 解释不了走势，实际跟涨 ${item.board_display}`}
    >
      {label}
    </em>
  ) : (
    <>{label}</>
  );
}

const TIER_GROUP: Record<string, number> = {
  "一线游资": 0,
  "知名活跃": 0,
  "区域游资": 0,
  "情绪观察": 1,
  "反面观察": 1,
  "量化观察": 1,
  "机构/量化观察": 2,
};

function watchStatText(stat: HotMoneyWatchStat) {
  const excess = stat.avg_t1_excess_pct != null ? `T+1超额${signed(stat.avg_t1_excess_pct, 2)}` : "待结算";
  const rate = stat.excess_positive_rate_pct != null
    ? ` · 跑赢${stat.excess_positive_rate_pct.toFixed(0)}%`
    : "";
  const fade = stat.kind === "caution" && stat.avg_fade_pct != null
    ? ` · 冲高回落${stat.avg_fade_pct.toFixed(1)}%`
    : "";
  return `${stat.kind_label} ${excess}${rate}${fade}（${stat.sample_count}次）`;
}

function statsSummary(stats: HotMoneySeatStats | null | undefined) {
  if (!stats || !stats.window_buy_count) return "窗口内无净买样本";
  const excess = stats.avg_t1_excess_pct != null ? `T+1超额${signed(stats.avg_t1_excess_pct, 1)}` : "超额待评估";
  const win = stats.t1_win_rate_pct != null
    ? `胜率${stats.t1_win_rate_pct.toFixed(0)}%`
    : `${stats.sample_count}次样本`;
  return `${excess} · ${win} · ${stats.style_label}`;
}

export function captureStatusView(capture: HotMoneyCaptureStatus) {
  const latest = capture.latest_captured_date;
  if (capture.state === "ready") {
    return { showTodayMetrics: true, title: "", detail: "" };
  }
  if (capture.state === "error") {
    return {
      showTodayMetrics: false,
      title: "本次核验失败",
      detail: latest ? `当前展示 ${latest} 及之前已落库数据，后台将自动重试` : "后台将自动重试",
    };
  }
  if (capture.state === "stale") {
    return {
      showTodayMetrics: false,
      title: "该交易日数据尚未完整落库",
      detail: latest ? `当前最新完整数据为 ${latest}` : "暂时没有完整榜单可展示",
    };
  }
  return {
    showTodayMetrics: false,
    title: "今日榜单等待披露",
    detail: latest ? `当前展示 ${latest} 及之前已落库数据` : "榜单完整发布后将自动更新",
  };
}

function HotMoneyPanel({
  data,
  loading,
  refreshing = false,
  error,
  mainlinePicks,
  onSelectSector,
  onRefresh,
  reviewDate,
  onPickStock,
  sectionId = "hot-money",
  embedded = false,
}: {
  data: HotMoneyOverview | null;
  loading: boolean;
  refreshing?: boolean;
  error: string;
  mainlinePicks?: Record<string, { sector: string; sector_display?: string; contrarian: boolean }>;
  onSelectSector?: (sector: string) => void;
  onRefresh?: () => void;
  reviewDate?: string;
  /** ↗ 直达个股复盘（明日清单/合力票/席位活动/陌生席位异动行内；不传零视觉变化） */
  onPickStock?: (symbol: string, name: string) => void;
  /** 嵌入折叠抽屉时可传 undefined，由外层 <details id="hot-money"> 承接锚点防双 ID */
  sectionId?: string;
  /** 嵌入 03 折叠抽屉（2026-12-10 进化审）：不画外框、不重复 <h2>/副标题，数据概览收成紧凑顶部状态条；
   *  席位显微镜/明日清单/合力票/刷新等功能全量保留 */
  embedded?: boolean;
}) {
  const [selectedKey, setSelectedKey] = useState("");
  const detailRef = useRef<HTMLDivElement | null>(null);
  // 席位显微镜（10-01-seat-scope）：跟踪席位 chips + 抽屉入口，卡内自洽——
  // 抽屉写入成功后经 refresh() 让 chips 角标即时更新，不动总览加载链
  const [seatScopeOpen, setSeatScopeOpen] = useState(false);
  const [seatScopeSeat, setSeatScopeSeat] = useState<string | null>(null);
  const trackedSeats = useTrackedSeats(5);
  const openSeatScope = (seat: string | null) => {
    setSeatScopeSeat(seat);
    setSeatScopeOpen(true);
  };
  const closeSeatScope = () => {
    setSeatScopeOpen(false);
    setSeatScopeSeat(null);
  };
  // 两列各自限高独立滚动：切换席位时详情列回到顶部，页面必要时微滚让详情头进视口
  const selectSeat = (key: string) => {
    setSelectedKey(key);
    const detail = detailRef.current;
    if (!detail) return;
    detail.scrollTo({ top: 0 });
    detail.scrollIntoView({ block: "nearest" });
  };
  const { poolAdded, poolBusy, addToPool } = usePoolAdder(reviewDate);
  const poolButton = (tsCode: string, name: string) => {
    const state = poolAdded[tsCode];
    return (
      <button
        type="button"
        className={`queue-pool-btn ${state === "ok" ? "is-done" : state === "fail" ? "is-fail" : ""}`}
        disabled={!reviewDate || poolBusy === tsCode || state === "ok"}
        onClick={() => void addToPool(tsCode, tsCode.slice(0, 6), name)}
        title={state === "ok" ? "已加入今日复盘池" : state === "fail" ? "加入失败，点击重试" : "加入今日复盘池（个股复盘页）"}
        aria-label={`${name}加入复盘池`}
      >
        {state === "ok" ? <Check size={13} aria-hidden="true" /> : <Plus size={13} aria-hidden="true" />}
      </button>
    );
  };
  const orderedSeats = useMemo(() => {
    if (!data) return [];
    return [...data.seats].sort((a, b) => (
      (TIER_GROUP[a.tier] ?? 0) - (TIER_GROUP[b.tier] ?? 0)
      || Number(b.today_records > 0) - Number(a.today_records > 0)
      || Math.abs(b.today_net_yi) - Math.abs(a.today_net_yi)
      || b.record_count - a.record_count
    ));
  }, [data]);
  const selected: HotMoneySeat | null = orderedSeats.find((seat) => seat.key === selectedKey) || orderedSeats[0] || null;
  const watchlist = data?.tomorrow_watchlist || [];
  const synergy = data?.synergy_stocks || [];
  const unknownStocks = data?.unknown_big_stocks || [];
  const candidates = data?.candidate_pool || [];
  const captureView = data ? captureStatusView(data.capture) : null;

  // pending 等披露期间给「约N分钟后自动重试」倒数：以数据到达时刻为基准，
  // 每30秒走秒——后端 retry_after_seconds 是响应生成时刻的剩余秒数
  const [pendingTick, setPendingTick] = useState(() => Date.now());
  // 数据到达时刻存 state 而非 ref：下面的倒数在 render 里就要读它，
  // render 中读 ref.current 违反 react-hooks/refs（8/22 审计 P2#6）
  const [dataArrivedAt, setDataArrivedAt] = useState(0);
  useEffect(() => {
    if (!data || data.capture.state !== "pending") return;
    setDataArrivedAt(Date.now());
    const timer = window.setInterval(() => setPendingTick(Date.now()), 30_000);
    return () => window.clearInterval(timer);
  }, [data]);
  const retryRemainingMin = (() => {
    if (!data || data.capture.state !== "pending") return null;
    const retrySeconds = data.capture.retry_after_seconds;
    if (retrySeconds == null || !dataArrivedAt) return null;
    const elapsed = (pendingTick - dataArrivedAt) / 1000;
    return Math.max(0, Math.ceil((retrySeconds - elapsed) / 60));
  })();

  const stateTone = (seat: HotMoneySeat) => {
    if (seat.state === "今日净买") return "buy";
    if (seat.state === "今日净卖") return "sell";
    if (seat.record_count > 0) return "recent";
    return "quiet";
  };

  // 数据概览（截至日期/今日活跃席位/原始记录/战绩窗口）：独立视图放标题行右侧，抽屉内嵌时收成紧凑状态条
  const headline = data ? (
    <div className="hot-money-headline" aria-label="游资龙虎榜数据概览">
      <span>{captureView?.showTodayMetrics ? "截至" : "已落库"} <b>{captureView?.showTodayMetrics ? data.trade_date : data.capture.latest_captured_date || "--"}</b></span>
      {captureView?.showTodayMetrics && <span>今日活跃 <b>{data.today_active_seat_count}/{data.seats.length}</b></span>}
      {captureView?.showTodayMetrics && <span>原始记录 <b>{data.today_record_count}</b></span>}
      {data.stats_window_sessions != null && <span>战绩窗口 <b>{data.stats_window_sessions}</b> 日</span>}
    </div>
  ) : null;

  return (
    <section
      id={sectionId}
      className={embedded ? "hot-money-panel is-embedded" : "market-heat-panel hot-money-panel"}
    >
      {embedded ? (
        headline && <div className="hot-money-embedded-bar">{headline}</div>
      ) : (
        <div className="market-heat-panel-head compact">
          <div>

            <h2>游资龙虎榜核验</h2>
            <p>原始席位明细 + 超额口径战绩：看谁在买、跟他有没有用，并输出明日清单。</p>
          </div>
          {headline}
        </div>
      )}
      <div className="hot-money-scope-bar">
        <TrackedSeatsStrip
          seats={trackedSeats.data?.seats ?? []}
          loading={trackedSeats.loading}
          error={trackedSeats.error}
          onOpenSeat={openSeatScope}
        />
        <button
          type="button"
          className="seat-scope-entry-btn"
          onClick={() => openSeatScope(null)}
          title="席位显微镜：任意席位自由查（战绩/动向/个股反查/跟踪）"
        >
          <Search size={13} aria-hidden="true" />
          席位显微镜
        </button>
      </div>
      {seatScopeOpen && (
        <SeatScopeDrawer
          focusSeat={seatScopeSeat}
          onClose={closeSeatScope}
          onTrackedChange={trackedSeats.refresh}
        />
      )}
      {data && captureView && !captureView.showTodayMetrics && (
        <div className={`hot-money-capture-status state-${data.capture.state}`} role="status">
          <div>
            <strong>{captureView.title}</strong>
            <span>
              {captureView.detail}
              {retryRemainingMin != null && retryRemainingMin > 0 ? ` · 约${retryRemainingMin}分钟后自动重试` : ""}
            </span>
          </div>
          {onRefresh && (
            <button type="button" onClick={onRefresh} disabled={refreshing} title="立即重新核验龙虎榜">
              <RefreshCw size={14} aria-hidden="true" className={refreshing ? "is-spinning" : ""} />
              <span>{refreshing ? "核验中" : "重新核验"}</span>
            </button>
          )}
        </div>
      )}
      {error ? (
        <div className="market-core-loading text-destructive">{error}</div>
      ) : loading || !data ? (
        <div className="market-core-loading">正在核验龙虎榜营业部明细...</div>
      ) : !selected ? (
        <div className="market-core-loading">当前没有可用的游资席位数据</div>
      ) : (
        <>
          {(watchlist.length > 0 || (data.watch_stats?.length || 0) > 0) && (
            <div className="hot-money-watchlist" aria-label="明日清单">
              <div className="hot-money-block-caption">
                <strong>明日清单</strong>
                <span>由今晚榜单自动生成 · 关注 → 谨慎 → 回避</span>
              </div>
              {(data.watch_stats?.length || 0) > 0 && (
                <div className="hot-money-watch-stats" aria-label="明日清单历史战绩">
                  {data.watch_stats!.map((stat) => (
                    <span key={stat.kind} className={`kind-${stat.kind}`} title={stat.note || "超额=个股T+1收益减当日全部龙虎榜净买样本均值；冲高回落=次日盘中高点收益减收盘收益"}>
                      {watchStatText(stat)}
                    </span>
                  ))}
                </div>
              )}
              {watchlist.length > 0 ? (
                <div className="hot-money-watch-items">
                  {watchlist.map((item) => (
                    <div key={item.ts_code} className={`hot-money-watch-item kind-${item.kind}`}>
                      <i>{WATCH_KIND_LABEL[item.kind]}</i>
                      <strong>
                        <PickableStockName name={item.stock_name} tsCode={item.ts_code} onPickStock={onPickStock} />
                      </strong>
                      <small>
                        {boardTag(item)}
                        {item.limit_streak ? ` · ${item.limit_streak}板` : ""}
                        {item.pct_chg != null ? ` · 今日${signed(item.pct_chg, 1)}` : ""}
                      </small>
                      <span>{item.reasons.join("；")}</span>
                      {poolButton(item.ts_code, item.stock_name)}
                    </div>
                  ))}
                </div>
              ) : (
                <div className="hot-money-empty">
                  {data.capture.state === "pending"
                    ? "今日榜单披露后将自动生成明日清单（盘后约 18:00 落库，无需手动刷新）"
                    : "今日没有触发关注/回避条件的个股"}
                </div>
              )}
            </div>
          )}
          {synergy.length > 0 && (
            <div className="hot-money-synergy" aria-label="今日合力票">
              <div className="hot-money-block-caption">
                <strong>今日合力票</strong>
                <span>≥2 个追踪席位同日净买</span>
              </div>
              <div className="hot-money-watch-items">
                {synergy.map((stock) => (
                  <div key={stock.ts_code} className="hot-money-watch-item kind-focus">
                    <i>{stock.seat_count}席位合力</i>
                    <strong>
                      <PickableStockName name={stock.stock_name} tsCode={stock.ts_code} onPickStock={onPickStock} />
                      {mainlinePicks?.[stock.ts_code] && (
                        <a
                          href="#decision-workbench"
                          className={`hot-money-mainline-badge ${mainlinePicks[stock.ts_code].contrarian ? "is-contrarian" : ""}`}
                          title={`命中主线 ${mainlinePicks[stock.ts_code].sector_display || mainlinePicks[stock.ts_code].sector}${mainlinePicks[stock.ts_code].contrarian ? "（逆势抗跌）" : ""} · 点击回跳主线决策`}
                          onClick={() => onSelectSector?.(mainlinePicks[stock.ts_code].sector)}
                        >
                          主线√
                        </a>
                      )}
                    </strong>
                    <small>
                      {boardTag(stock)}
                      {stock.limit_streak ? ` · ${stock.limit_streak}板` : ""}
                      {stock.float_ratio_pct != null ? ` · 占流通${stock.float_ratio_pct.toFixed(2)}%` : ""}
                    </small>
                    <span>
                      {stock.seat_names.join("、")} 合计{flow(stock.total_net_yi)}
                      {stock.mainline_state === "resonance" ? " · 与确认主线同阵营" : stock.mainline_state === "leader" ? " · 当日领涨阵营" : stock.mainline_state === "against" ? " · 处于承压阵营" : ""}
                    </span>
                    {poolButton(stock.ts_code, stock.stock_name)}
                  </div>
                ))}
              </div>
            </div>
          )}
          <div className="hot-money-grid">
            <div className="hot-money-seat-list" aria-label="追踪游资席位">
              <div className="hot-money-list-caption">
                <span>追踪名单</span>
                <b>{data.from_date.slice(5)} 至 {data.trade_date.slice(5)}</b>
              </div>
              {orderedSeats.map((seat) => {
                const net = seat.today_records > 0 ? seat.today_net_yi : seat.disclosed_net_yi;
                const meta = `${seat.tier} · 归因${seat.confidence} · ${statsSummary(seat.stats)}`;
                return (
                  <button
                    key={seat.key}
                    type="button"
                    className={selected.key === seat.key ? "active" : ""}
                    onClick={() => selectSeat(seat.key)}
                  >
                    <div>
                      <strong>{seat.name}</strong>
                      <small title={meta}>{meta}</small>
                    </div>
                    <span className={stateTone(seat)}>{seat.state}</span>
                    <b className={net > 0 ? "text-up" : net < 0 ? "text-down" : ""}>{seat.record_count ? flow(net) : "--"}</b>
                  </button>
                );
              })}
            </div>
            <div className="hot-money-detail" ref={detailRef}>
              <div className="hot-money-detail-head">
                <div>
                  <span className="market-heat-overline">席位核验</span>
                  <h3>{selected.name}</h3>
                  <p>{selected.note} · 明细范围 {data.lookback} 个交易日 · 战绩窗口 {data.stats_window_sessions ?? "--"} 日</p>
                </div>
                <span className={`hot-money-confidence confidence-${selected.confidence}`}>归因 {selected.confidence}</span>
              </div>
              <div className="hot-money-metrics">
                <div><span>今日状态</span><strong className={selected.today_net_yi > 0 ? "text-up" : selected.today_net_yi < 0 ? "text-down" : ""}>{selected.state}</strong></div>
                <div><span>今日披露净额</span><strong className={selected.today_net_yi > 0 ? "text-up" : selected.today_net_yi < 0 ? "text-down" : ""}>{selected.today_records ? flow(selected.today_net_yi) : "--"}</strong></div>
                <div>
                  <span>T+1 超额战绩</span>
                  <strong className={(selected.stats?.avg_t1_excess_pct || 0) > 0 ? "text-up" : (selected.stats?.avg_t1_excess_pct || 0) < 0 ? "text-down" : ""}>
                    {selected.stats?.avg_t1_excess_pct != null ? signed(selected.stats.avg_t1_excess_pct, 2) : "待评估"}
                  </strong>
                  <small>{selected.stats?.t1_win_rate_pct != null ? `胜率 ${selected.stats.t1_win_rate_pct.toFixed(0)}%（${selected.stats.sample_count}次）` : selected.stats?.win_rate_note || ""}</small>
                </div>
                <div>
                  <span>持仓风格</span>
                  <strong>{selected.stats?.style_label || "样本不足"}</strong>
                  <small>{selected.stats?.one_day_trip_rate != null ? `一日游${selected.stats.one_day_trip_rate.toFixed(0)}% · 续仓${(selected.stats.continuation_rate ?? 0).toFixed(0)}%` : ""}</small>
                </div>
              </div>
              {selected.activities.length === 0 ? (
                <div className="hot-money-empty">近 {data.lookback} 个交易日未匹配到该公开归因席位</div>
              ) : (
                <div className="table-responsive">
                  <table className="table table-sm hot-money-table">
                    <thead>
                      <tr><th>日期</th><th>个股</th><th>行为</th><th className="text-end">净额</th><th className="text-end">买入 / 卖出</th><th className="text-end">当日涨跌</th><th className="text-end">占流通 / T+1</th></tr>
                    </thead>
                    <tbody>
                      {selected.activities.map((activity, index) => (
                        <tr key={`${activity.trade_date}-${activity.ts_code}-${activity.period}-${index}`}>
                          <td><strong>{activity.trade_date.slice(5)}</strong><small>{activity.period}</small></td>
                          <td>
                            <strong>
                              <PickableStockName name={activity.stock_name} tsCode={activity.ts_code} onPickStock={onPickStock} />
                              {activity.limit_streak ? <em className="hot-money-streak">{activity.limit_streak}板</em> : null}
                            </strong>
                            <small>{activity.ts_code} · {boardTag(activity)}</small>
                          </td>
                          <td><span className={`hot-money-behavior ${activity.net_yi > 0 ? "buy" : activity.net_yi < 0 ? "sell" : "flat"}`}>{activity.behavior}</span><small>{activity.seat}</small></td>
                          <td className={`text-end font-mono ${activity.net_yi > 0 ? "text-up" : activity.net_yi < 0 ? "text-down" : ""}`}>{flow(activity.net_yi)}</td>
                          <td className="text-end font-mono"><span className="text-up">{activity.buy_yi.toFixed(2)}</span> / <span className="text-down">{activity.sell_yi.toFixed(2)}</span>亿</td>
                          <td className={`text-end font-mono ${(activity.pct_chg || 0) >= 0 ? "text-up" : "text-down"}`}>{signed(activity.pct_chg)}</td>
                          <td className="text-end font-mono">
                            {activity.float_ratio_pct != null ? `${activity.float_ratio_pct.toFixed(2)}%` : "--"}
                            {" / "}
                            <span className={(activity.t1_pct || 0) > 0 ? "text-up" : (activity.t1_pct || 0) < 0 ? "text-down" : ""}>{activity.t1_pct != null ? signed(activity.t1_pct, 1) : "待出"}</span>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
              <div className="hot-money-source">
                <span>{data.source_label}</span>
                <strong>{data.notes[2] || data.notes[1]}</strong>
              </div>
            </div>
          </div>
          {(unknownStocks.length > 0 || candidates.length > 0) && (
            <div className="hot-money-discover">
              <div className="hot-money-discover-col" aria-label="陌生席位异动个股">
                <div className="hot-money-block-caption">
                  <strong>陌生席位异动个股</strong>
                  <span>以个股聚合 · 排除公共通道 · 同股净买或净卖合计 ≥ 0.5亿</span>
                </div>
                {unknownStocks.length === 0 ? (
                  <div className="hot-money-empty">今日没有达到门槛的陌生席位异动个股</div>
                ) : unknownStocks.map((stock) => (
                  <div key={stock.ts_code} className={`hot-money-discover-item hot-money-stock-alert verdict-${stock.verdict}`}>
                    <div className="hot-money-stock-alert-main">
                      <div className="hot-money-stock-alert-title">
                        <strong>
                          <PickableStockName name={stock.stock_name} tsCode={stock.ts_code} onPickStock={onPickStock} />
                        </strong>
                        {stock.mainline_state === "resonance" && <span className="is-resonance">主线共振</span>}
                        {stock.mainline_state === "leader" && <span className="is-leader">领涨阵营</span>}
                        {stock.mainline_state === "against" && <span className="is-against">承压阵营</span>}
                      </div>
                      <small>{stock.ts_code} · {boardTag(stock)} · {stock.seat_count}个陌生席位</small>
                      <small className="hot-money-stock-alert-seats">
                        {stock.seats.slice(0, 2).map((seat) => {
                          const activity = seat.activity_state === "candidate"
                            ? `候选 · T+1超额${seat.avg_t1_excess_pct != null ? signed(seat.avg_t1_excess_pct, 1) : "待评估"}`
                            : seat.activity_state === "repeat" ? `近窗${seat.active_days}日出现` : "首次";
                          return `${seat.seat} ${flow(seat.net_yi)}（${activity}）`;
                        }).join("；")}
                        {stock.seats.length > 2 ? `；另${stock.seats.length - 2}个席位` : ""}
                      </small>
                    </div>
                    <div className="hot-money-stock-alert-side">
                      <b>{stock.verdict_label}</b>
                      <small className={stock.net_yi > 0 ? "text-up" : stock.net_yi < 0 ? "text-down" : ""}>
                        {stock.direction === "mixed"
                          ? `买${flow(stock.buy_net_yi)} / 卖${flow(-stock.sell_net_yi)}`
                          : `净额 ${flow(stock.net_yi)}`}
                      </small>
                      <div className="hot-money-stock-alert-pool">{poolButton(stock.ts_code, stock.stock_name)}</div>
                    </div>
                  </div>
                ))}
              </div>
              <div className="hot-money-discover-col" aria-label="席位候选池">
                <div className="hot-money-block-caption">
                  <strong>候选池 · 按超额战绩排名</strong>
                  <span>窗口 {data.stats_window_sessions ?? "--"} 日 · 小样本降权</span>
                </div>
                {candidates.length === 0 ? (
                  <div className="hot-money-empty">战绩数据积累中，候选池暂空</div>
                ) : candidates.map((candidate) => (
                  <div key={candidate.seat} className="hot-money-discover-item">
                    <div>
                      <strong>{candidate.seat}</strong>
                      <small>
                        {candidate.buy_count}次净买 · 合计{flow(candidate.total_net_yi)} · T+1超额{candidate.avg_t1_excess_pct != null ? signed(candidate.avg_t1_excess_pct, 2) : "--"}
                        {candidate.t1_win_rate_pct != null ? ` · 胜率${candidate.t1_win_rate_pct.toFixed(0)}%` : ` · ${candidate.sample_count}次样本`}
                      </small>
                    </div>
                    <b className={candidate.score > 0 ? "text-up" : ""}>{candidate.score.toFixed(2)}</b>
                  </div>
                ))}
              </div>
            </div>
          )}
          <div className="hot-money-footnotes">
            {data.notes.map((note) => <span key={note}>{note}</span>)}
          </div>
        </>
      )}
    </section>
  );
}

export default memo(HotMoneyPanel);
