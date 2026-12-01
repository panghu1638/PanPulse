import { describe, expect, it } from "vitest";
import { reviewDraftMismatch } from "@/lib/reviewWorkspace";

describe("reviewDraftMismatch", () => {
  it("allows saving when the draft still belongs to the workspace", () => {
    expect(reviewDraftMismatch({ symbol: "600000", review_date: "2026-08-21" }, "600000", "2026-08-21")).toBeNull();
  });

  it("blocks a draft saved after the symbol switched", () => {
    const mismatch = reviewDraftMismatch({ symbol: "600000", review_date: "2026-08-21" }, "000001", "2026-08-21");
    expect(mismatch).toContain("标的");
  });

  it("blocks a draft saved after the review date switched", () => {
    const mismatch = reviewDraftMismatch({ symbol: "600000", review_date: "2026-08-20" }, "600000", "2026-08-21");
    expect(mismatch).toContain("日期");
  });
});
