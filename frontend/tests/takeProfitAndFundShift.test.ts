import { describe, expect, it } from "vitest";

import {
  buildWatchBroadcastEvents,
  diffFundShiftBroadcastEvent,
  filterAndDedupeEvents,
} from "@/lib/broadcastEngine";
import { signalAlertSound } from "@/components/watch/watchAlerts";
import { t0TagText } from "@/components/watch/WatchStockRow";
import type { IntradayFundShift, WatchRow } from "@/types";

function makeRow(overrides: Partial<WatchRow>): WatchRow {
  return {
    code: "600641",
    name: "先导基电",
    suspended: false,
    signals: [],
    ...overrides,
  };
}

describe("2026-12-10 全天按分类止盈播报与资金动向切换", () => {
  it("先导基电炸板破均 + 太辰光逆板冲高/主力连撤 生成极简 P0 口播，工行/皇台生成 P1 口播", () => {
    const xd = makeRow({
      code: "600641",
      name: "先导基电",
      trade_category: "offense",
      trade_category_label: "进攻科技",
      signals: [{ key: "tp_zha_ban", label: "先止盈·炸板破均", level: "down", detail: "均差-1.3%" }],
    });
    const tcg = makeRow({
      code: "300570",
      name: "太辰光",
      trade_category: "offense",
      trade_category_label: "进攻科技",
      signals: [
        { key: "tp_spike_diverge", label: "高抛止盈·逆板冲高", level: "down", detail: "均差+4.0%拐头 · 10.0倍爆量" },
        { key: "tp_flow_giveback", label: "减仓止盈·主力连撤", level: "down", detail: "主力峰+3.96亿→+3.34亿" },
      ],
    });
    const icbc = makeRow({
      code: "601398",
      name: "工商银行",
      trade_category: "defense",
      trade_category_label: "防御红利",
      signals: [{ key: "tp_defense_pulse", label: "护盘脉冲·不追", level: "warn", detail: "防御20m+0.44%" }],
    });
    const ht = makeRow({
      code: "000995",
      name: "皇台酒业",
      trade_category: "consumer",
      trade_category_label: "内需消费",
      signals: [{ key: "tp_lag_sector", label: "弱于主线·降档", level: "warn", detail: "跑输板块-2.1pp" }],
    });

    const map = new Map<string, WatchRow>([
      ["600641", xd],
      ["300570", tcg],
      ["601398", icbc],
      ["000995", ht],
    ]);

    const events = buildWatchBroadcastEvents(
      [
        "600641:tp_zha_ban",
        "300570:tp_spike_diverge",
        "300570:tp_flow_giveback",
        "601398:tp_defense_pulse",
        "000995:tp_lag_sector",
      ],
      [],
      map,
      Date.parse("2026-12-10T13:50:00+08:00"),
    );

    expect(events).toHaveLength(5);
    expect(events[0]).toMatchObject({
      priority: "p0",
      scope: "mine",
      tone: "defense",
      dedupeKey: "watch:tp:600641:tp_zha_ban",
      speech: "先止盈，先导基电，科技炸板破均",
    });
    expect(events[1]).toMatchObject({
      priority: "p0",
      scope: "mine",
      tone: "defense",
      dedupeKey: "watch:tp:300570:tp_spike_diverge",
      speech: "高抛止盈，太辰光，逆板块冲高",
    });
    expect(events[2]).toMatchObject({
      priority: "p0",
      scope: "mine",
      tone: "defense",
      dedupeKey: "watch:tp:300570:tp_flow_giveback",
      speech: "减仓止盈，太辰光，主力连撤",
    });
    expect(events[3]).toMatchObject({
      priority: "p1",
      scope: "mine",
      speech: "护盘拉升，工商银行，逢高不追",
    });
    expect(events[4]).toMatchObject({
      priority: "p1",
      scope: "mine",
      speech: "弱于板块，皇台酒业，先降档",
    });
  });

  it("分类止盈同票同级 6 小时内绝不复读轰炸，但不同升级级别可独立播报", () => {
    const tcg = makeRow({ code: "300570", name: "太辰光", trade_category: "offense" });
    const map = new Map([["300570", tcg]]);
    const cooldown = new Map<string, number>();
    const t0 = Date.parse("2026-12-10T13:02:00+08:00");

    const first = filterAndDedupeEvents(
      buildWatchBroadcastEvents(["300570:tp_spike_diverge"], [], map, t0),
      cooldown,
      t0,
      "core",
    );
    expect(first).toHaveLength(1);

    // 30 分钟后同票同信号再触发 → 必须拦截
    const repeat = filterAndDedupeEvents(
      buildWatchBroadcastEvents(["300570:tp_spike_diverge"], [], map, t0 + 30 * 60_000),
      cooldown,
      t0 + 30 * 60_000,
      "core",
    );
    expect(repeat).toHaveLength(0);

    // 1 小时后升级为「主力连撤」→ 允许播报
    const upgrade = filterAndDedupeEvents(
      buildWatchBroadcastEvents(["300570:tp_flow_giveback"], [], map, t0 + 60 * 60_000),
      cooldown,
      t0 + 60 * 60_000,
      "core",
    );
    expect(upgrade).toHaveLength(1);
    expect(upgrade[0].speech).toContain("主力连撤");
  });

  it("盘中资金动向切换播报：首帧静默，balanced → shift_to_defense 触发 P0 防守口播", () => {
    const shift: IntradayFundShift = {
      status: "ready",
      as_of: "13:50",
      compare_window_minutes: 20,
      regime: "shift_to_defense",
      priority: "p0",
      headline: "撤出[半导体设备-0.65%] → 流向[银行+0.44%]",
      speech: "资金切防守，半导体设备回落，银行护盘，进攻票先止盈",
      outflow_top: [],
      inflow_top: [],
      market_peak_net_yi: 581.7,
      market_cur_net_yi: 490.2,
      market_giveback_yi: 91.5,
      market_giveback_pct: 15.7,
      camps: [],
    };
    const nowMs = Date.parse("2026-12-10T13:50:10+08:00");
    // 首帧（prevRegime=null）静默不补播
    expect(diffFundShiftBroadcastEvent(null, shift, nowMs)).toBeNull();
    // 同态不重播
    expect(diffFundShiftBroadcastEvent("shift_to_defense", shift, nowMs)).toBeNull();
    // 真正切换 → 触发 P0
    const ev = diffFundShiftBroadcastEvent("balanced", shift, nowMs);
    expect(ev).not.toBeNull();
    expect(ev?.priority).toBe("p0");
    expect(ev?.tone).toBe("defense");
    expect(ev?.speech).toContain("资金切防守");
  });

  it("条件破盾展示与防守音映射：未破盾仍为逼空免卖，破盾切换为护盾已破", () => {
    const baseT0 = {
      version: "v3.1",
      regime: "neutral" as const,
      regime_label: "震·宜倒T",
      rail_pct: 2.6,
      rail_price: 146.76,
      dev_pct: -1.3,
      vwap: 32.17,
      on_rail: false,
      squeeze_blocked: true,
      state: "idle" as const,
    };
    expect(t0TagText(baseT0)).toBe("逼空免卖");
    expect(t0TagText({ ...baseT0, squeeze_broken: true, squeeze_broken_reason: "炸板回落" })).toBe("护盾已破");
    expect(signalAlertSound(["tp_zha_ban"])).toBe("defense");
    expect(signalAlertSound(["tp_spike_diverge"])).toBe("defense");
    expect(signalAlertSound(["tp_flow_giveback"])).toBe("defense");
  });
});
