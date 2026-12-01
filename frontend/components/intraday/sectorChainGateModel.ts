/**
 * 2026-11-05 拍板：盘中板块三源串联闸 fail-closed——今日池、昨日池、
 * 实时计划、资金档任一缺失即拦截；板块名只做精确相等，不做模糊归属。
 * 2026-11-05 P2：昨日池空=口径异常拦截，候选标注昨日同名涨停家数（续/新，
 * 不过滤）；资金档须与页面同日，候选须当日与窗口双净流入。
 */
import type { LinkagePlanCheckItem, MarketLimitStock } from "@/types";
import { buildSectorLimitDigest } from "./sectorLimitDigestModel";

export type SectorChainBlocker =
  | "live_pool"
  | "prev_pool"
  | "plan"
  | "fund"
  | "intersection";

export interface SectorChainCandidate {
  sector: string;
  planState: string;
  livePct: number | null;
  limitCount: number;
  /** 昨日池同组（digest_board；旧档回退 industry/board_display 精确相等）涨停家数：>0=续，0=新 */
  prevLimitCount: number;
  fundWindowYi: number;
  fundTodayYi: number;
}

export interface SectorChainGate {
  status: "blocked" | "ready";
  blockers: SectorChainBlocker[];
  candidates: SectorChainCandidate[];
}

export type BoardFund = { window: number | null; today: number | null; state?: string };

export interface GroupFund {
  window: number | null;
  today: number | null;
  /** 取数来源：东财板块名，或「组内票」（组内涨停票主力净额加总） */
  source: string;
  level: "board" | "stocks";
}

/**
 * 定格组头资金（2026-11-10 子任务 C 用户拍板：板块资金优先+组内票兜底）。
 * 候选=组内首票 digest_fund_boards（同名→线族成员→一级别名），旧载荷退化为
 * [组名]；先在带窗口差分的资金档（boardFundMap）按序找，再在全量跟踪板当日
 * 净额（boardNetMap）按序找；都无→组内涨停票 main_net_yi 加总（全空=null）。
 */
export function resolveGroupFund(
  board: string,
  groupStocks: MarketLimitStock[],
  boardFundMap?: Map<string, BoardFund> | null,
  boardNetMap?: Map<string, number> | null,
): GroupFund | null {
  const candidates = groupStocks.find((s) => s.digest_fund_boards?.length)?.digest_fund_boards ?? [board];
  for (const name of candidates) {
    const fund = boardFundMap?.get(name);
    if (fund) return { window: fund.window, today: fund.today, source: name, level: "board" };
  }
  for (const name of candidates) {
    const net = boardNetMap?.get(name);
    if (net != null) return { window: null, today: net, source: name, level: "board" };
  }
  const nets = groupStocks.map((s) => s.main_net_yi).filter((v): v is number => typeof v === "number");
  if (nets.length === 0) return null;
  return { window: null, today: nets.reduce((a, b) => a + b, 0), source: "组内票", level: "stocks" };
}

export const SECTOR_CHAIN_BLOCKER_LABEL: Record<SectorChainBlocker, string> = {
  live_pool: "今日涨停池缺失",
  prev_pool: "昨日池缺失或为空（口径异常）",
  plan: "实时计划缺失或非当日（防串日）",
  fund: "资金档缺失或非当日",
  intersection: "同名板块未同时满足：计划兑现 × 涨停≥3 × 资金当日与窗口双净流入",
};

export function buildSectorChainGate(input: {
  date: string;
  poolTradeDate?: string | null;
  poolError: string;
  upStocks: MarketLimitStock[];
  prevUpStocks: MarketLimitStock[] | null;
  prevFailed: boolean;
  planItems: LinkagePlanCheckItem[] | null;
  planLiveAvailable: boolean;
  /** 计划实时快照所属交易日：必须等于页面日，防历史日池 × 今日实时计划串日 */
  planLiveDate: string;
  planError: string;
  /** 资金档（camp_flows）所属交易日：必须等于页面日 */
  fundTradeDate: string | null;
  boardFundMap: Map<string, BoardFund>;
}): SectorChainGate {
  const blockers: SectorChainBlocker[] = [];
  const livePoolReady = !input.poolError && Boolean(input.poolTradeDate) && input.poolTradeDate === input.date;
  const prevPoolReady = input.prevUpStocks != null && input.prevUpStocks.length > 0 && !input.prevFailed;
  const planReady = input.planItems != null && input.planItems.length > 0 && input.planLiveAvailable
    && input.planLiveDate === input.date && !input.planError;
  const fundReady = input.boardFundMap.size > 0 && input.fundTradeDate === input.date;

  if (!livePoolReady) blockers.push("live_pool");
  if (!prevPoolReady) blockers.push("prev_pool");
  if (!planReady) blockers.push("plan");
  if (!fundReady) blockers.push("fund");
  if (blockers.length > 0) return { status: "blocked", blockers, candidates: [] };

  const groups = buildSectorLimitDigest(input.upStocks, "up").filter((group) => group.count >= 3);
  const candidates = groups.flatMap((group) => {
    const plan = input.planItems?.find((item) => item.sector === group.board && item.verdict === "fulfilled");
    if (!plan) return [];
    // 只认板块级窗口资金（组内票兜底无窗口、口径也不是板块资金）
    const fund = resolveGroupFund(group.board, group.stocks, input.boardFundMap);
    if (!fund || fund.level !== "board" || fund.window == null || fund.today == null) return [];
    if (fund.window <= 0 || fund.today <= 0) return [];
    const prevLimitCount = (input.prevUpStocks ?? []).filter(
      (stock) => stock.digest_board
        ? stock.digest_board === group.board
        : stock.industry === group.board || stock.board_display === group.board,
    ).length;
    return [{
      sector: group.board,
      planState: plan.plan_state,
      livePct: plan.live_pct,
      limitCount: group.count,
      prevLimitCount,
      fundWindowYi: fund.window,
      fundTodayYi: fund.today,
    }];
  });
  if (candidates.length === 0) return { status: "blocked", blockers: ["intersection"], candidates };
  return { status: "ready", blockers: [], candidates };
}
