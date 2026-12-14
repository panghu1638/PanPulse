/**
 * P2-3 / A 步（2026-11-03 联审拍板3）：联动钻探收编进总览。
 * 三件套断言：六态标签（state_reason 由既有表承载）、行内个股展开
 * （复用 drilldown 端点）、as_of 单源披露（view-model）。
 * 项目测试惯例为纯逻辑 + 源码守卫断言（先例 marketHeatDirSplit20261017）。
 */
import { describe, expect, it } from "vitest";
import { existsSync, readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { buildLinkageDrillViewModel, isLinkageStockDrillAvailable } from "@/components/linkage/LinkageDrillPanel";
import type { LinkageFundRadarResponse } from "@/types";

const base: LinkageFundRadarResponse = {
  trade_date: "2026-11-03",
  as_of: "2026-11-03 15:02",
  data_scope: "close",
  available: true,
  source_time: { market: "x", sector_fund: "x", stock_fund: "x", board_member: "x" },
  risk_warnings: [],
  market_layer: null,
  sector_layer: [],
} as unknown as LinkageFundRadarResponse;

describe("buildLinkageDrillViewModel（as_of 单源披露）", () => {
  it("正常档：as_of 与数据日同日只露时分（日期不在同一行重复）+ close 作用域数据日", () => {
    const vm = buildLinkageDrillViewModel(base);
    expect(vm.headText).toBe("as_of 15:02");
    expect(vm.scopeText).toBe("数据日 2026-11-03");
    expect(vm.unavailableText).toBe("");
  });

  it("ISO as_of 同日：同样只露时分", () => {
    const vm = buildLinkageDrillViewModel({ ...base, as_of: "2026-11-03T14:41:25+08:00" });
    expect(vm.headText).toBe("as_of 14:41");
  });

  it("as_of 跨日（与数据日不一致）：保留完整时间戳，不掩盖错位", () => {
    const vm = buildLinkageDrillViewModel({ ...base, as_of: "2026-11-04T09:31:00+08:00" });
    expect(vm.headText).toBe("as_of 2026-11-04T09:31:00+08:00");
  });

  it("回放档：scopeText 标注回放", () => {
    const vm = buildLinkageDrillViewModel({ ...base, data_scope: "replay" });
    expect(vm.scopeText).toBe("回放档 · 数据日 2026-11-03");
  });

  it("as_of 未对齐（null）：显示「as_of 未对齐」而非臆造", () => {
    const vm = buildLinkageDrillViewModel({ ...base, as_of: null });
    expect(vm.headText).toBe("as_of 未对齐");
  });

  it("不可用档：透出首条 risk_warning，不静默", () => {
    const vm = buildLinkageDrillViewModel({
      ...base,
      available: false,
      risk_warnings: [{ level: "warn", message: "板块资金档缺失" } as never],
    });
    expect(vm.unavailableText).toBe("板块资金档缺失");
  });

  it("无数据：读取中，不显示任何日期", () => {
    const vm = buildLinkageDrillViewModel(null);
    expect(vm.headText).toBe("读取中");
    expect(vm.scopeText).toBe("");
  });
});

describe("isLinkageStockDrillAvailable（个股层 fail-closed 展示闸）", () => {
  it("stock_fund 有档才允许展开；缺档只保留板块级六态", () => {
    expect(isLinkageStockDrillAvailable(base)).toBe(true);
    expect(isLinkageStockDrillAvailable({ ...base, source_time: { ...base.source_time, stock_fund: null } })).toBe(false);
    expect(isLinkageStockDrillAvailable(null)).toBe(false);
  });
});

const read = (rel: string) =>
  readFileSync(fileURLToPath(new URL(rel, import.meta.url)), "utf8");

describe("总览挂载守卫（源码断言，拍板3 三件套）", () => {
  it("MarketHeatDashboard 接线：联动收盘档并入雷达明细表（R2 板块表合并）且随 03 证据区真懒加载，换日重挂", () => {
    const src = read("../components/MarketHeatDashboard.tsx");
    expect(src).toContain("useLinkageFundRadar(date, evidenceActivated)");
    expect(src).toContain("<LinkageEvidenceBar");
    expect(src).toContain("linkage={linkageBoard}");
    expect(src).toContain("stockDrillAvailable={linkageStockDrillAvailable}");
    expect(src).toContain("key={date}");
    expect(src).not.toContain("<LinkageDrillPanel");
  });

  it("联动三件套：六态进雷达明细表 + 个股展开端点 + as_of 披露；无 /linkage 跳转（已退役）", () => {
    const src = read("../components/linkage/LinkageDrillPanel.tsx");
    const radar = read("../components/SectorMainlineRadar.tsx");
    // ① 六态与个股共振：雷达明细表六态列（state_reason 悬停）+ 行内个股表
    expect(radar).toContain("六态 · 个股共振");
    expect(radar).toContain("title={row.state_reason}");
    expect(radar).toContain("<LinkageStockFundTable");
    // 独立联动板块表已并表删除（与雷达明细同一收盘档双显）
    expect(existsSync(fileURLToPath(new URL("../components/linkage/LinkageSectorFundTable.tsx", import.meta.url)))).toBe(false);
    // ② 行内个股展开复用 drilldown 端点（个股层 fail-closed 闸门在后端不变）
    expect(src).toContain("getLinkageFundRadarStocks");
    // ③ as_of 单源披露：view-model 文案进区头
    expect(src).toContain("vm.headText");
    // /linkage 已退役：不得再跳转
    expect(src).not.toContain('href="/linkage"');
  });

  it("后端零删除守卫：联动两端点仍在 api.ts（收编不删后端）", () => {
    const src = read("../lib/api.ts");
    expect(src).toContain("getLinkageFundRadar");
    expect(src).toContain("getLinkageFundRadarStocks");
  });

  it("/linkage 退役重定向：page.tsx redirect 总览锚点，不渲染整页", () => {
    const src = read("../app/linkage/page.tsx");
    expect(src).toContain('redirect("/#sector-radar-evidence")');
    expect(src).not.toContain("LinkageGraphPage");
  });

  it("导航不再有 /linkage 项；盘面层组件已删（用户拍板不迁）", () => {
    const nav = read("../components/AppNav.tsx");
    expect(nav).not.toContain('href="/linkage"');
    expect(nav).not.toContain('"linkage"');
    expect(existsSync(fileURLToPath(new URL("../components/LinkageGraphPage.tsx", import.meta.url)))).toBe(false);
    expect(existsSync(fileURLToPath(new URL("../components/linkage/LinkageMarketFundCard.tsx", import.meta.url)))).toBe(false);
  });
});
