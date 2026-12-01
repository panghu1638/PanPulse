"use client";

// 盘中节奏时钟钩子（2026-09-10 方案5）：分钟戳/竞价窗/交易时段原本散在
// 页面组件里（555/570 裸魔法数、14:50-15:00 仍交易却被归「收盘复盘」），
// 收口成单一钩子＋命名常量；时段判定抽成纯函数供行为单测。
import { useEffect, useMemo, useState } from "react";
import dayjs from "dayjs";

import { isIntradayRefreshWindow, limitBucketKey5m } from "@/lib/intradaySession";

/** 集合竞价开始 09:15（分钟数）：竞价预演窗起点 */
export const AUCTION_START_MINUTE = 9 * 60 + 15;
/** 连续竞价开盘 09:30（分钟数）：竞价预演窗在此自然收起 */
export const MARKET_OPEN_MINUTE = 9 * 60 + 30;

export interface TradingPhase {
  phase: string;
  sub: string;
  tone: "active" | "rest" | "warn";
}

/** 交易时段判定（纯函数，分钟数入参可单测）。
 * 盘中节奏审查（2026-09-10）：原字符串版把 14:50-15:00 归「收盘复盘」，
 * 此时仍在交易——尾盘决战延至 15:00 收盘。 */
export function tradingPhaseOf(nowMinutes: number): TradingPhase {
  if (nowMinutes < AUCTION_START_MINUTE) return { phase: "盘前准备", sub: "等待集合竞价", tone: "rest" };
  if (nowMinutes <= 9 * 60 + 25) return { phase: "集合竞价", sub: "隔夜大单与竞价抢筹", tone: "warn" };
  if (nowMinutes < MARKET_OPEN_MINUTE) return { phase: "竞价定格", sub: "9:25分多空终局定格", tone: "active" };
  if (nowMinutes <= 10 * 60) return { phase: "龙头冲锋", sub: "前排秒板与开盘弱转强", tone: "active" };
  if (nowMinutes <= 11 * 60 + 30) return { phase: "日内分歧", sub: "换手承接与首批封死检验", tone: "active" };
  if (nowMinutes < 13 * 60) return { phase: "午间休市", sub: "舆情发酵与暗涌准备", tone: "rest" };
  if (nowMinutes <= 14 * 60) return { phase: "午后突围", sub: "新题材偷袭与老龙回封", tone: "active" };
  if (nowMinutes < 15 * 60) return { phase: "尾盘决战", sub: "防范炸板潮与次日抢筹", tone: "warn" };
  return { phase: "收盘复盘", sub: "多空终局与数据沉淀", tone: "rest" };
}

/** 竞价预演窗判定（纯函数）：09:15（含）至 09:30（不含） */
export function auctionWindowOf(nowMinutes: number): boolean {
  return nowMinutes >= AUCTION_START_MINUTE && nowMinutes < MARKET_OPEN_MINUTE;
}

export interface IntradayClientSession {
  today: string;
  inRefreshWindow: boolean;
  currentBucket: string | null;
}

/** Static-prerender-safe client session snapshot.
 *
 * The first server/client render returns null; clock-derived values are populated
 * only in an effect. Consumers can therefore derive live state without reading
 * `Date.now()`/dayjs during render and without burning build-time values into HTML.
 */
export function useIntradayClientSession(): IntradayClientSession | null {
  const [session, setSession] = useState<IntradayClientSession | null>(null);

  useEffect(() => {
    const read = () => {
      const now = dayjs();
      const next: IntradayClientSession = {
        today: now.format("YYYY-MM-DD"),
        inRefreshWindow: isIntradayRefreshWindow(now),
        currentBucket: limitBucketKey5m(now),
      };
      setSession((prev) => (
        prev
        && prev.today === next.today
        && prev.inRefreshWindow === next.inRefreshWindow
        && prev.currentBucket === next.currentBucket
          ? prev
          : next
      ));
    };
    read();
    const timer = window.setInterval(read, 30_000);
    return () => window.clearInterval(timer);
  }, []);

  return session;
}

/** 盘中节奏页面时钟：30s 分钟戳驱动，派生竞价窗/开盘倒计时/交易时段。
 * isToday=false（历史回看）时时段固定为「历史档案」，且挂载落定一次即停
 * 不起 30s 心跳（2026-09-23 审查 P3：历史页长挂不再无意义走表）。
 *
 * 2026-09-16 审查 P1-2：/intraday 是静态预渲染页——渲染期读钟会把构建时刻
 * 的时段文本烧进 HTML，客户端水合必错配（#418×2 之一）。改为挂载 effect 落定
 * 分钟值，首帧（SSR 与客户端一致）输出空占位；30s 走动语义不变（读钟的派生
 * 值不能 memo 死在挂载参数上）。 */
export function useIntradayClock(isToday: boolean) {
  const [minute, setMinute] = useState<number | null>(null);
  useEffect(() => {
    const tick = () => {
      const now = dayjs();
      setMinute(now.hour() * 60 + now.minute());
    };
    tick();
    // 心跳只服务今日盘中：历史页落定一次即返回，不启 interval
    if (!isToday) return;
    const timer = window.setInterval(tick, 30_000);
    return () => window.clearInterval(timer);
  }, [isToday]);

  const clockReady = minute != null;
  const nowMinutes = minute ?? 0;
  const minuteStamp = clockReady
    ? `${String(Math.floor(nowMinutes / 60)).padStart(2, "0")}:${String(nowMinutes % 60).padStart(2, "0")}`
    : "";
  const isAuctionWindow = isToday && clockReady && auctionWindowOf(nowMinutes);
  const minutesToOpen = clockReady ? Math.max(0, MARKET_OPEN_MINUTE - nowMinutes) : 0;
  const tradingPhase = useMemo(
    () => {
      if (!clockReady) return { phase: "—", sub: "", tone: "rest" as const };
      return isToday
        ? tradingPhaseOf(nowMinutes)
        : { phase: "历史档案", sub: "历史定格", tone: "rest" as const };
    },
    // nowMinutes 随 30s tick 刷新；未跨分钟时值相同无需重算
    [isToday, clockReady, nowMinutes],
  );
  return { minuteStamp, nowMinutes, isAuctionWindow, minutesToOpen, tradingPhase };
}
