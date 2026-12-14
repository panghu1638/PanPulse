"use client";
/** 盘中节奏 · 情绪周期自足面板（2026-08-29 开盘仪表盘盘中版；08-30 整合）。
 *
 * 单块（2026-12-09 瘦身主包下线右栏「题材聚集 · 接力对照」）：
 * - A 情绪周期盘中位置：4 张较昨卡 + 近12日柱线图 + 今日 live 点叠加 + 池量40情绪门虚线；
 * - C 题材聚集接力退场：SectorContinuityBar 已提供概念线口径的新旧对照，本面板原
 *   东财概念口径的 rotation 与之打架且多一次 getMarketLimitPool 请求——单栏铺满。
 *   （2026-11-12 另移除 D 收盘指数条：盘中指数以页首 IndexTrendsStrip 实时条为准。）
 *
 * 池数据由页面级 useLiveLimitPools 单源供给（与梯队/炸板预警共用，本面板
 * 不自拉任何池）；历史背景（opening-dashboard 本地库）按日期一次自取。
 * B 断板高危移入「炸板预警」面板（BreakWarningPanel）。
 */
import { useEffect, useMemo, useState } from "react";
import dynamic from "next/dynamic";

import { signed } from "@/lib/format";
import { getOpeningDashboard } from "@/lib/api";
import {
  buildLiveCycleChartOption,
  liveSentimentNumbers,
  mergeLiveDay,
} from "@/lib/openingDashboard";
import type { OpeningDashboard } from "@/types";
import type { LiveLimitPools } from "./LiveCoreLadder";

const ReactECharts = dynamic(
  () => import("echarts-for-react").then((mod) => mod.default),
  { ssr: false, loading: () => null },
);
import echartsCore, { CHART_THEME } from "@/lib/echartsCore";

export default function IntradaySentimentPanel({
  date,
  pools,
}: {
  date: string;
  pools: LiveLimitPools;
}) {
  const [opening, setOpening] = useState<OpeningDashboard | null>(null);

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
        <em>{isLiveToday ? "较昨变化" : "归档对照"} · 周期位置</em>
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
      </div>
    </section>
  );
}
