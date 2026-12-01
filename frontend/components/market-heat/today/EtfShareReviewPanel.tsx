"use client";

import dynamic from "next/dynamic";
import { memo, useEffect, useMemo, useState } from "react";
import type { EtfShareReviewResponse, EtfShareThemeRow } from "@/types";
import { getEtfShareReview } from "@/lib/api";
import echartsCore, { CHART_THEME } from "@/lib/echartsCore";
import { fmtDate, fmtFlow, huijinChart, huijinSummary, reviewBanner, themeRowLabel } from "./etfShareReviewModel";

const ReactECharts = dynamic(
  () => import("echarts-for-react").then((mod) => mod.default),
  { ssr: false, loading: () => null },
);

const RANGES = [["近3月", 60], ["近6月", 120], ["近1年", 250]] as const;

function ThemeList({ rows, empty }: { rows: EtfShareThemeRow[]; empty: string }) {
  if (rows.length === 0) return <p className="etf-share-empty">{empty}</p>;
  return (
    <ol className="etf-share-theme-list">
      {rows.map((row) => {
        const label = themeRowLabel(row);
        return (
          <li key={row.index_code ?? row.index_name ?? ""}>
            <details>
              <summary>
                <span className="etf-share-theme-name">{label.title}{!label.mapped && <em>未映射</em>}</span>
                <small>{label.sector}</small>
                <strong className={row.flow_amt_yi >= 0 ? "up" : "down"}>{fmtFlow(row.flow_amt_yi)}</strong>
              </summary>
              <table>
                <tbody>
                  {row.etfs.map((etf) => (
                    <tr key={etf.ts_code}>
                      <td>{etf.ts_code.slice(0, 6)}</td>
                      <td>{etf.name}</td>
                      <td>{fmtFlow(etf.flow_share_yi, "亿份")}</td>
                      <td>{fmtFlow(etf.flow_amt_yi)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </details>
          </li>
        );
      })}
    </ol>
  );
}

/** ETF 份额复盘（2026-11-05 P1）：只展示，不参与任何闸值；口径见后端 etf_share_review.py。 */
function EtfShareReviewPanel({ date }: { date: string }) {
  const [data, setData] = useState<EtfShareReviewResponse | null>(null);
  const [error, setError] = useState(false);
  const [range, setRange] = useState<number>(250);
  const [themeWindow, setThemeWindow] = useState<"1d" | "5d">("1d");

  useEffect(() => {
    let alive = true;
    setError(false);
    getEtfShareReview(date || undefined)
      .then((resp) => { if (alive) setData(resp); })
      .catch(() => { if (alive) setError(true); });
    return () => { alive = false; };
  }, [date]);

  const chartOption = useMemo(() => {
    if (!data?.huijin) return null;
    const chart = huijinChart(data.huijin.series, range);
    return {
      tooltip: { trigger: "axis" },
      legend: { data: ["日份额变化(亿份)", "加仓指数"], top: 0 },
      grid: { left: 48, right: 48, top: 30, bottom: 28 },
      xAxis: { type: "category", data: chart.dates },
      yAxis: [{ type: "value", name: "亿份" }, { type: "value", name: "指数", scale: true }],
      series: [
        {
          name: "日份额变化(亿份)", type: "bar", data: chart.flows,
          itemStyle: { color: (p: { value: number | null }) => ((p.value ?? 0) >= 0 ? "#d9534f" : "#3c9a5f") },
        },
        {
          name: "加仓指数", type: "line", yAxisIndex: 1, data: chart.levels, showSymbol: false, connectNulls: false,
          markLine: { silent: true, symbol: "none", data: [{ yAxis: 100 }], lineStyle: { type: "dashed" } },
        },
      ],
    };
  }, [data, range]);

  const banner = data ? reviewBanner(data) : null;
  const board = data?.themes?.[themeWindow] ?? null;
  const summary = data?.huijin ? huijinSummary(data.huijin) : null;

  return (
    <section id="etf-share-review" className="market-heat-panel etf-share-panel" aria-label="ETF份额复盘">
      <div className="market-heat-panel-head compact">
        <div>
          <h2>ETF 份额复盘 · 按跟踪指数归并</h2>
          <p>T+1 份额（Tushare fund_share，交易所口径）· {fmtDate(data?.trade_date)} · 只展示，不入闸</p>
        </div>
      </div>
      {error && <p className="etf-share-banner warn">ETF份额复盘读取失败</p>}
      {!data && !error && <p className="etf-share-empty">正在读取 ETF 份额...</p>}
      {banner && <p className={`etf-share-banner ${banner.tone}`}>{banner.text}</p>}
      {data && data.status !== "unavailable" && (
        <div className="etf-share-body">
          {data.huijin && summary && (
            <div className="etf-share-block">
              <div className="etf-share-block-head">
                <h3>国家队宽基 · 汇金{data.huijin.as_of}名单（20只）</h3>
                <div className="etf-share-toggle">
                  {RANGES.map(([label, n]) => (
                    <button key={n} type="button" className={range === n ? "active" : ""} onClick={() => setRange(n)}>{label}</button>
                  ))}
                </div>
              </div>
              <div className="etf-share-chips">
                <span>加仓指数 <strong>{summary.level}</strong></span>
                <span>当日份额 <strong>{summary.lastFlow}</strong></span>
                <span>当日金额 <strong>{summary.lastAmt}</strong></span>
              </div>
              {chartOption && (
                <ReactECharts echarts={echartsCore} theme={CHART_THEME} option={chartOption} style={{ height: 260, width: "100%" }} notMerge lazyUpdate />
              )}
              <details className="etf-share-members">
                <summary>名单明细（1日 / 5日份额变化）</summary>
                <table>
                  <thead><tr><th>代码</th><th>名称</th><th>2025年报持仓(亿份)</th><th>现份额(亿份)</th><th>1日</th><th>5日</th></tr></thead>
                  <tbody>
                    {data.huijin.members.map((m) => (
                      <tr key={m.ts_code}>
                        <td>{m.ts_code.slice(0, 6)}</td><td>{m.name}</td><td>{m.holding_yi_share_2025ar.toFixed(1)}</td>
                        <td>{m.total_share_yi == null ? "缺档" : m.total_share_yi.toFixed(1)}</td>
                        <td>{fmtFlow(m.flow_1d_yi, "")}</td><td>{fmtFlow(m.flow_5d_yi, "")}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                <p className="etf-share-note">{data.huijin.note}</p>
              </details>
            </div>
          )}

          <div className="etf-share-block">
            <div className="etf-share-block-head">
              <h3>主题 ETF 申赎榜 · 按金额（宽基已剔除）</h3>
              <div className="etf-share-toggle">
                {(["1d", "5d"] as const).map((w) => (
                  <button key={w} type="button" className={themeWindow === w ? "active" : ""} onClick={() => setThemeWindow(w)}>
                    {w === "1d" ? "1日" : "5日"}
                  </button>
                ))}
              </div>
            </div>
            {board ? (
              <div className="etf-share-theme-grid">
                <div><h4>净申购 Top10</h4><ThemeList rows={board.inflow} empty="无净申购指数" /></div>
                <div><h4>净赎回 Top10</h4><ThemeList rows={board.outflow} empty="无净赎回指数" /></div>
              </div>
            ) : (
              <p className="etf-share-empty">窗口内有缺档日，不计数</p>
            )}
          </div>

          <div className="etf-share-block">
            <h3>板块 × ETF 背离（阈值 {data.divergence?.threshold_yi ?? "--"} 亿，仅提示）</h3>
            {data.divergence?.status !== "ready" ? (
              <p className="etf-share-empty">板块涨跌暂不可用，背离不判定</p>
            ) : data.divergence.items.length === 0 ? (
              <p className="etf-share-empty">今日无超阈值背离</p>
            ) : (
              <ul className="etf-share-divergence">
                {data.divergence.items.map((item) => <li key={item.sector} className={item.kind}>{item.text}</li>)}
              </ul>
            )}
          </div>

          <details className="etf-share-method">
            <summary>
              口径 · 指数映射覆盖 {data.coverage?.mapped_amount_pct ?? "--"}%（按成交额）· 未映射 {data.coverage?.unmapped_count ?? "--"} 只 · 剔除 {data.excluded?.count ?? 0} 条假跳变
            </summary>
            <p>份额 = Tushare fund_share（与沪深交易所官方报表逐只核对一致）；金额 = 日度份额变化 × 当日收盘价，逐日累加。</p>
            <p>剔除：上市首日（募集份额不算申购）、份额折算（份额比 ≈ 价格反比）。跨缺档日不拼接，窗口含缺档即不计数。</p>
            <p>份额变化是所有投资者申赎的合计，名单只是 2025 年报的历史标签，不能证明任何机构当日交易。仅供内部复盘。</p>
          </details>
        </div>
      )}
    </section>
  );
}

export default memo(EtfShareReviewPanel);
