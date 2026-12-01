import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

const css = readFileSync(fileURLToPath(new URL("../app/globals.css", import.meta.url)), "utf8");
const component = readFileSync(fileURLToPath(new URL("../components/SectorMainlineRadar.tsx", import.meta.url)), "utf8");

function v3ColumnWidth(nth: number): number | null {
  const selector = nth === 1 ? "th:first-child" : `th:nth-child\\(${nth}\\)`;
  const match = css.match(new RegExp(`\\.sector-radar-v3-details \\.direct-fund-table ${selector}\\s*\\{\\s*width:\\s*([\\d.]+)%`));
  return match ? Number(match[1]) : null;
}

describe("板块资金证据 · 可用性自适应列宽", () => {
  it("七列都有显式宽度且合计不超过 100%，「动作」列不被 table-layout:fixed 挤成 0 宽", () => {
    const headerCount = (component.match(/<thead><tr>(.*?)<\/tr><\/thead>/)?.[1].match(/<th[ >]/g) ?? []).length;
    expect(headerCount).toBe(7);
    const widths = Array.from({ length: headerCount }, (_, i) => v3ColumnWidth(i + 1));
    expect(widths.every((w) => w != null && w > 0)).toBe(true);
    expect(widths.reduce<number>((sum, w) => sum + (w ?? 0), 0)).toBeLessThanOrEqual(100);
    expect(widths[6]).toBeGreaterThanOrEqual(10);
  });
});
