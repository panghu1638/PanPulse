import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

const css = readFileSync(fileURLToPath(new URL("../app/globals.css", import.meta.url)), "utf8");

describe("盘中节奏窄屏布局", () => {
  it("主舞台 tab、自动切换提示与板块 chip 不撑出横向滚动", () => {
    expect(css).toMatch(
      /@media \(max-width: 560px\)[\s\S]*?\.ird-tabs\s*{[^}]*flex-wrap:\s*wrap;/,
    );
    expect(css).toMatch(
      /@media \(max-width: 560px\)[\s\S]*?\.ird-tab-hint\s*{[^}]*white-space:\s*normal;/,
    );
    expect(css).toMatch(
      /@media \(max-width: 560px\)[\s\S]*?\.sector-digest-chip\s*{[^}]*max-width:\s*100%;[^}]*white-space:\s*normal;/,
    );
  });
});
