/**
 * P2-3 / C3（2026-11-03 联审拍板）：调度链健康 chip view-model。
 * fail-open：接口失败 → 心跳未知，不算停摆也不算在线。
 * 2026-12-09 P0-2：适配盘中休眠态——idle 链不算停摆（盘后正常），连败链计「异常」。
 */
import { describe, expect, it } from "vitest";
import { buildSchedulerChipModel } from "@/components/market-heat/trust/SchedulerTrustChip";
import type { SchedulerChainStatus, SchedulerHealthResponse } from "@/lib/api";

function chain(name: string, overrides: Partial<SchedulerChainStatus> = {}): SchedulerChainStatus {
  return {
    chain: name,
    expected_period_minutes: 65,
    last_ok_at: "x",
    last_fail_at: null,
    consecutive_failures: 0,
    last_error: "",
    tracked: true,
    stale: false,
    ...overrides,
  };
}

/** ztFailures：zt_tushare 的 consecutive_failures（旧后端无 failing 字段时的连败推导来源；默认 0=全绿） */
function health(stale: string[], ztFailures = 0): SchedulerHealthResponse {
  return {
    generated_at: "2026-11-03T13:04:13+08:00",
    chains: [
      chain("close_snapshot", { expected_period_minutes: 35 }),
      chain("zt_tushare", {
        expected_period_minutes: 1440,
        last_fail_at: ztFailures > 0 ? "y" : null,
        consecutive_failures: ztFailures,
        last_error: ztFailures > 0 ? "boom" : "",
        stale: stale.includes("zt_tushare"),
      }),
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
    // 纯停摆（无连败）沿用「N 条停摆」口径
    const vm = buildSchedulerChipModel(health(["zt_tushare"]), false);
    expect(vm.state).toBe("stale");
    expect(vm.label).toBe("调度 2 链 · 1 条停摆");
    expect(vm.title).toBe("停摆链：zt_tushare");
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

describe("buildSchedulerChipModel · 盘中休眠态（2026-12-09 P0-2）", () => {
  it("盘后仅有 idle 链：state=ok，「调度 N 链正常」，staleJoined 为空，title 标注休眠链与生成时间", () => {
    const vm = buildSchedulerChipModel({
      ...health([]),
      idle: ["intraday_snapshot", "limit_pool_self_capture"],
      is_trading_window: false,
    }, false);
    expect(vm.state).toBe("ok");
    expect(vm.label).toBe("调度 2 链正常");
    expect(vm.staleJoined).toBe("");
    expect(vm.title).toBe(
      "盘后正常：2 条盘中链休眠（intraday_snapshot、limit_pool_self_capture），其余在线（2026-11-03T13:04:13+08:00）",
    );
    expect(vm.label).not.toBe("调度 2 链在线");
  });

  it("休眠链被旧口径自然置 stale（整日不跑）：以服务端 idle 豁免为准，不误报停摆", () => {
    const vm = buildSchedulerChipModel({ ...health(["zt_tushare"]), idle: ["zt_tushare"] }, false);
    expect(vm.state).toBe("ok");
    expect(vm.label).toBe("调度 2 链正常");
    expect(vm.staleJoined).toBe("");
  });

  it("休眠链带历史连败：旧兜底不推导成连败（盘后归档链失败属正常，2026-11-18 拍板）", () => {
    const vm = buildSchedulerChipModel({ ...health([]), idle: ["zt_tushare"] }, false);
    expect(vm.state).toBe("ok");
    expect(vm.label).toBe("调度 2 链正常");
  });

  it("连败链（旧后端按 consecutive_failures>0 推导）：state=stale，「N 条异常」，title 标注连败链", () => {
    const vm = buildSchedulerChipModel(health([], 3), false);
    expect(vm.state).toBe("stale");
    expect(vm.label).toBe("调度 2 链 · 1 条异常");
    expect(vm.title).toBe("连败链：zt_tushare");
    expect(vm.staleJoined).toBe("zt_tushare");
  });

  it("连败与停摆并存：合并去重计数，title 分列两类，同一链不重复点名", () => {
    const base = health(["close_snapshot"], 3);
    const vm = buildSchedulerChipModel({
      ...base,
      chains: [
        ...base.chains,
        chain("intraday_snapshot", { consecutive_failures: 2, last_error: "timeout" }),
      ],
      failing: ["intraday_snapshot", "zt_tushare"],
      idle: [],
    }, false);
    expect(vm.state).toBe("stale");
    expect(vm.label).toBe("调度 3 链 · 3 条异常");
    expect(vm.title).toBe("连败链：intraday_snapshot、zt_tushare；停摆链：close_snapshot");
    expect(vm.staleJoined).toBe("intraday_snapshot,zt_tushare,close_snapshot");
  });

  it("同一链既连败又停摆：只计一次，title 归入连败链", () => {
    const vm = buildSchedulerChipModel(health(["zt_tushare"], 3), false);
    expect(vm.state).toBe("stale");
    expect(vm.label).toBe("调度 2 链 · 1 条异常");
    expect(vm.title).toBe("连败链：zt_tushare");
    expect(vm.staleJoined).toBe("zt_tushare");
  });

  it("服务端显式 failing 名单优先于 consecutive_failures 推导（显式空名单=全部正常）", () => {
    const vm = buildSchedulerChipModel({ ...health([], 3), failing: [] }, false);
    expect(vm.state).toBe("ok");
    expect(vm.label).toBe("调度 2 链在线");
    expect(vm.staleJoined).toBe("");
  });
});
