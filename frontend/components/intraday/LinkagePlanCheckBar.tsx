"use client";

/**
 * 盘中联动计划验证条：联动雷达盘后六态计划（进攻态前 10）× 实时板块快照的四态判决。
 *
 * 只在挂载与手动刷新时拉一次 /api/stocks/market/linkage-plan-check，
 * 不自建定时器（页面级节拍由 IntradayRhythmPage 统一管）。
 * 2026-11-05 追加三源串联闸：计划数据与页面单源池/资金档交叉，fail-closed 展示。
 */
import { useCallback, useEffect, useState } from "react";
import { useMemo } from "react";
import { getLinkagePlanCheck } from "@/lib/api";
import type { LinkagePlanCheckView, MarketLimitStock } from "@/types";
import {
  PLAN_CHECK_VERDICT_LABEL,
  sortPlanCheckItems,
  summarizePlanCheck,
} from "./linkagePlanCheckModel";
import {
  SECTOR_CHAIN_BLOCKER_LABEL,
  buildSectorChainGate,
  type BoardFund,
} from "./sectorChainGateModel";

function pctText(value: number | null): string {
  if (value == null) return "—";
  return `${value > 0 ? "+" : ""}${value.toFixed(2)}%`;
}

interface ChainInput {
  date: string;
  poolTradeDate?: string | null;
  poolError: string;
  upStocks: MarketLimitStock[];
  prevUpStocks: MarketLimitStock[] | null;
  prevFailed: boolean;
  fundTradeDate: string | null;
  boardFundMap: Map<string, BoardFund>;
}

export default function LinkagePlanCheckBar({
  refreshTick = 0,
  chain,
}: {
  refreshTick?: number;
  chain?: ChainInput;
}) {
  const [view, setView] = useState<LinkagePlanCheckView | null>(null);
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    try {
      const view = await getLinkagePlanCheck();
      setView(view);
      setError("");
    } catch (err) {
      setView(null);
      setError(err instanceof Error ? err.message : "联动计划验证获取失败");
    }
  }, []);

  // 跟随页面节拍（终审 P1-2）：挂载拉一次 + 页面分钟轮询/手动刷新通过 refreshTick 递增重拉
  useEffect(() => {
    void load();
  }, [load, refreshTick]);

  const items = view?.items || [];
  const counts = view?.counts || summarizePlanCheck(items);
  const planDate = view?.plan_date || "";
  const planReason = view?.plan_reason || "";
  const liveAt = view?.live_at || "";
  const liveAvailable = Boolean(view?.live_available);
  const liveReason = view?.live_reason || "";
  const sorted = sortPlanCheckItems(items);
  const sectorChain = useMemo(
    () => chain
      ? buildSectorChainGate({
          ...chain,
          planItems: view?.items ?? null,
          planLiveAvailable: liveAvailable,
          planLiveDate: view?.live_trade_date ?? "",
          planError: error,
        })
      : null,
    [chain, view, liveAvailable, error],
  );
  return (
    <section className="linkage-plan-check-bar" aria-label="盘中联动计划验证条">
      <div className="bar-head">
        <b>联动计划验证</b>
        <span className="bar-chip">盘后 {planDate || "—"}</span>
        {liveAvailable ? (
          <span className="bar-chip">实时 {liveAt.slice(11, 16) || "—"}</span>
        ) : (
          <span className="bar-chip chip-missing" title={liveReason}>
            {liveReason || "实时源降级"}
          </span>
        )}
        {liveAvailable && counts && (
          <>
            <span className="bar-chip chip-fulfilled">兑现 {counts.fulfilled}</span>
            <span className="bar-chip chip-weakening">走弱 {counts.weakening}</span>
            <span className="bar-chip chip-pending">等待 {counts.pending}</span>
            <span className="bar-chip chip-missing">缺实时 {counts.missing}</span>
          </>
        )}
        <button type="button" onClick={() => void load()} aria-label="刷新联动计划验证">刷新</button>
      </div>
      {error && <p className="linkage-dim">{error}</p>}
      {sorted.length === 0 && !error && <p className="linkage-dim">{planReason || "暂无盘后联动计划"}</p>}
      {sectorChain && (
        <div className="rounded-lg border border-slate-200/80 dark:border-slate-800 bg-slate-50/80 dark:bg-slate-900/40 px-2.5 py-2">
          <div className="flex flex-wrap items-center gap-2">
            <b className="text-slate-700 dark:text-slate-200">三源串联闸</b>
            <span
              className={`rounded-full border px-2 py-0.5 text-[11px] ${
                sectorChain.status === "ready"
                  ? "border-emerald-300 bg-emerald-50 text-emerald-700 dark:border-emerald-800 dark:bg-emerald-950/40 dark:text-emerald-300"
                  : "border-slate-300 bg-white text-slate-500 dark:border-slate-700 dark:bg-slate-950 dark:text-slate-400"
              }`}
            >
              {sectorChain.status === "ready" ? "可串联" : "拦截"}
            </span>
            <small className="text-[11px] text-slate-400">今日池 × 昨日池 × 实时计划 × 资金档，同名精确匹配</small>
          </div>
          {sectorChain.status === "ready" ? (
            <ul className="mt-1.5 flex flex-wrap gap-x-4 gap-y-1">
              {sectorChain.candidates.map((candidate) => (
                <li key={candidate.sector} className="flex items-baseline gap-1.5">
                  <b className="text-slate-700 dark:text-slate-200">{candidate.sector}</b>
                  <span>涨停{candidate.limitCount}家</span>
                  <span>{candidate.prevLimitCount > 0 ? `续·昨${candidate.prevLimitCount}家` : "新起"}</span>
                  <span>资金窗{candidate.fundWindowYi >= 0 ? "+" : ""}{candidate.fundWindowYi.toFixed(1)}亿</span>
                </li>
              ))}
            </ul>
          ) : (
            <p className="mt-1.5 text-[11px] text-slate-500 dark:text-slate-400">
              {sectorChain.blockers.map((blocker) => SECTOR_CHAIN_BLOCKER_LABEL[blocker]).join("；")}
            </p>
          )}
        </div>
      )}
      <ul>
        {sorted.map((item) => (
          <li key={item.sector}>
            <b>{item.sector}</b>
            <small title={item.state_reason}>{item.plan_state}</small>
            <span>→ {PLAN_CHECK_VERDICT_LABEL[item.verdict]}</span>
            <span>{pctText(item.live_pct)}</span>
          </li>
        ))}
      </ul>
    </section>
  );
}
