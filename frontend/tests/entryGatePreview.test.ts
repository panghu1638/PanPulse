/**
 * P2-3 / C1+C2+C5（2026-11-03 联审拍板）：明日开仓闸预览 view-model。
 * 契约：只消费 /entry-gate 返回值；fail-closed（失败绝不显示可开仓）。
 * 2026-11-04 D3：删除英文「大盘权限」行——权限看判词卡，数字看闸卡。
 */
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import EntryGatePreviewCard, { buildEntryGateViewModel } from "@/components/market-heat/trust/EntryGatePreviewCard";
import type { EntryGateResponse } from "@/lib/api";

const healthy: EntryGateResponse = {
  permission: "trial",
  base_cap_pct: 40,
  cap_pct: 40,
  reasons: [],
  sentiment: {
    available: true,
    trade_date: "2026-11-03",
    pool: 60,
    top_streak: 5,
    broken_rate: 20,
    streak_delta: 0,
    factor: 1,
    factor_reasons: [],
  },
};

describe("buildEntryGateViewModel", () => {
  it("健康日：徽标=限仓40%、显示主体、无拒因、未减半不显示情绪系数行", () => {
    const vm = buildEntryGateViewModel(healthy, false, "");
    expect(vm.unavailable).toBe(false);
    expect(vm.blocked).toBe(false);
    expect(vm.badgeText).toBe("限仓 40%");
    expect(vm.showBody).toBe(true);
    expect(vm.reasons).toEqual([]);
    expect(vm.factorAppliedText).toBe("");
    expect(vm.sentiment?.factor).toBe(1);
  });

  it("减半日：徽标=限仓20%、拒因透传、情绪系数行=½→实际20%", () => {
    const halved: EntryGateResponse = {
      ...healthy,
      cap_pct: 20,
      reasons: ["炸板率 45.0%≥40%，仓位减半"],
      sentiment: { ...healthy.sentiment, broken_rate: 45, factor: 0.5, factor_reasons: ["炸板率 45.0%≥40%，仓位减半"] },
    };
    const vm = buildEntryGateViewModel(halved, false, "");
    expect(vm.badgeText).toBe("限仓 20%");
    expect(vm.factorAppliedText).toBe("情绪系数 减半 ½ → 实际限仓 20%");
    expect(vm.reasons[0]).toContain("仓位减半");
  });

  it("冰点日：blocked=禁开徽标，拒因含冰点", () => {
    const frozen: EntryGateResponse = {
      ...healthy,
      cap_pct: 0,
      reasons: ["情绪周期闸禁止开仓：冰点：涨停池 15 家（<20）且最高板 2（<=2），当日禁止开仓"],
      sentiment: { ...healthy.sentiment, pool: 15, top_streak: 2, factor: 0 },
    };
    const vm = buildEntryGateViewModel(frozen, false, "");
    expect(vm.blocked).toBe(true);
    expect(vm.badgeText).toBe("禁开");
    expect(vm.reasons[0]).toContain("冰点");
  });

  it("fail-closed：permission=unavailable → 徽标无「限仓」字样、不显示主体", () => {
    const broken: EntryGateResponse = {
      permission: "unavailable",
      base_cap_pct: null,
      cap_pct: 0,
      reasons: ["闸状态不可用（RuntimeError），按不可开仓处理"],
      sentiment: { available: false, reason: "闸状态不可用" },
    };
    const vm = buildEntryGateViewModel(broken, false, "");
    expect(vm.unavailable).toBe(true);
    expect(vm.badgeText).toBe("闸状态不可用");
    expect(vm.badgeText).not.toContain("限仓");
    expect(vm.showBody).toBe(false);
    expect(vm.noteText).toContain("闸状态不可用");
  });

  it("fail-closed：接口报错 → 显示错误文案且不显示主体", () => {
    const vm = buildEntryGateViewModel(null, false, "网络失败");
    expect(vm.unavailable).toBe(true);
    expect(vm.noteText).toBe("网络失败");
    expect(vm.badgeText).not.toContain("限仓");
  });

  it("fail-closed：加载中 → 「读取中」且不显示主体", () => {
    const vm = buildEntryGateViewModel(null, true, "");
    expect(vm.unavailable).toBe(true);
    expect(vm.noteText).toContain("读取中");
  });

  it("blocked 权限（forbidden）同样走禁开徽标", () => {
    const vm = buildEntryGateViewModel(
      { ...healthy, permission: "blocked", base_cap_pct: null, cap_pct: 0, reasons: ["当前明日交易权限禁止买入"] },
      false, "",
    );
    expect(vm.blocked).toBe(true);
    expect(vm.badgeText).toBe("禁开");
  });

  it("sentiment 缺档：view-model 原样透传（available=false 由渲染层显示文案）", () => {
    const vm = buildEntryGateViewModel(
      { ...healthy, sentiment: { available: false, reason: "情绪日档缺失或未收档" } },
      false, "",
    );
    expect(vm.sentiment?.available).toBe(false);
    expect(vm.sentiment?.reason).toContain("日档缺失");
  });

  it("D3：view-model 不再暴露 permission 字段（英文原值无消费者）", () => {
    const vm = buildEntryGateViewModel(healthy, false, "");
    expect("permission" in vm).toBe(false);
  });
});

describe("EntryGatePreviewCard 渲染（D3：权限看判词卡，数字看闸卡）", () => {
  it("健康日：不显示英文「大盘权限」，基础限仓/情绪系数行仍在", () => {
    const html = renderToStaticMarkup(createElement(EntryGatePreviewCard, {
      date: "2026-11-04", data: healthy, loading: false, error: "",
    }));
    expect(html).not.toContain("大盘权限");
    expect(html).toContain("基础限仓 40%");
    expect(html).toContain("闸输入");
  });

  it("fail-closed 渲染不变：闸状态不可用文案在场，不显示主体数字", () => {
    const broken: EntryGateResponse = {
      permission: "unavailable",
      base_cap_pct: null,
      cap_pct: 0,
      reasons: [],
      sentiment: { available: false, reason: "闸状态不可用" },
    };
    const html = renderToStaticMarkup(createElement(EntryGatePreviewCard, {
      date: "2026-11-04", data: broken, loading: false, error: "",
    }));
    expect(html).toContain("闸状态不可用");
    expect(html).not.toContain("基础限仓");
  });
});
