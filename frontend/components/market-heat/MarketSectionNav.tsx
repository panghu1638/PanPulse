"use client";

import { memo, useEffect, useState } from "react";
import { useAnchorNumberKeys } from "../useAnchorNumberKeys";
import type { CockpitTabId } from "./cockpit/cockpitTabs";

/** 锚点 = 五大区（2026-12-09 Wave 2 一屏驾驶舱重排）：
    01 战术 HUD → 02 终端工作区（多空制衡）→ 梯队图谱（自动切 Tab）→ 03 证据筛选 → 龙虎榜。
    数字键 1-5 直滚（与盘中页同款，未挂载 Tab 锚点由 hashchange 自动切 Tab 落地）。 */
const ANCHORS = [
  ["market-verdict", "大盘HUD"],
  ["decision-workbench", "终端工作区"],
  ["market-leaders", "梯队图谱"],
  ["evidence", "证据筛选"],
  ["hot-money", "龙虎榜"],
] as const;

const ANCHOR_IDS = ANCHORS.map(([id]) => id);

/**
 * 盘面模块导航 + scrollspy（9/6，2026-12-09 Wave 2 联动 Tab）：
 * 滚到对应区块时锚点亮起；处于工作区且切到梯队 Tab 时「梯队图谱」同步点亮。
 */
function MarketSectionNav({
  activeTab,
  onNavigateAnchor,
}: {
  activeTab?: CockpitTabId;
  onNavigateAnchor?: (anchorId: string) => void;
}) {
  const [active, setActive] = useState<string>("");
  useAnchorNumberKeys(ANCHOR_IDS);

  useEffect(() => {
    let frame = 0;
    const onScroll = () => {
      if (frame) return;
      frame = requestAnimationFrame(() => {
        frame = 0;
        const line = window.scrollY + window.innerHeight * 0.3;
        let current: string = ANCHORS[0][0];
        for (const [id] of ANCHORS) {
          const el = document.getElementById(id);
          if (el && el.getBoundingClientRect().top + window.scrollY <= line) current = id;
        }
        setActive(current);
      });
    };
    window.addEventListener("scroll", onScroll, { passive: true });
    onScroll();
    return () => {
      window.removeEventListener("scroll", onScroll);
      if (frame) cancelAnimationFrame(frame);
    };
  }, [activeTab]);

  return (
    <nav className="market-section-nav" aria-label="盘面模块导航">
      {ANCHORS.map(([id, label]) => {
        const isCurrent = active === id
          || (id === "market-leaders" && active === "decision-workbench" && activeTab === "ladder");
        return (
          <a
            key={id}
            href={`#${id}`}
            className={isCurrent ? "is-active" : ""}
            onClick={() => onNavigateAnchor?.(id)}
          >
            {label}
          </a>
        );
      })}
    </nav>
  );
}

export default memo(MarketSectionNav);
