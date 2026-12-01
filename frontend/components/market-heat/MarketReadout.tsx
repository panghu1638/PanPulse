"use client";

import { memo } from "react";
import type { MarketLimitStock, MarketOverview } from "@/types";
import { buildMarketReadout, type DecisionItem } from "./shared";

function MarketReadout({
  data,
  items,
  upStocks,
  downStocks,
}: {
  data: MarketOverview;
  items: DecisionItem[];
  upStocks: MarketLimitStock[];
  downStocks: MarketLimitStock[];
}) {
  const readout = buildMarketReadout(data, items, upStocks, downStocks);
  return (
    // 昨今对比数字行已删（2026-08-30 R3）：与上方 KPI 卡「涨停与接力」「亏钱
    // 效应」同口径同数双显；本抽屉聚焦 KPI 没有的风险锚点个股与明日验证清单，
    <section className={`market-readout ${readout.repairFailed ? "warning" : "normal"}`} aria-label="风险与明日验证">
      <div className="market-readout-focus">
        <div><span>风险锚点</span><strong>{readout.riskNames.join(" · ") || "跌停风险较低"}</strong><small>优先判断是否向同板块高成交核心传导</small></div>
        <div><span>明日只验证三件事</span><strong>{readout.verification}</strong></div>
      </div>
    </section>
  );
}

export default memo(MarketReadout);
