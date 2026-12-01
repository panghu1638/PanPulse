"use client";

/**
 * 板块 → 个股连续下钻抽屉。
 *
 * 第一层：板块成分股完整榜单，支持涨幅/主力净流入排序与本地搜索。
 * 第二层：仍在抽屉内加载个股行情、K线、资金流与量价指标；只有明确点击
 * “进入完整复盘”才离开 /linkage，避免图谱上下文被整页跳转打断。
 */
import { useEffect, useMemo, useRef, useState } from "react";
import KlineChart from "@/components/KlineChart";
import { useNavigateToReviewStock } from "@/components/useReviewStockNavigation";
import {
  getKline, getMoneyflow, getQuote, getSectorDrilldown, getStockIndicators,
} from "@/lib/api";
import type {
  KlineItem, MoneyflowItem, Quote, SectorDrilldownResponse, SectorDrilldownStock, StockIndicators,
} from "@/types";

type SortKey = "pct" | "fund";
type StockDetail = {
  quote: Quote | null;
  kline: KlineItem[];
  moneyflow: MoneyflowItem[];
  indicators: StockIndicators | null;
};

export default function SectorDrilldownDrawer({
  sector,
  onClose,
}: {
  sector: string | null;
  onClose: () => void;
}) {
  const [response, setResponse] = useState<SectorDrilldownResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [sortKey, setSortKey] = useState<SortKey>("pct");
  const [searchText, setSearchText] = useState("");
  const [selectedStock, setSelectedStock] = useState<SectorDrilldownStock | null>(null);
  const [detail, setDetail] = useState<StockDetail | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState("");
  const drawerRef = useRef<HTMLElement | null>(null);
  const closeRef = useRef<HTMLButtonElement | null>(null);
  // 进入完整复盘：全站统一跳转收口（2026-10-02 阶段 1 去整页刷新），客户端导航
  const navigateToReviewStock = useNavigateToReviewStock();

  useEffect(() => {
    if (!sector) return;
    let alive = true;
    setLoading(true);
    setError("");
    setResponse(null);
    setSelectedStock(null);
    setSearchText("");
    getSectorDrilldown(sector)
      .then((r) => {
        if (!alive) return;
        setResponse(r);
        if (!r.found) setError("该板块暂无成分股数据（数据源断供或板块未覆盖）");
      })
      .catch((e: Error) => alive && setError(e?.message || "板块个股获取失败"))
      .finally(() => alive && setLoading(false));
    return () => { alive = false; };
  }, [sector]);

  useEffect(() => {
    if (!sector) return;
    const restoreFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    closeRef.current?.focus();

    const trapDrawerFocus = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        if (selectedStock) setSelectedStock(null);
        else onClose();
        return;
      }
      if (event.key !== "Tab" || !drawerRef.current) return;
      const focusables = Array.from(
        drawerRef.current.querySelectorAll<HTMLElement>(
          "button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex='-1'])",
        ),
      ).filter((node) => node.offsetParent !== null);
      if (focusables.length === 0) return;
      const first = focusables[0];
      const last = focusables[focusables.length - 1];
      const active = document.activeElement;
      if (event.shiftKey && active === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && active === last) {
        event.preventDefault();
        first.focus();
      }
    };

    window.addEventListener("keydown", trapDrawerFocus);
    return () => {
      window.removeEventListener("keydown", trapDrawerFocus);
      restoreFocus?.focus();
    };
  }, [sector, onClose, selectedStock]);

  useEffect(() => {
    if (!selectedStock) {
      setDetail(null);
      setDetailError("");
      return;
    }
    let alive = true;
    const fallbackDate = new Date();
    const date = response?.trade_date || [
      fallbackDate.getFullYear(),
      String(fallbackDate.getMonth() + 1).padStart(2, "0"),
      String(fallbackDate.getDate()).padStart(2, "0"),
    ].join("-");
    setDetailLoading(true);
    setDetailError("");
    Promise.all([
      getQuote(selectedStock.symbol, date).catch(() => null),
      getKline(selectedStock.symbol, 120, date).catch(() => []),
      getMoneyflow(selectedStock.symbol, 20, date).catch(() => []),
      getStockIndicators(selectedStock.symbol, 160, date).catch(() => null),
    ]).then(([quote, kline, moneyflow, indicators]) => {
      if (!alive) return;
      setDetail({ quote, kline, moneyflow, indicators });
      if (!quote && kline.length === 0 && moneyflow.length === 0) {
        setDetailError("个股分析数据暂不可用");
      }
    }).finally(() => alive && setDetailLoading(false));
    return () => { alive = false; };
  }, [selectedStock, response?.trade_date]);

  const stocks = useMemo(() => response?.stocks ?? [], [response]);
  const fundAvailable = response?.fund_available ?? false;
  const fundCoverage = response?.fund_coverage ?? 0;
  const effectiveSort: SortKey = sortKey === "fund" && !fundAvailable ? "pct" : sortKey;
  const sorted = useMemo(() => {
    const keyword = searchText.trim().toLowerCase();
    const rows = stocks.filter((s) => !keyword || s.name.toLowerCase().includes(keyword) || s.symbol.includes(keyword));
    if (effectiveSort === "fund") {
      rows.sort((a, b) => (b.fund_net_yi ?? -1e9) - (a.fund_net_yi ?? -1e9));
    } else {
      rows.sort((a, b) => (b.pct_chg ?? -1e9) - (a.pct_chg ?? -1e9));
    }
    return rows;
  }, [stocks, effectiveSort, searchText]);

  if (!sector) return null;

  const openFullReview = (stock: SectorDrilldownStock) => {
    navigateToReviewStock(stock.symbol, stock.name);
  };

  return (
    <div className="drill-mask" onClick={onClose} role="presentation">
      <aside
        ref={drawerRef}
        className="drill-drawer"
        onClick={(event) => event.stopPropagation()}
        role="dialog"
        aria-modal={true}
        aria-label={`${sector} 板块个股`}
      >
        <div className="drill-head">
          <div>
            {selectedStock ? (
              <>
                <button type="button" className="drill-back" onClick={() => setSelectedStock(null)}>
                  ← 返回板块列表
                </button>
                <h2>{selectedStock.name}</h2>
                <small>{selectedStock.symbol} · {sector}</small>
              </>
            ) : (
              <>
                <h2>{sector}</h2>
                <small>
                  {loading
                    ? "成分股读取中…"
                    : response?.total && response.total > stocks.length
                      ? `前 ${stocks.length}/${response.total} 只成分股`
                      : `${stocks.length} 只成分股`}
                  {response?.trade_date ? ` · ${response.trade_date}` : ""}
                  {response?.source === "tencent" ? " · 备源" : ""}
                </small>
              </>
            )}
          </div>
          <button type="button" ref={closeRef} className="drill-close" onClick={onClose} aria-label="关闭">×</button>
        </div>

        {selectedStock ? (
          <div className="drill-detail">
            <div className="drill-detail-metrics">
              <Metric
                label="涨幅"
                value={(detail?.quote?.pct_chg ?? selectedStock.pct_chg) == null ? "—" :
                  signedPct(detail?.quote?.pct_chg ?? selectedStock.pct_chg)}
                className={pctClass(detail?.quote?.pct_chg ?? selectedStock.pct_chg)}
              />
              <Metric label="现价" value={detail?.quote?.close?.toFixed(2) ?? "—"} />
              <Metric
                label="主力净流"
                value={latestFlow(detail, selectedStock)?.text ?? "—"}
                className={fundClass(latestFlow(detail, selectedStock)?.value ?? null)}
              />
              <Metric label="成交额" value={selectedStock.amount_yi == null ? "—" : `${selectedStock.amount_yi.toFixed(2)}亿`} />
              <Metric label="换手" value={selectedStock.turnover_pct == null ? "—" : `${selectedStock.turnover_pct.toFixed(2)}%`} />
              <Metric label="量比" value={selectedStock.vol_multiple == null ? "—" : `${selectedStock.vol_multiple.toFixed(1)}x`} />
            </div>

            {detailLoading && <div className="drill-error">个股分析读取中…</div>}
            {detailError && <div className="drill-error">{detailError}</div>}
            {!detailLoading && detail && (
              <div className="drill-chart">
                <KlineChart data={detail.kline} indicators={detail.indicators} />
              </div>
            )}
            {detail?.moneyflow?.length ? (
              <div className="drill-flow">
                <b>近{detail.moneyflow.length}日主力净流</b>
                <span className={fundClass(sumFlow(detail.moneyflow.slice(-1)))}>{flowWanText(sumFlow(detail.moneyflow.slice(-1)))}</span>
                <span className={fundClass(sumFlow(detail.moneyflow.slice(-3)))}>3日 {flowWanText(sumFlow(detail.moneyflow.slice(-3)))}</span>
                <span className={fundClass(sumFlow(detail.moneyflow.slice(-5)))}>5日 {flowWanText(sumFlow(detail.moneyflow.slice(-5)))}</span>
              </div>
            ) : null}
            <button type="button" className="drill-full-review" onClick={() => openFullReview(selectedStock)}>
              进入完整复盘
            </button>
          </div>
        ) : (
          <>
            <div className="drill-sort">
              <span>排序</span>
              <button
                type="button"
                key="pct"
                className={effectiveSort === "pct" ? "active" : ""}
                onClick={() => setSortKey("pct")}
              >按涨幅</button>
              <button
                type="button"
                key="fund"
                className={effectiveSort === "fund" ? "active" : ""}
                onClick={() => fundAvailable && setSortKey("fund")}
                disabled={!fundAvailable}
                title={fundAvailable ? "" : "当前数据源无主力净流入字段"}
              >按主力净流入</button>
              <input
                value={searchText}
                onChange={(event) => setSearchText(event.target.value)}
                placeholder="搜索名称/代码"
                aria-label="搜索板块成分股"
              />
            </div>
            <div className="drill-coverage">
              资金覆盖 {fundCoverage}/{stocks.length}
              {response?.total ? ` · 板块总数 ${response.total}` : ""}
              {response?.fund_source ? ` · ${response.fund_source}` : ""}
            </div>
            {error && <div className="drill-error">{error}</div>}
            {!error && sorted.length === 0 && !loading && (
              <div className="drill-error">无匹配成分股</div>
            )}
            <div className="drill-list">
              {sorted.map((stock, index) => (
                <button
                  type="button"
                  key={stock.symbol}
                  className="drill-row"
                  onClick={() => setSelectedStock(stock)}
                  title={`查看 ${stock.name} 个股分析`}
                >
                  <span className="drill-rank">{index + 1}</span>
                  <span className="drill-name">{stock.name}</span>
                  <span className="drill-code">{stock.symbol}</span>
                  <span className={`drill-pct ${pctClass(stock.pct_chg)}`}>
                    {stock.pct_chg != null ? `${stock.pct_chg > 0 ? "+" : ""}${stock.pct_chg}%` : "—"}
                  </span>
                  <span className={`drill-fund ${fundClass(stock.fund_net_yi)}`}>
                    {stock.fund_net_yi != null ? `${stock.fund_net_yi > 0 ? "+" : ""}${stock.fund_net_yi}亿` : "—"}
                  </span>
                  <span className="drill-volx">{stock.vol_multiple?.toFixed(1) ?? "—"}</span>
                </button>
              ))}
            </div>
            <p className="drill-foot">点个股先看抽屉内分析 · 红涨绿跌 · 主力净流入=东财 f62 口径</p>
          </>
        )}
      </aside>
    </div>
  );
}

function Metric({ label, value, className = "" }: { label: string; value: string; className?: string }) {
  return (
    <div className={`drill-metric ${className}`}>
      <span>{label}</span>
      <b>{value}</b>
    </div>
  );
}

function signedPct(value: number | null) {
  if (value == null) return "—";
  return `${value > 0 ? "+" : ""}${value.toFixed(2)}%`;
}

function latestFlow(detail: StockDetail | null, stock: SectorDrilldownStock) {
  const latest = detail?.moneyflow?.[detail.moneyflow.length - 1]?.net_mf_amount;
  if (latest != null) return { value: latest, text: flowWanText(latest) };
  if (stock.fund_net_yi != null) return { value: stock.fund_net_yi, text: flowYiText(stock.fund_net_yi) };
  return null;
}

function flowYiText(value: number) {
  return `${value > 0 ? "+" : ""}${value.toFixed(2)}亿`;
}

function flowWanText(value: number | null | undefined) {
  if (value == null) return "—";
  const yi = value / 10000;
  return `${yi > 0 ? "+" : ""}${yi.toFixed(2)}亿`;
}

function sumFlow(rows: MoneyflowItem[]) {
  const values = rows.map((row) => row.net_mf_amount).filter((value): value is number => value != null);
  if (!values.length) return null;
  return values.reduce((sum, value) => sum + value, 0);
}

function pctClass(v: number | null): string {
  if (v == null || v === 0) return "";
  return v > 0 ? "up" : "down";
}

function fundClass(v: number | null): string {
  if (v == null || v === 0) return "";
  return v > 0 ? "up" : "down";
}
