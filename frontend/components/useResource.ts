"use client";
/** 通用「日期驱动 + 版本守卫」的数据加载 hook。
 *
 * MarketHeatDashboard / IntradayRhythmPage 等页面对同一后端资源重复手写
 * 「begin → loading → fetch → 守卫 → setData → catch → 守卫 → 清数据 →
 * finally → 守卫 → 关 loading」样板（每份 20~30 行），收敛到这里。
 *
 * 守卫语义与手写版一致：请求发起即登记版本；响应回来时若同 key 已有更新
 * 请求（换日期/手动刷新）或父流程已过期，则丢弃结果不落 state。
 */
import { useCallback, useState } from "react";
import { useRequestVersionGuard, type RequestToken } from "./useRequestVersionGuard";

export interface ResourceState<T> {
  data: T | null;
  loading: boolean;
  error: string;
  /** parent 必须自带父流程的校验函数：token 属于调用方自己的版本守卫
   *  （useRequestVersionGuard 每实例一个 tracker，跨实例查 token 恒为过期，
   *  2026-08-29 修复：此前只传 token 时 parentLatest 永远 false，
   *  总览页 pulse/verdict/workbench/battlePlan/opening 全部空数据卡 loading）。 */
  load: (tradeDate: string, parent?: ParentGuard) => Promise<void>;
  /** 手动补数据（如轮询直达更新）或清空，不经过守卫。 */
  setData: React.Dispatch<React.SetStateAction<T | null>>;
  setError: React.Dispatch<React.SetStateAction<string>>;
}

export interface ParentGuard {
  token: RequestToken;
  isLatest: (token: RequestToken) => boolean;
}

export function useResource<T>(
  key: string,
  fetcher: (tradeDate: string) => Promise<T>,
  options: { initialLoading?: boolean; errorFallback?: string } = {},
): ResourceState<T> {
  const [data, setData] = useState<T | null>(null);
  const [loading, setLoading] = useState(options.initialLoading ?? false);
  const [error, setError] = useState("");
  const { begin, isLatest } = useRequestVersionGuard();

  const load = useCallback(async (tradeDate: string, parent?: ParentGuard) => {
    const token = begin(key);
    const parentOk = () => !parent || parent.isLatest(parent.token);
    setLoading(true);
    setError("");
    try {
      const result = await fetcher(tradeDate);
      if (!(isLatest(token) && parentOk())) return;
      setData(result);
    } catch (loadError) {
      if (!(isLatest(token) && parentOk())) return;
      setData(null);
      setError((loadError as Error).message || options.errorFallback || "加载失败");
    } finally {
      if (isLatest(token) && parentOk()) setLoading(false);
    }
  }, [begin, isLatest, key, fetcher, options.errorFallback]);

  return { data, loading, error, load, setData, setError };
}
