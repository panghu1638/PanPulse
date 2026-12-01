import { describe, expect, it } from "vitest";

import {
  AUCTION_START_MINUTE,
  MARKET_OPEN_MINUTE,
  auctionWindowOf,
  tradingPhaseOf,
} from "../components/useIntradayClock";

// 盘中节奏时钟（2026-09-10 方案5）：时段判定从页面字符串比较收口成
// 纯函数＋命名常量，这里锁全部边界分钟——含 14:50-15:00 归类修复
describe("tradingPhaseOf 交易时段边界", () => {
  it("盘前 → 集合竞价：09:14 盘前，09:15（含）起集合竞价", () => {
    expect(tradingPhaseOf(9 * 60 + 14).phase).toBe("盘前准备");
    expect(tradingPhaseOf(AUCTION_START_MINUTE).phase).toBe("集合竞价");
    expect(tradingPhaseOf(9 * 60 + 25).phase).toBe("集合竞价");
  });

  it("竞价定格 → 龙头冲锋：09:26-09:29 定格，09:30 起冲锋", () => {
    expect(tradingPhaseOf(9 * 60 + 26).phase).toBe("竞价定格");
    expect(tradingPhaseOf(MARKET_OPEN_MINUTE - 1).phase).toBe("竞价定格");
    expect(tradingPhaseOf(MARKET_OPEN_MINUTE).phase).toBe("龙头冲锋");
    expect(tradingPhaseOf(10 * 60).phase).toBe("龙头冲锋");
  });

  it("日内分歧 → 午间休市 → 午后突围", () => {
    expect(tradingPhaseOf(10 * 60 + 1).phase).toBe("日内分歧");
    expect(tradingPhaseOf(11 * 60 + 30).phase).toBe("日内分歧");
    expect(tradingPhaseOf(11 * 60 + 31).phase).toBe("午间休市");
    expect(tradingPhaseOf(13 * 60 - 1).phase).toBe("午间休市");
    expect(tradingPhaseOf(13 * 60).phase).toBe("午后突围");
    expect(tradingPhaseOf(14 * 60).phase).toBe("午后突围");
  });

  it("14:50-14:59 仍在交易：归「尾盘决战」不归「收盘复盘」（2026-09-10 审查修复）", () => {
    expect(tradingPhaseOf(14 * 60 + 50).phase).toBe("尾盘决战");
    expect(tradingPhaseOf(14 * 60 + 59).phase).toBe("尾盘决战");
    expect(tradingPhaseOf(14 * 60 + 59).tone).toBe("warn");
    expect(tradingPhaseOf(15 * 60).phase).toBe("收盘复盘");
    expect(tradingPhaseOf(15 * 60).tone).toBe("rest");
  });
});

describe("auctionWindowOf 竞价预演窗", () => {
  it("09:15（含）至 09:30（不含）：9:30 条件失效自然收起", () => {
    expect(auctionWindowOf(AUCTION_START_MINUTE - 1)).toBe(false);
    expect(auctionWindowOf(AUCTION_START_MINUTE)).toBe(true);
    expect(auctionWindowOf(9 * 60 + 29)).toBe(true);
    expect(auctionWindowOf(MARKET_OPEN_MINUTE)).toBe(false);
  });
});
