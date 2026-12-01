import { afterEach, describe, expect, it, vi } from "vitest";
import dayjs from "dayjs";
import {
  auctionPreviewVisible,
  intradayCatchupCheckpoint,
  intradayWindowLabel,
  isStaleCurrentSessionResponse,
  poolIsLiveToday,
  shouldRollToToday,
} from "@/lib/intradaySession";

describe("intradayWindowLabel", () => {
  it("keeps legacy window labels for old snapshots", () => {
    expect(intradayWindowLabel("2026-07-31 09:30")).toBe("09:30-10:00");
    expect(intradayWindowLabel("2026-07-31 11:00")).toBe("11:00-11:30");
    expect(intradayWindowLabel("2026-07-31 13:00")).toBe("13:00-13:30");
    expect(intradayWindowLabel("2026-07-31 14:30")).toBe("14:30-15:00");
  });

  it("labels new snapshots by their actual checkpoint", () => {
    expect(intradayWindowLabel("2026-07-31 09:30", "checkpoints")).toBe("09:30");
    expect(intradayWindowLabel("2026-07-31 10:00", "checkpoints")).toBe("10:00");
    expect(intradayWindowLabel("2026-07-31 11:30", "checkpoints")).toBe("11:30");
    expect(intradayWindowLabel("2026-07-31 15:00", "checkpoints")).toBe("15:00");
  });
});

describe("isStaleCurrentSessionResponse", () => {
  it("rejects yesterday when today's weekday session was requested", () => {
    const now = dayjs("2026-08-14T11:00:00");
    expect(isStaleCurrentSessionResponse("2026-08-14", "2026-08-13", now)).toBe(true);
  });

  it("accepts the requested session and weekend calendar fallback", () => {
    expect(isStaleCurrentSessionResponse(
      "2026-08-14",
      "2026-08-14",
      dayjs("2026-08-14T11:00:00"),
    )).toBe(false);
    expect(isStaleCurrentSessionResponse(
      "2026-08-15",
      "2026-08-14",
      dayjs("2026-08-15T11:00:00"),
    )).toBe(false);
  });

  it("工作日法定节假日：后端判定今天非交易日时，回退上一日属正常展示", () => {
    // 2026-10-01 是周四（国庆）：本地只能判出「工作日」，须听后端交易日历
    expect(isStaleCurrentSessionResponse(
      "2026-10-01",
      "2026-09-30",
      dayjs("2026-10-01T11:00:00"),
      false,
    )).toBe(false);
    // 同一天若后端说今天是交易日（如调休上班），回退仍是数据未就绪
    expect(isStaleCurrentSessionResponse(
      "2026-10-01",
      "2026-09-30",
      dayjs("2026-10-01T11:00:00"),
      true,
    )).toBe(true);
  });
});

describe("intradayCatchupCheckpoint", () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it("asks for a refresh while the current checkpoint is still within catch-up", () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date(2026, 6, 31, 10, 5, 0));

    expect(intradayCatchupCheckpoint(dayjs(), null)).toBe("2026-07-31 10:00");
  });

  it("tracks the 09:35 opening five-minute checkpoint", () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date(2026, 6, 31, 9, 37, 0));

    expect(intradayCatchupCheckpoint(dayjs(), null)).toBe("2026-07-31 09:35");
  });

  it("does not refresh once the current checkpoint snapshot has been captured", () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date(2026, 6, 31, 10, 5, 0));

    expect(intradayCatchupCheckpoint(dayjs(), "2026-07-31 10:00")).toBeNull();
  });

  it("keeps waiting when only an older snapshot exists", () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date(2026, 6, 31, 10, 5, 0));

    expect(intradayCatchupCheckpoint(dayjs(), "2026-07-31 09:30")).toBe("2026-07-31 10:00");
  });

  it("stops asking after the catch-up window closes", () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date(2026, 6, 31, 10, 20, 0));

    expect(intradayCatchupCheckpoint(dayjs(), null)).toBeNull();
  });

  it("does not track the removed afternoon-open checkpoint", () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date(2026, 6, 31, 13, 5, 0));

    expect(intradayCatchupCheckpoint(dayjs(), null)).toBeNull();
  });

  it("tracks the afternoon resume checkpoint", () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date(2026, 6, 31, 13, 35, 0));

    expect(intradayCatchupCheckpoint(dayjs(), null)).toBe("2026-07-31 13:30");
  });
});

// 跨日自动翻页判定（2026-09-17 实报：隔夜标签页整个上午停在昨日终态）
describe("shouldRollToToday 跨日自动翻页", () => {
  it("非显式历史 + 刷新窗口内 + 日期非今天 → 翻页", () => {
    expect(shouldRollToToday({
      date: "2026-09-16", today: "2026-09-17",
      inRefreshWindow: true, explicitHistory: false,
    })).toBe(true);
  });
  it("显式历史（URL ?date=/手动选日）不夺页——历史复盘链路保护", () => {
    expect(shouldRollToToday({
      date: "2026-09-16", today: "2026-09-17",
      inRefreshWindow: true, explicitHistory: true,
    })).toBe(false);
  });
  it("刷新窗口外（隔夜 0:00-9:15）不翻——盘前历史定格是合法状态", () => {
    expect(shouldRollToToday({
      date: "2026-09-16", today: "2026-09-17",
      inRefreshWindow: false, explicitHistory: false,
    })).toBe(false);
  });
  it("已是今天/日期未落定（空串）不翻", () => {
    expect(shouldRollToToday({
      date: "2026-09-17", today: "2026-09-17",
      inRefreshWindow: true, explicitHistory: false,
    })).toBe(false);
    expect(shouldRollToToday({
      date: "", today: "2026-09-17",
      inRefreshWindow: true, explicitHistory: false,
    })).toBe(false);
  });
});

describe("auctionPreviewVisible 竞价预演显示闸（2026-09-23 审查 P2）", () => {
  it("节假日/周末（todayIsTradingDay=false）恒藏——回退档 auction_snapshot 不得冒充今日竞价", () => {
    expect(auctionPreviewVisible({
      todayIsTradingDay: false,
      stateTradeDate: "2026-10-09", // 后端回退到上一交易日的 ready 档案
      pageDate: "2026-10-12",
    })).toBe(false);
  });

  it("交易日且 intraday-state 属今日 → 显示完整竞价三榜", () => {
    expect(auctionPreviewVisible({
      todayIsTradingDay: true,
      stateTradeDate: "2026-09-23",
      pageDate: "2026-09-23",
    })).toBe(true);
  });

  it("交易日但状态未就绪（回退闸已置 null）→ 仍显示，只剩高危名单降级档", () => {
    expect(auctionPreviewVisible({
      todayIsTradingDay: true,
      stateTradeDate: null,
      pageDate: "2026-09-23",
    })).toBe(true);
  });

  it("交易日历未落定（null）且状态未就绪 → 藏（挂载瞬态不得闪出昨日竞价）", () => {
    expect(auctionPreviewVisible({
      todayIsTradingDay: null,
      stateTradeDate: null,
      pageDate: "2026-09-23",
    })).toBe(false);
  });

  it("状态属前一日（非节假日回退路径）→ 藏", () => {
    expect(auctionPreviewVisible({
      todayIsTradingDay: true,
      stateTradeDate: "2026-09-22",
      pageDate: "2026-09-23",
    })).toBe(false);
  });
});

describe("poolIsLiveToday 三池直播态从严（2026-09-23 审查 P2）", () => {
  const base = { date: "2026-09-23", today: "2026-09-23", poolTradeDate: "2026-09-23", inWindow: true };

  it("全条件满足 → live", () => {
    expect(poolIsLiveToday(base)).toBe(true);
  });

  it("归属日未知（空串）≠今天——加载期不得提前亮「实时」", () => {
    expect(poolIsLiveToday({ ...base, poolTradeDate: "" })).toBe(false);
  });

  it("归属日是前一日（盘前回退档）→ 不 live", () => {
    expect(poolIsLiveToday({ ...base, poolTradeDate: "2026-09-22" })).toBe(false);
  });

  it("历史页/刷新窗口外 → 不 live", () => {
    expect(poolIsLiveToday({ ...base, date: "2026-09-22" })).toBe(false);
    expect(poolIsLiveToday({ ...base, inWindow: false })).toBe(false);
  });
});
