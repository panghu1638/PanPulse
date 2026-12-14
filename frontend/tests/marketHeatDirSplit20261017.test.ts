/**
 * market-heat 目录化契约（2026-10-17，全项目审查 Top1 子任务，L3 判官 GO：
 * 消费域修正案——原数据域 3 子块改为按主消费者归类）。
 *
 * 结构裁定：
 * - components/intraday/（23 文件）：盘中节奏域（IntradayRhythmPage 消费的
 *   17 组件 + 3 工具 + DataStatusChip/moduleStatus/sectorLimitDigestModel 内层）
 * - components/market-heat/seats/（4 文件）：席位·龙虎域（HotMoneyPanel/
 *   SeatScopeDrawer/TrackedSeatsStrip/useTrackedSeats）
 * - market-heat/ 根收窄为市场热度编排域（Dashboard 消费 + 通用原子）
 * - IntradayRhythmEntry 删除（R4 契约从"文件保留"升级为"已删除"）
 * - SectorTable 留档（DecisionWorkbench 已弃用，反断言锁定，勿新增引用）
 * - 2026-12-11 方案 A：IntradayStateBand 从 /intraday 挂载下线（文件留在 intraday/ 供纯函数
 *   单测与回退，页面零引用）；新增 AuctionArchiveStrip（09:25 竞价留档条）落 intraday/
 */
import { existsSync, readdirSync, readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

const dir = (p: string) => fileURLToPath(new URL(p, import.meta.url));
const read = (p: string) => readFileSync(dir(p), "utf8");

const INTRADAY_MOVED = [
  "AlertRail", "AuctionArchiveStrip", "AuctionPreviewPanel", "BreakWarningPanel", "ConsoleHeaderStrip",
  "IndexTrendsStrip", "IntradayDisciplineCard", "IntradaySectorHeatmap",
  "IntradaySentimentPanel", "IntradayStateBand", "IntradayTierCurve",
  "LiveCoreLadder", "MoodTimeline", "OpeningAlertBand", "RoundChangeDigest",
  "SectorContinuityBar", "SectorLimitDigest", "SkyeyeFeedPanel",
];
const SEATS_MOVED = ["HotMoneyPanel", "SeatScopeDrawer", "TrackedSeatsStrip"];

describe("market-heat 目录化（消费域修正案）", () => {
  it("盘中节奏域组件全部迁至 components/intraday/（18 组件+3 工具+3 内层；12-11 新增 AuctionArchiveStrip）", () => {
    for (const name of INTRADAY_MOVED) {
      expect(existsSync(dir(`../components/intraday/${name}.tsx`)), `${name}.tsx 应在 intraday/`).toBe(true);
      expect(existsSync(dir(`../components/market-heat/${name}.tsx`)), `${name} 不得残留 market-heat 根`).toBe(false);
    }
    for (const tool of ["rhythmAlerts", "stageMode", "useTabTitleAlerter", "moduleStatus", "sectorLimitDigestModel"]) {
      expect(existsSync(dir(`../components/intraday/${tool}.ts`)), `${tool}.ts 应在 intraday/`).toBe(true);
    }
  });

  it("席位·龙虎域迁至 market-heat/seats/（4 文件）", () => {
    for (const name of SEATS_MOVED) {
      expect(existsSync(dir(`../components/market-heat/seats/${name}.tsx`)), `${name} 应在 seats/`).toBe(true);
      expect(existsSync(dir(`../components/market-heat/${name}.tsx`)), `${name} 不得残留根`).toBe(false);
    }
    expect(existsSync(dir("../components/market-heat/seats/useTrackedSeats.ts"))).toBe(true);
  });

  it("盘中节奏页 import 全量指向 intraday/，不再引用 market-heat 平铺路径", () => {
    const page = read("../components/IntradayRhythmPage.tsx");
    expect(page).toContain('"./intraday/AuctionArchiveStrip"');
    expect(page).toContain('"./intraday/stageMode"');
    expect(page).not.toMatch(/"\.\/market-heat\/(AlertRail|IntradayStateBand|MoodTimeline|stageMode|rhythmAlerts)"/);
    // 2026-12-11 方案 A：节奏带已从 /intraday 挂载下线——页面零引用（文件留档，同 SectorTable 先例）
    expect(page).not.toContain('"./intraday/IntradayStateBand"');
    expect(page).not.toContain("IntradayStateBand");
  });

  it("IntradayStateBand 留档带弃用注记（2026-12-11 方案 A，参照 SectorTable / RoundChangeDigest 先例）", () => {
    const band = read("../components/intraday/IntradayStateBand.tsx");
    expect(band).toContain("状态注记（2026-12-11 方案 A 拍板）：本组件已从 /intraday 挂载下线");
    expect(band).toContain("AuctionArchiveStrip");
    expect(band).toContain("IntradaySectorHeatmap");
    expect(band).toContain("include_band_timeline=true");
    expect(band).toContain("请勿新增引用");
  });

  it("跨域/跨页引用走显式路径并带消费者注记（判官点名）", () => {
    // 联动雷达页已退役（2026-11-03）；钻探面板（收编后）不消费 seats 域。
    expect(read("../components/linkage/LinkageDrillPanel.tsx")).not.toContain("market-heat/seats/");
    // seats 域消费方：总览编排层与主页独立视图都显式引用 seats 域
    expect(read("../app/page.tsx")).toContain('"@/components/market-heat/seats/HotMoneyView"');
    expect(read("../components/market-heat/seats/HotMoneyView.tsx")).toContain('"./HotMoneyPanel"');
    expect(read("../components/MarketHeatDashboard.tsx")).toContain('"./market-heat/seats/HotMoneyPanel"');
    // intraday 域反向引用编排域留根组件（跨目录显式路径）
    expect(read("../components/intraday/LiveCoreLadder.tsx")).toContain('"../market-heat/MarketCoreLadder"');
  });

  it("IntradayRhythmEntry 已删除（R4 契约升级），SectorTable 留档带弃用注记", () => {
    expect(existsSync(dir("../components/market-heat/IntradayRhythmEntry.tsx"))).toBe(false);
    const sectorTable = read("../components/market-heat/SectorTable.tsx");
    expect(sectorTable).toContain("已被 DecisionWorkbench 弃用");
  });

  it("market-heat 根收窄后不再超过 30 文件（编排域规模上限）", () => {
    const root = readdirSync(dir("../components/market-heat")).filter((f) => !f.startsWith("."));
    const rootFiles = root.filter((f) => f.endsWith(".tsx") || f.endsWith(".ts"));
    expect(rootFiles.length).toBeLessThanOrEqual(30);
  });
});
