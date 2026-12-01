/** 跨面板板块命名统一（2026-11-10 子任务 C）：组头资金三档解析 + 串联闸只认
 * 板块级窗口 + 同页面板跟随定格分组键（digest_board 缺省回退旧口径）。 */
import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { buildContinuity } from "@/components/intraday/SectorContinuityBar";
import { buildNameBoardMap } from "@/components/intraday/MoodTimeline";
import { buildSectorChainGate, resolveGroupFund } from "@/components/intraday/sectorChainGateModel";
import type { MarketLimitStock } from "@/types";

function stock(code: string, overrides: Partial<MarketLimitStock> = {}): MarketLimitStock {
  return {
    symbol: code, ts_code: `${code}.SZ`, name: `股${code}`, industry: "汽车零部件",
    price: 10, pct_chg: 10, amount_yi: 1, turnover_pct: 5, sealed_amount_yi: 1, streak: 1,
    limit_days: 1, limit_count: 1, first_limit_time: "09:31", last_limit_time: "09:31", open_count: 0,
    ...overrides,
  } as MarketLimitStock;
}

const robot = (code: string, net = 1) => stock(code, {
  digest_board: "机器人", digest_fund_boards: ["机器人", "机器人概念", "人形机器人"], main_net_yi: net,
});

describe("resolveGroupFund 三档", () => {
  const group = [robot("000001", 1.5), robot("000002", -0.5)];

  it("候选命中带窗口资金档（任一候选）优先：资金窗+当日", () => {
    const fund = resolveGroupFund("机器人", group,
      new Map([["人形机器人", { window: 0.8, today: 2.1 }]]),
      new Map([["机器人", 5.0]]));
    expect(fund).toEqual({ window: 0.8, today: 2.1, source: "人形机器人", level: "board" });
  });

  it("只命中 78 跟踪板：当日净额、窗口为空，注明来源板块", () => {
    const fund = resolveGroupFund("机器人", group, new Map(), new Map([["机器人概念", 5.0]]));
    expect(fund).toEqual({ window: null, today: 5.0, source: "机器人概念", level: "board" });
  });

  it("都没有：组内涨停票主力净额加总", () => {
    const fund = resolveGroupFund("机器人", group, new Map(), new Map());
    expect(fund).toEqual({ window: null, today: 1, source: "组内票", level: "stocks" });
  });

  it("旧载荷无候选字段：只按组名精确查；组内票全无净额返回 null", () => {
    const legacy = [stock("000003", { industry: "电子" })];
    expect(resolveGroupFund("电子", legacy, new Map([["电子", { window: 1, today: 2 }]]))?.source).toBe("电子");
    expect(resolveGroupFund("电子", legacy, new Map())).toBeNull();
  });
});

describe("串联闸跟随定格分组", () => {
  const plan = { sector: "机器人", plan_state: "加速", state_reason: "", plan_score: 80, live_pct: 2, verdict: "fulfilled" as const };
  const base = {
    date: "2026-11-10", poolTradeDate: "2026-11-10", poolError: "",
    upStocks: [robot("000001"), robot("000002"), robot("000003")],
    prevUpStocks: [stock("000009", { digest_board: "机器人", industry: "通用设备" }), stock("000008")],
    prevFailed: false, planItems: [plan], planLiveAvailable: true, planLiveDate: "2026-11-10",
    planError: "", fundTradeDate: "2026-11-10",
  };

  it("资金经候选板块命中即可过闸；昨日同名家数读 digest_board", () => {
    const gate = buildSectorChainGate({ ...base, boardFundMap: new Map([["机器人概念", { window: 1, today: 3 }]]) });
    expect(gate.status).toBe("ready");
    expect(gate.candidates[0]).toMatchObject({ sector: "机器人", prevLimitCount: 1, fundWindowYi: 1, fundTodayYi: 3 });
  });

  it("组内票兜底（非板块级）不过闸", () => {
    const gate = buildSectorChainGate({ ...base, boardFundMap: new Map([["无关板", { window: 1, today: 3 }]]) });
    expect(gate.candidates).toEqual([]);
    expect(gate.blockers).toEqual(["intersection"]);
  });
});

describe("同页面板读 digest_board", () => {
  it("新旧对照条：簇名取定格分组键", () => {
    const today = [robot("000001"), stock("000002", { board_display: "旧名" })];
    const prev = [stock("000005", { digest_board: "机器人", board_display: "机器人概念" })];
    const result = buildContinuity(today, prev, { date: "2026-11-10", poolTradeDate: "2026-11-10" });
    expect(result?.carry).toEqual(["机器人"]);
    expect(result?.fresh).toEqual(["旧名"]);
  });

  it("情绪时间线名牌：digest_board 优先，缺省回退 board_display", () => {
    const map = buildNameBoardMap([robot("000001"), stock("000002", { board_display: "旧名" })]);
    expect(map.get("000001")?.board).toBe("机器人");
    expect(map.get("000002")?.board).toBe("旧名");
  });

  it("轮次变化摘要与定格组头资金接线", () => {
    const round = readFileSync(new URL("../components/intraday/RoundChangeDigest.tsx", import.meta.url), "utf8");
    const digest = readFileSync(new URL("../components/intraday/SectorLimitDigest.tsx", import.meta.url), "utf8");
    const page = readFileSync(new URL("../components/IntradayRhythmPage.tsx", import.meta.url), "utf8");
    expect((round.match(/s\.digest_board \|\| s\.board_display \|\| s\.industry/g) || []).length).toBe(2);
    expect(digest).toContain("resolveGroupFund(group.board, group.stocks, boardFundMap");
    expect(digest).toContain("组内票主力");
    expect(page).toContain("boardNetMap={boardNetMap}");
  });
});
