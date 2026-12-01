/**
 * P2-3 / C3（2026-11-03 联审拍板）：调度链健康 chip view-model。
 * fail-open：接口失败 → 心跳未知，不算停摆也不算在线。
 */
import { describe, expect, it } from "vitest";
import { buildSchedulerChipModel } from "@/components/market-heat/trust/SchedulerTrustChip";
import type { SchedulerHealthResponse } from "@/lib/api";

function health(stale: string[]): SchedulerHealthResponse {
  return {
    generated_at: "2026-11-03T13:04:13+08:00",
    chains: [
      { chain: "close_snapshot", expected_period_minutes: 35, last_ok_at: "x", last_fail_at: null, consecutive_failures: 0, last_error: "", tracked: true, stale: false },
      { chain: "zt_tushare", expected_period_minutes: 1440, last_ok_at: "x", last_fail_at: null, consecutive_failures: 3, last_error: "boom", tracked: true, stale: stale.includes("zt_tushare") },
    ],
    stale,
  };
}

describe("buildSchedulerChipModel", () => {
  it("全链在线：state=ok，label 带 N 链", () => {
    const vm = buildSchedulerChipModel(health([]), false);
    expect(vm.state).toBe("ok");
    expect(vm.label).toBe("调度 2 链在线");
    expect(vm.staleJoined).toBe("");
  });

  it("有停摆链：state=stale，名单进 title/data-stale", () => {
    const vm = buildSchedulerChipModel(health(["zt_tushare"]), false);
    expect(vm.state).toBe("stale");
    expect(vm.label).toBe("调度 2 链 · 1 条停摆");
    expect(vm.title).toContain("zt_tushare");
    expect(vm.staleJoined).toBe("zt_tushare");
  });

  it("接口失败：state=unknown，不算停摆", () => {
    const vm = buildSchedulerChipModel(null, true);
    expect(vm.state).toBe("unknown");
    expect(vm.label).toBe("调度心跳未知");
    expect(vm.staleJoined).toBe("");
  });

  it("接口未返回（null 未失败）：同样 unknown", () => {
    const vm = buildSchedulerChipModel(null, false);
    expect(vm.state).toBe("unknown");
  });
});
