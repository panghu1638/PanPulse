"use client";

// 盘中节奏页的三池数据源 + 「核心梯队」渲染壳（板块涨停定格 2026-10-15
// 归位页面定格区块直渲染，不再内嵌于此）。
// useLiveLimitPools 由页面级调用一次（2026-08-30 池单源化）：情绪面板/炸板
// 预警共用同一份池数据。2026-09-10 方案3：三池+桶快照从 4 个请求并为打包
// 接口单请求，三池共用同一次交易日解析（9:25 切日不错配），并带
// prevTradeDate（请求日的上一开市日，竞价窗/新旧对照条的锚点）。
// 池数据分钟级新鲜（后端 live 池缓存 50s），桶快照仍 5 分钟一档——
// 徽章/diff 用「桶基线 vs 当前池」。
import { useCallback, useEffect, useRef, useState } from "react";
import dayjs from "dayjs";

import { getMarketLimitPoolsBundle } from "@/lib/api";
import type { MarketLimitSnapshotsResponse, MarketLimitStock } from "@/types";
import MarketCoreLadder from "../market-heat/MarketCoreLadder";
import { poolIsLiveToday } from "@/lib/intradaySession";
import { useIntradayClientSession } from "../useIntradayClock";
import { useIntradayMinutePolling } from "../useIntradayMinutePolling";

export interface LiveLimitPools {
  upStocks: MarketLimitStock[];
  downStocks: MarketLimitStock[];
  brokenStocks: MarketLimitStock[];
  upTotal: number;
  downTotal: number;
  brokenTotal: number;
  /** 盘中5分钟桶快照：全天趋势 + 前一桶 diff 基线 */
  snapshots: MarketLimitSnapshotsResponse | null;
  /** 池数据自己的交易日（盘前回退档是昨日）：复盘入账与 live 判定用 */
  poolTradeDate: string;
  /** 请求日的上一开市日（后端交易日历口径）：竞价窗「昨日断板高危」与
   * 新旧对照条的锚点——9:25 切日池归属跳变时它保持稳定 */
  prevTradeDate: string;
  fetchedAt: string | null;
  /** 单调递增拉取序号（同分钟双刷仍可驱动依赖副作用） */
  fetchSeq?: number;
  loading: boolean;
  error: string;
  /** 池真属今天且在交易窗口：桶徽章/定格 live 口径的开关 */
  isLiveToday: boolean;
  /** 手动重拉三池+快照（审查 #9：顶部刷新按钮接入，轮询外可重试） */
  refresh?: () => void;
  /** 挂载后计算的当前 5 分钟桶；live 徽章用，静态首帧为 null */
  currentBucket: string | null;
}

const EMPTY_POOLS: LiveLimitPools = {
  upStocks: [],
  downStocks: [],
  brokenStocks: [],
  upTotal: 0,
  downTotal: 0,
  brokenTotal: 0,
  snapshots: null,
  poolTradeDate: "",
  prevTradeDate: "",
  fetchedAt: null,
  loading: true,
  error: "",
  isLiveToday: false,
  currentBucket: null,
};

/** 失败保留旧数据只置错误（2026-09-16 审查 P1-1：东财抖动一分钟 ≠ 清屏，
 * 对齐 BreakWarningPanel 的保旧模式）：导出纯函数锁住「不清池」的行为。 */
export function poolsRetainedOnError(prev: LiveLimitPools, message: string): LiveLimitPools {
  return { ...prev, loading: false, error: message };
}

/** 当日交易时段每分钟自动刷新（2026-08-25 拍板提速：当初 5 分钟是怕频繁
 *  请求惹毛数据源，实测负载无虞）。 */
export function useLiveLimitPools(
  date: string,
  /** 今天是否交易日（后端交易日历口径）：法定节假日为 false 时停轮询 */
  todayIsTradingDay: boolean | null,
): LiveLimitPools {
  const [pools, setPools] = useState<LiveLimitPools>(EMPTY_POOLS);
  const generationRef = useRef(0);
  const clientSession = useIntradayClientSession();

  const load = useCallback(async (tradeDate: string) => {
    const generation = ++generationRef.current;
    // 刷新不拆面板：保留旧数据只亮 loading（换日残影由下方 effect 清）
    setPools((prev) => ({ ...prev, loading: true, error: "" }));
    try {
      const bundle = await getMarketLimitPoolsBundle(tradeDate);
      if (generation !== generationRef.current) return;
      setPools({
        upStocks: bundle.up.stocks,
        downStocks: bundle.down.stocks,
        brokenStocks: bundle.broken.stocks,
        upTotal: bundle.up.total,
        downTotal: bundle.down.total,
        brokenTotal: bundle.broken.total,
        snapshots: bundle.snapshots,
        poolTradeDate: bundle.trade_date || "",
        prevTradeDate: bundle.prev_trade_date || "",
        fetchedAt: dayjs().format("HH:mm"),
        fetchSeq: generation,
        loading: false,
        error: "",
        isLiveToday: false,
        currentBucket: null,
      });
    } catch (loadError) {
      if (generation !== generationRef.current) return;
      // 保留旧池只亮错（2026-09-16 审查 P1-1：此前清空旧池，东财抖动=核心
      // 梯队/板块定格/情绪联动整屏白一分钟；数据陈旧性由错误条+旧 fetchedAt 自证）
      setPools((prev) => poolsRetainedOnError(prev, (loadError as Error).message || "涨跌停个股池暂时不可用"));
    }
  }, []);

  useEffect(() => {
    // date 为空=页面挂载未落定（hydration 对齐，2026-09-16 审查 P1-2）：不发请求
    if (!date) return;
    // 换日清残影：MarketCoreLadder「有数据不整块加载」，换日必须先同步清空
    // 旧池，否则新日加载期间继续渲染上一日的四栏与定格
    setPools(EMPTY_POOLS);
    void load(date);
  }, [date, load]);

  useIntradayMinutePolling(() => void load(date), { date, todayIsTradingDay });

  // 直播态必须池数据真属于今天：盘前 9:15-9:25 后端回退返回昨日终态池，
  // 此时既不亮「本桶变化」，加复盘池也要记到昨日账上（reviewDate=池的 trade_date）。
  // 2026-10-01 审查：时钟只在挂载 effect 后进入会话快照，静态预渲染首帧
  // 一致为 false；当前桶同样由会话快照供给，渲染路径不再读钟。
  const isLiveToday = clientSession
    ? poolIsLiveToday({
      date,
      today: clientSession.today,
      poolTradeDate: pools.poolTradeDate,
      inWindow: clientSession.inRefreshWindow,
    })
    : false;
  // 盘中节奏审查 #9（2026-09-08）：暴露手动刷新——顶部刷新按钮原只重拉
  // getIntradayState，三池/快照要等下一轮轮询，午休/盘后轮询停了更无从重试
  const refresh = useCallback(() => { void load(date); }, [load, date]);
  return {
    ...pools,
    isLiveToday,
    currentBucket: clientSession?.currentBucket ?? null,
    refresh,
  };
}

export default function LiveCoreLadder({
  pools,
  date,
  onPickStock,
}: {
  pools: LiveLimitPools;
  date: string;
  /** 行内 ↗ 直达个股复盘（盘中页跨页通道，未传不渲染） */
  onPickStock?: (symbol: string, name: string) => void;
}) {
  return (
    <>
      <MarketCoreLadder
        upStocks={pools.upStocks}
        downStocks={pools.downStocks}
        brokenStocks={pools.brokenStocks}
        upTotal={pools.upTotal}
        downTotal={pools.downTotal}
        brokenTotal={pools.brokenTotal}
        loading={pools.loading}
        error={pools.error}
        reviewDate={pools.poolTradeDate || date}
        snapshots={pools.snapshots}
        poolFetchedAt={pools.fetchedAt}
        currentBucket={pools.currentBucket}
        title="盘中市场核心梯队"
        maxRows={400}
        summaryMode="lean"
        // 炸板率带与页顶全天情绪心跳重复（2026-10-17 去重拍板A）：同源桶快照，
        // 情绪心跳 amber 段+悬停读数已覆盖；新封板带（增量视角）保留
        showBrokenRateTrend={false}
        onPickStock={onPickStock}
      />
      {/* 板块涨停定格已于 2026-10-15 归位定格区块（页面直渲染）：下拉式全览
          平铺后此处内嵌份与定格区块同屏两份（用户报重复），天梯回归纯梯队 */}
    </>
  );
}
