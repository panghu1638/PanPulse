import { describe, expect, it } from "vitest";

import {
  SIGNAL_REARM_MS,
  advanceAlertTracker,
  alertKeyOf,
  alertSignalsOf,
  emptyAlertTracker,
  signalAlertSound,
  type AlertSignalRow,
  type AlertTracker,
} from "@/components/watch/watchAlerts";
import type { WatchVerdictKind } from "@/types";

const row = (keys: string[], verdict?: WatchVerdictKind): AlertSignalRow => ({
  code: "600519",
  signals: [...(verdict ? [{ key: "verdict" }] : []), ...keys.map((key) => ({ key }))],
  verdict: verdict ? { verdict } : null,
});

/** 依次喂帧，返回每帧的 fresh；首帧按基线处理。 */
function run(frames: Array<[number, AlertSignalRow]>): string[][] {
  const [[t0, first], ...rest] = frames;
  let tracker: AlertTracker = advanceAlertTracker(emptyAlertTracker(), first, t0).tracker;
  return rest.map(([at, frame]) => {
    const step = advanceAlertTracker(tracker, frame, at);
    tracker = step.tracker;
    return step.fresh;
  });
}

describe("基础信号重臂窗", () => {
  it("重臂窗是 120 秒", () => {
    expect(SIGNAL_REARM_MS).toBe(120_000);
  });

  it("首次亮起判新增", () => {
    expect(run([[0, row([])], [10_000, row(["surge"])]])).toEqual([["surge"]]);
  });

  it("持续亮着不判新增", () => {
    expect(run([[0, row(["surge"])], [10_000, row(["surge"])]])).toEqual([[]]);
  });

  it("窗内亮灭不判新增", () => {
    expect(run([
      [0, row(["surge"])],
      [10_000, row([])],
      [20_000, row(["surge"])],
    ])).toEqual([[], []]);
  });

  it("差 1 毫秒满窗仍不判新增，满窗判新增", () => {
    expect(run([
      [0, row(["surge"])],
      [10_000, row([])],
      [SIGNAL_REARM_MS - 1, row(["surge"])],
    ])).toEqual([[], []]);
    expect(run([
      [0, row(["surge"])],
      [10_000, row([])],
      [SIGNAL_REARM_MS, row(["surge"])],
    ])).toEqual([[], ["surge"]]);
  });

  it("长时间拉取失败后，持续亮着的信号不判新增", () => {
    expect(run([
      [0, row(["seal_up"])],
      [SIGNAL_REARM_MS * 10, row(["seal_up"])],
    ])).toEqual([[]]);
  });

  it("新加入的票没有基线，按新增处理（保持现状）", () => {
    expect(advanceAlertTracker(emptyAlertTracker(), row(["seal_up"]), 0).fresh).toEqual(["seal_up"]);
  });
});

describe("判词翻转", () => {
  it("翻转判新增，映射到防守音/轻音/不响", () => {
    expect(run([[0, row([], "real")], [10_000, row([], "trap")]])).toEqual([["verdict:trap"]]);
    expect(run([[0, row([], "trap")], [10_000, row([], "real")]])).toEqual([["verdict:real"]]);
    expect(run([[0, row([], "real")], [10_000, row([], "doubt")]])).toEqual([["verdict:doubt"]]);
    expect(signalAlertSound(["verdict:trap"])).toBe("defense");
    expect(signalAlertSound(["verdict:real"])).toBe("light");
    expect(signalAlertSound(["verdict:doubt"])).toBeNull();
    // 2026-11-11 P2：疑似出货与诱多同档防守音；洗盘/回落存疑不出声
    expect(signalAlertSound(["verdict:dump"])).toBe("defense");
    expect(signalAlertSound(["verdict:washout"])).toBeNull();
    expect(signalAlertSound(["verdict:pullback_doubt"])).toBeNull();
    // 2026-11-11 P3：持仓结论转减仓/清仓 → 防守音；持有类不出声
    expect(signalAlertSound(["holding:clear"])).toBe("defense");
    expect(signalAlertSound(["holding:reduce"])).toBe("defense");
    expect(signalAlertSound(["holding:hold", "holding:hold_watch"])).toBeNull();
  });

  it("判不了夹在中间不算翻转，哪怕超过重臂窗", () => {
    expect(run([
      [0, row([], "real")],
      [10_000, row([], "unknown")],
      [SIGNAL_REARM_MS * 2, row([], "real")],
    ])).toEqual([[], []]);
  });

  it("未拉升同判不了：不占提醒键，回到原判词不算翻转", () => {
    expect(run([
      [0, row([], "real")],
      [10_000, row([], "flat")],
      [SIGNAL_REARM_MS * 2, row([], "real")],
    ])).toEqual([[], []]);
    expect(alertKeyOf({ key: "verdict" }, row([], "flat"))).toBe("verdict");
  });

  it("判词短暂消失（午休）后重现不算翻转", () => {
    expect(run([
      [0, row([], "trap")],
      [10_000, row([])],
      [SIGNAL_REARM_MS * 50, row([], "trap")],
    ])).toEqual([[], []]);
  });

  it("判不了之后变成不同判词仍算翻转", () => {
    expect(run([
      [0, row([], "real")],
      [10_000, row([], "unknown")],
      [20_000, row([], "trap")],
    ])).toEqual([[], ["verdict:trap"]]);
  });

  it("窗内来回翻转，回到出现过的判词不提醒", () => {
    expect(run([
      [0, row([], "real")],
      [10_000, row([], "trap")],
      [20_000, row([], "real")],
    ])).toEqual([["verdict:trap"], []]);
  });

  it("判不了本身从不判新增", () => {
    expect(run([[0, row([])], [10_000, row([], "unknown")]])).toEqual([[]]);
  });
});

describe("声音映射", () => {
  it("基础信号映射与现状一致", () => {
    expect(signalAlertSound(["seal_up"])).toBe("attack");
    expect(signalAlertSound(["surge"])).toBe("attack");
    for (const key of ["dive", "zha_ban", "seal_down", "seal_decay"]) {
      expect(signalAlertSound([key])).toBe("defense");
    }
    expect(signalAlertSound(["bid_strong", "volume_surge"])).toBeNull();
  });

  it("一轮一声：进攻 > 防守 > 轻音", () => {
    expect(signalAlertSound(["verdict:real", "dive", "surge"])).toBe("attack");
    expect(signalAlertSound(["verdict:real", "verdict:trap"])).toBe("defense");
  });
});

describe("辅助函数", () => {
  it("alertKeyOf 给判词 chip 派生提醒键，判不了不命中", () => {
    const signal = { key: "verdict" };
    expect(alertKeyOf(signal, row([], "trap"))).toBe("verdict:trap");
    expect(alertKeyOf(signal, row([], "unknown"))).toBe("verdict");
    expect(alertKeyOf({ key: "surge" }, row(["surge"], "trap"))).toBe("surge");
  });

  it("alertSignalsOf 建立基线后，下一帧同样的信号不判新增", () => {
    const baseline = alertSignalsOf([row(["seal_up"], "real")], 0);
    const tracker = baseline.get("600519");
    expect(tracker).toBeDefined();
    expect(advanceAlertTracker(tracker!, row(["seal_up"], "real"), 10_000).fresh).toEqual([]);
  });
});
