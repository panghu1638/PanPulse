/** 板块→个股连续下钻契约：完整榜单、真实排序、抽屉内个股分析。 */
import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

const drawer = readFileSync(
  new URL("../components/SectorDrilldownDrawer.tsx", import.meta.url),
  "utf8",
);
const api = readFileSync(new URL("../lib/api.ts", import.meta.url), "utf8");
const types = readFileSync(new URL("../types/index.ts", import.meta.url), "utf8");
const backend = readFileSync(
  new URL("../../backend/stocks_api.py", import.meta.url),
  "utf8",
);

describe("板块个股连续下钻", () => {
  it("板块 API 返回最多 200 只并带资金覆盖元数据", () => {
    expect(backend).toContain("le=200");
    expect(types).toContain("fund_available?: boolean");
    expect(types).toContain("fund_coverage?: number");
    expect(types).toContain("total: number");
    expect(api).toContain("limit = 200");
  });

  it("抽屉支持搜索、涨幅排序与主力资金排序", () => {
    expect(drawer).toContain("searchText");
    expect(drawer).toContain('key="pct"');
    expect(drawer).toContain('key="fund"');
    expect(drawer).toContain("fund_available");
    expect(drawer).toContain("资金覆盖");
  });

  it("点个股留在抽屉内并展示分析，不直接跳复盘", () => {
    expect(drawer).toContain("selectedStock");
    expect(drawer).toContain("detailLoading");
    expect(drawer).toContain("KlineChart");
    expect(drawer).toContain("getQuote");
    expect(drawer).toContain("getKline");
    expect(drawer).toContain("getMoneyflow");
    expect(drawer).toContain("返回板块列表");
    expect(drawer).toContain("进入完整复盘");
  });
});
