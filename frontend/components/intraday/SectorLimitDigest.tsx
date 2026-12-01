"use client";

import { memo, useMemo } from "react";
import type { MarketLimitSnapshotsResponse, MarketLimitStock } from "@/types";
import {
  buildFirstDownMap,
  buildLastBreakMap,
  buildRecentEntrants,
  buildSectorLimitDigest,
  digestBoardOf,
  GENERIC_SHELL_INDUSTRIES,
  type SectorLimitDigestGroup,
} from "./sectorLimitDigestModel";
import { signed } from "@/lib/format";
import { resolveGroupFund, type BoardFund, type GroupFund } from "./sectorChainGateModel";
import type { MarketLimitSnapshotBucket } from "@/types";
import PickableStockName from "../market-heat/PickableStockName";
import DataStatusChip from "./DataStatusChip";
import { moduleStatus } from "./moduleStatus";

type Direction = "up" | "down" | "broken";

const DIRECTION_META: Record<Direction, { label: string; note: string; orderNote: string; empty: string; recentTag: string }> = {
  up: {
    label: "涨停池",
    note: "概念线为纲 · 核心概念(前3位)池内≥3家成线，其余按同花顺一级大类",
    orderNote: "组内按首封时间（涨停顺序）",
    empty: "当日无涨停池样本",
    recentTag: "新上榜",
  },
  broken: {
    label: "炸板池",
    note: "同花顺一级大类",
    // 炸板池源无末次时间字段：末炸由5分钟桶快照反推（缺桶回退首封）
    orderNote: "组内按最后炸板时间（最新在前，5分钟桶口径）",
    empty: "当日无炸板样本，封板质量高",
    recentTag: "新炸",
  },
  down: {
    label: "跌停池",
    note: "同花顺一级大类",
    // 跌停池源无时间字段：首触由5分钟桶快照反推（先跌停=风险源头），
    // 快照断供的老日期无时间 → 排序自然落到成交额降序
    orderNote: "组内按首次跌停时间（5分钟桶口径）",
    empty: "当日无跌停风险样本",
    recentTag: "新跌停",
  },
};

/** 连板标签：「4天4板」跨日口径优先，退回「3连板」连续口径 */
function ladderLabel(stock: MarketLimitStock): string | null {
  if (stock.limit_days >= stock.limit_count && stock.limit_count >= 2) {
    return `${stock.limit_days}天${stock.limit_count}板`;
  }
  return stock.streak >= 2 ? `${stock.streak}连板` : null;
}

function DigestChip({ stock, direction, groupBoard, breakTime, downTime, recent, onPickStock }: {
  stock: MarketLimitStock;
  direction: Direction;
  /** 所属组名：chip 名牌与组名不同时内联展示（「其他」散票/强线组的真行业） */
  groupBoard: string;
  /** 桶快照反推的末炸时间（仅炸板池有值；快照缺桶为 null 回退首封） */
  breakTime: string | null;
  /** 桶快照反推的首触跌停时间（仅跌停池有值；快照断供为 null 显 --） */
  downTime: string | null;
  /** 最新时段新进池（学核心梯队徽章）：live=当前池 vs 前一桶基线，收盘档=尾桶新进 */
  recent: boolean;
  /** 名字可点直达个股复盘（未传退化为纯文本） */
  onPickStock?: (symbol: string, name: string) => void;
}) {
  const meta = DIRECTION_META[direction];
  // 名牌：有定格分组键时亮东财二级行业（线组/大类组里看真行业）；旧档回退
  // 泛/壳行业票用概念改判板块（与分组键同规则）、真行业恒行业名
  const boardName = stock.digest_board
    ? stock.digest_l2 || stock.industry || ""
    : direction === "up" && GENERIC_SHELL_INDUSTRIES.has(stock.industry || "")
      ? stock.board_display || stock.industry || ""
      : stock.industry || stock.board_display || "";
  const ladder = direction === "up" ? ladderLabel(stock) : null;
  const downStreak = direction === "down" && stock.streak >= 2 ? `${stock.streak}日跌停` : null;
  const firstSeal = stock.first_limit_time || "--";
  const time = direction === "broken" ? breakTime || firstSeal : firstSeal;
  // 板型着色沿用梯队行口径：一字/T字=强封青绿、尾盘=偷袭警示、其余中性
  const boardTypeClass =
    stock.board_type === "一字" || stock.board_type === "T字"
      ? " is-strong-board"
      : stock.board_type === "尾盘"
        ? " is-late-board"
        : "";
  const breakNote = direction === "broken"
    ? breakTime
      ? ` · 末炸≈${breakTime}（5分钟桶口径）`
      : " · 快照缺桶，末炸按首封兜底"
    : "";
  const downNote = direction === "down"
    ? downTime
      ? ` · 首触跌停≈${downTime}（5分钟桶口径）`
      : " · 快照断供，首触时间未知"
    : "";
  const recentNote = recent ? " · 【本时段新进池】" : "";
  // 当日概念聚集提示（悬停可见）：其他组散票的暗线线索——组内不编概念组
  // （标签交集噪声大，我爱我家·华为式误聚比散着更伤），hover 给证据
  const conceptNote =
    direction === "up" && stock.digest_line_count
      ? ` · 核心概念线：${stock.digest_board}（池内${stock.digest_line_count}家挂标）`
      : direction === "up" && !stock.digest_board && stock.concept && (stock.concept_count ?? 0) >= 2
        ? ` · 当日概念：${stock.concept}（池内${stock.concept_count}家聚集）`
        : "";
  const title =
    direction === "up"
      ? `${stock.name}${ladder ? ` ${ladder}` : " 首板"} · 首封${firstSeal}${stock.board_type ? ` · ${stock.board_type}` : ""}${stock.open_count > 0 ? ` · 开板${stock.open_count}次` : ""} · ${boardName}${conceptNote}${recentNote}`
      : direction === "broken"
        ? `${stock.name} · 首封${firstSeal}${breakNote} · 炸开后${signed(stock.pct_chg, 1)} · 开板${Math.max(stock.open_count, 1)}次 · ${boardName}${recentNote}`
        : `${stock.name}${downStreak ? ` · ${downStreak}` : ""}${downNote} · ${boardName}${recentNote}`;
  const timeLabel =
    direction === "broken"
      ? `末炸${time}`
      : direction === "down"
        ? downTime ? `跌停${downTime}` : "--"
        : time;
  return (
    <span className={`sector-digest-chip ${direction}${recent ? " is-recent" : ""}`} title={title}>
      {recent && <b className="sector-recent-tag">{meta.recentTag}</b>}
      <strong>
        <PickableStockName name={stock.name} tsCode={stock.ts_code} onPickStock={onPickStock} />
      </strong>
      {ladder && <b>{ladder}</b>}
      {downStreak && <b>{downStreak}</b>}
      <i>{timeLabel}</i>
      {direction === "up" && stock.board_type && <em className={boardTypeClass}>{stock.board_type}</em>}
      {direction === "up" && stock.open_count > 0 && <u>炸{stock.open_count}</u>}
      {direction === "broken" && <u>炸{Math.max(stock.open_count, 1)}次</u>}
      {direction === "broken" && <b className="sector-chip-pct">{signed(stock.pct_chg, 1)}</b>}
      {/* 名牌与组名不同才内联：其他组散票亮自己的板块，强线组亮真行业——
          身份不丢（2026-08-25 外部审查案：病原体防治组的透景生命·医疗器械
          此前只在悬停里）；壳票名牌=组名（同概念）自然不重复 */}
      {boardName && boardName !== groupBoard && <small>· {boardName}</small>}
    </span>
  );
}

/** 板组接力质量指标（盘中节奏升级第 3 步，2026-09-08）：先分列展示不加综合分。 */
export interface BoardMetrics {
  newUp: number;
  newBroken: number;
  topStreak: number;
  ladderText: string;
  prevCoreText: string;
  /** 最近有效资金窗口净额（亿，相邻检查点差分）；null=该板无资金档 */
  fundWindowYi: number | null;
  fundTodayYi: number | null;
  /** 资金来源（东财板块名/「组内票」）与口径级别；null=无资金数据 */
  fundSource: string | null;
  fundLevel: GroupFund["level"] | null;
}

function code6Of(v: string): string {
  return String(v || "").slice(0, 6);
}

export function buildBoardMetrics(input: {
  board: string;
  groupStocks: MarketLimitStock[];
  latestBucket?: MarketLimitSnapshotBucket | null;
  prevUpStocks?: MarketLimitStock[] | null;
  upCodes: Set<string>;
  brokenCodes: Set<string>;
  /** 本板今日炸板池代码集：新炸的票通常已不在涨停组里，须按炸板池归属计数 */
  brokenBoardCodes?: Set<string>;
  /** 板块级资金窗口（camp_flows members 提取）：缺该板=无档不硬凑 */
  boardFund?: (BoardFund & Partial<Pick<GroupFund, "source" | "level">>) | null;
}): BoardMetrics {
  const { board, groupStocks, latestBucket, prevUpStocks, upCodes, brokenCodes, brokenBoardCodes } = input;
  const groupCodes = new Set(groupStocks.map((st) => code6Of(st.symbol || st.ts_code || "")));
  const newUp = (latestBucket?.new_up_symbols ?? []).filter((sym) => groupCodes.has(code6Of(sym))).length;
  const brokenScope = brokenBoardCodes ?? groupCodes;
  const newBroken = (latestBucket?.new_broken_symbols ?? []).filter((sym) => brokenScope.has(code6Of(sym))).length;
  const streakCounts = new Map<number, number>();
  let topStreak = 0;
  for (const st of groupStocks) {
    const streak = st.streak || 1;
    topStreak = Math.max(topStreak, streak);
    if (streak >= 2) streakCounts.set(streak, (streakCounts.get(streak) || 0) + 1);
  }
  const ladderText = [...streakCounts.entries()]
    .sort((a, b) => b[0] - a[0])
    .map(([n, c]) => `${n}板×${c}`)
    .join("·");
  const prevCore = (prevUpStocks ?? [])
    .filter((st) => digestBoardOf(st, "up") === board)
    .sort((a, b) => (b.streak || 0) - (a.streak || 0))
    .slice(0, 3);
  const prevCoreText = prevCore
    .map((st) => {
      const c = code6Of(st.symbol || st.ts_code || "");
      const state = upCodes.has(c) ? "涨停" : brokenCodes.has(c) ? "炸板" : "出池";
      return `${st.name}${state}`;
    })
    .join("·");
  return {
    newUp, newBroken, topStreak, ladderText, prevCoreText,
    fundWindowYi: input.boardFund?.window ?? null,
    fundTodayYi: input.boardFund?.today ?? null,
    fundSource: input.boardFund ? input.boardFund.source ?? board : null,
    fundLevel: input.boardFund ? input.boardFund.level ?? "board" : null,
  };
}

function DigestSection({ direction, stocks, breakTimes, downTimes, recentCodes, onPickStock,
                         latestBucket, prevUpStocks, upCodes, brokenCodes, brokenStocks,
                         boardFundMap, boardNetMap, fundWindowAt }: {
  direction: Direction;
  stocks: MarketLimitStock[];
  breakTimes: Map<string, string>;
  downTimes: Map<string, string>;
  /** 最新时段新进池代码集（本节方向） */
  recentCodes: Set<string>;
  onPickStock?: (symbol: string, name: string) => void;
  /** 最新桶（第 3 步：本板新增/新炸家数来源，仅 up 区传） */
  latestBucket?: MarketLimitSnapshotBucket | null;
  /** 昨日涨停池（第 3 步：昨核心今日表现，仅 up 区传） */
  prevUpStocks?: MarketLimitStock[] | null;
  upCodes?: Set<string>;
  brokenCodes?: Set<string>;
  /** 今日炸板池（仅 up 区传：本板新炸按炸板池归属计数） */
  brokenStocks?: MarketLimitStock[];
  /** 板块级资金窗口映射（仅 up 区传） */
  boardFundMap?: Map<string, { window: number | null; today: number | null; state?: string }>;
  /** 全量跟踪板块当日主力净额（current_snapshot.items，无窗口差分） */
  boardNetMap?: Map<string, number>;
  fundWindowAt?: string | null;
}) {
  const meta = DIRECTION_META[direction];
  const groups = useMemo(
    () => buildSectorLimitDigest(stocks, direction, breakTimes, downTimes),
    [stocks, direction, breakTimes, downTimes],
  );
  return (
    <div className={`sector-digest-section ${direction}`}>
      <div className="sector-digest-section-head">
        <h3>{meta.label}</h3>
        <b>{stocks.length} 家</b>
        <em>{meta.note} · {meta.orderNote}</em>
      </div>
      {groups.length === 0 ? (
        <div className="sector-digest-empty">{meta.empty}</div>
      ) : (
        groups.map((group: SectorLimitDigestGroup) => (
          <div key={group.board} className="sector-digest-group">
            <span
              className={`sector-digest-group-head${group.count >= 3 ? " is-hot" : ""}${group.misc ? " is-misc" : ""}`}
              title={group.misc
                ? `单家板块归并：各票自己的板块见 chip 内标（无板块效应的散点）`
                : group.poolTagCount
                  ? `${group.board}：池内${group.poolTagCount}家挂此概念标签，随线入组${group.count}家——其余挂标票归了更强的线（核心概念取前3位，挂标与组员都≥3家才成线）`
                  : `${group.board}今日${direction === "up" ? "涨停" : direction === "broken" ? "炸板" : "跌停"}${group.count}家：≥3家为板块效应`}
            >
              {group.board}
              <b>×{group.count}</b>
            </span>
            {direction === "up" && (
              <BoardMetricsLine
                metrics={buildBoardMetrics({
                  board: group.board,
                  groupStocks: group.stocks,
                  latestBucket,
                  prevUpStocks,
                  upCodes: upCodes ?? new Set(),
                  brokenCodes: brokenCodes ?? new Set(),
                  brokenBoardCodes: new Set(
                    (brokenStocks ?? [])
                      .filter((st) => digestBoardOf(st, "broken") === group.board)
                      .map((st) => code6Of(st.symbol || st.ts_code || "")),
                  ),
                  boardFund: resolveGroupFund(group.board, group.stocks, boardFundMap, boardNetMap),
                })}
                fundWindowAt={fundWindowAt}
              />
            )}
            <div className="sector-digest-chips">
              {group.stocks.map((stock) => (
                <DigestChip
                  key={stock.ts_code}
                  stock={stock}
                  direction={direction}
                  groupBoard={group.board}
                  breakTime={direction === "broken" ? breakTimes.get(stock.ts_code) || null : null}
                  downTime={direction === "down" ? downTimes.get(stock.ts_code) || null : null}
                  recent={recentCodes.has(stock.ts_code)}
                  onPickStock={onPickStock}
                />
              ))}
            </div>
          </div>
        ))
      )}
    </div>
  );
}

function BoardMetricsLine({ metrics, fundWindowAt }: { metrics: BoardMetrics; fundWindowAt?: string | null }) {
  const parts: string[] = [];
  if (metrics.newUp > 0 || metrics.newBroken > 0) {
    parts.push(`本轮+${metrics.newUp}新·${metrics.newBroken}炸`);
  }
  if (metrics.topStreak >= 2) {
    parts.push(`最高${metrics.topStreak}板${metrics.ladderText ? `（${metrics.ladderText}）` : ""}`);
  }
  if (metrics.prevCoreText) {
    parts.push(`昨核：${metrics.prevCoreText}`);
  }
  const fmt = (v: number) => `${v >= 0 ? "+" : ""}${v.toFixed(1)}亿`;
  if (metrics.fundWindowYi != null) {
    parts.push(`资金窗${fmt(metrics.fundWindowYi)}`);
  } else if (metrics.fundTodayYi != null) {
    parts.push(metrics.fundLevel === "stocks"
      ? `组内票主力${fmt(metrics.fundTodayYi)}`
      : `主力${fmt(metrics.fundTodayYi)}·${metrics.fundSource}`);
  }
  if (parts.length === 0) return null;
  return (
    <div
      className="px-1 pb-0.5 text-[10px] text-slate-400 dark:text-slate-500 truncate"
      title={`接力质量（第 3 步）：本轮新增/新炸 · 最高板与梯队分布 · 昨日核心今日表现 · 最近资金窗口（${fundWindowAt ? `检查点 ${fundWindowAt.slice(11, 16)} 档` : "相邻检查点差分"}${metrics.fundSource ? `，取自${metrics.fundSource === "组内票" ? "组内涨停票主力净额加总（无板块资金档）" : `东财板块「${metrics.fundSource}」`}` : ""}）——分列展示，不合成总分`}
    >
      {parts.join(" ｜ ")}
    </div>
  );
}

/**
 * 板块涨停定格：三池按概念线/一级大类分组的一屏纸（对标开盘啦「午间涨停」形态）。
 * 纯展示组件——三池数据由宿主（LiveCoreLadder）随梯队一并供给，零额外请求；
 * 桶快照供炸板池反推末次炸板时间（每桶新进炸板池=一次「封→炸」事件）。
 */
function SectorLimitDigest({
  upStocks,
  downStocks,
  brokenStocks,
  snapshots,
  prevUpStocks,
  boardFundMap,
  boardNetMap,
  fundWindowAt,
  loading,
  error,
  poolFetchedAt,
  poolMode,
  poolTradeDate,
  onPickStock,
}: {
  upStocks: MarketLimitStock[];
  downStocks: MarketLimitStock[];
  brokenStocks: MarketLimitStock[];
  /** 盘中5分钟桶快照：炸板池末炸时间的来源 */
  snapshots?: MarketLimitSnapshotsResponse | null;
  /** 昨日涨停池（第 3 步：昨核心今日表现；对照条上抛复用，零额外请求） */
  prevUpStocks?: MarketLimitStock[] | null;
  /** 板块级资金窗口（第 3 步第四项；camp_flows members 提取，零额外请求） */
  boardFundMap?: Map<string, { window: number | null; today: number | null; state?: string }>;
  /** 全量跟踪板块当日主力净额（current_snapshot.items，无窗口差分） */
  boardNetMap?: Map<string, number>;
  fundWindowAt?: string | null;
  loading: boolean;
  error: string;
  /** 池数据抓取时刻 HH:mm（宿主轮询节奏与本面板无关，仅展示） */
  poolFetchedAt?: string | null;
  /** 盘中实时池 / 收盘终态池：定格口径标注 */
  poolMode?: "live" | "archive";
  /** 三池真实归属交易日：archive 徽标带真实日期（盘前/节假日回退档自证归属） */
  poolTradeDate?: string;
  /** 名字可点直达个股复盘（未传退化为纯文本） */
  onPickStock?: (symbol: string, name: string) => void;
}) {
  const breakTimes = useMemo(() => buildLastBreakMap(snapshots), [snapshots]);
  const upCodes = useMemo(
    () => new Set(upStocks.map((st) => String(st.symbol || st.ts_code || "").slice(0, 6))),
    [upStocks],
  );
  const brokenCodes = useMemo(
    () => new Set(brokenStocks.map((st) => String(st.symbol || st.ts_code || "").slice(0, 6))),
    [brokenStocks],
  );
  const downTimes = useMemo(() => buildFirstDownMap(snapshots), [snapshots]);
  // 最新时段新进池高亮（学核心梯队徽章）：live=当前池 vs 前一桶基线；
  // 收盘档=尾桶新进名单
  const recent = useMemo(
    () => buildRecentEntrants(snapshots, { up: upStocks, down: downStocks, broken: brokenStocks }, poolMode === "live" ? "live" : "archive"),
    [snapshots, poolMode, upStocks, downStocks, brokenStocks],
  );
  const empty = upStocks.length + downStocks.length + brokenStocks.length === 0;
  return (
    <section id="sector-digest" className="market-heat-panel sector-digest-panel">
      <div className="market-heat-panel-head compact">
        <div>

          <h2>板块涨停定格</h2>
          <p>概念线为纲的一屏定格：核心概念池内≥3家成线，其余按同花顺一级大类；组间家数降序（「其他」置尾）；高亮=最新时段新上榜。</p>
        </div>
        {(poolFetchedAt || poolMode) && (
          <div className="sector-digest-meta">
            <DataStatusChip
              status={moduleStatus({
                date: poolMode === "live" ? "today" : "archive",
                today: "today",
                error,
              })}
              note={poolMode === "live"
                ? undefined
                : poolTradeDate ? `${poolTradeDate.slice(5)} 收盘终态档` : "收盘终态档"}
            />
            {poolMode === "live" ? "盘中实时池" : poolMode === "archive" ? "收盘终态池" : ""}
            {poolFetchedAt ? `${poolMode ? " · " : ""}数据 ${poolFetchedAt}` : ""}
          </div>
        )}
      </div>
      {error && empty ? (
        <div className="sector-digest-empty text-destructive">
          三池读取失败：{error}
        </div>
      ) : (
        <>
          {/* P2-3（2026-09-18）：9/16 保旧池修复只到 state 层，error 分支
              整体渲染 null 会把保留数据连同卡片正文一起藏掉——有保留数据时
              错误降级为顶部提示条，正文照常渲染 */}
          {error && (
            <div className="sector-digest-empty text-destructive" role="status">
              本轮三池刷新失败，下方仍为最近成功数据：{error}
            </div>
          )}
          {empty ? (
            <div className="sector-digest-empty">
              {loading ? "正在读取三池数据..." : "当日三池暂无样本"}
            </div>
          ) : (
            <>
              <DigestSection
                direction="up"
                stocks={upStocks}
                breakTimes={breakTimes}
                downTimes={downTimes}
                recentCodes={recent.up}
                onPickStock={onPickStock}
                latestBucket={snapshots?.buckets?.[Math.max(0, (snapshots?.buckets?.length ?? 1) - 1)] ?? null}
                prevUpStocks={prevUpStocks}
                upCodes={upCodes}
                brokenCodes={brokenCodes}
                brokenStocks={brokenStocks}
                boardFundMap={boardFundMap}
                boardNetMap={boardNetMap}
                fundWindowAt={fundWindowAt}
              />
              <DigestSection direction="broken" stocks={brokenStocks} breakTimes={breakTimes} downTimes={downTimes} recentCodes={recent.broken} onPickStock={onPickStock} />
              <DigestSection direction="down" stocks={downStocks} breakTimes={breakTimes} downTimes={downTimes} recentCodes={recent.down} onPickStock={onPickStock} />
            </>
          )}
        </>
      )}
    </section>
  );
}

export default memo(SectorLimitDigest);
