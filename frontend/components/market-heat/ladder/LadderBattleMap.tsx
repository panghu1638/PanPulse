"use client";

import { memo, useMemo, useState } from "react";
import type { MarketLimitStock, MarketOverview } from "@/types";
import { signed } from "../shared";
import {
  buildLadderMapModel,
  LADDER_TIME_SLOTS,
  type LadderMapNode,
  type LadderPoolKind,
} from "./ladderMapModel";

function nodeTooltip(node: LadderMapNode): string {
  const s = node.stock;
  const parts = [
    `${s.name}（${s.symbol}）`,
    node.pool === "up" ? `${node.streak}板` : node.pool === "broken" ? "炸板" : `跌停${s.streak > 1 ? `${s.streak}连` : ""}`,
    `板块：${node.sector}`,
    `首封：${node.timeLabel}`,
    `成交：${s.amount_yi == null ? "--" : `${s.amount_yi.toFixed(1)}亿`}`,
    s.sealed_amount_yi != null ? `封单：${s.sealed_amount_yi.toFixed(2)}亿` : "",
    s.pct_chg != null ? `涨跌：${signed(s.pct_chg)}` : "",
    s.open_count > 0 ? `开板${s.open_count}次` : "",
    s.turnover_pct != null ? `换手${s.turnover_pct.toFixed(1)}%` : "",
    node.isHighRisk ? `⚠ 断板高危：${node.highRiskText}` : "",
  ].filter(Boolean);
  return parts.join(" · ");
}

function formatShortSector(sector: string): string {
  const clean = sector.replace(/概念$/, "");
  return clean.length > 5 ? clean.slice(0, 5) : clean;
}

function LadderStockTile({
  node,
  selected,
  showSector,
  onSelect,
}: {
  node: LadderMapNode;
  selected: boolean;
  showSector: boolean;
  onSelect?: (stock: MarketLimitStock, pool: LadderPoolKind) => void;
}) {
  const amountText = node.amountYi > 0 ? `${node.amountYi.toFixed(node.amountYi >= 10 ? 0 : 1)}亿` : "--";
  const pctText = node.pool !== "up" && node.stock.pct_chg != null ? signed(node.stock.pct_chg, 1) : "";

  return (
    <button
      type="button"
      className={[
        "ladder-tile",
        `kind-${node.sealKind}`,
        node.isHeavyAmount ? "is-heavy" : "",
        node.isHighRisk ? "is-high-risk" : "",
        selected ? "is-selected" : "",
      ].join(" ").trim()}
      title={nodeTooltip(node)}
      aria-label={nodeTooltip(node)}
      onClick={() => onSelect?.(node.stock, node.pool)}
    >
      <div className="ladder-tile-top">
        <strong className="ladder-tile-name">{node.stock.name}</strong>
        {node.isHighRisk && <i className="ladder-tile-risk" aria-hidden="true">危</i>}
        {node.isHeavyAmount && !node.isHighRisk && <i className="ladder-tile-heavy" aria-hidden="true">大</i>}
      </div>
      <div className="ladder-tile-meta">
        <span>{node.timeLabel}</span>
        <b>{amountText}</b>
        {pctText ? <em className={node.pool === "down" ? "is-down" : "is-broken"}>{pctText}</em> : null}
        {!pctText && showSector && node.sector !== "其他" && (
          <em className="ladder-tile-sector">{formatShortSector(node.sector)}</em>
        )}
      </div>
      <span className="ladder-tile-bar" aria-hidden="true">
        <i style={{ width: `${Math.round(node.amountRatio * 100)}%` }} />
      </span>
    </button>
  );
}

function LadderBattleMap({
  upStocks,
  brokenStocks,
  downStocks,
  relay,
  sectorFilter,
  selectedStockCode,
  onSectorFilterChange,
  onSelectStock,
  onSelectSector,
}: {
  upStocks: MarketLimitStock[];
  brokenStocks: MarketLimitStock[];
  downStocks: MarketLimitStock[];
  relay?: MarketOverview["short_term_relay"];
  sectorFilter: string;
  selectedStockCode?: string;
  onSectorFilterChange: (sector: string) => void;
  onSelectStock?: (stock: MarketLimitStock, pool: LadderPoolKind) => void;
  onSelectSector?: (sector: string) => void;
}) {
  const [sortBy, setSortBy] = useState<"time" | "amount">("time");
  const [expandedLanes, setExpandedLanes] = useState<Record<string, boolean>>({});
  const [expandAll, setExpandAll] = useState(false);

  const model = useMemo(
    () => buildLadderMapModel({
      upStocks,
      brokenStocks,
      downStocks,
      relay,
      sectorFilter,
      sortBy,
      expandedLanes,
      expandAll,
    }),
    [upStocks, brokenStocks, downStocks, relay, sectorFilter, sortBy, expandedLanes, expandAll],
  );

  const handleSectorPillClick = (sector: string) => {
    const next = sectorFilter === sector ? "" : sector;
    onSectorFilterChange(next);
    if (next) onSelectSector?.(next);
  };

  const toggleLane = (laneKey: string) => {
    setExpandedLanes((prev) => ({ ...prev, [laneKey]: !prev[laneKey] }));
  };

  const multiHidden = model.tiers
    .filter((t) => t.streak >= 2)
    .reduce((acc, t) => acc + t.hiddenCount, 0);
  const totalHidden = model.tiers.reduce((acc, t) => acc + t.hiddenCount, 0)
    + model.brokenLane.hiddenCount
    + model.downLane.hiddenCount;
  const hasAnyManualExpanded = Object.values(expandedLanes).some(Boolean);
  const hasAnyNode = model.tiers.length > 0 || model.brokenLane.totalCount > 0 || model.downLane.totalCount > 0;
  const showSectorTag = !sectorFilter;

  return (
    <div className="ladder-battle-wrap" aria-label="市场核心梯队图谱与板块攻防">
      {/* 板块三池攻防（涨/炸/跌）联动过滤条 */}
      {model.sectorStats.length > 0 && (
        <div className="ladder-sector-bar" role="group" aria-label="板块三池攻防过滤条">
          <button
            type="button"
            className={`ladder-sector-pill is-all${sectorFilter === "" ? " is-active" : ""}`}
            onClick={() => onSectorFilterChange("")}
          >
            <strong>全部板块</strong>
            <span>涨{upStocks.length} · 炸{brokenStocks.length} · 跌{downStocks.length}</span>
          </button>
          {model.sectorStats.slice(0, 12).map((stat) => {
            const total = Math.max(1, stat.upCount + stat.brokenCount + stat.downCount);
            const upW = Math.round((stat.upCount / total) * 100);
            const brokenW = Math.round((stat.brokenCount / total) * 100);
            const downW = Math.max(0, 100 - upW - brokenW);
            const active = sectorFilter === stat.sector;
            return (
              <button
                key={stat.sector}
                type="button"
                className={`ladder-sector-pill${active ? " is-active" : ""}${stat.downCount > stat.upCount ? " is-defense-heavy" : ""}`}
                onClick={() => handleSectorPillClick(stat.sector)}
                title={`${stat.sector}：涨停${stat.upCount}（连板${stat.multiCount}，最高${stat.highestStreak}板） · 炸板${stat.brokenCount} · 跌停${stat.downCount}${stat.sealSuccessRate != null ? ` · 封板率${stat.sealSuccessRate}%` : ""} · 三池成交${stat.totalAmountYi.toFixed(1)}亿`}
              >
                <div className="ladder-sector-pill-top">
                  <strong>{stat.sector}</strong>
                  {stat.highestStreak >= 2 && <em>{stat.highestStreak}板</em>}
                </div>
                <div className="ladder-sector-pill-nums">
                  <b className="is-up">涨{stat.upCount}</b>
                  {stat.brokenCount > 0 && <b className="is-broken">炸{stat.brokenCount}</b>}
                  {stat.downCount > 0 && <b className="is-down">跌{stat.downCount}</b>}
                </div>
                <div className="ladder-sector-ratio" aria-hidden="true">
                  {upW > 0 && <i className="bar-up" style={{ width: `${upW}%` }} />}
                  {brokenW > 0 && <i className="bar-broken" style={{ width: `${brokenW}%` }} />}
                  {downW > 0 && <i className="bar-down" style={{ width: `${downW}%` }} />}
                </div>
              </button>
            );
          })}
        </div>
      )}

      {/* 矩阵控制微条：格内排序 + 一键全展开（杜绝静默截断） */}
      {hasAnyNode && (
        <div className="ladder-matrix-controls">
          <div className="ladder-matrix-status">
            <span>
              {sectorFilter ? `板块「${sectorFilter}」全量：` : "当前展示："}
              <b>涨停 {model.filteredCounts.up}</b>（连板 {model.filteredCounts.multi}）·
              炸板 {model.filteredCounts.broken} · 跌停 {model.filteredCounts.down}
            </span>
            {totalHidden > 0 && (
              <span className="ladder-hidden-hint">
                {multiHidden > 0
                  ? `已折叠 ${totalHidden} 只（含连板 ${multiHidden} 只，可一键全展）`
                  : `首板/风险池折叠 ${totalHidden} 只（连板全量直出）`}
              </span>
            )}
          </div>
          <div className="ladder-matrix-actions">
            <div className="core-sort-toggle" role="group" aria-label="时段格内排序">
              <i>格内排序</i>
              <button type="button" className={sortBy === "time" ? "is-on" : ""} onClick={() => setSortBy("time")}>
                首封先后
              </button>
              <button type="button" className={sortBy === "amount" ? "is-on" : ""} onClick={() => setSortBy("amount")}>
                成交额
              </button>
            </div>
            {(totalHidden > 0 || expandAll || hasAnyManualExpanded) && !sectorFilter && (
              <button
                type="button"
                className={`ladder-expand-all-btn${expandAll ? " is-on" : ""}`}
                onClick={() => {
                  if (expandAll || (totalHidden === 0 && hasAnyManualExpanded)) {
                    setExpandAll(false);
                    setExpandedLanes({});
                  } else {
                    setExpandAll(true);
                  }
                }}
              >
                {expandAll || (totalHidden === 0 && hasAnyManualExpanded)
                  ? "收起至精简态 ▴"
                  : `展开全部 +${totalHidden} 只 ▾`}
              </button>
            )}
          </div>
        </div>
      )}

      {/* 零重叠全名矩阵：纵轴板层 × 横轴黄金 5 时段 × 名片底条成交体量 */}
      {!hasAnyNode ? (
        <div className="market-core-loading">
          {sectorFilter ? `板块「${sectorFilter}」在当前涨跌停三池无样本` : "当前无涨跌停图谱样本"}
        </div>
      ) : (
        <div className="ladder-map-scroll">
          <div className="ladder-matrix" role="region" aria-label="板层乘首封时间乘成交面积图谱">
            {/* 顶部 5 时段列头 */}
            <div className="ladder-matrix-head">
              <div className="ladder-matrix-corner">板层 \ 首封时段</div>
              {LADDER_TIME_SLOTS.map((slot) => (
                <div
                  key={slot.id}
                  className="ladder-slot-head"
                  title={`${slot.label}（${slot.range}）：涨停池全量 ${model.slotCounts[slot.id]} 只（含折叠首板）`}
                >
                  <div>
                    <strong>{slot.label}</strong>
                    <small>{slot.range}</small>
                  </div>
                  <span className="ladder-slot-count">涨{model.slotCounts[slot.id]}</span>
                </div>
              ))}
            </div>

            {/* 涨停板层行（高板→首板，全名零重叠平铺） */}
            {model.tiers.map((tier) => {
              const laneKey = `tier-${tier.streak}`;
              const isManuallyExpanded = Boolean(expandedLanes[laneKey]);
              return (
                <div key={tier.streak} className={`ladder-matrix-row${tier.streak >= 4 ? " is-space" : ""}${tier.streak === 1 ? " is-first-board" : ""}`}>
                  <div className="ladder-lane-head">
                    <strong>{tier.label}</strong>
                    <span>
                      {tier.totalCount}家
                      {tier.hiddenCount > 0 ? `（示${tier.nodes.length}）` : ""}
                    </span>
                    {tier.promoLabel && <small>{tier.promoLabel}</small>}
                    {(tier.hiddenCount > 0 || isManuallyExpanded) && !expandAll && !sectorFilter && (
                      <button
                        type="button"
                        className="ladder-lane-toggle"
                        onClick={() => toggleLane(laneKey)}
                      >
                        {tier.hiddenCount > 0 ? `+其余${tier.hiddenCount}只 ▾` : "收起 ▴"}
                      </button>
                    )}
                  </div>
                  {LADDER_TIME_SLOTS.map((slot) => {
                    const items = tier.bySlot[slot.id];
                    return (
                      <div key={slot.id} className={`ladder-slot-cell${items.length === 0 ? " is-empty" : ""}`}>
                        {items.map((node) => (
                          <LadderStockTile
                            key={node.stock.ts_code}
                            node={node}
                            selected={selectedStockCode === node.stock.ts_code}
                            showSector={showSectorTag}
                            onSelect={onSelectStock}
                          />
                        ))}
                      </div>
                    );
                  })}
                </div>
              );
            })}

            {/* 底部双风险池：炸板池 + 跌停池（同样全名零重叠 + 真实全量计数） */}
            {model.brokenLane.totalCount > 0 && (
              <div className="ladder-matrix-row is-broken-lane">
                <div className="ladder-lane-head">
                  <strong>{model.brokenLane.label}</strong>
                  <span>
                    {model.brokenLane.totalCount}家
                    {model.brokenLane.hiddenCount > 0 ? `（示${model.brokenLane.nodes.length}）` : ""}
                  </span>
                  <small>{model.brokenLane.subtitle}</small>
                  {(model.brokenLane.hiddenCount > 0 || expandedLanes.broken) && !expandAll && !sectorFilter && (
                    <button
                      type="button"
                      className="ladder-lane-toggle"
                      onClick={() => toggleLane("broken")}
                    >
                      {model.brokenLane.hiddenCount > 0 ? `+其余${model.brokenLane.hiddenCount}只 ▾` : "收起 ▴"}
                    </button>
                  )}
                </div>
                {LADDER_TIME_SLOTS.map((slot) => {
                  const items = model.brokenLane.bySlot[slot.id];
                  return (
                    <div key={slot.id} className={`ladder-slot-cell${items.length === 0 ? " is-empty" : ""}`}>
                      {items.map((node) => (
                        <LadderStockTile
                          key={`b-${node.stock.ts_code}`}
                          node={node}
                          selected={selectedStockCode === node.stock.ts_code}
                          showSector={showSectorTag}
                          onSelect={onSelectStock}
                        />
                      ))}
                    </div>
                  );
                })}
              </div>
            )}

            {model.downLane.totalCount > 0 && (
              <div className="ladder-matrix-row is-down-lane">
                <div className="ladder-lane-head">
                  <strong>{model.downLane.label}</strong>
                  <span>
                    {model.downLane.totalCount}家
                    {model.downLane.hiddenCount > 0 ? `（示${model.downLane.nodes.length}）` : ""}
                  </span>
                  <small>{model.downLane.subtitle}</small>
                  {(model.downLane.hiddenCount > 0 || expandedLanes.down) && !expandAll && !sectorFilter && (
                    <button
                      type="button"
                      className="ladder-lane-toggle"
                      onClick={() => toggleLane("down")}
                    >
                      {model.downLane.hiddenCount > 0 ? `+其余${model.downLane.hiddenCount}只 ▾` : "收起 ▴"}
                    </button>
                  )}
                </div>
                {LADDER_TIME_SLOTS.map((slot) => {
                  const items = model.downLane.bySlot[slot.id];
                  return (
                    <div key={slot.id} className={`ladder-slot-cell${items.length === 0 ? " is-empty" : ""}`}>
                      {items.map((node) => (
                        <LadderStockTile
                          key={`d-${node.stock.ts_code}`}
                          node={node}
                          selected={selectedStockCode === node.stock.ts_code}
                          showSector={showSectorTag}
                          onSelect={onSelectStock}
                        />
                      ))}
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        </div>
      )}

      {/* 底部紧凑图例 */}
      <div className="ladder-map-legend">
        <span><i className="bar-swatch kind-one_word" /> 一字/竞价</span>
        <span><i className="bar-swatch kind-early" /> 早盘先手</span>
        <span><i className="bar-swatch kind-turnover" /> 换手/回封</span>
        <span><i className="bar-swatch kind-late" /> 尾盘</span>
        <span><i className="bar-swatch kind-broken" /> 炸板</span>
        <span><i className="bar-swatch kind-down" /> 跌停</span>
        <span><b className="legend-tag-risk">危</b> 断板高危</span>
        <span><b className="legend-tag-heavy">大</b> ≥15亿中军</span>
        <em>底条长度=成交额占比（最大 {model.maxAmountYi.toFixed(1)}亿）· 点击名片联动右侧快查与板块</em>
      </div>
    </div>
  );
}

export default memo(LadderBattleMap);
