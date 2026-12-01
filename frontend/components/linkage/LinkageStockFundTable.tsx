"use client";

/** 个股资金层子表：板块行展开后渲染。缺数据纪律同板块层。 */
import type { LinkageSectorStocksResponse, LinkageStockRow } from "@/types";
import {
  breakdownSummary,
  formatAmountYuan,
  formatPct,
  formatRatio,
  scoreWithCeiling,
  stockStateClass,
} from "./linkageFundRadarModel";

function pctTone(value: number | null | undefined): string {
  if (value === null || value === undefined) return "";
  return value > 0 ? " lfr-up" : value < 0 ? " lfr-down" : "";
}

export default function LinkageStockFundTable({
  response,
  loading,
  error,
  onOpenStock,
}: {
  response: LinkageSectorStocksResponse | null;
  loading: boolean;
  error: string;
  onOpenStock: (symbol: string, name: string) => void;
}) {
  if (loading) {
    return <p className="lfr-stocks-status linkage-dim">正在读取板块内个股资金…</p>;
  }
  if (error) {
    return (
      <p className="lfr-stocks-status lfr-level-warn" role="alert">
        个股资金读取失败：{error}
      </p>
    );
  }
  if (!response || !response.available) {
    return (
      <p className="lfr-stocks-status lfr-level-warn">
        个股层不可用：
        {response?.risk_warnings?.[0]?.message || "仅最新交易日收盘后可用（回放档不造数）"}
      </p>
    );
  }
  return (
    <div className="lfr-stocks-wrap">
      <p className="lfr-stocks-head linkage-dim">
        {response.sector.sector_name} · 板块状态 {response.sector.sector_state} · 数据日{" "}
        {response.trade_date}
        {response.fund_source ? ` · 资金源 ${response.fund_source}` : ""}
      </p>
      <div className="lfr-table-scroll">
        <table className="lfr-table lfr-stock-table">
          <thead>
            <tr>
              <th scope="col">#</th>
              <th scope="col">个股</th>
              <th scope="col">涨幅</th>
              <th scope="col">主力净流入</th>
              <th scope="col">净流入÷成交额</th>
              <th scope="col">成交额</th>
              <th scope="col">换手</th>
              <th scope="col">量比</th>
              <th scope="col">涨停</th>
              <th scope="col">日内新高</th>
              <th scope="col">资金确认分</th>
              <th scope="col">个股状态</th>
            </tr>
          </thead>
          <tbody>
            {response.stocks.map((stock: LinkageStockRow) => (
              <tr key={stock.symbol} title={breakdownSummary(stock.score_breakdown)}>
                <td className="lfr-mono">{stock.fund_rank ?? "缺数据"}</td>
                <td className="lfr-cell-name">
                  <button
                    type="button"
                    className="lfr-stock-link"
                    title="进入完整复盘"
                    onClick={() => onOpenStock(stock.symbol, stock.name || stock.symbol)}
                  >
                    {stock.name || stock.symbol}
                  </button>
                </td>
                <td className={`lfr-mono${pctTone(stock.pct_chg)}`}>{formatPct(stock.pct_chg)}</td>
                <td className={`lfr-mono${pctTone(stock.net_inflow)}`}>{formatAmountYuan(stock.net_inflow)}</td>
                <td className="lfr-mono">{formatRatio(stock.inflow_to_turnover)}</td>
                <td className="lfr-mono">{formatAmountYuan(stock.amount)}</td>
                <td className="lfr-mono">{formatRatio(stock.turnover_pct === null ? null : stock.turnover_pct / 100, 1)}</td>
                <td className="lfr-mono">{stock.vol_multiple === null || stock.vol_multiple === undefined ? "缺数据" : `${stock.vol_multiple.toFixed(2)}x`}</td>
                <td>{stock.is_limit_up === null ? <span className="lfr-missing">缺数据</span> : stock.is_limit_up ? "涨停" : "—"}</td>
                <td>
                  {stock.new_high_intraday === null ? (
                    <span className="lfr-missing" title="无日内高低价源，显式缺数据">缺数据</span>
                  ) : stock.new_high_intraday ? "新高" : "—"}
                </td>
                <td className="lfr-mono" title={breakdownSummary(stock.score_breakdown)}>
                  {scoreWithCeiling(stock)}
                </td>
                <td>
                  <span className={`lfr-state-chip ${stockStateClass(stock.stock_state)}`} title={stock.state_reason}>
                    {stock.stock_state}
                  </span>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
