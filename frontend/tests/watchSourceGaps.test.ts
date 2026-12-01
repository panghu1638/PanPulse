import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

const page = readFileSync(fileURLToPath(new URL("../components/watch/WatchlistMonitorPage.tsx", import.meta.url)), "utf8");
const types = readFileSync(fileURLToPath(new URL("../types/index.ts", import.meta.url)), "utf8");
const css = readFileSync(fileURLToPath(new URL("../app/globals.css", import.meta.url)), "utf8");

describe("盘中盯单局部缺源提示", () => {
  it("快照类型、状态条和样式暴露 source_gaps，不把 -- 字段静默成无数据", () => {
    expect(types).toContain("source_gaps?: string[];");
    expect(page).toContain("部分数据源缺失");
    expect(page).toContain("sourceGapLabels");
    expect(css).toMatch(/\.watch-source-gaps\s*{[^}]*white-space:\s*normal;/);
  });
});
