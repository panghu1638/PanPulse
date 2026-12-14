"use client";

import { memo, useCallback, useRef, useState } from "react";
import type {
  DecisionWorkbenchItem,
  MarketBoardStock,
  MarketGpsResponse,
  MarketLimitStock,
  MarketOverview,
  StyleIndexComparison,
  TurningPointPoolResponse,
} from "@/types";
import BalanceBubbles from "../balance/BalanceBubbles";
import type { BalanceBubbleDatum } from "../balance/balanceModel";
import MarketCoreLadder from "../MarketCoreLadder";
import MarketGpsPanel from "../MarketGpsPanel";
import MainlineBattleMap from "../MainlineBattleMap";
import SelectedSector from "../SelectedSector";
import TurningPointPoolPanel from "../TurningPointPoolPanel";
import type { MainlineBattleCard } from "../mainlineBattleModel";
import { stockSectorKey, type LadderPoolKind } from "../ladder/ladderMapModel";
import { groupLabels, isDecisionRepair, type DecisionItem, type Group } from "../shared";
import { COCKPIT_TABS, nextTabIndexByKey, type CockpitTabId } from "./cockpitTabs";
import LadderStockQuickCard from "./LadderStockQuickCard";

/**
 * 02 一屏终端驾驶舱工作区（2026-12-09 Wave 2）：
 * - 左主画布（ARIA tablist）：多空制衡 / 梯队图谱 / 大盘GPS / 主线沙盘 四视角合一；
 * - 右联动检查器（常驻吸顶）：个股梯队快查卡（点击梯队节点弹出）+ 板块判词与实时成分股（SelectedSector）；
 * - 导出 PNG 时（exporting=true）按顺序同时渲染核心画布，避免长图截断未选中的 Tab。
 */
function OverviewCockpitWorkspace({
  activeTab,
  onTabChange,
  loading,
  workbenchError,
  workbench,
  decisionItems,
  visibleItems,
  selectedItem,
  selectedSectorName,
  group,
  stocks,
  stockTotal,
  stockLoading,
  stockError,
  stockBoardName,
  selectedEmptyHint,
  reviewDate,
  marketAmountYi,
  marketAmountChangePct,
  styleIndexes,
  onGroupChange,
  onSelectSector,
  onPickStock,
  // 梯队图谱数据
  upStocks,
  downStocks,
  brokenStocks,
  upTotal,
  downTotal,
  brokenTotal,
  limitPoolLoading,
  limitPoolError,
  relay,
  // 大盘 GPS 数据
  gpsData,
  gpsLoading,
  gpsError,
  // 主线沙盘 + 转折首板
  mainlineBattleCards,
  mainlineBattleLoading,
  mainlineBattleError,
  turningPointData,
  turningPointLoading,
  turningPointError,
  exporting = false,
}: {
  activeTab: CockpitTabId;
  onTabChange: (tab: CockpitTabId) => void;
  loading: boolean;
  workbenchError?: string;
  workbench: Record<string, DecisionWorkbenchItem>;
  decisionItems: DecisionItem[];
  visibleItems: DecisionItem[];
  selectedItem: DecisionItem | null;
  selectedSectorName?: string;
  group: Group;
  stocks: MarketBoardStock[];
  stockTotal: number;
  stockLoading: boolean;
  stockError: string;
  stockBoardName?: string;
  selectedEmptyHint?: string;
  reviewDate?: string;
  marketAmountYi?: number | null;
  marketAmountChangePct?: number | null;
  styleIndexes?: StyleIndexComparison[];
  onGroupChange: (group: Group) => void;
  onSelectSector: (sector: string) => void;
  onPickStock?: (symbol: string, name: string) => void;
  upStocks: MarketLimitStock[];
  downStocks: MarketLimitStock[];
  brokenStocks: MarketLimitStock[];
  upTotal: number;
  downTotal: number;
  brokenTotal: number;
  limitPoolLoading: boolean;
  limitPoolError: string;
  relay?: MarketOverview["short_term_relay"];
  gpsData: MarketGpsResponse | null;
  gpsLoading: boolean;
  gpsError: string;
  mainlineBattleCards: MainlineBattleCard[];
  mainlineBattleLoading: boolean;
  mainlineBattleError: string;
  turningPointData: TurningPointPoolResponse | null;
  turningPointLoading: boolean;
  turningPointError: string;
  exporting?: boolean;
}) {
  const [selectedBalanceBubble, setSelectedBalanceBubble] = useState<{
    reviewDate?: string;
    bubble: BalanceBubbleDatum;
  } | null>(null);
  const [focusedLadderStock, setFocusedLadderStock] = useState<{
    reviewDate?: string;
    stock: MarketLimitStock;
    pool: LadderPoolKind;
  } | null>(null);
  const tabRefs = useRef<Array<HTMLButtonElement | null>>([]);
  const effectiveSelectedSector = selectedSectorName || selectedItem?.sector || "";
  const activeFocusedStock = focusedLadderStock && focusedLadderStock.reviewDate === reviewDate
    ? focusedLadderStock
    : null;
  const activeBalanceBubble = selectedBalanceBubble && selectedBalanceBubble.reviewDate === reviewDate
    ? selectedBalanceBubble.bubble
    : null;

  const handleSelectBalanceBubble = useCallback((bubble: BalanceBubbleDatum | null) => {
    setSelectedBalanceBubble(bubble ? { reviewDate, bubble } : null);
  }, [reviewDate]);

  const handleSelectLadderStock = useCallback((stock: MarketLimitStock, pool: LadderPoolKind) => {
    setFocusedLadderStock({ reviewDate, stock, pool });
    const sector = stockSectorKey(stock);
    if (sector && sector !== "其他") {
      // 尽量按精确或子串匹配到判词宇宙板块，联动右侧板块判词与成分股
      const exact = decisionItems.find((row) => row.sector === sector || row.sectorDisplay === sector);
      const fuzzy = exact || decisionItems.find(
        (row) => sector.length >= 2 && (row.sector.includes(sector) || sector.includes(row.sector)),
      );
      if (fuzzy) onSelectSector(fuzzy.sector);
    }
  }, [decisionItems, onSelectSector, reviewDate]);

  const handleSelectLadderSector = useCallback((sector: string) => {
    if (!sector) return;
    const exact = decisionItems.find((row) => row.sector === sector || row.sectorDisplay === sector);
    const fuzzy = exact || decisionItems.find(
      (row) => sector.length >= 2 && (row.sector.includes(sector) || sector.includes(row.sector)),
    );
    onSelectSector(fuzzy ? fuzzy.sector : sector);
  }, [decisionItems, onSelectSector]);

  const handleTabKeyDown = (index: number, event: React.KeyboardEvent<HTMLButtonElement>) => {
    const next = nextTabIndexByKey(index, event.key, COCKPIT_TABS.length);
    if (next == null) return;
    event.preventDefault();
    onTabChange(COCKPIT_TABS[next].id);
    tabRefs.current[next]?.focus();
  };

  const tabBadge = (tabId: CockpitTabId): string => {
    if (tabId === "balance") return `${visibleItems.length}`;
    if (tabId === "ladder") return `涨${upTotal}·炸${brokenTotal}`;
    if (tabId === "gps") return gpsData?.today?.phase_label || (gpsLoading ? "…" : "GPS");
    const accel = mainlineBattleCards.filter((c) => c.stage === "accelerating").length;
    return accel > 0 ? `${accel}主升/${mainlineBattleCards.length}` : `${mainlineBattleCards.length}组`;
  };

  const showBalance = exporting || activeTab === "balance";
  const showLadder = exporting || activeTab === "ladder";
  const showGps = exporting || activeTab === "gps";
  const showSandtable = exporting || activeTab === "sandtable";

  return (
    <div id="decision-workbench-content" className={`ov-terminal-workspace${exporting ? " is-exporting" : ""}`}>
      {workbenchError && (
        <div className="notice decision-workbench-error" role="alert">
          判词引擎暂不可用（{workbenchError}）：决策视图为雷达结构口径的降级展示，判词一律「等待确认」，请勿据此判断当日主线。
        </div>
      )}

      {/* 顶部统一驾驶舱 Tab 栏 + 视角上下文控制 */}
      <div className="ov-terminal-toolbar">
        <div className="ov-terminal-toolbar-left">
          <span className="ov-terminal-layer-badge">02</span>
          <div className="ov-terminal-tablist" role="tablist" aria-label="一屏终端工作区主视角">
            {COCKPIT_TABS.map((tab, index) => {
              const selected = activeTab === tab.id;
              return (
                <button
                  key={tab.id}
                  ref={(el) => { tabRefs.current[index] = el; }}
                  id={`ov-terminal-tab-${tab.id}`}
                  type="button"
                  role="tab"
                  aria-selected={selected}
                  aria-controls={`ov-terminal-panel-${tab.id}`}
                  tabIndex={selected ? 0 : -1}
                  className={`ov-terminal-tab${selected ? " is-active" : ""}`}
                  title={tab.description}
                  onClick={() => onTabChange(tab.id)}
                  onKeyDown={(event) => handleTabKeyDown(index, event)}
                >
                  <span>{tab.label}</span>
                  <b>{tabBadge(tab.id)}</b>
                </button>
              );
            })}
          </div>
        </div>

        {activeTab === "balance" && !loading && (
          <div className="market-heat-filters ov-terminal-group-filters" role="tablist" aria-label="养家视角板块分组">
            {(Object.keys(groupLabels) as Group[]).map((value) => (
              <button
                key={value}
                type="button"
                role="tab"
                aria-selected={group === value}
                className={group === value ? "active" : ""}
                onClick={() => onGroupChange(value)}
              >
                {groupLabels[value]}
                <b>{value === "all"
                  ? decisionItems.length
                  : value === "repair"
                    ? decisionItems.filter(isDecisionRepair).length
                    : value === "confirmed"
                      ? decisionItems.filter((item) => item.decisionState === "mainline").length
                      : value === "avoid"
                        ? decisionItems.filter((item) => item.decisionState === "retreat" || item.decisionState === "distribution").length
                        : decisionItems.filter((item) => item.decisionState === "watch" || item.decisionState === "reflow").length}</b>
              </button>
            ))}
          </div>
        )}
      </div>

      {/* 主体：左主画布（~65%） + 右常驻联动检查器（~35%） */}
      <div className="ov-terminal-split">
        <div className="ov-terminal-primary">
          {showBalance && (
            <div
              id="ov-terminal-panel-balance"
              role="tabpanel"
              aria-labelledby="ov-terminal-tab-balance"
              className="ov-terminal-panel"
            >
              {loading ? (
                <section className="market-heat-empty decision-loading-state" aria-live="polite">
                  <strong>正在合并真实板块决策证据...</strong>
                  <span>板块主力、价格、广度与连续性齐备后再输出判词。</span>
                </section>
              ) : (
                <BalanceBubbles
                  decisionItems={decisionItems}
                  visibleItems={visibleItems}
                  selectedSector={effectiveSelectedSector}
                  group={group}
                  reviewDate={reviewDate}
                  marketAmountYi={marketAmountYi}
                  marketAmountChangePct={marketAmountChangePct}
                  styleIndexes={styleIndexes}
                  onSelect={onSelectSector}
                  onSelectBubble={handleSelectBalanceBubble}
                />
              )}
              <TurningPointPoolPanel
                data={turningPointData}
                loading={turningPointLoading}
                error={turningPointError}
                limitUpStocks={upStocks}
                onPickStock={onPickStock}
              />
            </div>
          )}

          {showLadder && (
            <div
              id="ov-terminal-panel-ladder"
              role="tabpanel"
              aria-labelledby="ov-terminal-tab-ladder"
              className="ov-terminal-panel"
            >
              <MarketCoreLadder
                upStocks={upStocks}
                downStocks={downStocks}
                brokenStocks={brokenStocks}
                upTotal={upTotal}
                downTotal={downTotal}
                brokenTotal={brokenTotal}
                loading={limitPoolLoading}
                error={limitPoolError}
                relay={relay}
                reviewDate={reviewDate}
                maxRows={15}
                multiMaxRows={16}
                summaryMode="lean"
                showHighRiskStrip
                defaultView="map"
                compactInCockpit
                selectedStockCode={activeFocusedStock?.stock.ts_code}
                onSelectStock={handleSelectLadderStock}
                onSelectSector={handleSelectLadderSector}
                onPickStock={onPickStock}
              />
            </div>
          )}

          {showGps && (
            <div
              id="ov-terminal-panel-gps"
              role="tabpanel"
              aria-labelledby="ov-terminal-tab-gps"
              className="ov-terminal-panel"
            >
              <MarketGpsPanel
                data={gpsData}
                loading={gpsLoading}
                error={gpsError}
                sectionId="market-gps"
              />
            </div>
          )}

          {showSandtable && (
            <div
              id="ov-terminal-panel-sandtable"
              role="tabpanel"
              aria-labelledby="ov-terminal-tab-sandtable"
              className="ov-terminal-panel"
            >
              <MainlineBattleMap
                cards={mainlineBattleCards}
                loading={mainlineBattleLoading}
                error={mainlineBattleError}
                selectedSector={effectiveSelectedSector}
                forceExpanded
                sectionId="sector-mainline-radar"
                onSelectSector={onSelectSector}
                onPickStock={onPickStock}
              />
            </div>
          )}
        </div>

        {/* 右侧常驻联动检查器（桌面吸顶内滚，窄屏自然下沉单列） */}
        <aside id="decision-sector-detail" className="ov-terminal-inspector" aria-label="右侧联动检查器">
          {activeFocusedStock && (
            <LadderStockQuickCard
              stock={activeFocusedStock.stock}
              pool={activeFocusedStock.pool}
              reviewDate={reviewDate}
              onClose={() => setFocusedLadderStock(null)}
              onSelectSector={handleSelectLadderSector}
              onPickStock={onPickStock}
            />
          )}
          <SelectedSector
            item={selectedItem}
            fallbackBubble={!selectedItem && activeBalanceBubble?.sector === effectiveSelectedSector ? activeBalanceBubble : null}
            workbenchItem={selectedItem ? workbench[selectedItem.sector] || null : null}
            reviewDate={reviewDate}
            stocks={stocks}
            stockTotal={stockTotal}
            stockLoading={stockLoading}
            stockError={stockError}
            stockBoardName={stockBoardName}
            emptyHint={selectedEmptyHint}
            onSelectParent={onSelectSector}
          />
        </aside>
      </div>
    </div>
  );
}

export default memo(OverviewCockpitWorkspace);
