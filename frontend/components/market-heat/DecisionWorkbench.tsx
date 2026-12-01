"use client";

import { memo, useState } from "react";
import DecisionMap from "./DecisionMap";
import QuadrantChart from "./QuadrantChart";
import SelectedSector from "./SelectedSector";
import type { DecisionWorkbenchItem, MarketBoardStock } from "@/types";
import { groupLabels, isDecisionRepair, type DecisionItem, type Group } from "./shared";

type DecisionView = "quadrant" | "stages";

function DecisionWorkbench({
  loading,
  workbenchError,
  workbench,
  decisionItems,
  visibleItems,
  selectedItem,
  group,
  stocks,
  stockTotal,
  stockLoading,
  stockError,
  stockBoardName,
  selectedEmptyHint,
  reviewDate,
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
  onGroupChange: (group: Group) => void;
  onSelect: (sector: string) => void;
}) {
  const [decisionView, setDecisionView] = useState<DecisionView>("quadrant");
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
            <h2>板块决策视图</h2>
            <p>{decisionView === "quadrant" ? "横轴看真实板块今日价格，纵轴看板块主力净额占成交。" : "按共振、回流、承接、等待、兑现与撤退分层。"}</p>
          </div>
          <div className="decision-view-tools">
            <div className="market-heat-filters" role="tablist" aria-label="决策视图">
              <button type="button" role="tab" aria-selected={decisionView === "quadrant"} className={decisionView === "quadrant" ? "active" : ""} onClick={() => setDecisionView("quadrant")}>价格 × 主力</button>
              <button type="button" role="tab" aria-selected={decisionView === "stages"} className={decisionView === "stages" ? "active" : ""} onClick={() => setDecisionView("stages")}>阶段分组</button>
            </div>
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
          {decisionView === "quadrant" ? (
            <QuadrantChart items={visibleItems} selectedSector={selectedItem?.sector || ""} onSelect={onSelect} groupLabel={group === "all" ? undefined : groupLabels[group]} />
          ) : (
            <DecisionMap items={visibleItems} selectedSector={selectedItem?.sector || ""} onSelect={onSelect} onGroupChange={onGroupChange} />
          )}
          <div id="decision-sector-detail">
            <SelectedSector
              item={selectedItem}
              workbenchItem={selectedItem ? workbench[selectedItem.sector] || null : null}
              reviewDate={reviewDate}
              stocks={stocks}
              stockTotal={stockTotal}
              stockLoading={stockLoading}
              stockError={stockError}
              stockBoardName={stockBoardName}
              emptyHint={selectedEmptyHint}
            />
          </div>
        </div>
      </section>
    </div>
    </>
  );
}

export default memo(DecisionWorkbench);
