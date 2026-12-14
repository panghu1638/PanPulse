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

/** 份额来源（2026-12-10 进化审：写清 Tushare fund_share 与沪深交易所官网两源口径） */
const SOURCE_NOTE = "Tushare fund_share / 沪深交易所官网口径";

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

/** ETF 份额复盘（2026-11-05 P1）：只展示，不参与任何闸值；口径见后端 etf_share_review.py。
 *  embedded（2026-12-10 进化审）：嵌入 03 折叠抽屉时不再自画 .market-heat-panel 外框与 <h2> 标题行
 *  （标题由外层 <summary> 统一承接），只留一行紧凑口径元信息，消除展开后的双标题/双边框套娃。 */
function EtfShareReviewPanel({
  date,
  embedded = false,
  onSettled,
}: {
  date: string;
  embedded?: boolean;
  onSettled?: (date: string) => void;
}) {
  const [data, setData] = useState<EtfShareReviewResponse | null>(null);
  const [error, setError] = useState(false);
  const [range, setRange] = useState<number>(250);
  const [themeWindow, setThemeWindow] = useState<"1d" | "5d">("1d");

  useEffect(() => {
    let alive = true;
    setError(false);
    getEtfShareReview(date || undefined)
      .then((resp) => {
        if (alive) {
          setData(resp);
          onSettled?.(date);
        }
      })
      .catch(() => {
        if (alive) {
          setError(true);
          onSettled?.(date);
        }
      });
    return () => { alive = false; };
  }, [date, onSettled]);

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
  // 2026-12-10 进化审 P0：指数/份额/金额三个读数对齐到同一有效锚点（锚定 data.trade_date），
  // stale 回落时不再出现「指数有值、份额却缺档」的自相矛盾；芯片标注各自读数所属日期
  const summary = data?.huijin ? huijinSummary(data.huijin, data.trade_date) : null;
  const meta = `T+1 份额（${SOURCE_NOTE}）· ${fmtDate(data?.trade_date)} · 只展示，不入闸`;
  // 2026-12-10 进化审 P1：剔除条数分「当日」与「区间累计」两个口径（count/today_count 与 items 同口径）
  const excludedToday = data?.excluded?.today_count ?? data?.excluded?.count ?? 0;
  const excludedTotal = data?.excluded?.total_count;

  const content = (
    <>
      {error && <p className="etf-share-banner warn">ETF份额复盘读取失败</p>}
      {!data && !error && <p className="etf-share-empty">正在读取 ETF 份额...</p>}
      {banner && <p className={`etf-share-banner ${banner.tone}`}>{banner.text}</p>}
      {data && data.status !== "unavailable" && (
        <div className="etf-share-body">
          {data.huijin && summary && (
            <div className="etf-share-block">
              <div className="etf-share-block-head">
                {/* 2026-12-10 进化审：去锚定改名——不再以「国家队/汇金」命名区块，如实描述为代表篮子 */}
                <h3>核心宽基 ETF 份额 · 20只代表篮子</h3>
                <div className="etf-share-toggle">
                  {RANGES.map(([label, n]) => (
                    <button key={n} type="button" className={range === n ? "active" : ""} onClick={() => setRange(n)}>{label}</button>
                  ))}
                </div>
              </div>
              <p className="etf-share-note etf-share-basket-note">篮子沿用 {data.huijin.as_of} 样本，为全市场投资者合计申赎，不代表单一机构交易。</p>
              <div className="etf-share-chips">
                <span>{summary.levelAsOfDate ? `${summary.levelAsOfDate} ` : ""}加仓指数 <strong>{summary.level}</strong></span>
                <span>{summary.asOfDate ? `${summary.asOfDate} ` : ""}份额变化 <strong>{summary.lastFlow}</strong></span>
                <span>{summary.asOfDate ? `${summary.asOfDate} ` : ""}净申赎金额 <strong>{summary.lastAmt}</strong></span>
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
              口径 · 指数映射覆盖 {data.coverage?.mapped_amount_pct ?? "--"}%（按成交额）· 未映射 {data.coverage?.unmapped_count ?? "--"} 只 · 当日剔除 {excludedToday} 条假跳变{excludedTotal != null ? ` · 区间累计 ${excludedTotal} 条` : ""}
            </summary>
            <p>份额 = Tushare fund_share / 沪深交易所官网口径（两源逐只核对一致；Tushare 当日未就绪时回退交易所官网直连）；金额 = 日度份额变化 × 当日收盘价，逐日累加。</p>
            <p>剔除：上市首日（募集份额不算申购）、份额折算（份额比 ≈ 价格反比）。「当日剔除」只计最新完整交易日，「区间累计」为回填区间内的全部剔除。跨缺档日不拼接，窗口含缺档即不计数。</p>
            <p>份额变化是所有投资者申赎的合计，名单只是 2025 年报的历史标签，不能证明任何机构当日交易。仅供内部复盘。</p>
          </details>
        </div>
      )}
    </>
  );

  if (embedded) {
    return (
      <section id="etf-share-review" className="etf-share-panel is-embedded" aria-label="ETF份额复盘">
        <p className="etf-share-meta">{meta}</p>
        {content}
      </section>
    );
  }
  return (
    <section id="etf-share-review" className="market-heat-panel etf-share-panel" aria-label="ETF份额复盘">
      <div className="market-heat-panel-head compact">
        <div>
          <h2>ETF 份额复盘 · 按跟踪指数归并</h2>
          <p>{meta}</p>
        </div>
      </div>
      {content}
    </section>
  );
}

export default memo(EtfShareReviewPanel);
