"use client";

/**
 * 作战一屏常驻顶部条（03 作战一屏阶段 3，2026-10-02）：挂在盘中页顶栏
 * 下方，一屏内同时可见 指数分时 + 情绪门 + 预警轨。2026-11-12 去重：
 * 三池/高度当前值由页面顶栏胶囊唯一展示，本条只保留环境与告警。
 *
 * 数据零新增请求：
 * - 指数分时条与预警轨由页面以节点槽传入（indexTrends / alertRail）——
 *   两者的数据获取、接线与展开状态仍归页面（阶段 2 的 IndexTrendsStrip
 *   自取数；AlertRail 的 children 恒挂载语义），本组件只做常驻布局；
 * - 情绪门 pill：liveSentimentNumbers + sentimentGateOpen（单源阈值推导，
 *   只显示开闭，不带池量/高度数字）。
 *
 * 零渲染期读钟（static-prerender-deploy 三禁）：本组件不读钟不读 URL，
 * 全部数据经 props 注入。
 */
import type { ReactNode } from "react";
import { ShieldCheck, ShieldQuestion, ShieldX } from "lucide-react";

import { liveSentimentNumbers, sentimentGateOpen } from "@/lib/openingDashboard";
import type { LiveLimitPools } from "./LiveCoreLadder";

export default function ConsoleHeaderStrip({
  pools,
  indexTrends,
  alertRail,
}: {
  /** 页面单源三池（情绪门推导与空态判定，零新增请求） */
  pools: LiveLimitPools;
  /** 指数分时条（阶段 2 组件移入重排：自取数，页面持轮询闸） */
  indexTrends: ReactNode;
  /** 预警轨（常驻紧凑化：当轮事件内联可见，抽屉行为保留在组件内） */
  alertRail: ReactNode;
}) {
  const live = liveSentimentNumbers(pools.upStocks, pools.brokenStocks);
  const gateOk = sentimentGateOpen(live);
  const poolsEmpty = pools.upTotal + pools.downTotal + pools.brokenTotal === 0;
  const loadingPools = pools.loading && poolsEmpty;
  // 数据故障态（2026-10-08 审查 P2-2）：首拉失败保旧=EMPTY_POOLS（totals 0
  // 且 loading=false）——此前被渲染成「池0·高度0·门闭」，错误冒充极弱空市
  //（0 是合法值，用户无从辨别）。失败且无数据时门态中性「—」，
  // 不下开闭结论（「失败不冒充」纪律，9/16 P1-1 家族）。
  const poolsBroken = Boolean(pools.error) && poolsEmpty && !loadingPools;

  return (
    <section className="console-header-strip" aria-label="作战一屏常驻条">
      <div className="chs-row">
        <div className="chs-cell chs-index">{indexTrends}</div>

        {/* 情绪门 pill：单源阈值判定。当前值不再随行展示，归页面顶栏胶囊。
            加载中/数据故障不出开闭结论（信息不足≠门闭） */}
        <div
          className={`chs-cell chs-gate${gateOk && !loadingPools && !poolsBroken ? " is-open" : ""}`}
          title={loadingPools || poolsBroken
            ? (poolsBroken ? `三池数据故障：${pools.error}——门状态未知，不作开闭判定` : "三池加载中——门状态未知")
            : "情绪门：池量或高度达标；门闭时跟风票只看不追"}
        >
          <span className={`chs-gate-pill${gateOk && !loadingPools && !poolsBroken ? " ok" : ""}`}>
            {loadingPools || poolsBroken
              ? <ShieldQuestion aria-hidden="true" />
              : gateOk
                ? <ShieldCheck aria-hidden="true" />
                : <ShieldX aria-hidden="true" />}
            情绪门{loadingPools || poolsBroken ? "—" : gateOk ? "开" : "闭"}
          </span>
        </div>
      </div>
      {/* 预警轨常驻行：AlertRail 紧凑横条（当轮事件内联）+ 抽屉展开区 */}
      <div className="chs-alert">{alertRail}</div>
    </section>
  );
}
