"use client";

import { memo, useEffect, useState } from "react";
import { useAnchorNumberKeys } from "../useAnchorNumberKeys";

/** 锚点 = 五大区（「板块雷达」2026-08-22 拍板撤下：与主线决策入口重复，
    锚点 id 保留仅供 02 区「全量证据↓」按钮直达，勿加回导航）。
    数字键 1-5 直滚（2026-10-17 起，与盘中页同款） */
const ANCHORS = [
  // 2026-11-04 03 重做：梯队并入 01；龙虎榜保留总览挂载，并有独立主页视图
  ["market-verdict", "大盘判词"],
  ["market-leaders", "涨停梯队"],
  ["decision-workbench", "主线决策"],
  ["evidence", "证据筛选"],
  ["hot-money", "龙虎榜"],
] as const;

const ANCHOR_IDS = ANCHORS.map(([id]) => id);

/**
 * 盘面模块导航 + scrollspy（9/6）：8900px 长页滚到哪个区、对应锚点亮起。
 * 判定=视口上沿 30% 线以下最近的区块头（与吸顶 header+导航条偏移对齐）。
 */
function MarketSectionNav() {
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
  }, []);

  return (
    <nav className="market-section-nav" aria-label="盘面模块导航">
      {ANCHORS.map(([id, label]) => (
        <a key={id} href={`#${id}`} className={active === id ? "is-active" : ""}>
          {label}
        </a>
      ))}
    </nav>
  );
}

export default memo(MarketSectionNav);
