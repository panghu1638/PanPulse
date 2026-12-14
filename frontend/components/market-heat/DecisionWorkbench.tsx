"use client";

import { memo, useState } from "react";
import SelectedSector from "./SelectedSector";
import BalanceBubbles from "./balance/BalanceBubbles";
import type { BalanceBubbleDatum } from "./balance/balanceModel";
import type { DecisionWorkbenchItem, MarketBoardStock, StyleIndexComparison } from "@/types";
import { groupLabels, isDecisionRepair, type DecisionItem, type Group } from "./shared";

/**
 * 02 板块决策视图（2026-12-09 方案 B 瘦身）：
 * 阶段分组（DecisionMap，与主线作战沙盘及分组按钮三重重复）与
 * 价格×主力散点（QuadrantChart，85%被多空制衡上位覆盖，余下「跌中承接」已由
 * BalanceBubbles「承」角标吸收）退出日常挂载，组件文件留档防回滚。
 */
function DecisionWorkbench({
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
  onSelect,
}: {
  loading: boolean;
  /** 判词引擎拉取失败：明确报错而不是静默把全表降成「等待确认」 */
  workbenchError?: string;
  workbench: Record<string, DecisionWorkbenchItem>;
  decisionItems: DecisionItem[];
  visibleItems: DecisionItem[];
  selectedItem: DecisionItem | null;
  /** 实际选中的板块名（含子行业/动态板，用于多空制衡高亮与实况卡回退） */
  selectedSectorName?: string;
  group: Group;
  /** 跟随选中板块联动的实时成分股（供 SelectedSector 下钻，替代原热点细分面板） */
  stocks: MarketBoardStock[];
  stockTotal: number;
  stockLoading: boolean;
  stockError: string;
  stockBoardName?: string;
  /** selectedItem 为 null 且非分组过滤导致时的占位说明（动态概念板场景） */
  selectedEmptyHint?: string;
  reviewDate?: string;
  marketAmountYi?: number | null;
  marketAmountChangePct?: number | null;
  styleIndexes?: StyleIndexComparison[];
  onGroupChange: (group: Group) => void;
  onSelect: (sector: string) => void;
}) {
  const [selectedBalanceBubble, setSelectedBalanceBubble] = useState<BalanceBubbleDatum | null>(null);
  const effectiveSelectedSector = selectedSectorName || selectedItem?.sector || "";

  if (loading) {
    return (
      <section id="decision-workbench-content" className="market-heat-empty decision-loading-state" aria-live="polite">
        <strong>正在合并真实板块决策证据...</strong>
        <span>板块主力、价格、广度与连续性齐备后再输出判词。</span>
      </section>
    );
  }
  return (
    <>
      {workbenchError && (
        <div className="notice decision-workbench-error" role="alert">
          判词引擎暂不可用（{workbenchError}）：决策视图为雷达结构口径的降级展示，判词一律「等待确认」，请勿据此判断当日主线。
        </div>
      )}
      <div id="decision-workbench-content" className="decision-workbench">
      <section className="market-heat-panel market-heat-explorer">
        <div className="market-heat-panel-head">
          <div>
            <h2>板块决策视图 · 多空制衡</h2>
            <p>
              一屏面积+力场位置+盘中峰值虚环，透视权重压盘、价涨钱出（背）、跌中承接（承）与26档分时跷跷板（只读复盘透镜）。
            </p>
          </div>
          <div className="decision-view-tools">
            <div className="market-heat-filters" role="tablist" aria-label="养家视角板块分组">
              {(Object.keys(groupLabels) as Group[]).map((value) => (
                <button key={value} type="button" role="tab" aria-selected={group === value} className={group === value ? "active" : ""} onClick={() => onGroupChange(value)}>
                  {groupLabels[value]}<b>{value === "all"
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
          </div>
        </div>
        <div className="market-heat-explorer-grid">
          <BalanceBubbles
            decisionItems={decisionItems}
            visibleItems={visibleItems}
            selectedSector={effectiveSelectedSector}
            group={group}
            reviewDate={reviewDate}
            marketAmountYi={marketAmountYi}
            marketAmountChangePct={marketAmountChangePct}
            styleIndexes={styleIndexes}
            onSelect={onSelect}
            onSelectBubble={setSelectedBalanceBubble}
          />
          <div id="decision-sector-detail">
            <SelectedSector
              item={selectedItem}
              fallbackBubble={!selectedItem && selectedBalanceBubble?.sector === effectiveSelectedSector ? selectedBalanceBubble : null}
              workbenchItem={selectedItem ? workbench[selectedItem.sector] || null : null}
              reviewDate={reviewDate}
              stocks={stocks}
              stockTotal={stockTotal}
              stockLoading={stockLoading}
              stockError={stockError}
              stockBoardName={stockBoardName}
              emptyHint={selectedEmptyHint}
              onSelectParent={onSelect}
            />
          </div>
        </div>
      </section>
    </div>
    </>
  );
}

export default memo(DecisionWorkbench);
