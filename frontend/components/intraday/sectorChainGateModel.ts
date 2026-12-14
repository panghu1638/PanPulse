/**
 * 2026-11-05 拍板：盘中板块三源串联闸 fail-closed——今日池、昨日池、
 * 实时计划、资金档任一缺失即拦截；板块名只做精确相等，不做模糊归属。
 * 2026-11-05 P2：昨日池空=口径异常拦截，候选标注昨日同名涨停家数（续/新，
 * 不过滤）；资金档须与页面同日，候选须当日与窗口双净流入。
 * 2026-12-11 方案 A 配套：资金档改接全板块窗口资金单源（board_window_flows），
 * gap/waiting 断档归入 fund 拦截并诚实归因。
 */
import type { IntradayStateMonitor, LinkagePlanCheckItem, MarketLimitStock } from "@/types";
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

/**
 * 页面级板块资金档 Map（2026-12-11 方案 A 配套，P0-2 同族盲区修复）。
 * board_window_flows.items 非空时仅用它——东财原名 + 显示名双键（定格组头候选板块是
 * 东财原名，2026-11-10 子任务 C）；断档/盘中新入选板块 window=null，只带当日净额。
 * 单源为空（旧后端 / 尚无留档行）回退 camp_flows.members——旧口径只含 emerging 阵营的
 * 动态概念，核心行业板块缺窗口差分，正是被静默拦截的盲区。
 */
export function buildBoardFundMap(
  monitor: Pick<IntradayStateMonitor, "board_window_flows" | "camp_flows"> | null | undefined,
): Map<string, BoardFund> {
  const map = new Map<string, BoardFund>();
  const windowFlows = monitor?.board_window_flows?.items;
  if (windowFlows && windowFlows.length > 0) {
    for (const m of windowFlows) {
      const fund: BoardFund = {
        window: m.window_net_yi ?? null,
        today: m.today_net_yi ?? null,
        state: m.state_label ?? undefined,
      };
      map.set(m.sector, fund);
      if (m.sector_display && !map.has(m.sector_display)) map.set(m.sector_display, fund);
    }
    return map;
  }
  for (const camp of monitor?.camp_flows ?? []) {
    for (const m of camp.members ?? []) {
      for (const key of new Set([m.sector_display || m.sector, m.sector])) {
        if (key) {
          map.set(key, {
            window: m.window_flow_yi ?? null,
            today: m.flow_yi ?? null,
            state: m.state_label,
          });
        }
      }
    }
  }
  return map;
}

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
 * 2026-12-11 全板块资金档（board_window_flows）接入后 map 变稠密：断档/新入选
 * 板块也在档但 window=null，按序首个命中会让 null 挡住后面的有效候选——改两轮：
 * 第一轮只认 window!=null；全无再取首个 today!=null（无窗口，仅有当日净额）。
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
    if (fund && fund.window != null) return { window: fund.window, today: fund.today, source: name, level: "board" };
  }
  for (const name of candidates) {
    const fund = boardFundMap?.get(name);
    if (fund && fund.today != null) return { window: null, today: fund.today, source: name, level: "board" };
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
  fund: "资金档缺失、非当日或相邻窗口断档",
  intersection: "同名板块未同时满足：计划兑现 × 涨停≥3 × 资金当日与窗口双净流入",
};

/**
 * 全板块窗口资金档状态（2026-12-11）：与 IntradayBoardWindowFlows.status 同值。
 * gap/waiting = 无相邻检查点差分可用——串联闸归入 fund 拦截并诚实归因，
 * 不再静默落到 intersection（map 仍有当日净额条目，单看 size 会误判资金档就绪）。
 */
export type FundWindowStatus = "ready" | "baseline_zero" | "gap" | "waiting";

export function isFundWindowBroken(status?: FundWindowStatus | null): boolean {
  return status === "gap" || status === "waiting";
}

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
  /** 全板块窗口资金档状态（2026-12-11）：gap/waiting=相邻检查点断档，无窗口差分可用。
   *  不传（旧调用方/存量单测）保持原行为：只看 boardFundMap 非空且同日 */
  fundWindowStatus?: FundWindowStatus | null;
}): SectorChainGate {
  const blockers: SectorChainBlocker[] = [];
  const livePoolReady = !input.poolError && Boolean(input.poolTradeDate) && input.poolTradeDate === input.date;
  const prevPoolReady = input.prevUpStocks != null && input.prevUpStocks.length > 0 && !input.prevFailed;
  const planReady = input.planItems != null && input.planItems.length > 0 && input.planLiveAvailable
    && input.planLiveDate === input.date && !input.planError;
  const fundReady = input.boardFundMap.size > 0 && input.fundTradeDate === input.date
    && !isFundWindowBroken(input.fundWindowStatus);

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
