"use client";
/** 开盘决策仪表盘面板：①情绪周期（四数+12日趋势图）、③题材聚集轮动、④断板高危。
 *
 * 数据来自 /api/stocks/market/opening-dashboard（本地库聚合，毫秒级）；
 * 口径文案在 lib/openingDashboard.ts 纯函数里，测试锁口径。
 * ②指数 regime 卡在 MarketOverviewPanel.StyleIndexStrip（同一份 style_indexes 数据）。
 */
import { useEffect, useMemo, useState } from "react";
import dynamic from "next/dynamic";
import dayjs from "dayjs";

import {
  buildSentimentChartOption,
  rotationTagLabel,
  streakTrendNote,
} from "@/lib/openingDashboard";
import type { OpeningDashboard, OpeningRotationRow } from "@/types";
import HighRiskList from "./market-heat/HighRiskList";

// echarts 只在客户端渲染（KlineChart 同款接线）
const ReactECharts = dynamic(
  () => import("echarts-for-react").then((mod) => mod.default),
  { ssr: false, loading: () => null },
);
import echartsCore, { CHART_THEME } from "@/lib/echartsCore";

interface PanelProps {
  data: OpeningDashboard | null;
  loading: boolean;
  error: string;
}

function PanelLoading({ text }: { text: string }) {
  return <div className="market-core-loading">{text}</div>;
}

/** 档案日标注：盘后 15:00-17:30 当日日档未落（zt_archive 17:30 起入库），
 *  三块面板展示的还是昨日档案——无标注会被当成当日（2026-09-18 二轮审查）。
 *  数据基准日≠今日就明示（读钟挂载后落定，P2-2 同族）。 */
function OdArchiveBadge({ tradeDate }: { tradeDate?: string }) {
  const [today, setToday] = useState("");
  useEffect(() => {
    setToday(dayjs().format("YYYY-MM-DD"));
  }, [tradeDate]);
  if (!tradeDate || !today || tradeDate === today) return null;
  return (
    <span className="od-archive-badge" title="开盘仪表盘数据基准日（当日日档 17:30 起才入库）">
      昨日档案 {tradeDate.slice(5).replace("-", "/")}
    </span>
  );
}

/** ① 情绪周期：池量/最高板/连板/炸板率 四卡 + 近12日「池量柱+高度线」。 */
export function SentimentCyclePanel({ data, loading, error }: PanelProps) {
  const sentiment = data?.sentiment ?? null;
  const chartOption = useMemo(
    () => (sentiment ? buildSentimentChartOption(sentiment.days) : null),
    [sentiment],
  );
  if (loading && !sentiment) return <PanelLoading text="正在读取情绪周期..." />;
  if (!sentiment) {
    return (
      <div className="notice" role="alert">{error || "情绪周期数据暂不可用"}</div>
    );
  }
  const brokenTone =
    sentiment.broken_rate == null ? "neutral"
    : sentiment.broken_rate >= 30 ? "down"
    : sentiment.broken_rate >= 20 ? "warn" : "up";
  // 口径与 lib/openingDashboard.sentimentGateOpen 同源（池≥40 或 高度≥4），
  // 但 OpeningSentiment.broken 为可空，与 LiveSentimentNumbers 类型对不上，
  // 按任务约保持内联不新增适配层（2026-11-04 D2）；阈值改动须两侧同步
  const gateOk = sentiment.pool >= 40 || sentiment.top_streak >= 4;
  return (
    <section className="od-cycle-panel market-heat-panel" aria-label="情绪周期">
      <div className="market-heat-panel-head compact">
        <div>
          <h2>情绪周期 · 高度与池量 <OdArchiveBadge tradeDate={data?.trade_date} /></h2>
          <p>
            池量/高度/连板=tushare 日档 · 炸板率=东财池（缺档日为空）·
            {/* D2（2026-11-04 口径去冲突）：此门是跟风票可信度滤网，非开仓闸——
                与同屏「限仓 X%」不再打架（开仓闸冰点=池<20 且 高度≤2，另一套口径） */}
            跟风滤网（池≥40 或 高度≥4，非开仓闸）：
            <b className={gateOk ? "od-gate-ok" : "od-gate-blocked"}>
              {gateOk ? "通过" : "关闭"}
            </b>
          </p>
        </div>
      </div>
      <div className="od-cycle-cards">
            <div className="od-stat">
              <span>池量·tushare</span>
              <b>{sentiment.pool}</b>
              <small>家 · 全口径（判词 KPI 的涨停池为东财口径，两者常不相等）</small>
            </div>
        <div className="od-stat">
          <span>最高板</span>
          <b>
            {sentiment.top_streak}
            {sentiment.streak_delta != null && sentiment.streak_delta !== 0 && (
              <i className={sentiment.streak_delta > 0 ? "text-up" : "text-down"}>
                {sentiment.streak_delta > 0 ? "↑" : "↓"}
                {Math.abs(sentiment.streak_delta)}
              </i>
            )}
          </b>
          <small>{streakTrendNote(sentiment.days) || "高度"}</small>
        </div>
        <div className="od-stat">
          <span>连板数</span>
          <b>{sentiment.lianban}</b>
          <small>家（≥2板）</small>
        </div>
        <div className={`od-stat od-stat--${brokenTone}`}>
          <span>炸板率</span>
          <b>{sentiment.broken_rate == null ? "—" : `${sentiment.broken_rate}%`}</b>
          <small>
            {sentiment.broken == null ? "东财缺档" : `${sentiment.broken} 家炸板`}
            {sentiment.broken_rate != null && sentiment.broken_rate >= 30 ? " · 分歧加大" : ""}
          </small>
        </div>
      </div>
      {chartOption && (
        <div className="od-cycle-chart">
          <ReactECharts echarts={echartsCore} theme={CHART_THEME} option={chartOption} style={{ height: 190 }} notMerge lazyUpdate />
        </div>
      )}
    </section>
  );
}

/** ③ 题材聚集轮动：近5日行业涨停聚集矩阵，连续聚集/新起/消散一眼可见。 */
export function IndustryRotationPanel({ data, loading, error }: PanelProps) {
  const rotation = data?.rotation ?? null;
  if (loading && !rotation) return <PanelLoading text="正在读取题材聚集..." />;
  if (!rotation || rotation.rows.length === 0) {
    return (
      <div className="notice" role="alert">{error || "题材聚集轮动数据暂不可用"}</div>
    );
  }
  const latestCol = rotation.dates.length - 1;
  return (
    <section className="od-rotation-panel market-heat-panel" aria-label="题材聚集轮动">
      <div className="market-heat-panel-head compact">
        <div>
          <h2>题材聚集轮动 · 近{rotation.dates.length}日 <OdArchiveBadge tradeDate={data?.trade_date} /></h2>
          <p>各行业涨停家数矩阵 · 聚集≥3家=主线口径 · 标签=连续聚集/新起/消散（今日 vs 昨日）</p>
        </div>
      </div>
      <div className="od-rotation-table-wrap">
        <table className="od-rotation-table">
          <thead>
            <tr>
              <th>行业</th>
              {rotation.dates.map((d, i) => (
                <th key={d} className={i === latestCol ? "od-col-latest" : ""}>
                  {d.slice(5).replace("-", "/")}
                </th>
              ))}
              <th>标签</th>
            </tr>
          </thead>
          <tbody>
            {rotation.rows.map((row: OpeningRotationRow) => (
              <tr key={row.industry}>
                <td className="od-rot-industry">{row.industry}</td>
                {row.counts.map((c, i) => (
                  <td
                    key={`${row.industry}-${rotation.dates[i]}`}
                    className={[
                      i === latestCol ? "od-col-latest" : "",
                      c != null && c >= 3 ? "od-cell-strong" : "",
                    ].join(" ").trim()}
                  >
                    {c == null ? "·" : c}
                  </td>
                ))}
                <td>
                  {row.tag ? (
                    <span className={`od-tag od-tag--${row.tag}`}>{rotationTagLabel(row.tag)}</span>
                  ) : (
                    <span className="od-tag od-tag--none">—</span>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

/** ④ 断板高危名单：连板≥2 且换手/开板超标的票——次日竞价要盯的名单。 */
export function HighRiskPanel({
  data,
  loading,
  error,
  onPickStock,
}: PanelProps & { onPickStock?: (symbol: string, name: string) => void }) {
  const stocks = data?.high_risk ?? [];
  if (loading && !data) return <PanelLoading text="正在读取断板高危名单..." />;
  if (!data) {
    return <div className="notice" role="alert">{error || "断板高危名单暂不可用"}</div>;
  }
  return (
    <section className="od-risk-panel market-heat-panel" aria-label="断板高危名单">
      <div className="market-heat-panel-head compact">
        <div>
          <h2>断板高危 · 明日竞价名单 <OdArchiveBadge tradeDate={data?.trade_date} /></h2>
          <p>连板≥2 且 末板换手超阈值（&lt;60亿盘&gt;20%、60亿+盘&gt;15%）或 开板≥5次</p>
        </div>
      </div>
      <HighRiskList stocks={stocks} onPickStock={onPickStock} />
    </section>
  );
}
