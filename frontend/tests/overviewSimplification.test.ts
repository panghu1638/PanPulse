/**
 * 盘面总览模块精简（10-11 任务，PRD 已批准）：
 * 卸载 IndustryRotationPanel / 主题雷达入口卡 / 盘中节奏入口卡 / 风格引擎验收卡，
 * 停止总览 getStyleAudit 请求；opening-dashboard 与 intraday-state 数据链、
 * 后端 style-audit API 全保留。OpeningDashboardPanels / IntradayRhythmEntry
 * 组件文件保留（最小回滚）。
 */
import { existsSync, readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

const read = (path: string) => readFileSync(fileURLToPath(new URL(path, import.meta.url)), "utf8");
const dashboard = read("../components/MarketHeatDashboard.tsx");
const techFlow = read("../components/market-heat/TechnologyFlowPanel.tsx");
const api = read("../lib/api.ts");
const appNav = read("../components/AppNav.tsx");

describe("总览卸载项（10-11 精简）", () => {
  it("R2 题材聚集轮动面板卸载：IndustryRotationPanel 连挂载带 import 退场，组件文件保留", () => {
    expect(dashboard).not.toContain("IndustryRotationPanel");
    expect(existsSync(fileURLToPath(new URL("../components/OpeningDashboardPanels.tsx", import.meta.url)))).toBe(true);
    // OpeningDashboardPanels 导出不动：回滚=把挂载加回来
    expect(read("../components/OpeningDashboardPanels.tsx")).toContain("IndustryRotationPanel");
  });

  it("R3 主题雷达入口卡卸载；/linkage 已退役（2026-11-03 收编总览钻探面板）", () => {
    expect(dashboard).not.toContain('aria-label="主题雷达入口"');
    expect(dashboard).not.toContain("linkage-entry");
    expect(dashboard).not.toContain("进入雷达 →");
    expect(dashboard).not.toContain('href="/linkage"');
    // 导航不再有 /linkage 项；钻探面板收编六态/个股/as_of 三件套
    expect(appNav).not.toContain('href: "/linkage"');
    expect(appNav).not.toContain('"linkage"');
  });

  it("R4 盘中节奏入口卡卸载 + 2026-11-03 总览全收盘口径：intraday-state 链退出总览，盘中归盘中两页", () => {
    expect(dashboard).not.toContain("IntradayRhythmEntry");
    expect(existsSync(fileURLToPath(new URL("../components/market-heat/IntradayRhythmEntry.tsx", import.meta.url)))).toBe(false); // 2026-10-17 目录化删除（L3 判官拍板）
    // 2026-11-03 用户拍板：总览是复盘页，全部用收盘后数据——盘中快照覆盖与
    // 分钟轮询退出，雷达/风格直连快照改取 basis=close 收盘档
    expect(dashboard).not.toContain("getIntradayState");
    expect(dashboard).not.toContain("intradayStateData");
    expect(dashboard).toContain('getSectorMainlineRadar(tradeDate, "close")');
    expect(dashboard).toContain('getTechnologyFlow7d(tradeDate, "close")');
    expect(dashboard).toContain("<DataTrustBar");
    expect(appNav).toContain('href: "/intraday"');
    expect(appNav).toContain('label: "盘中节奏"');
  });

  it("R5 风格引擎验收卡卸载：总览不再请求 style-audit，API client 与类型保留", () => {
    expect(dashboard).not.toContain("getStyleAudit");
    // state/props/loading OR 链全清，不留恒 false 死 state（卡类名/prop 名/类型名一并锁）
    expect(dashboard).not.toContain("styleAudit");
    expect(dashboard).not.toContain("StyleRotationAudit");
    expect(techFlow).not.toContain("style-audit-card");
    expect(techFlow).not.toContain("auditLoading");
    expect(techFlow).not.toContain("auditError");
    expect(techFlow).not.toContain("audit=");
    expect(techFlow).not.toContain("StyleRotationAudit");
    // 后端 API client 不动：直连后端 style-audit 仍 200
    expect(api).toContain("export function getStyleAudit");
    expect(api).toContain("/api/stocks/market/style-audit");
    expect(read("../types/index.ts")).toContain("export interface StyleRotationAudit");
  });
});

describe("总览保留项与数据链", () => {
  it("R1 市场 GPS 与情绪周期同时保留，GPS 在上（先对账再读局部情绪）", () => {
    expect(dashboard.indexOf("<MarketGpsPanel")).toBeGreaterThan(-1);
    expect(dashboard.indexOf("<MarketGpsPanel")).toBeLessThan(dashboard.indexOf("<SentimentCyclePanel"));
    expect(dashboard).toContain("<SentimentCyclePanel");
    expect(dashboard).toContain("<HighRiskPanel");
  });

  it("opening-dashboard 仍加载（情绪周期与断板高危消费方）", () => {
    expect(dashboard).toContain('"opening-dashboard", getOpeningDashboard');
  });

  it("主体模块挂载保持：判词/作战单/沙盘/判词工作台/风格轮动/雷达证据/梯队/龙虎榜 + 2026-11-04 M1-M4 增量", () => {
    for (const marker of [
      "<VerdictHeroStrip",
      "<BattlePlanStrip",
      "<MainlineBattleMap",
      "<DecisionWorkbench",
      "<TechnologyFlowPanel",
      "<SectorMainlineRadarDetails",
      "<MarketCoreLadder",
      "<HotMoneyPanel",
      // 2026-11-04 口径去冲突+补四项：持仓×盘面对照（M1）/当日宏观（M2）/
      // 两融杠杆 KPI（M3）/今日 vs 昨日摘要（M4）
      "<HoldingExposureCard",
      "<DayDeltaStrip",
      "杠杆环境",
    ]) {
      expect(dashboard).toContain(marker);
    }
  });

  it("大盘判词首屏精简：量价状态挪入判词依据，风险抽屉默认展开", () => {
    expect(dashboard).toContain("volumePriceState={data.volume_price_state || null}");
    expect(dashboard).not.toContain("<VolumePriceStateStrip state={data.volume_price_state || null} />");
    expect(dashboard).toContain("const [verdictDetailOpen, setVerdictDetailOpen] = useState(true);");
  });

  it("大盘判词排序：结论卡先于数据与罗盘，KPI 桌面六列/中屏三列（2026-11-04 M3 第 6 格两融杠杆）", () => {
    const styles = read("../app/globals.css");
    const verdict = dashboard.indexOf("<VerdictHeroStrip");
    expect(verdict).toBeLessThan(dashboard.indexOf("<StyleIndexesStrip"));
    expect(verdict).toBeLessThan(dashboard.indexOf("<MarketGpsPanel"));
    expect(dashboard.indexOf("<BattlePlanStrip")).toBeGreaterThan(verdict);
    expect(styles).toContain(".market-heat-kpis { display: grid; grid-template-columns: repeat(6, minmax(0, 1fr));");
    expect(styles).toContain("@media (max-width: 1280px) {\n  .market-heat-kpis { grid-template-columns: repeat(3, minmax(0, 1fr)); }");
    expect(styles.indexOf(".market-heat-kpis { grid-template-columns: repeat(2")).toBeGreaterThan(styles.indexOf("@media (max-width: 820px)"));
    // 同属性同优先级，后写者胜：3 列档若排在 820 之后，≤820px 会被撑成 3 列，2 列档失效
    expect(styles.indexOf("@media (max-width: 1280px) {\n  .market-heat-kpis")).toBeLessThan(styles.indexOf("@media (max-width: 820px) {"));
  });

  it("风格轮动主体保留：多向监测/篮子/强度曲线在场，历史验收退出", () => {
    expect(techFlow).toContain("风格轮动 · 多向监测");
    expect(techFlow).toContain("rotation-basket");
    expect(techFlow).toContain("20日风格强度曲线");
    expect(techFlow).not.toContain("风格引擎验收");
  });
});
