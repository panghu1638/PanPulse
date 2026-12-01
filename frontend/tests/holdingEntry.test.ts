import { describe, expect, it } from "vitest";

import {
  buildExitReview,
  buildHoldingReview,
  holdingFormDefaults,
  isTimeStopHit,
  validateHoldingForm,
} from "@/components/watch/holdingEntry";
import type { Review } from "@/types";

/** 盯单页录入持仓（2026-11-10 P1.5）：走 POST /api/reviews 同一闸链；只降不升的纪律前端先拦。 */

const TODAY = "2026-11-10";
const form = { cost: "10", stop: "9.5", entryDate: TODAY, maxDays: "2" };

describe("构造持仓复盘", () => {
  it("新录入：持有动作 + 持仓字段 + 逻辑默认有效", () => {
    const review = buildHoldingReview({ code: "600001", name: "甲", today: TODAY, base: null, form });
    expect(review).toMatchObject({
      symbol: "600001", name: "甲", review_date: TODAY, position_status: "holding", next_action: "hold",
      holding_cost: 10, stop_price: 9.5, initial_stop_price: 9.5, entry_date: TODAY, max_holding_days: 2,
      logic_status: "valid",
    });
  });

  it("当天已有复盘：合并保留文字字段与初始防守价、逻辑状态，只改持仓字段", () => {
    const base: Review = {
      symbol: "600001", review_date: TODAY, thesis: "龙头补涨", risks: "高位", next_action: "buy",
      initial_stop_price: 9.2, logic_status: "weakened",
    };
    const review = buildHoldingReview({ code: "600001", name: "甲", today: TODAY, base, form });
    expect(review.thesis).toBe("龙头补涨");
    expect(review.risks).toBe("高位");
    expect(review.next_action).toBe("hold");
    expect(review.initial_stop_price).toBe(9.2);
    expect(review.logic_status).toBe("weakened");
  });

  it("清仓：exited + sell + 当日现价", () => {
    const review = buildExitReview({ code: "600001", name: "甲", today: TODAY, base: null, price: 10.5 });
    expect(review).toMatchObject({
      symbol: "600001", review_date: TODAY, position_status: "exited", next_action: "sell",
      exit_date: TODAY, exit_price: 10.5, exit_reason: "manual",
    });
  });
});

describe("表单校验（纪律只降不升）", () => {
  it("成本、防守价必须为正数", () => {
    expect(validateHoldingForm({ ...form, cost: "" }, null)).toBe("成本价须为正数");
    expect(validateHoldingForm({ ...form, stop: "0" }, null)).toBe("防守价须为正数（纪律：持仓必须设防守价）");
    expect(validateHoldingForm({ ...form, maxDays: "0" }, null)).toBe("持有上限须为正整数");
    expect(validateHoldingForm(form, null)).toBeNull();
  });

  it("修改已有持仓：防守价不许下移、持有上限不许放宽", () => {
    const prev = { stop: 9.8, maxDays: 2, timeStopHit: false };
    expect(validateHoldingForm({ ...form, stop: "9.5" }, prev)).toBe("防守价只许上移，不许放宽（原 9.8）");
    expect(validateHoldingForm({ ...form, stop: "9.8", maxDays: "5" }, prev)).toBe("持有上限只许缩短，不许延长（原 2 日）");
    expect(validateHoldingForm({ ...form, stop: "10" }, prev)).toBeNull();
  });

  it("已触发时间止损：不许继续记为持有", () => {
    const prev = { stop: 9.5, maxDays: 2, timeStopHit: true };
    expect(validateHoldingForm(form, prev)).toBe("已触发时间止损（超期且未站上成本）：只许减仓或清仓");
  });
});

describe("时间止损判定（与 discipline.ts / 服务端同口径：现价 ≤ 成本）", () => {
  const held = { holding_days: 3, max_holding_days: 3, price: 10, cost: 10 };
  it("超期且现价等于成本 → 触发", () => {
    expect(isTimeStopHit(held)).toBe(true);
    expect(isTimeStopHit({ ...held, price: 9.9 })).toBe(true);
  });
  it("站上成本、未到期或缺数据 → 不触发", () => {
    expect(isTimeStopHit({ ...held, price: 10.01 })).toBe(false);
    expect(isTimeStopHit({ ...held, holding_days: 2 })).toBe(false);
    expect(isTimeStopHit({ ...held, holding_days: null })).toBe(false);
    expect(isTimeStopHit(null)).toBe(false);
  });
});

describe("表单默认值", () => {
  it("未持仓：买入日默认今天、上限 2 日", () => {
    expect(holdingFormDefaults(null, TODAY)).toEqual({ cost: "", stop: "", entryDate: TODAY, maxDays: "2" });
  });

  it("已持仓：带出现有值", () => {
    expect(holdingFormDefaults({ cost: 10, stop: 9.8, entry_date: "2026-11-06", max_holding_days: 3 }, TODAY))
      .toEqual({ cost: "10", stop: "9.8", entryDate: "2026-11-06", maxDays: "3" });
  });
});
