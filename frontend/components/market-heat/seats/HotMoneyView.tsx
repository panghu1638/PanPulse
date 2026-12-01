"use client";

/**
 * 游资龙虎榜主页视图（2026-11-04，03 证据区重做子任务 5 · Q6 拍板）。
 *
 * 总览 03 证据区保留常驻面板；此视图作为 /?view=hotmoney 的独立深钻入口，
 * 随主页日期换日，复用主页的「↗ 个股复盘」与「点板块回总览」。
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import type { BattlePlanResponse, HotMoneyOverview } from "@/types";
import { getBattlePlan, getHotMoneyOverview, refreshHotMoneyOverview } from "@/lib/api";
import { useResource } from "../../useResource";
import HotMoneyPanel from "./HotMoneyPanel";
import { PoolAdderProvider } from "../usePoolAdder";

const fetchHotMoney = (d: string) => getHotMoneyOverview(d, 6);

export default function HotMoneyView({
  reviewDate,
  onPickStock,
  onSelectSector,
}: {
  reviewDate: string;
  onPickStock?: (symbol: string, name: string) => void;
  onSelectSector?: (sector: string) => void;
}) {
  const hotMoney = useResource<HotMoneyOverview>("hot-money-view", fetchHotMoney, {
    errorFallback: "游资龙虎榜暂时不可用",
  });
  // 作战单只用于「合力票 ∩ 主线」标记：失败只丢标记，不挡面板
  const battlePlan = useResource<BattlePlanResponse>("hot-money-view-battle", getBattlePlan);
  const [refreshing, setRefreshing] = useState(false);
  const { load: loadHotMoney, data: hotMoneyData, setData: setHotMoneyData, setError: setHotMoneyError } = hotMoney;
  const loadBattlePlan = battlePlan.load;

  useEffect(() => {
    if (!reviewDate) return;
    void loadHotMoney(reviewDate);
    void loadBattlePlan(reviewDate);
  }, [reviewDate, loadHotMoney, loadBattlePlan]);

  const refresh = useCallback(async () => {
    if (!hotMoneyData) return;
    const requestedDate = hotMoneyData.trade_date;
    setRefreshing(true);
    setHotMoneyError("");
    try {
      const result = await refreshHotMoneyOverview(requestedDate, 6);
      setHotMoneyData((current) => (current && current.trade_date === requestedDate ? result : current));
    } catch (refreshError) {
      setHotMoneyError((refreshError as Error).message || "重新核验失败，请稍后重试");
    } finally {
      setRefreshing(false);
    }
  }, [hotMoneyData, setHotMoneyData, setHotMoneyError]);

  const mainlinePicks = useMemo(() => {
    const map: Record<string, { sector: string; sector_display?: string; contrarian: boolean }> = {};
    for (const pick of battlePlan.data?.picks || []) {
      map[pick.ts_code] = { sector: pick.sector, sector_display: pick.sector_display, contrarian: pick.contrarian };
    }
    return map;
  }, [battlePlan.data]);

  if (!reviewDate) {
    return <div className="market-core-loading">正在确定复盘交易日...</div>;
  }

  return (
    <PoolAdderProvider reviewDate={reviewDate}>
      <HotMoneyPanel
        data={hotMoney.data}
        loading={hotMoney.loading}
        refreshing={refreshing}
        error={hotMoney.error}
        mainlinePicks={mainlinePicks}
        onSelectSector={onSelectSector}
        onRefresh={refresh}
        reviewDate={reviewDate}
        onPickStock={onPickStock}
      />
    </PoolAdderProvider>
  );
}
