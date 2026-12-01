import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

const page = readFileSync(new URL("../components/watch/WatchlistMonitorPage.tsx", import.meta.url), "utf8");

describe("盘中盯单 2026-10-01 审查", () => {
  it("derives session phase from the mounted clock instead of reading dayjs in render", () => {
    expect(page).not.toContain("function lunchBreak()");
    expect(page).not.toContain("function preOpen()");
    expect(page).not.toContain("preOpen()");
    expect(page).not.toContain("lunchBreak()");
    // 2026-10-22 推送区块下线：推送 meta 分支随区块移除，主状态条仍吃挂载后的 clockTick
    expect(page).toContain("minuteOfDay: clockTick?.minute ?? null");
  });

  it("primes the snapshot alert stream after its first successful read", () => {
    // 2026-10-22 推送区块下线：push 流基线随区块移除，只锁 snapshot 流
    expect(page).toContain("const alertStreamPrimedRef = useRef({ snapshot: false })");
    expect(page).toContain("const shouldPrimeSnapshot");
    expect(page).toContain("snapshotBaselineRef.current = alertSignalsOf(snapshotRows!)");
    expect(page).not.toContain("const alertPrimedRef = useRef(false)");
  });

  it("does not hijack browser combination shortcuts for sort keys", () => {
    expect(page).toContain("if (event.altKey || event.ctrlKey || event.metaKey) return;");
  });
});
