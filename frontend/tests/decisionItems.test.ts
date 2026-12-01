import { describe, expect, it } from "vitest";
import { buildDecisionItems, sortByMode, type DecisionItem } from "../components/market-heat/shared";
import type { SectorFlowValidation, TechnologyFlowOverview } from "../types";

describe("actual-board decision items", () => {
  it("uses fixed actual boards as rows and keeps ETF data as optional validation", () => {
    const validation = [
      {
        sector: "半导体",
        ts_code: "512480.SH",
        name: "半导体ETF",
        etf_net_inflow_5d_yi: 8,
      },
      {
        sector: "农业",
        ts_code: "159825.SZ",
        name: "农业ETF",
        etf_net_inflow_5d_yi: 3,
      },
    ] as SectorFlowValidation[];
    const rotation = {
      items: [],
      defense_items: [],
      direct_sector_funds: {
        status: "ready",
        items: [
          {
            sector: "半导体",
            board_name: "半导体",
            board_code: "BK1036",
            board_kind: "industry",
            taxonomy_level: "standalone",
            is_dynamic: false,
            state: "sustained_inflow",
            state_label: "持续流入",
            today_net_yi: 20,
            five_day_net_yi: 35,
            ten_day_net_yi: 50,
            pct_chg: 2.5,
            up_ratio: 78,
          },
          {
            sector: "AI语料",
            board_name: "AI语料",
            board_code: "BK1172",
            board_kind: "theme",
            taxonomy_level: "standalone",
            is_dynamic: true,
            state: "active_reflow",
          },
        ],
      },
    } as unknown as TechnologyFlowOverview;

    const result = buildDecisionItems(validation, rotation, null, null, {
      半导体: { decision_state: "mainline", decision_label: "共振确认", camp: "technology" },
      农业: { decision_state: "reflow", decision_label: "主动回流", camp: "other" },
      AI语料: { decision_state: "reflow", decision_label: "主动回流", camp: "technology" },
    });

    // 2026-08-21 K1 拍板：动态概念板与静态板同入表格宇宙——后端给动态板判词
    // 并记账，表格不显示=「记账却不给看」，且与作战条计数口径打架
    expect(result.map((item) => item.sector)).toEqual(["半导体", "AI语料"]);
    expect(result[0]).toMatchObject({
      name: "半导体",
      boardCode: "BK1036",
      etfCode: "512480.SH",
      etfName: "半导体ETF",
      isDynamic: false,
    });
    expect(result[1]).toMatchObject({
      sector: "AI语料",
      boardCode: "BK1172",
      decisionState: "reflow",
      decisionLabel: "主动回流",
      isDynamic: true,
    });
  });
});

describe("sortByMode", () => {
  it("ranks reflow opportunities by today net inflow in the all view", () => {
    const reflowItem = (sector: string, todayNet: number, score: number) =>
      ({
        sector,
        decisionState: "reflow",
        directTodayNetYi: todayNet,
        directFundItem: { score },
      }) as unknown as DecisionItem;
    const liquid = reflowItem("液冷服务器", 86.54, 65);
    const grain = reflowItem("粮食概念", 7.27, 86);

    expect(sortByMode([grain, liquid], "all").map((item) => item.sector)).toEqual([
      "液冷服务器",
      "粮食概念",
    ]);
  });
});
