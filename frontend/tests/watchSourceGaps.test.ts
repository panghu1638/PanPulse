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

  // 2026-12-09：分时T0（v3.1 实验）新增 minute_data 缺源键，状态条不得裸露英文键名
  it("minute_data 缺源映射为中文「分钟分时」，不裸露英文键", () => {
    const labels = page.match(/const SOURCE_GAP_LABELS[^=]*=\s*{([\s\S]*?)};/)?.[1] ?? "";
    expect(labels).toContain('minute_data: "分钟分时"');
    // 标签表里每个值都是中文（含既有三键），未映射键才会回退显示英文原键
    const values = [...labels.matchAll(/:\s*"([^"]+)"/g)].map((m) => m[1]);
    expect(values.length).toBeGreaterThanOrEqual(4);
    for (const value of values) expect(value).toMatch(/[\u4e00-\u9fa5]/);
  });
});
