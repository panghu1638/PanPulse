"use client";

// 打新底仓两层观察面板：半年冻结池 + 每日便宜度。定位是观察清单，不是买卖指令。
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { toPng } from "html-to-image";
import { Download, RefreshCw } from "lucide-react";
import { getDxcBase, refreshDxcBase } from "@/lib/api";
import type { DxcBaseResponse, DxcRow } from "@/types";
import { sanitizeExportFileName } from "@/components/screenerExport";
import {
  changeText,
  changeTone,
  dividendQualityBadge,
  filterDxcRows,
  getIndustryStats,
  hardEventDetailLabel,
  lotAllocation,
  marketLabel,
  sortDxcRows,
  tierLabel,
  valuationScore,
  zoneLabel,
} from "@/components/dxcBaseModel";

function fmt(v: number | null | undefined, digits = 2): string {
  return v == null ? "—" : (v * 100 / 100).toFixed(digits);
}

function fmtPercent(v: number | null | undefined): string {
  return v == null ? "—" : `${v.toFixed(1)}%`;
}

/** 接口抛的是带后端 detail 的 Error；非 Error（如 fetch TypeError）退回通用文案。 */
function errorMessage(error: unknown, fallback: string): string {
  return error instanceof Error && error.message ? error.message : fallback;
}

/** 股息列内的分红质量小角标（P1-6）；无三态标记时渲染 null，单元格不留空位。 */
function DivQualityBadge({ row }: { row: DxcRow }) {
  const badge = dividendQualityBadge(row);
  if (!badge) return null;
  return (
    <span className={`dxc-div-badge dxc-div-badge-${badge.tone}`} title={badge.title}>
      {badge.label}
    </span>
  );
}

function zoneClass(zone: DxcRow["cheap_zone"]): string {
  if (zone === "buy") return "dxc-zone dxc-zone-buy";
  if (zone === "rich") return "dxc-zone dxc-zone-rich";
  if (zone === "insufficient" || zone == null) return "dxc-zone dxc-zone-muted";
  return "dxc-zone dxc-zone-hold";
}

export default function DxcBaseView({
  onPickStock,
}: {
  onPickStock?: (tsCode: string, name: string) => void;
}) {
  const [data, setData] = useState<DxcBaseResponse | null>(null);
  const [loading, setLoading] = useState(true);
  // P1-4（2026-12-09）错误态拆分：首次加载失败 ≠ 快照未生成；刷新失败保留旧读数。
  const [loadError, setLoadError] = useState<string | null>(null);
  const [refreshError, setRefreshError] = useState<string | null>(null);
  const [refreshing, setRefreshing] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [industry, setIndustry] = useState<string | null>(null);
  const [targetLots, setTargetLots] = useState("");
  const exportRootRef = useRef<HTMLDivElement>(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      setData(await getDxcBase());
      setLoadError(null);
    } catch (error) {
      // 取数失败不等于「快照未生成」：落独立错误态供重试，清掉读数避免半新半旧。
      setData(null);
      setLoadError(errorMessage(error, "底仓读数接口暂时不可用"));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const refresh = useCallback(async () => {
    setRefreshing(true);
    try {
      const result = await refreshDxcBase();
      setData(result.overview);
      // 刷新成功即拿到全量 overview：同时清掉刷新失败提示与首次加载错误态。
      setRefreshError(null);
      setLoadError(null);
    } catch (error) {
      // 保留旧读数，等待下一日调度自愈；顶部提示条告知当前是旧读数。
      setRefreshError(errorMessage(error, "刷新请求未成功"));
    } finally {
      setRefreshing(false);
    }
  }, []);

  const exportPng = useCallback(async () => {
    const node = exportRootRef.current;
    if (!node || !data?.date || exporting) return;
    setExporting(true);
    try {
      const dataUrl = await toPng(node, {
        pixelRatio: 2,
        backgroundColor: "#ffffff",
        filter: (el) => !(el instanceof HTMLElement && el.dataset.dxcNoExport === "true"),
      });
      const link = document.createElement("a");
      link.href = dataUrl;
      link.download = `${sanitizeExportFileName(`打新底仓_${data.date}`)}.png`;
      link.click();
    } catch {
      // 导出失败不打断读数。
    } finally {
      setExporting(false);
    }
  }, [data, exporting]);

  const rows = useMemo(() => sortDxcRows(data?.pool ?? [], null), [data?.pool]);
  const visibleRows = useMemo(() => filterDxcRows(rows, industry), [rows, industry]);
  const industries = useMemo(() => getIndustryStats(rows), [rows]);
  const buyCount = rows.filter((row) => row.cheap_zone === "buy").length;
  const coreCount = rows.filter((row) => row.tier === "core").length;
  const shCount = rows.filter((row) => row.market === "sh").length;
  const szCount = rows.filter((row) => row.market === "sz").length;
  const lots = parseInt(targetLots, 10) || 0;
  const allocation = useMemo(
    () => lotAllocation(lots, shCount, szCount),
    [lots, shCount, szCount],
  );
  const bondAnchorMissing = Boolean(data?.date && (data.bond_y10 == null || data.bond_stale === true));

  return (
    <div className="dxc">
      <div ref={exportRootRef} className="dxc-stack">
        <section className="dxc-card dxc-hero">
          <div className="dxc-hero-main">
            <p className="dxc-kicker">DXC · Base Pool</p>
            <h1 className="dxc-title">打新底仓 · 便宜度观察</h1>
            <p className="dxc-desc">
              半年冻结池，每日只更新便宜度读数；PE/PB/股息率使用自身十年历史分位。
              观察清单，非买卖指令。
              {data?.date && <span className="dxc-snapshot">快照 {data.date}</span>}
            </p>
          </div>
          <div className="dxc-actions" data-dxc-no-export="true">
            <button type="button" className="dxc-btn dxc-btn-ghost" onClick={() => void refresh()} disabled={refreshing}>
              <RefreshCw size={13} className={refreshing ? "animate-spin" : ""} aria-hidden="true" />
              {refreshing ? "刷新中" : "刷新"}
            </button>
            <button type="button" className="dxc-btn dxc-btn-primary" onClick={() => void exportPng()} disabled={!data?.date || exporting}>
              <Download size={13} aria-hidden="true" />
              {exporting ? "导出中" : "导出 PNG"}
            </button>
          </div>
        </section>

        {loading && <section className="dxc-card"><div className="dxc-empty">底仓读数加载中</div></section>}
        {!loading && loadError && (
          <section className="dxc-card dxc-error" role="alert">
            <div className="dxc-error-title">底仓读数加载失败</div>
            <p className="dxc-error-msg">{loadError}</p>
            <button type="button" className="dxc-btn dxc-btn-ghost" onClick={() => void load()} disabled={loading}>
              <RefreshCw size={13} aria-hidden="true" />
              重试
            </button>
          </section>
        )}
        {!loading && !loadError && !data?.date && (
          <section className="dxc-card">
            <div className="dxc-empty">快照未生成。系统会在数据就绪后的半年度首次运行时建池。</div>
          </section>
        )}
        {refreshError && (
          <div className="dxc-card dxc-notice" role="status" data-dxc-no-export="true">
            <RefreshCw size={13} aria-hidden="true" />
            <span>{data?.date ? "刷新失败，当前保留旧读数。" : "刷新失败，暂无可用读数。"}{refreshError}</span>
          </div>
        )}

        {data?.date && (
          <>
            <div className="dxc-kpis">
              <div className="dxc-card dxc-kpi">
                <span>池规模</span>
                <strong>{rows.length}<small> 只 · 千亿 {coreCount}</small></strong>
                <em>两次重筛之间只剔除 ST 或分红缩水</em>
              </div>
              <div className="dxc-card dxc-kpi">
                <span>买入区</span>
                <strong>{buyCount}<small> 只</small></strong>
                <em>估值与国债利差同时达标</em>
              </div>
              <div className="dxc-card dxc-kpi">
                <span>中债 10 年</span>
                <strong>{data.bond_y10 == null || data.bond_stale ? "过期" : `${data.bond_y10.toFixed(2)}%`}</strong>
                <em>{data.bond_y10 == null || data.bond_stale ? "国债锚已过期（超过 5 个交易日）" : `锚日 ${data.bond_date ?? "—"}`}</em>
              </div>
              <div className="dxc-card dxc-kpi">
                <span>下次重筛</span>
                <strong>{data.next_rescreen ?? "—"}</strong>
                <em>每年 5 月 / 9 月首个交易日</em>
              </div>
            </div>

            {bondAnchorMissing && (
              <div className="dxc-card dxc-alert">国债锚缺失：买入/高估判定退化为只看估值分位，不虚构利差。</div>
            )}

            <section className="dxc-card">
              <div className="dxc-card-head">
                <div>
                  <h2 className="dxc-card-title">配号换算</h2>
                  <p className="dxc-card-sub">沪市每 1 万市值=1 配号 · 深市每 5 千=1 配号 · 沪深独立不可交叉</p>
                </div>
              </div>
              <div className="dxc-card-body">
                <div className="dxc-lot-calculator">
                  <label>
                    目标配号
                    <input
                      type="number"
                      min={1}
                      value={targetLots === "" ? "" : lots}
                      onChange={(e) => setTargetLots(e.target.value)}
                      placeholder="如 10"
                    />
                  </label>
                  {lots > 0 && (
                    <p>
                      目标 <strong>{lots}</strong> 号：沪需 <strong>{allocation.shMvWan}</strong> 万市值
                      {allocation.shPerStockWan != null && (
                        <span>（约 {shCount} 只等权每只 {allocation.shPerStockWan} 万）</span>
                      )}
                      · 深需 <strong>{allocation.szMvWan}</strong> 万市值
                      {allocation.szPerStockWan != null && (
                        <span>（约 {szCount} 只等权每只 {allocation.szPerStockWan} 万）</span>
                      )}
                    </p>
                  )}
                </div>
              </div>
            </section>

            <section className="dxc-card">
              <div className="dxc-card-head">
                <div>
                  <h2 className="dxc-card-title">统一底仓池</h2>
                  <p className="dxc-card-sub">默认买入区在前，再按估值分位升序；周期股只看 PB 分位。</p>
                </div>
              </div>
              <div className="dxc-card-body">
                <div className="dxc-filter-bar">
                  <button type="button" className={`dxc-filter-chip ${industry === null ? "active" : ""}`} onClick={() => setIndustry(null)}>
                    全部 {rows.length}
                  </button>
                  {industries.map((item) => (
                    <button
                      key={item.industry}
                      type="button"
                      className={`dxc-filter-chip ${industry === item.industry ? "active" : ""}`}
                      onClick={() => setIndustry(industry === item.industry ? null : item.industry)}
                    >
                      {item.industry} {item.count}
                    </button>
                  ))}
                </div>

                <div className="dxc-table-wrap">
                  <table className="dxc-table">
                    <thead>
                      <tr>
                        <th>区间</th>
                        <th>代码</th>
                        <th>名称</th>
                        <th>行业</th>
                        <th>层级</th>
                        <th>市</th>
                        <th className="dxc-num">PE / 分位</th>
                        <th className="dxc-num">PB / 分位</th>
                        <th className="dxc-num">股息 / 分位</th>
                        <th className="dxc-num">利差 pp</th>
                        <th className="dxc-num">综合分位</th>
                        <th className="dxc-num">市值亿</th>
                      </tr>
                    </thead>
                    <tbody>
                      {visibleRows.map((row) => (
                        <tr key={row.symbol}>
                          <td><span className={zoneClass(row.cheap_zone)}>{zoneLabel(row.cheap_zone)}</span></td>
                          <td>
                            {onPickStock ? (
                              <button type="button" className="dxc-link" onClick={() => onPickStock(row.symbol, row.name)}>
                                {row.symbol}
                              </button>
                            ) : (
                              <span className="dxc-code">{row.symbol}</span>
                            )}
                          </td>
                          <td className="dxc-strong">{row.name}</td>
                          <td className="dxc-mut">{row.industry || "—"}</td>
                          <td><span className="dxc-chip">{tierLabel(row.tier)}</span></td>
                          <td><span className="dxc-chip">{marketLabel(row.market)}</span></td>
                          <td className="dxc-num">{fmt(row.pe, 1)} / {fmtPercent(row.pe_pct)}</td>
                          <td className="dxc-num">{fmt(row.pb)} / {fmtPercent(row.pb_pct)}</td>
                          <td className="dxc-num dxc-strong">
                            {fmt(row.dv, 1)} / {fmtPercent(row.dv_pct)}
                            <DivQualityBadge row={row} />
                          </td>
                          <td className="dxc-num">{row.spread == null ? "—" : row.spread.toFixed(2)}</td>
                          <td className="dxc-num">{valuationScore(row) == null ? (row.cheap_zone == null ? "数据缺失" : "样本不足") : fmtPercent(valuationScore(row))}</td>
                          <td className="dxc-num dxc-mut">{row.mv_yi == null ? "—" : Math.round(row.mv_yi)}</td>
                        </tr>
                      ))}
                      {visibleRows.length === 0 && (
                        <tr><td colSpan={12} className="dxc-empty">当前筛选条件下无票</td></tr>
                      )}
                    </tbody>
                  </table>
                </div>
              </div>
            </section>

            <section className="dxc-card">
              <div className="dxc-card-head">
                <div>
                  <h2 className="dxc-card-title">池间硬事件</h2>
                  <p className="dxc-card-sub">仅记录 ST 或分红缩水导致的移出，不把价格波动解释成卖出指令。</p>
                </div>
              </div>
              <div className="dxc-card-body">
                {data.changes.length === 0 ? (
                  <div className="dxc-empty">暂无硬事件，当前池保持冻结</div>
                ) : (
                  <div className="dxc-table-wrap">
                    <table className="dxc-table">
                      <thead><tr><th>日期</th><th>事件</th><th>原因</th></tr></thead>
                      <tbody>
                        {data.changes.map((change) => (
                          <tr key={`${change.trade_date}-${change.symbol}-${change.direction}`}>
                            <td className="dxc-code">{change.trade_date}</td>
                            <td><span className={changeTone(change.direction)}>{changeText(change)}</span></td>
                            <td className="dxc-mut">{hardEventDetailLabel(change.detail)}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>
            </section>
          </>
        )}
      </div>
    </div>
  );
}
