import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { captureStatusView } from "@/components/market-heat/seats/HotMoneyPanel";
import type { HotMoneyCaptureStatus } from "@/types";

function status(overrides: Partial<HotMoneyCaptureStatus>): HotMoneyCaptureStatus {
  return {
    state: "ready",
    requested_date: "2026-07-29",
    latest_captured_date: "2026-07-29",
    last_attempt_at: null,
    retry_after_seconds: null,
    message: "",
    ...overrides,
  };
}

describe("captureStatusView", () => {
  it("replaces zero-count metrics with a disclosure-pending message", () => {
    const view = captureStatusView(status({
      state: "pending",
      latest_captured_date: "2026-07-28",
    }));

    expect(view.showTodayMetrics).toBe(false);
    expect(view.title).toContain("等待披露");
    expect(view.detail).toContain("2026-07-28");
  });

  it("shows today's metrics only after the requested date is captured", () => {
    expect(captureStatusView(status({})).showTodayMetrics).toBe(true);
    expect(captureStatusView(status({ state: "error" })).showTodayMetrics).toBe(false);
  });

  it("presents unknown-seat activity as stock-first decision evidence", () => {
    const source = readFileSync(
      new URL("../components/market-heat/seats/HotMoneyPanel.tsx", import.meta.url),
      "utf8",
    );

    expect(source).toContain("data?.unknown_big_stocks");
    expect(source).toContain("陌生席位异动个股");
    expect(source).toContain("主线共振");
    // L2门控三态：主线共振(与确认主线同阵营) / 领涨阵营(仅当日净额前三降级) / 承压阵营
    expect(source).toContain('stock.mainline_state === "leader" && <span className="is-leader">领涨阵营</span>');
    expect(source).toContain("与确认主线同阵营");
    expect(source).toContain("首次");
    expect(source).not.toContain("今日大额陌生席位");
  });
});
