"use client";

import { useEffect, useRef } from "react";
import dayjs from "dayjs";

import { isIntradayRefreshWindow } from "@/lib/intradaySession";

/**
 * 交易时段每分钟轮询的统一闸门（2026-08-30 收口：盘中页/三池/封单流水
 * 各自复制的 60s 守卫 effect 合一）。三道闸缺一不可：
 * - date 是今天：历史回看日不空转；
 * - todayIsTradingDay !== false：后端交易日历口径，法定节假日（周一到周五的
 *   非交易日）isIntradayRefreshWindow 认不出来，靠这道闸停；
 * - isIntradayRefreshWindow()：竞价 9:15 起到收盘缓冲 15:10，午休不转。
 *
 * refreshOnVisible：切回标签页立即补一次（盘中页主轮询的行为，面板级轮询
 * 保持纯 60s 节奏不给数据源加压）。fn 存 latest-ref：interval 不随宿主
 * 重渲染而重置。
 */

/** 三道闸判定（纯函数，2026-10-02 抽出）：React 钩子外的轮询方（如
 *  useWatchSnapshot 的模块级 store）与本 hook 共用同一份闸门定义，
 *  不许复制第二份口径（驾驶舱右栏与 /watch 共享一条 watch 快照轮询）。 */
export function intradayPollingTickAllowed(date: string, todayIsTradingDay?: boolean | null): boolean {
  if (date !== dayjs().format("YYYY-MM-DD")) return false;
  if (todayIsTradingDay === false) return false;
  if (!isIntradayRefreshWindow()) return false;
  return true;
}

export function useIntradayMinutePolling(
  fn: () => void,
  options: {
    date: string;
    todayIsTradingDay?: boolean | null;
    refreshOnVisible?: boolean;
    /** 轮询间隔，默认 60s；盘中盯单页传 10s（后端快照有 5s TTL 兜着） */
    intervalMs?: number;
  },
) {
  const { date, todayIsTradingDay, refreshOnVisible = false, intervalMs = 60 * 1000 } = options;
  const fnRef = useRef(fn);
  useEffect(() => {
    fnRef.current = fn;
  }, [fn]);

  useEffect(() => {
    const tick = () => {
      if (!intradayPollingTickAllowed(date, todayIsTradingDay)) return;
      fnRef.current();
    };
    const timer = window.setInterval(tick, intervalMs);
    const onVisibilityChange = () => {
      if (document.visibilityState === "visible") tick();
    };
    if (refreshOnVisible) {
      document.addEventListener("visibilitychange", onVisibilityChange);
    }
    return () => {
      window.clearInterval(timer);
      if (refreshOnVisible) {
        document.removeEventListener("visibilitychange", onVisibilityChange);
      }
    };
  }, [date, intervalMs, refreshOnVisible, todayIsTradingDay]);
}
