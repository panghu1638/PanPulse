import { describe, expect, it } from "vitest";
import { createRequestVersionTracker } from "@/components/useRequestVersionGuard";

describe("createRequestVersionTracker", () => {
  it("invalidates earlier tokens when the same key begins again", () => {
    const tracker = createRequestVersionTracker();
    const first = tracker.begin("load-stock");
    expect(tracker.isLatest(first)).toBe(true);
    tracker.begin("load-stock");
    expect(tracker.isLatest(first)).toBe(false);
  });

  it("keeps independent scopes from invalidating each other", () => {
    const tracker = createRequestVersionTracker();
    const stock = tracker.begin("load-stock");
    tracker.begin("pool");
    expect(tracker.isLatest(stock)).toBe(true);
  });

  it("current() snapshots the latest token without bumping the version", () => {
    const tracker = createRequestVersionTracker();
    const snapshot = tracker.current("load-stock");
    expect(tracker.isLatest(snapshot)).toBe(true);
    tracker.begin("load-stock");
    expect(tracker.isLatest(snapshot)).toBe(false);
    expect(tracker.isLatest(tracker.current("load-stock"))).toBe(true);
  });

  it("keeps a current() snapshot valid while other keys churn", () => {
    const tracker = createRequestVersionTracker();
    tracker.begin("load-stock");
    const snapshot = tracker.current("load-stock");
    tracker.begin("pool");
    tracker.begin("market");
    tracker.invalidate("daily-memo");
    expect(tracker.isLatest(snapshot)).toBe(true);
  });
});
