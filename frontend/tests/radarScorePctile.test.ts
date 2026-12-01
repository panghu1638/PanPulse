import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import { radarStrengthOrder, radarStrengthTitle } from "../components/SectorMainlineRadar";
import type { DirectSectorFundItem } from "../types";

const read = (path: string) => readFileSync(fileURLToPath(new URL(path, import.meta.url)), "utf8");
const component = read("../components/SectorMainlineRadar.tsx");
const dashboard = read("../components/MarketHeatDashboard.tsx");

const item = (sector: string, score: number, score_pctile?: number | null) =>
  ({ sector, score, score_pctile, score_breakdown: [] }) as unknown as DirectSectorFundItem;

describe("03 明细表强度列：截面百分位（11-04 子任务 3）", () => {
  it("按 score_pctile 降序，缺失沉底，同分位按绝对分", () => {
    const sorted = [item("CRO", 81, 74), item("缺", 99, null), item("半导体设备", 77, 83), item("黄金", 70, 83)]
      .sort(radarStrengthOrder)
      .map((i) => i.sector);
    expect(sorted).toEqual(["半导体设备", "黄金", "CRO", "缺"]);
  });

  it("悬停注明截面百分位与 02 内部绝对分", () => {
    const title = radarStrengthTitle(item("半导体设备", 77, 83));
    expect(title).toContain("当日截面百分位 83");
    expect(title).toContain("02 内部绝对分 77");
  });

  it("强度列渲染分位而非绝对分", () => {
    expect(component).toContain("item.score_pctile ??");
    expect(component).toContain("<small>分位</small>");
  });
});

describe("删除与审计相反的雷达主线战绩行（Q4 拍板）", () => {
  it("组件与总览不再携带 mainlineStats / 战绩文案", () => {
    expect(component).not.toContain("mainlineStats");
    expect(component).not.toContain("雷达主线/新启动信号");
    expect(component).not.toContain("战绩积累中");
    expect(dashboard).not.toContain("mainlineStats=");
  });
});
