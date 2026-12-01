/** 节奏带变化方向信号（2026-10-14 联审定稿 D 案）：
 * ① 阵营净流趋势箭头：相邻 band 锚做差，delta>0 ↑ / delta<0 ↓ / 首段/缺上段 null
 * ② 板块轮动三态：排位对比 new/hold/weaken，missing 段不参与
 * 纯函数直测 + 组件源码接线锁。 */
import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import {
  campFlowArrow,
  campFlowDirection,
  sectorRankMap,
  sectorRotationBadge,
  sectorRotationState,
} from "@/components/intraday/IntradayStateBand";
import type { IntradaySectorCue } from "@/types";

const source = readFileSync(
  new URL("../components/intraday/IntradayStateBand.tsx", import.meta.url),
  "utf8",
);

function cue(sector: string, windowNet: number): IntradaySectorCue {
  return {
    sector, sector_display: sector, side: "technology",
    state: "active_reflow", state_label: "主动回流",
    pct_chg: 1.0, today_net_yi: 10, window_net_yi: windowNet,
  } as IntradaySectorCue;
}

describe("阵营净流趋势箭头", () => {
  it("delta>0 → up（净流增强），delta<0 → down（收窄），≈0 → null", () => {
    expect(campFlowDirection(5.0, 3.0)).toBe("up");
    expect(campFlowDirection(3.0, 5.0)).toBe("down");
    expect(campFlowDirection(5.0, 5.0)).toBe(null);
    expect(campFlowDirection(5.01, 5.0)).toBe(null); // 差值<0.01 不显
  });

  it("首段/缺上段/上段无该 camp → null（无箭头）", () => {
    expect(campFlowDirection(5.0, null)).toBe(null);
    expect(campFlowDirection(null, 3.0)).toBe(null);
    expect(campFlowDirection(null, null)).toBe(null);
  });

  it("箭头字符与配色", () => {
    expect(campFlowArrow("up")).toBe("↑");
    expect(campFlowArrow("down")).toBe("↓");
    expect(campFlowArrow(null)).toBe("");
  });
});

describe("板块轮动三态", () => {
  it("上段未入榜 → new（新进榜）", () => {
    expect(sectorRotationState("半导体", 1, null)).toBe("new");
  });

  it("排位持平或上升 → hold", () => {
    expect(sectorRotationState("半导体", 2, 2)).toBe("hold");
    expect(sectorRotationState("半导体", 1, 3)).toBe("hold"); // 上升
  });

  it("排位下滑 → weaken", () => {
    expect(sectorRotationState("半导体", 3, 1)).toBe("weaken");
  });

  it("badge 文案", () => {
    expect(sectorRotationBadge("new")).toBe("↑新进");
    expect(sectorRotationBadge("hold")).toBe("");
    expect(sectorRotationBadge("weaken")).toBe("↓弱化");
    expect(sectorRotationBadge(null)).toBe("");
  });
});

describe("sectorRankMap 排位表", () => {
  it("按 |window_net_yi| 降序排位，rising+falling 合并", () => {
    const rising = [cue("半导体", 10), cue("白酒", 5)];
    const falling = [cue("煤炭", -8)];
    const rank = sectorRankMap(rising, falling);
    expect(rank.get("半导体")).toBe(1);   // |10| 最大
    expect(rank.get("煤炭")).toBe(2);     // |-8| 第二
    expect(rank.get("白酒")).toBe(3);     // |5| 第三
  });

  it("window_net_yi 为 null 的 cue 不入排位", () => {
    const cues = [cue("半导体", 10), { ...cue("白酒", 0), window_net_yi: null }];
    const rank = sectorRankMap(cues, []);
    expect(rank.size).toBe(1);
    expect(rank.has("白酒")).toBe(false);
  });
});

describe("组件接线锁", () => {
  it("阵营净流方向箭头接线在场", () => {
    expect(source).toContain("campFlowDirection");
    expect(source).toContain("campFlowArrow");
    expect(source).toContain("intraday-camp-dir");
    expect(source).toContain("净流增强（较上段）");
    expect(source).toContain("净流收窄（较上段）");
  });

  it("板块轮动三态接线在场", () => {
    expect(source).toContain("sectorRotationState");
    expect(source).toContain("sectorRotationBadge");
    expect(source).toContain("intraday-sector-rotation");
    expect(source).toContain("新进榜（上段未入前N）");
    expect(source).toContain("排位下滑（较上段）");
  });

  it("missing 段跳过（只取实锚做差）", () => {
    expect(source).toContain("timeline.filter((p) => !p.missing");
    expect(source).toContain("realTimeline");
  });
});
