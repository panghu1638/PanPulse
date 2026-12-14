import { readFileSync } from "node:fs";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import MainlineBattleMap from "@/components/market-heat/MainlineBattleMap";
import type { MainlineBattleCard } from "@/components/market-heat/mainlineBattleModel";

const card: MainlineBattleCard = {
  family: "半导体",
  stage: "accelerating",
  stateLabel: "共振确认",
  previousStateLabel: "主动回流",
  previousKnown: true,
  representativeSector: "半导体",
  members: ["PCB", "半导体", "光模块"],
  directTodayNetYi: 18.6,
  directFiveDayNetYi: 42.8,
  sectorPct: 3.8,
  breadth: 78,
  score: 92,
  leaders: [
    { tsCode: "100001.SZ", symbol: "100001", name: "微电", streak: 3, firstLimitTime: "10:15:00" },
  ],
  riskLeaders: [
    { tsCode: "100003.SZ", symbol: "100003", name: "科技", streak: 1, firstLimitTime: "10:40:00" },
  ],
  execTierLabel: "正常参与",
  capNote: "单板块上限20%",
  invalidationReasons: ["空间板断板", "净流入转负"],
  degraded: false,
  evidence: "资金、价格与广度共振",
};

function render(extra: Record<string, unknown> = {}) {
  return renderToStaticMarkup(createElement(MainlineBattleMap, {
    cards: [card],
    loading: false,
    error: "",
    selectedSector: "",
    onSelectSector: () => {},
    onPickStock: () => {},
    ...extra,
  } as never));
}

describe("MainlineBattleMap", () => {
  it("renders five lifecycle lanes and one family battle card", () => {
    const html = render();

    expect(html).toContain("主线作战沙盘");
    for (const stage of ["发酵", "确认", "加速", "分歧", "退潮"]) {
      expect(html).toContain(stage);
    }
    expect(html).toContain("半导体");
    expect(html).toContain("主动回流 → 共振确认");
    expect(html).toContain("+18.6亿");
    expect(html).toContain("微电");
    expect(html).toContain("3板");
    expect(html).toContain("正常参与");
    expect(html).toContain("空间板断板");
  });

  // 2026-10-17 联审：传导证据链整块下线（信息与卡片重复，用户无阅读价值），
  // 后端与 intraday-state 数据链保留
  it("no longer renders the transmission evidence chain section", () => {
    const html = render();
    const source = readFileSync(new URL("../components/market-heat/MainlineBattleMap.tsx", import.meta.url), "utf8");

    expect(html).not.toContain("传导证据链");
    expect(html).not.toContain("风险分支");
    expect(source).not.toContain("MainlineTransmissionChain");
  });

  it("lets a crowded stage expand instead of showing a dead more button", () => {
    const source = readFileSync(new URL("../components/market-heat/MainlineBattleMap.tsx", import.meta.url), "utf8");

    expect(source).toContain("setExpandedStages");
    expect(source).toContain("aria-expanded");
    expect(source).toContain("其余 {stageCards.length - 3} 组");
  });

  it("waits for sector-fund evidence before declaring the map empty", () => {
    const dashboard = readFileSync(new URL("../components/MarketHeatDashboard.tsx", import.meta.url), "utf8");
    const cockpit = readFileSync(new URL("../components/market-heat/cockpit/OverviewCockpitWorkspace.tsx", import.meta.url), "utf8");

    expect(dashboard).toContain("const mainlineBattleLoading = workbench.loading");
    expect(dashboard).toContain("decisionItems.length === 0 && technologyFlowLoading");
    expect(dashboard).toContain("mainlineBattleLoading={mainlineBattleLoading}");
    expect(cockpit).toContain("loading={mainlineBattleLoading}");
  });

  it("always reserves an invalidation line when battle-plan evidence is missing", () => {
    const html = render({
      cards: [{
        ...card,
        execTierLabel: null,
        capNote: null,
        invalidationReasons: [],
      }],
    });

    expect(html).toContain("失效条件以作战单为准");
  });

  it("renders explicit loading and error states instead of an empty panel", () => {
    expect(render({ loading: true, cards: [] })).toContain("正在读取主线作战数据");
    expect(render({ error: "接口失败", cards: [] })).toContain("主线作战数据暂不可用");
  });

  it("三按钮语义（2026-10 联审）：看梯队不再误调 onSelectSector，全市场梯队语义入 title", () => {
    const source = readFileSync(new URL("../components/market-heat/MainlineBattleMap.tsx", import.meta.url), "utf8");

    // MarketCoreLadder 不消费 selectedSector：看梯队行不得携带 onSelectSector
    const ladderLine = source.split("\n").find((line) => line.includes('href="#market-leaders"'));
    expect(ladderLine).toBeDefined();
    expect(ladderLine).not.toContain("onSelectSector");
    expect(source).toContain("查看全市场涨停/跌停/炸板梯队");
    // 看判词/看资金仍是板块联动入口
    expect(source).toContain('href="#decision-workbench-content"');
    expect(source).toContain('href="#sector-radar-evidence"');
    expect((source.match(/selectRepresentative\(card\.representativeSector\)/g) || []).length).toBe(3);
  });

  it("空串防御（2026-10 联审）：representativeSector 为空时回调短路，不清空当前选中", () => {
    const source = readFileSync(new URL("../components/market-heat/MainlineBattleMap.tsx", import.meta.url), "utf8");

    // 回调短路锁：空串不进 onSelectSector（含卡片头/看判词/看资金三处）
    expect(source).toContain("const selectRepresentative = useCallback");
    expect(source).toContain("if (sector) onSelectSector(sector)");
    // 行为面：空 representativeSector 渲染不炸，三按钮仍在，title 走「暂无归属」文案
    const html = render({ cards: [{ ...card, representativeSector: "" }] });
    expect(html).toContain("看判词");
    expect(html).toContain("看资金");
    expect(html).toContain("看梯队");
    expect(html).toContain("暂无精确归属板块：仅滚动定位，不改当前选中");
    expect(html).toContain("查看全市场涨停/跌停/炸板梯队");
  });
});

describe("MainlineBattleMap styles", () => {
  it("keeps the five-stage sandbox usable on narrow screens", () => {
    const styles = readFileSync(new URL("../app/globals.css", import.meta.url), "utf8");

    expect(styles).toContain(".mainline-battle-map");
    expect(styles).toContain(".mainline-battle-lanes");
    expect(styles).not.toContain(".mainline-transmission-nodes");
    expect(styles).toContain("overflow-x: auto");
  });
});
