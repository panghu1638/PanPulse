import { describe, expect, it } from "vitest";
import type { IntradayCampMemberFlow } from "@/types";
import { dynamicFlowStatus, rankDynamicMembers } from "@/lib/intradayDynamicRank";

function member(
  sector: string,
  flow_yi: number | null,
  window_flow_yi: number | null,
): IntradayCampMemberFlow {
  return {
    member_key: `theme:${sector}`,
    sector,
    board_code: sector,
    flow_yi,
    window_flow_yi,
    pct_chg: null,
    state: "mixed",
    state_label: "方向反复",
  };
}

describe("dynamic intraday flow ranking", () => {
  it("ranks current inflows and outflows separately by the latest window", () => {
    const ranking = rankDynamicMembers([
      member("种植业", 16.1, 2.1),
      member("粮食概念", 16.3, 3.0),
      member("华为概念", -238.7, 10.2),
      member("央企国企改革", -170.1, 13.8),
      member("减速器", 13.7, 6.2),
      member("历史新高", -12.3, 3.9),
      member("题材股", -101.3, -4.6),
      member("冲高方向", 12.0, -2.0),
    ]);

    expect(ranking.basis).toBe("window");
    expect(ranking.inflows.map((item) => item.sector)).toEqual([
      "央企国企改革", "华为概念", "减速器", "历史新高", "粮食概念", "种植业",
    ]);
    expect(ranking.outflows.map((item) => item.sector)).toEqual([
      "题材股", "冲高方向",
    ]);
  });

  it("falls back to daily flow only before a window comparison exists", () => {
    const ranking = rankDynamicMembers([
      member("种植业", 16.1, null),
      member("退潮方向", -10.0, null),
    ]);

    expect(ranking.basis).toBe("daily");
    expect(ranking.inflows.map((item) => item.sector)).toEqual(["种植业"]);
    expect(ranking.outflows.map((item) => item.sector)).toEqual(["退潮方向"]);
  });

  it("labels continuation, reflow, distribution, and continuing outflow distinctly", () => {
    expect(dynamicFlowStatus(member("持续流入", 10, 2)).key).toBe("continuing_inflow");
    expect(dynamicFlowStatus(member("回流", -10, 2)).key).toBe("reflow");
    expect(dynamicFlowStatus(member("兑现", 10, -2)).key).toBe("distribution");
    expect(dynamicFlowStatus(member("持续流出", -10, -2)).key).toBe("continuing_outflow");
  });
});
