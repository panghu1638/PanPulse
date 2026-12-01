"use client";
/** 盘中节奏 · 情绪周期自足面板（2026-08-29 开盘仪表盘盘中版；08-30 整合）。
 *
 * 两块（2026-11-12 移除 D 收盘指数条：盘中指数以页首 IndexTrendsStrip
 * 实时条为准，收盘点位/涨幅重复出现在 LIVE 面板内会误读成今日数据）：
 * - A 情绪周期盘中位置：近12日柱线图 + 今日 live 点叠加 + 池量40情绪门虚线；
 * - C 题材聚集接力：今日 live 聚集 vs 上一归档日，↑加速/→持平/↓散伙。
 *
 * 池数据由页面级 useLiveLimitPools 单源供给（与梯队/炸板预警共用，本面板
 * 不再自拉 up/broken 池）；历史背景（opening-dashboard 本地库）按日期
 * 一次自取。B 断板高危移入「炸板预警」面板（BreakWarningPanel）。
 */
import { useEffect, useMemo, useState } from "react";
import dynamic from "next/dynamic";

import { signed } from "@/lib/format";
import { getMarketLimitPool, getOpeningDashboard } from "@/lib/api";
import {
  buildLiveCycleChartOption,
  compareRotation,
  liveIndustryCounts,
  liveSentimentNumbers,
  mergeLiveDay,
  rotationPrevCounts,
  rotationPrevDate,
} from "@/lib/openingDashboard";
import type {
  MarketLimitStock,
  OpeningDashboard,
} from "@/types";
import type { LiveLimitPools } from "./LiveCoreLadder";

const ReactECharts = dynamic(
  () => import("echarts-for-react").then((mod) => mod.default),
  { ssr: false, loading: () => null },
);
import echartsCore, { CHART_THEME } from "@/lib/echartsCore";

const ARROW_TEXT: Record<string, string> = { up: "↑", flat: "→", down: "↓" };

export default function IntradaySentimentPanel({
  date,
  pools,
  sharedPrevPool,
}: {
  date: string;
  pools: LiveLimitPools;
  /** 页面级昨日涨停池单源（2026-09-23 审查 P3#5）：基准日命中时直接复用，
   * 免掉同参数的重复请求；未命中（rotation 基准日不同/页面未就绪）退回自拉 */
  sharedPrevPool?: { date: string; stocks: MarketLimitStock[] } | null;
}) {
  const [opening, setOpening] = useState<OpeningDashboard | null>(null);
  // C 对照基准：优先昨日东财池（与今日同函数同口径——board_display 概念修正），
  // 拉不到再退回 opening-dashboard 的 tushare 行业口径（口径差异由 source 标注）
  const [prevPoolCounts, setPrevPoolCounts] = useState<Record<string, number> | null>(null);

  // 历史背景：每日期一次（本地库/缓存，重）
  useEffect(() => {
    if (!date) return; // date 为空=页面挂载未落定：不发请求，落定后本效应重跑
    let cancelled = false;
    setOpening(null);
    getOpeningDashboard(date)
      .then((result) => { if (!cancelled) setOpening(result); })
      .catch(() => { if (!cancelled) setOpening(null); });
    return () => { cancelled = true; };
  }, [date]);

  const live = useMemo(
    () => liveSentimentNumbers(pools.upStocks, pools.brokenStocks),
    [pools.upStocks, pools.brokenStocks],
  );
  const baseDate = pools.poolTradeDate || date;
  // 昨日东财池：基准日定了才拉，一次/日期；页面单源已拉同一日档案时直接复用
  useEffect(() => {
    const prevDate = rotationPrevDate(opening?.rotation ?? null, baseDate);
    if (!prevDate) { setPrevPoolCounts(null); return; }
    if (sharedPrevPool && sharedPrevPool.date === prevDate) {
      setPrevPoolCounts(liveIndustryCounts(sharedPrevPool.stocks));
      return;
    }
    let cancelled = false;
    setPrevPoolCounts(null);
    getMarketLimitPool(prevDate, "up", 1000)
      .then((pool) => { if (!cancelled) setPrevPoolCounts(liveIndustryCounts(pool.stocks)); })
      .catch(() => { if (!cancelled) setPrevPoolCounts(null); });
    return () => { cancelled = true; };
  }, [opening, baseDate, sharedPrevPool]);
  const rotationRows = useMemo(() => {
    const prevCounts = prevPoolCounts
      ?? rotationPrevCounts(opening?.rotation ?? null, baseDate);
    return compareRotation(liveIndustryCounts(pools.upStocks), prevCounts);
  }, [pools.upStocks, opening, prevPoolCounts, baseDate]);

  const chartOption = useMemo(() => {
    const days = opening?.sentiment?.days ?? [];
    if (days.length === 0 || !pools.poolTradeDate || pools.poolTradeDate !== date) return null;
    return buildLiveCycleChartOption(mergeLiveDay(days, live, pools.poolTradeDate));
  }, [opening, live, pools.poolTradeDate, date]);

  const prevDay = opening?.sentiment ?? null;
  const brokenTone =
    live.broken_rate == null ? "neutral"
    : live.broken_rate >= 30 ? "down"
    : live.broken_rate >= 20 ? "warn" : "up";
  const poolDelta = prevDay?.pool == null ? null : live.pool - prevDay.pool;
  const streakDelta = prevDay?.top_streak == null ? null : live.top_streak - prevDay.top_streak;
  const brokenRateDelta = prevDay?.broken_rate == null || live.broken_rate == null
    ? null
    : live.broken_rate - prevDay.broken_rate;
  // 直播态判定归一（2026-09-23 审查 P2#3）：此前这里自算第四种口径，与
  // pools.isLiveToday 并存——现在全页只认三池钩子的单一判定
  const isLiveToday = pools.isLiveToday;

  return (
    <section id="intraday-sentiment" className="market-layer" aria-label="盘中情绪周期">
      <div className="market-layer-head">
        <span className={isLiveToday ? "" : "is-archive"}>{isLiveToday ? "LIVE" : "ARCHIVE"}</span>
        <h2>情绪周期 · {isLiveToday ? "盘中" : "档案"}</h2>
        <em>{isLiveToday ? "较昨变化" : "归档对照"} · 周期位置 · 题材接力</em>
      </div>
      {pools.error && <div className="notice" role="alert">{pools.error}</div>}
      <div className="od-opening-grid">
        <section className="od-cycle-panel market-heat-panel" aria-label="情绪周期盘中位置">
          <div className="market-heat-panel-head compact">
            <div>
              <h2>
                周期位置 · 今日 vs 近12日
                {isLiveToday && <b className="od-live-badge">LIVE</b>}
              </h2>
              <p>
                {pools.loading && !opening ? "正在读取…" : `基准日 ${opening?.trade_date ?? "待档"} · 近12日`}
              </p>
            </div>
          </div>
          <div className="od-cycle-cards">
            <div className="od-stat">
              <span>池量较昨</span>
              <b className={poolDelta == null ? "" : poolDelta >= 0 ? "text-up" : "text-down"}>
                {signed(poolDelta, 0, "家")}
              </b>
              <small>{prevDay?.pool != null ? `昨${prevDay.pool}家` : "昨日基准待档"}</small>
            </div>
            <div className="od-stat">
              <span>高度较昨</span>
              <b className={streakDelta == null ? "" : streakDelta >= 0 ? "text-up" : "text-down"}>
                {signed(streakDelta, 0, "板")}
              </b>
              <small>
                {prevDay?.top_streak != null ? `昨${prevDay.top_streak}板` : "昨日基准待档"}
              </small>
            </div>
            <div className="od-stat">
              <span>连板数</span>
              <b>{live.lianban}</b>
              <small>{prevDay?.lianban != null ? `昨${prevDay.lianban} · ` : ""}≥2板</small>
            </div>
            <div className={`od-stat od-stat--${brokenTone}`}>
              <span>炸板率较昨</span>
              <b className={brokenRateDelta == null ? "" : brokenRateDelta >= 0 ? "text-up" : "text-down"}>
                {signed(brokenRateDelta, 1, "pp")}
              </b>
              <small>{prevDay?.broken_rate != null ? `昨${prevDay.broken_rate}%` : "昨日基准待档"}</small>
            </div>
          </div>
          {chartOption ? (
            <div className="od-cycle-chart">
              <ReactECharts echarts={echartsCore} theme={CHART_THEME} option={chartOption} style={{ height: 190 }} notMerge lazyUpdate />
              <p className="od-live-chart-note">琥珀点=今日 · 虚线=池量40情绪门</p>
            </div>
          ) : (
            <div className="od-live-chart-note">
              {opening ? "当前池非本日实时档（盘前回退/历史日），仅展示归档序列" : "情绪周期背景读取中…"}
            </div>
          )}
        </section>

        <section className="od-rotation-panel market-heat-panel" aria-label="题材聚集接力">
          <div className="market-heat-panel-head compact">
            <div>
              <h2>题材聚集 · 接力对照</h2>
              <p>
                今日 {isLiveToday ? "live" : "归档"}聚集 vs 昨日东财池（同概念口径{prevPoolCounts ? "" : "，基准降级为行业口径"}）·
                ↑加速 →持平 ↓散伙 · ≥2家入列
              </p>
            </div>
          </div>
          {rotationRows.length === 0 ? (
            <div className="od-risk-empty">{pools.loading ? "正在读取…" : "暂无聚集对照数据"}</div>
          ) : (
            <div className="od-relay-row">
              {rotationRows.map((row) => (
                <span
                  key={row.industry}
                  className={`od-relay-chip od-relay-chip--${row.arrow}`}
                  title={`${row.industry} 上一档 ${row.prev} 家 → 今日 ${row.today} 家`}
                >
                  <b>{ARROW_TEXT[row.arrow]}</b>
                  {row.industry}
                  <i>{row.today}<em>/{row.prev}</em></i>
                </span>
              ))}
            </div>
          )}
        </section>
      </div>
    </section>
  );
}
