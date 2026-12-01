"use client";

/** 跟踪席位速览数据源（席位显微镜 R3）：龙虎榜卡顶部 chips 与抽屉共享。
 *
 * 由 HotMoneyPanel 持有一份：chips 渲染读它，抽屉里加入/移出跟踪成功后
 * 调 refresh() 让 chips 角标即时跟上——两处不各拉一份，避免写后视角分裂。
 * 窗口固定「近 5 个采集交易日」（recent_days），无渲染期读钟。 */
import { useCallback, useEffect, useState } from "react";
import type { TrackedSeatsView } from "@/types";
import { getTrackedSeats } from "@/lib/api";

export interface TrackedSeatsResource {
  data: TrackedSeatsView | null;
  loading: boolean;
  error: string;
  refresh: () => void;
}

export function useTrackedSeats(recentDays = 5): TrackedSeatsResource {
  const [data, setData] = useState<TrackedSeatsView | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  // 写后刷新与挂载首轮共用一个自增代际号：晚到的旧响应不覆盖新数据
  const [generation, setGeneration] = useState(0);

  useEffect(() => {
    let alive = true;
    setLoading(true);
    getTrackedSeats(recentDays)
      .then((view) => {
        if (!alive) return;
        setData(view);
        setError("");
      })
      .catch((loadError: Error) => {
        if (!alive) return;
        setData(null);
        setError(loadError?.message || "跟踪席位速览暂时不可用");
      })
      .finally(() => {
        if (alive) setLoading(false);
      });
    return () => { alive = false; };
  }, [generation, recentDays]);

  // 缓存作废由 api 写函数负责（invalidate("seat-scope:")）；
  // 这里只换代际号触发重拉
  const refresh = useCallback(() => {
    setGeneration((value) => value + 1);
  }, []);

  return { data, loading, error, refresh };
}
