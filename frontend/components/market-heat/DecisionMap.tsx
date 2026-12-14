"use client";

import { memo, useState } from "react";
import type { DecisionItem, DecisionState, Group } from "./shared";

function DecisionMap({
  items,
  selectedSector,
  onSelect,
}: {
  items: DecisionItem[];
  selectedSector: string;
  onSelect: (sector: string) => void;
  onGroupChange?: (group: Group) => void;
}) {
  // 2026-12-09 L2 进化审 P1-1：泳道原地展开/收起，替代原先只切 group 仍被 slice(0,6) 截断的死按钮
  const [expandedLanes, setExpandedLanes] = useState<Record<string, boolean>>({});
  const lanes: Array<{ label: string; states: DecisionState[]; group: Group }> = [
    { label: "共振确认", states: ["mainline"], group: "confirmed" },
    { label: "主动回流", states: ["reflow"], group: "watch" },
    { label: "修复 / 承接", states: ["repair", "absorption"], group: "repair" },
    { label: "等待确认", states: ["watch"], group: "watch" },
    { label: "兑现 / 撤退", states: ["distribution", "retreat"], group: "avoid" },
  ];
  return (
    <div className="decision-map" aria-label="板块赚钱效应证据分层">
      {lanes.map((lane) => {
        const laneItems = items.filter((item) => lane.states.includes(item.decisionState));
        const isExpanded = Boolean(expandedLanes[lane.label]);
        const visibleLaneItems = isExpanded ? laneItems : laneItems.slice(0, 6);
        const hiddenCount = laneItems.length - 6;
        return (
          <section key={lane.label} className={`decision-lane ${lane.states[0]}`}>
            <div><strong>{lane.label}</strong><b>{laneItems.length}</b></div>
            <div role="list">
              {visibleLaneItems.map((item) => (
                <button
                  key={item.sector}
                  type="button"
                  role="listitem"
                  className={`decision-tile ${item.decisionState} ${selectedSector === item.sector ? "selected" : ""}`}
                  onClick={() => onSelect(item.sector)}
                  aria-label={`${item.sectorDisplay}，${item.campLabel}，${item.decisionLabel}，${item.evidence}`}
                >
                  {item.sectorDisplay}
                </button>
              ))}
            </div>
            {hiddenCount > 0 && (
              <button
                type="button"
                className="decision-lane-more"
                aria-expanded={isExpanded}
                onClick={() => setExpandedLanes((prev) => ({ ...prev, [lane.label]: !prev[lane.label] }))}
              >
                {isExpanded ? "收起列表" : `展开其余 ${hiddenCount}`}
              </button>
            )}
          </section>
        );
      })}
    </div>
  );
}

export default memo(DecisionMap);
