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
  if (failed || !health) {
    return {
      state: "unknown",
      label: "调度心跳未知",
      title: "健康接口不可用",
      staleJoined: "",
    };
  }
  // 2026-12-09 P0-2 盘中休眠态适配：idle 是服务端对「停摆」的正式豁免（盘中链盘后本就不跑）——
  // 休眠链不计入停摆；当服务端未提供 failing 字段（旧后端兼容）时，按非休眠链的 consecutive_failures>0 推导；
  // 服务端显式给出的 failing 名单始终采信（盘后真连败不隐藏）。
  const idle = health.idle ?? [];
  const idleSet = new Set(idle);
  const stale = (health.stale ?? []).filter((chain) => !idleSet.has(chain));
  const failing = health.failing
    ?? health.chains
      .filter((chain) => chain.consecutive_failures > 0 && !idleSet.has(chain.chain))
      .map((chain) => chain.chain);
  const abnormal = Array.from(new Set([...failing, ...stale]));
  if (abnormal.length > 0) {
    const failingSet = new Set(failing);
    const staleOnly = stale.filter((chain) => !failingSet.has(chain));
    const title = [
      failing.length > 0 ? `连败链：${failing.join("、")}` : "",
      staleOnly.length > 0 ? `停摆链：${staleOnly.join("、")}` : "",
    ].filter(Boolean).join("；");
    return {
      state: "stale",
      // 仅停摆（无连败）沿用「N 条停摆」；含连败统一计「N 条异常」
      label: failing.length > 0
        ? `调度 ${total} 链 · ${abnormal.length} 条异常`
        : `调度 ${total} 链 · ${stale.length} 条停摆`,
      title,
      staleJoined: abnormal.join(","),
    };
  }
  if (idle.length > 0) {
    return {
      state: "ok",
      label: `调度 ${total} 链正常`,
      title: `盘后正常：${idle.length} 条盘中链休眠（${idle.join("、")}），其余在线（${health.generated_at}）`,
      staleJoined: "",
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
