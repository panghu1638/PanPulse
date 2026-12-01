"use client";

import { memo, useEffect, useState } from "react";
import { getSchedulerHealth, type SchedulerHealthResponse } from "@/lib/api";

/**
 * 调度链健康 chip（P2-3 / C3，2026-11-03 联审拍板）：接 P0-4 的
 * /api/health/schedulers，展示 stale 链数。独立小组件而非塞进
 * DataTrustBar（后者管数据源对齐，本件管后台链心跳，关注点分离）。
 * fail-open 展示：接口失败 → 「心跳未知」，不影响页面其他内容。
 */

export interface SchedulerChipModel {
  state: "unknown" | "stale" | "ok";
  label: string;
  title: string;
  staleJoined: string;
}

export function buildSchedulerChipModel(
  health: SchedulerHealthResponse | null,
  failed: boolean,
): SchedulerChipModel {
  const total = health?.chains.length ?? 0;
  const stale = health?.stale ?? [];
  if (failed || !health) {
    return {
      state: "unknown",
      label: "调度心跳未知",
      title: "健康接口不可用",
      staleJoined: "",
    };
  }
  if (stale.length > 0) {
    return {
      state: "stale",
      label: `调度 ${total} 链 · ${stale.length} 条停摆`,
      title: `停摆链：${stale.join("、")}`,
      staleJoined: stale.join(","),
    };
  }
  return {
    state: "ok",
    label: `调度 ${total} 链在线`,
    title: `全部链心跳正常（${health.generated_at}）`,
    staleJoined: "",
  };
}

function SchedulerTrustChip() {
  const [health, setHealth] = useState<SchedulerHealthResponse | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let alive = true;
    getSchedulerHealth()
      .then((res) => {
        if (alive) {
          setHealth(res);
          setFailed(false);
        }
      })
      .catch(() => {
        if (alive) setFailed(true);
      });
    return () => {
      alive = false;
    };
  }, []);

  const vm = buildSchedulerChipModel(health, failed);
  return (
    <span
      className={`scheduler-trust-chip is-${vm.state}`}
      title={vm.title}
      data-testid="scheduler-trust-chip"
      data-state={vm.state}
      data-stale={vm.staleJoined}
    >
      {vm.label}
    </span>
  );
}

export default memo(SchedulerTrustChip);
