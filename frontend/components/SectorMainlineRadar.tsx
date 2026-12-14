"use client";

import { Fragment, useCallback, useMemo, useState, type ReactNode } from "react";
import type { DecisionWorkbenchItem, DirectSectorFundItem, DirectSectorFundSnapshot, LinkageSectorStocksResponse, MarketDataSourceRoute, SectorCamp } from "@/types";
import type { LinkageBoardContext } from "./linkage/LinkageDrillPanel";
import { sectorStateClass, scoreWithCeiling } from "./linkage/linkageFundRadarModel";
import LinkageStockFundTable from "./linkage/LinkageStockFundTable";
import {
  anomalyReason,
  buildCanonicalRadarGroups,
  buildRadarHealth,
  pickUncoveredAnomalies,
  radarEvidence,
  radarItemKey,
  uniqueRadarItems,
} from "./sectorRadarModel";

type RadarActions = {
  selectedSector?: string;
  etfSectors?: ReadonlySet<string>;
  onSelectSector?: (sector: string) => void;
  onObserveSector?: (sector: string) => void;
  onOpenLeaders?: (item: DirectSectorFundItem) => void;
  onOpenEtf?: (item: DirectSectorFundItem) => void;
};

type RadarSummaryProps = RadarActions & {
  snapshot: DirectSectorFundSnapshot | null | undefined;
  workbench?: Record<string, DecisionWorkbenchItem>;
  loading?: boolean;
  error?: string;
};

type RadarDetailsProps = RadarActions & {
  snapshot: DirectSectorFundSnapshot | null | undefined;
  sourceRouting?: MarketDataSourceRoute[];
  workbench?: Record<string, DecisionWorkbenchItem>;
  /** 抽屉内表头区（2026-11-04：联动风险条随明细表折叠） */
  header?: ReactNode;
  /** 板块表合并（2026-11-03 R2）：联动六态行 + 个股展开，按 board_code 对齐 */
  linkage?: LinkageBoardContext;
  /** 缺档 fail-closed：false 时不渲染个股展开按钮，也不发起逐板块请求 */
  stockDrillAvailable?: boolean;
};

type StocksState = { loading: boolean; error: string; response: LinkageSectorStocksResponse | null };

type RowExpansion = {
  linkage?: LinkageBoardContext;
  expandedCode: string;
  stocksByCode: Record<string, StocksState>;
  onToggle: (boardCode: string) => void;
};

const DIRECT_FUND_CAMPS: Array<{ side: SectorCamp; title: string }> = [
  { side: "technology", title: "科技细分" },
  { side: "defense", title: "防守对手盘" },
  { side: "finance", title: "大金融" },
  { side: "cyclical", title: "周期资源" },
  { side: "healthcare", title: "医药" },
  { side: "newenergy", title: "新能源" },
  { side: "military", title: "军工" },
  { side: "auto", title: "汽车" },
  { side: "emerging", title: "动态新方向" },
];

import { flow, signed as _signed, toneClass } from "@/lib/format";

const signed = (value: number | null, digits = 1) => _signed(value, digits);

const valueTone = toneClass;

function RadarCard({ item, verdict, actions }: {
  item: DirectSectorFundItem;
  verdict: DecisionWorkbenchItem;
  actions: RadarActions;
}) {
  const selected = actions.selectedSector === item.sector;
  return (
    // 2026-08-30 瘦身：证据/失效条件/结构结论长文案与 02 表格（radarInvalidation/
    // radarStructureSummary 同函数）及下钻面板双写，卡片只留 名字+score+判词+成分股入口；
    // 证据全文保留在 aria-label 供读屏
    <article className={`sector-radar-v3-card ${selected ? "selected" : ""}`}>
      <button
        type="button"
        className="sector-radar-v3-card-main"
        onClick={() => actions.onSelectSector?.(item.sector)}
        aria-label={`${item.sector_display || item.sector}，${verdict.decision_label}，${radarEvidence(item)}`}
      >
        <span className="sector-radar-v3-card-name">
          <strong>
            {item.sector_display || item.sector}
            {verdict.family && (verdict.family_member_count || 1) > 1 && (
              <i className="sector-family-chip" title={`同主题家族「${verdict.family}」共 ${verdict.family_member_count} 板共振，作战条只露最强一板；逐板明细见 02 表格与 03 全量证据`}>
                {verdict.family} +{(verdict.family_member_count || 1) - 1}同族
              </i>
            )}
          </strong>
          <small>{item.taxonomy_level === "child" ? `${item.parent_sector} · ${item.cluster}` : item.structure_label || item.cluster}</small>
        </span>
        <span className="sector-radar-v3-card-score"><b>{item.score ?? "--"}</b><small>/100</small></span>
        <span className={`decision-state ${verdict.decision_state}`}>{verdict.decision_label}</span>
      </button>
      <div className="sector-radar-v3-actions" aria-label={`${item.sector_display || item.sector}可用动作`}>
        {actions.onOpenLeaders && <button type="button" onClick={() => actions.onOpenLeaders?.(item)}>看领涨成分股</button>}
      </div>
    </article>
  );
}

export function SectorMainlineRadarSummary({ snapshot, workbench = {}, loading = false, error = "", ...actions }: RadarSummaryProps) {
  const groups = buildCanonicalRadarGroups(snapshot, workbench, 3);
  const health = buildRadarHealth(snapshot);
  const itemCount = snapshot?.items?.length || 0;
  const verdictCount = Object.keys(workbench).length;
  return (
    <section id="sector-mainline-radar" className={`sector-radar-v3 ${snapshot?.status || "unavailable"}`} aria-labelledby="sector-mainline-radar-title">
      <div className="sector-radar-v3-head">
        <div>
          <h2 id="sector-mainline-radar-title">板块主线作战条</h2>
          <p>主线决策引擎统一定性，雷达按资金、价格、广度与生命周期提供证据。<a className="sector-radar-full-link" href="#sector-radar-evidence">全量证据 ↓</a></p>
        </div>
        <div className="sector-radar-v3-health" aria-label="雷达数据健康度">
          <span><small>置信度</small><strong>{health.confidence}%</strong><em>{health.confidenceLabel}</em></span>
          <span><small>覆盖率</small><strong>{health.coverage}%</strong><em>{itemCount} 个板块</em></span>
          <span><small>数据时点</small><strong>{health.ageLabel}</strong><em>{snapshot?.status_label || "等待数据"}</em></span>
        </div>
      </div>
      {error ? (
        <div className="sector-radar-v3-empty text-destructive">{error}</div>
      ) : loading && !snapshot ? (
        <div className="sector-radar-v3-empty">正在建立板块主线雷达...</div>
      ) : !snapshot || itemCount === 0 ? (
        <div className="sector-radar-v3-empty">{snapshot?.detail || "板块雷达数据暂不可用。"}</div>
      ) : (
        <>
          <div className="sector-radar-v3-command">
            <span>统一判词</span>
            <strong>{verdictCount ? `主线 ${groups[0].items.length} · 回流/修复 ${groups[1].items.length} · 风险 ${groups[2].items.length}（按主题家族）` : "等待主线决策引擎"}</strong>
            <small>{snapshot.detail}</small>
          </div>
          <div className="sector-radar-v3-groups">
            {groups.map((group) => (
              <section key={group.key} className={`sector-radar-v3-group ${group.key}`}>
                <div className="sector-radar-v3-group-head"><span>{group.eyebrow}</span><strong>{group.title}</strong><b>前 {group.items.length}</b></div>
                {group.items.length ? group.items.map((item) => (
                  <RadarCard key={`${group.key}-${radarItemKey(item)}`} item={item} verdict={workbench[item.sector]} actions={actions} />
                )) : <div className="sector-radar-v3-group-empty">{group.empty}</div>}
              </section>
            ))}
          </div>
        </>
      )}
    </section>
  );
}

function scoreBreakdownTitle(item: DirectSectorFundItem) {
  if (!item.score_breakdown?.length) return undefined;
  return item.score_breakdown
    .map((entry) => `${entry.label} ${entry.value.toFixed(0)} × ${(entry.weight * 100).toFixed(0)}% → ${entry.contribution.toFixed(1)}`)
    .join("\n");
}

/** 03 强度列（2026-11-04）：当日截面百分位；02 内部仍用绝对分 score */
export function radarStrengthTitle(item: DirectSectorFundItem) {
  const head = `当日截面百分位 ${item.score_pctile ?? "--"}（截断前原始分项各自排名 × 原权重）\n02 内部绝对分 ${item.score ?? "--"}`;
  const breakdown = scoreBreakdownTitle(item);
  return breakdown ? `${head}\n${breakdown}` : head;
}

export function radarStrengthOrder(left: DirectSectorFundItem, right: DirectSectorFundItem) {
  const byPctile = (right.score_pctile ?? -1) - (left.score_pctile ?? -1);
  return byPctile !== 0 ? byPctile : (right.score || 0) - (left.score || 0);
}

function canonicalVerdictChip(sector: string, workbench?: Record<string, DecisionWorkbenchItem>) {
  const verdict = workbench?.[sector];
  if (!verdict) return null;
  return (
    <small className="radar-verdict-chip" title="主线决策引擎最终判词">
      最终判词：{verdict.decision_label}
    </small>
  );
}

function LinkageStateCell({
  boardCode,
  expansion,
  canExpand,
}: {
  boardCode: string;
  expansion: RowExpansion;
  canExpand: boolean;
}) {
  const row = expansion.linkage?.rowsByCode[boardCode];
  if (!row) return <td className="radar-linkage-cell"><small className="linkage-dim" title="联动收盘档无该板块（统计类板块已过滤或档缺失）">—</small></td>;
  const expanded = expansion.expandedCode === boardCode;
  const facts = [
    `联动分 ${scoreWithCeiling(row)}`,
    row.consecutive_inflow_days == null ? null : `连续流入${row.consecutive_inflow_days}日`,
    row.limit_up_count == null ? null : `涨停${row.limit_up_count}`,
  ].filter(Boolean).join(" · ");
  return (
    <td className="radar-linkage-cell">
      {canExpand && (
        <button
          type="button"
          className="lfr-expand-btn"
          aria-pressed={expanded}
          aria-label={`${expanded ? "收起" : "展开"}${row.sector_name}个股资金`}
          onClick={() => expansion.onToggle(boardCode)}
        >
          {expanded ? "▾" : "▸"}
        </button>
      )}
      <span className={`lfr-state-chip ${sectorStateClass(row.sector_state)}`} title={row.state_reason}>{row.sector_state}</span>
      <small>{facts}</small>
    </td>
  );
}

function RadarTable({ title, side, items, workbench, actions, flowAccelBaseDate, expansion, stockDrillAvailable }: {
  title: string;
  /** anomalies = 02 未覆盖异动视图（2026-12-10）：跨阵营单表，复用同一套七列 */
  side: SectorCamp | "anomalies";
  items: DirectSectorFundItem[];
  flowAccelBaseDate?: string;
  workbench?: Record<string, DecisionWorkbenchItem>;
  actions: RadarActions;
  expansion: RowExpansion;
  stockDrillAvailable: boolean;
}) {
  return (
    <div className={`direct-fund-side ${side}`}>
      <div className="direct-fund-side-head"><strong>{title}</strong><span>{items.length} 个板块</span></div>
      <div className="table-responsive">
        <table className="table table-sm direct-fund-table">
          <thead><tr><th>方向 / 阶段</th><th className="text-end">强度</th><th className="text-end">主动资金</th><th className="text-end" title="较上一交易日主力净额变化（收盘口径）；无上一交易日档时显示 --">边际变化</th><th className="text-end">价格 / 广度</th><th>{stockDrillAvailable ? "六态 · 个股共振" : "六态（个股档缺失）"}</th><th>动作</th></tr></thead>
          <tbody>
            {items.map((item) => (
              <Fragment key={radarItemKey(item)}>
              <tr className={actions.selectedSector === item.sector ? "is-selected" : ""}>
                <td>
                  <button type="button" className="market-heat-sector-button" onClick={() => actions.onSelectSector?.(item.sector)}>{item.sector_display || item.sector}</button>
                  <span className={`sector-lifecycle ${item.lifecycle || "dormant"}`}>{item.lifecycle_label || item.state_label}</span>
                  {item.is_dynamic ? <em>动态</em> : null}
                  {canonicalVerdictChip(item.sector, workbench)}
                  <small>{item.cluster} · {item.conclusion}</small>
                </td>
                <td className="text-end font-mono radar-score-cell" title={radarStrengthTitle(item)}>
                  <strong className={item.score_pctile == null ? "" : item.score_pctile >= 80 ? "text-up" : item.score_pctile <= 20 ? "text-down" : ""}>{item.score_pctile ?? "--"}</strong><small>分位</small>
                  {item.score_breakdown && item.score_breakdown.length > 0 && (
                    <span className="radar-score-bars" aria-hidden="true">
                      {item.score_breakdown.map((entry) => (
                        <i key={entry.key} className={`seg-${entry.key}`} style={{ width: `${Math.max(2, entry.contribution)}%` }} />
                      ))}
                    </span>
                  )}
                </td>
                <td className={`text-end font-mono ${valueTone(item.today_net_yi)}`}><strong>{flow(item.today_net_yi)}</strong><small>占成交 {signed(item.flow_rate_pct)}</small></td>
                <td className={`text-end font-mono ${valueTone(item.flow_delta_yi)}`}><strong>{flow(item.flow_delta_yi)}</strong><small>5日 {flow(item.five_day_net_yi)}</small>
                  {item.flow_accel_pp != null && (
                    <small
                      className={`radar-flow-accel ${
                        item.flow_accel_pp >= 20 ? "text-up" : item.flow_accel_pp <= -20 ? "text-down" : ""
                      }`}
                      title={`资金加速度：5日净额截面百分位（今日 ${item.flow_accel_pct ?? "—"}）较${flowAccelBaseDate ?? "基期"}变化 ${item.flow_accel_pp > 0 ? "+" : ""}${item.flow_accel_pp}pp——百分位仍高但大幅回落=动量衰竭；低位快速抬升=接棒加速。观察层标注，不进评分`}
                    >
                      加速度{item.flow_accel_pp > 0 ? "+" : ""}{item.flow_accel_pp}pp
                    </small>
                  )}
                </td>
                <td className="text-end font-mono"><strong className={valueTone(item.pct_chg)}>{signed(item.pct_chg)}</strong><small>上涨 {item.up_ratio == null ? "--" : `${item.up_ratio.toFixed(0)}%`}</small></td>
                <LinkageStateCell boardCode={item.board_code} expansion={expansion} canExpand={stockDrillAvailable} />
                <td className="direct-fund-row-actions">
                  <button type="button" onClick={() => actions.onObserveSector?.(item.sector)}>观察</button>
                  {actions.onOpenLeaders && <button type="button" onClick={() => actions.onOpenLeaders?.(item)}>领涨</button>}
                  {actions.etfSectors?.has(item.sector) && actions.onOpenEtf && <button type="button" onClick={() => actions.onOpenEtf?.(item)}>ETF</button>}
                </td>
              </tr>
              {stockDrillAvailable && expansion.linkage && expansion.expandedCode === item.board_code && (
                <tr className="lfr-stocks-row">
                  <td colSpan={7}>
                    <LinkageStockFundTable
                      response={expansion.stocksByCode[item.board_code]?.response ?? null}
                      loading={expansion.stocksByCode[item.board_code]?.loading ?? false}
                      error={expansion.stocksByCode[item.board_code]?.error ?? ""}
                      onOpenStock={expansion.linkage.onOpenStock}
                    />
                  </td>
                </tr>
              )}
              </Fragment>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

export function SectorMainlineRadarDetails({
  snapshot,
  sourceRouting = [],
  workbench,
  header,
  linkage,
  stockDrillAvailable = false,
  ...actions
}: RadarDetailsProps) {
  const [campFilter, setCampFilter] = useState<SectorCamp | "all" | "anomalies">("all");
  const [expandedCode, setExpandedCode] = useState("");
  const [stocksByCode, setStocksByCode] = useState<Record<string, StocksState>>({});
  const loadStocks = linkage?.loadStocks;
  // 02 未覆盖异动（2026-12-10 进化审）：原 03「02 参与向核验」面板下线后并入本抽屉，
  // 由雷达快照 + 02 判词纯前端派生；useMemo 必须留在提前 return 之前（hook 顺序稳定）
  const anomalies = useMemo(
    () => pickUncoveredAnomalies(snapshot?.items ?? [], workbench),
    [snapshot, workbench],
  );
  const onToggle = useCallback((boardCode: string) => {
    if (!stockDrillAvailable) return;
    if (!loadStocks) return;
    if (expandedCode === boardCode) {
      setExpandedCode("");
      return;
    }
    setExpandedCode(boardCode);
    setStocksByCode((prev) => ({ ...prev, [boardCode]: { loading: true, error: "", response: null } }));
    loadStocks(boardCode)
      .then((response) => setStocksByCode((prev) => ({ ...prev, [boardCode]: { loading: false, error: "", response } })))
      .catch((e: unknown) => setStocksByCode((prev) => ({
        ...prev,
        [boardCode]: { loading: false, error: (e as Error)?.message || "个股资金读取失败", response: null },
      })));
  }, [expandedCode, loadStocks, stockDrillAvailable]);
  if (!snapshot || snapshot.items.length === 0) return null;
  const expansion: RowExpansion = { linkage, expandedCode, stocksByCode, onToggle };
  const presentCamps = DIRECT_FUND_CAMPS.filter((camp) => snapshot.items.some((item) => item.side === camp.side));
  const visibleCamps = campFilter === "all" || campFilter === "anomalies"
    ? presentCamps
    : presentCamps.filter((camp) => camp.side === campFilter);
  const showAnomalies = campFilter === "anomalies";
  return (
    <section className="direct-fund-band sector-radar-v3-details" aria-label="板块主线雷达详细数据">
      {/* 2026-11-04 03 重做（D1）：默认折叠（2026-12-10 核验矩阵下线后折叠习惯保留，展开才铺全量表） */}
      <details className="sector-radar-detail-drawer">
        <summary>
          <span><strong>板块资金证据 · 可用性自适应</strong><small>主力净额 · 含动态板与暂无判词板</small></span>
          <span className="radar-detail-summary-pills">
            {anomalies.length > 0 && (
              <i
                className="radar-anomaly-pill"
                title="02 参与向（可攻/试错）之外，分位≥85、当日净流入且连续≥2日或5日为正的板块；展开后在「02 未覆盖异动」页签查看"
              >
                含 {anomalies.length} 个02未覆盖异动
              </i>
            )}
            <b>展开 {snapshot.items.length} 个板块</b>
          </span>
        </summary>
        {header}
        <div className="radar-details-toolbar">
          <small className="radar-mainline-stats">固定与动态板块、评分分项及数据源；加速度=5日净额截面百分位较{snapshot.flow_accel?.base_date ?? "基期"}变化（观察层不进评分）；六态列来自联动收盘档{stockDrillAvailable ? "，点 ▸ 展开个股资金共振" : "；本档无逐股资金，展开已关闭"}；九类行业看上方九类行业资金去向</small>
          <div className="radar-camp-filter" role="tablist" aria-label="按阵营筛选">
            <button type="button" role="tab" aria-selected={campFilter === "all"} className={campFilter === "all" ? "active" : ""} onClick={() => setCampFilter("all")}>全部</button>
            <button
              type="button"
              role="tab"
              aria-selected={showAnomalies}
              className={`radar-anomaly-tab ${showAnomalies ? "active" : ""}`}
              onClick={() => setCampFilter("anomalies")}
            >
              02 未覆盖异动 ({anomalies.length})
            </button>
            {presentCamps.map((camp) => (
              <button key={camp.side} type="button" role="tab" aria-selected={campFilter === camp.side} className={campFilter === camp.side ? "active" : ""} onClick={() => setCampFilter(camp.side)}>
                {camp.title}
              </button>
            ))}
          </div>
        </div>
        {/* 快捷芯片条：仅在有异动且当前不在异动视角时出现，单行极紧凑；点击回跳 02 查看 */}
        {anomalies.length > 0 && !showAnomalies && (
          <div className="radar-anomaly-strip" aria-label="02 未覆盖异动快捷入口">
            <small>02 未覆盖异动</small>
            {anomalies.map((item) => (
              <button
                key={`anomaly-${radarItemKey(item)}`}
                type="button"
                className="radar-anomaly-chip"
                title={`02 未覆盖异动：${anomalyReason(item)} · 点击回 02 查看`}
                onClick={() => actions.onSelectSector?.(item.sector)}
              >
                {item.sector_display || item.sector}<small>分位 {item.score_pctile}</small>
              </button>
            ))}
          </div>
        )}
        {showAnomalies ? (
          anomalies.length > 0 ? (
            <div className="direct-fund-grid is-anomalies">
              <RadarTable title="02 未覆盖异动" side="anomalies" items={anomalies} workbench={workbench} actions={actions} flowAccelBaseDate={snapshot.flow_accel?.base_date} expansion={expansion} stockDrillAvailable={stockDrillAvailable} />
            </div>
          ) : (
            <div className="market-core-loading">今日无 02 未覆盖异动（条件：不在 02 参与向、分位≥85、当日净流入、连续≥2日或5日为正）</div>
          )
        ) : (
          <div className="direct-fund-grid">
            {visibleCamps.map((camp) => {
              const items = uniqueRadarItems(snapshot.items.filter((item) => item.side === camp.side))
                .sort(radarStrengthOrder);
              return <RadarTable key={camp.side} title={camp.title} side={camp.side} items={items} workbench={workbench} actions={actions} flowAccelBaseDate={snapshot.flow_accel?.base_date} expansion={expansion} stockDrillAvailable={stockDrillAvailable} />;
            })}
          </div>
        )}
        {sourceRouting.length > 0 && (
          <div className="source-routing-band" aria-label="数据源分工">
            {sourceRouting.map((source) => (
              <div key={source.key} className={source.active ? "active" : "standby"}>
                <span>{source.role_label}</span>
                <strong>{source.name}</strong>
                <small>{source.status_label} · {source.modules.join(" / ")}</small>
              </div>
            ))}
          </div>
        )}
      </details>
    </section>
  );
}
