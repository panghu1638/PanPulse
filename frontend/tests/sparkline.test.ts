import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import { computeSparkBars } from "../components/market-heat/Sparkline";

describe("computeSparkBars geometry", () => {
  it("maps positive values to up-bars above the midline", () => {
    const geo = computeSparkBars([1, 3], { height: 22, barWidth: 4, gap: 2 });
    expect(geo.maxAbs).toBe(3);
    expect(geo.bars[0].tone).toBe("up");
    expect(geo.bars[1].tone).toBe("up");
    expect(geo.bars[1].y).toBeLessThan(geo.mid);
    expect(geo.bars[1].height).toBeGreaterThan(geo.bars[0].height);
  });

  it("maps negative values to down-bars starting at the midline", () => {
    const geo = computeSparkBars([2, -2], { height: 22 });
    expect(geo.bars[1].tone).toBe("down");
    expect(geo.bars[1].y).toBe(geo.mid);
    // 绝对值相同 → 柱高相同（正负对称）
    expect(geo.bars[1].height).toBeCloseTo(geo.bars[0].height);
  });

  it("renders nulls as neutral ticks and degrades everything when maxAbs<=0", () => {
    const withNull = computeSparkBars([1, null, -1], {});
    expect(withNull.bars[1].tone).toBe("none");
    expect(withNull.bars[1].height).toBe(1);
    const allNull = computeSparkBars([null, null], {});
    expect(allNull.maxAbs).toBe(0);
    expect(allNull.bars.every((bar) => bar.tone === "none")).toBe(true);
  });

  it("lays bars out at barWidth+gap pitch and sizes svg accordingly", () => {
    const geo = computeSparkBars([1, 2, 3], { height: 22, barWidth: 4, gap: 2 });
    expect(geo.width).toBe(3 * (4 + 2) - 2);
    expect(geo.bars[2].x).toBe(2 * (4 + 2));
  });

  it("respects an explicit maxAbs for cross-row comparability", () => {
    const geo = computeSparkBars([5], { maxAbs: 100, height: 22 });
    expect(geo.maxAbs).toBe(100);
    expect(geo.bars[0].height).toBeCloseTo(1.5);
  });
});

describe("sparkline landing spots (source structure)", () => {
  it("embeds the 5-day main fund bars in the watch stock row", () => {
    const source = readFileSync(
      fileURLToPath(new URL("../components/watch/WatchStockRow.tsx", import.meta.url)),
      "utf8",
    );
    expect(source).toContain("<Sparkline");
  });
});
