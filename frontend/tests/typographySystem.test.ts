import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

const css = readFileSync(
  fileURLToPath(new URL("../app/globals.css", import.meta.url)),
  "utf8",
);

function cssVariable(name: string): string {
  const value = css.match(new RegExp(`--${name}:\\s*(#[0-9a-fA-F]{6})`))?.[1];
  if (!value) throw new Error(`Missing CSS variable --${name}`);
  return value;
}

function relativeLuminance(hex: string): number {
  const channels = hex.slice(1).match(/.{2}/g)?.map((value) => parseInt(value, 16) / 255) ?? [];
  const [red, green, blue] = channels.map((value) => (
    value <= 0.03928 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4
  ));
  return (0.2126 * red) + (0.7152 * green) + (0.0722 * blue);
}

function contrastRatio(first: string, second: string): number {
  const lighter = Math.max(relativeLuminance(first), relativeLuminance(second));
  const darker = Math.min(relativeLuminance(first), relativeLuminance(second));
  return (lighter + 0.05) / (darker + 0.05);
}

describe("global typography system", () => {
  it("defines one Chinese UI font stack and one numeric font stack", () => {
    expect(css).toContain('--font-ui: "Microsoft YaHei UI", "Microsoft YaHei", "PingFang SC"');
    expect(css).toContain('--font-data: "Cascadia Mono", "SFMono-Regular", Consolas');
    expect(css).toMatch(/body\s*{[\s\S]*?font-family:\s*var\(--font-ui\)/);
  });

  it("sets a stable global body baseline", () => {
    expect(css).toMatch(/body\s*{[\s\S]*?font-size:\s*14px/);
    expect(css).toMatch(/body\s*{[\s\S]*?font-weight:\s*400/);
    expect(css).toMatch(/body\s*{[\s\S]*?line-height:\s*1\.5/);
  });

  it("keeps semantic text levels readable on their intended surfaces", () => {
    const paper = cssVariable("paper");
    const darkSurface = cssVariable("surface-dark");

    for (const name of ["text-primary", "text-secondary", "text-tertiary", "text-subtle"]) {
      expect(contrastRatio(cssVariable(name), paper), name).toBeGreaterThanOrEqual(4.5);
    }
    for (const name of ["text-on-dark", "text-on-dark-muted", "text-on-dark-subtle"]) {
      expect(contrastRatio(cssVariable(name), darkSurface), name).toBeGreaterThanOrEqual(4.5);
    }
  });

  it("uses semantic tokens instead of repeating the light-surface gray values", () => {
    for (const value of ["#475059", "#4a5560", "#525c66"]) {
      expect(css.match(new RegExp(value, "gi")) ?? [], value).toHaveLength(1);
    }
  });

  it("allows the global discipline line to wrap on narrow screens", () => {
    expect(css).toMatch(
      /@media \(max-width: 820px\)[\s\S]*?\.market-discipline-motto\s*{[^}]*flex-wrap:\s*wrap;[^}]*white-space:\s*normal;/,
    );
  });
});
