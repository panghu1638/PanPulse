"use client";

import { useCallback } from "react";
import { useRouter } from "next/navigation";

/**
 * 全站统一的「个股复盘直达」跳转（2026-10-02 驾驶舱阶段 1 收口）。
 *
 * 之前 IntradayRhythmPage / WatchlistMonitorPage / SectorDrilldownDrawer 三处
 * 各写一份 `/?view=today&symbol=&name=` 的整页跳转（location.assign）——整页
 * 刷新丢滚动丢状态，且 URL 拼装口径各自维护。此 hook 是唯一实现：
 * - 客户端导航（router.push），主页挂载 effect 落地切 today 视图并装载个股
 *   （读取逻辑不变，见 app/page.tsx 的跨页导航落地注释）；
 * - code 归一口径与 PickableStockName 相同：ts_code（600000.SH）取 6 位代码，
 *   主页 onPickAuditStock 按 6 位装载。
 */
export function useNavigateToReviewStock() {
  const router = useRouter();
  return useCallback(
    (symbol: string, name: string) => {
      const code = symbol.split(".")[0];
      const params = new URLSearchParams({ view: "today", symbol: code, name });
      router.push(`/?${params.toString()}`);
    },
    [router],
  );
}
