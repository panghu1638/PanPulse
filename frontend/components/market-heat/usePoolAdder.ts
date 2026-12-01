"use client";

import { createContext, createElement, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { addReviewPoolItem } from "@/lib/api";

type PoolState = "ok" | "fail";
type PoolAdderValue = {
  reviewDate?: string;
  poolAdded: Record<string, PoolState>;
  poolBusy: string;
  addToPool: (key: string, symbol: string, name: string) => Promise<void>;
};

const PoolAdderContext = createContext<PoolAdderValue | null>(null);

function usePoolAdderState(reviewDate?: string): PoolAdderValue {
  const [allAdded, setAllAdded] = useState<Record<string, PoolState>>({});
  const [busy, setBusy] = useState<{ reviewDate: string; key: string } | null>(null);
  const reviewDateRef = useRef(reviewDate);
  useEffect(() => {
    reviewDateRef.current = reviewDate;
  }, [reviewDate]);

  const poolAdded = useMemo(() => {
    if (!reviewDate) return {};
    const prefix = `${reviewDate}:`;
    const current: Record<string, PoolState> = {};
    for (const [compoundKey, state] of Object.entries(allAdded)) {
      if (compoundKey.startsWith(prefix)) current[compoundKey.slice(prefix.length)] = state;
    }
    return current;
  }, [allAdded, reviewDate]);
  const poolBusy = busy && busy.reviewDate === reviewDate ? busy.key : "";

  const addToPool = useCallback(async (key: string, symbol: string, name: string) => {
    const requestDate = reviewDate;
    if (!requestDate || busy) return;
    setBusy({ reviewDate: requestDate, key });
    try {
      await addReviewPoolItem({ review_date: requestDate, symbol, name });
      if (reviewDateRef.current === requestDate) {
        setAllAdded((current) => ({ ...current, [`${requestDate}:${key}`]: "ok" }));
      }
    } catch {
      if (reviewDateRef.current === requestDate) {
        setAllAdded((current) => ({ ...current, [`${requestDate}:${key}`]: "fail" }));
      }
    } finally {
      setBusy((current) => current?.reviewDate === requestDate && current.key === key ? null : current);
    }
  }, [busy, reviewDate]);

  return useMemo(() => ({ reviewDate, poolAdded, poolBusy, addToPool }), [addToPool, poolAdded, poolBusy, reviewDate]);
}

export function PoolAdderProvider({ reviewDate, children }: { reviewDate?: string; children: ReactNode }) {
  const value = usePoolAdderState(reviewDate);
  return createElement(PoolAdderContext.Provider, { value }, children);
}

// 队列式入池的统一封装：总览 Provider 内共享反馈，其他页面保持本地状态。
export function usePoolAdder(reviewDate?: string): PoolAdderValue {
  const shared = useContext(PoolAdderContext);
  const local = usePoolAdderState(reviewDate);

  if (shared && shared.reviewDate === reviewDate) return shared;
  return local;
}
