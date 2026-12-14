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
    // 2026-11-03 + 2026-12-09 方案 B：总览全收盘口径；直连快照由 technology-flow-7d(basis=close) 单源承接，
    // 移除原空转的 getSectorMainlineRadar 请求
    expect(dashboard).not.toContain("getIntradayState");
    expect(dashboard).not.toContain("intradayStateData");
    expect(dashboard).not.toContain("getSectorMainlineRadar");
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
  const hud = read("../components/market-heat/today/MarketTacticalHud.tsx");
  const hudModel = read("../components/market-heat/today/tacticalHudModel.ts");
  const cockpit = read("../components/market-heat/cockpit/OverviewCockpitWorkspace.tsx");

  it("R1 市场 GPS 收进 02 终端工作区权威 Tab，撤掉 SentimentCyclePanel/HighRiskPanel 双口径重影（2026-12-09 Wave 2）", () => {
    expect(cockpit).toContain("<MarketGpsPanel");
    expect(cockpit).toContain("<MarketCoreLadder");
    expect(dashboard).not.toContain("<SentimentCyclePanel");
    expect(dashboard).not.toContain("<HighRiskPanel");
    expect(cockpit).toContain("showHighRiskStrip");
  });

  it("总览停拉 opening-dashboard（断板高危改由核心梯队与 HUD 从 upStocks 同源派生，组件与 API 保留）", () => {
    expect(dashboard).not.toContain("getOpeningDashboard");
    expect(api).toContain("export function getOpeningDashboard");
  });

  it("主体模块挂载保持：01 战术HUD（含判词/作战单/开仓闸/持仓对照/两融杠杆/昨今变化）+ 02 终端工作区（多空制衡/梯队/GPS/沙盘）+ 03 证据与龙虎榜", () => {
    expect(dashboard).toContain("<MarketTacticalHud");
    expect(dashboard).toContain("<OverviewCockpitWorkspace");
    expect(dashboard).toContain("<TechnologyFlowPanel");
    expect(dashboard).toContain("<SectorMainlineRadarDetails");
    expect(dashboard).toContain("<HotMoneyPanel");
    expect(cockpit).toContain("<BalanceBubbles");
    expect(cockpit).toContain("<MarketCoreLadder");
    expect(cockpit).toContain("<MarketGpsPanel");
    expect(cockpit).toContain("<MainlineBattleMap");
    expect(hudModel).toContain("buildHoldingExposureRows");
    expect(hudModel).toContain("buildDayDelta");
    expect(hudModel).toContain("buildMarginLeverageKpi");
    expect(hudModel).toContain('label: "杠杆环境"');
  });

  it("大盘判词首屏精简：量价状态挪入判词依据抽屉，风险与明日验证直嵌 HUD 战术带（2026-12-09 Wave 1）", () => {
    const hero = read("../components/market-heat/VerdictHeroStrip.tsx");
    expect(hud).toContain("VolumePriceStateStrip");
    expect(dashboard).not.toContain("<VolumePriceStateStrip state={data.volume_price_state || null} />");
    expect(dashboard).not.toContain("verdictDetailOpen");
    expect(hud).toContain("风险锚点");
    expect(hud).toContain("明日3验证");
    expect(hero).toContain("verdict-readout-inline");
  });

  it("01 战术 HUD 优先于 02 终端工作区，底数带 7 格单行（含指数 MA20 内联）与窄屏自适应", () => {
    const styles = read("../app/globals.css");
    expect(dashboard.indexOf("<MarketTacticalHud")).toBeLessThan(dashboard.indexOf("<OverviewCockpitWorkspace"));
    expect(styles).toContain(".tactical-hud-kpis {");
    expect(styles).toContain("grid-template-columns: repeat(7, minmax(0, 1fr))");
    expect(styles).toContain(".market-heat-kpis { display: grid; grid-template-columns: repeat(6, minmax(0, 1fr));");
    expect(styles).toContain("@media (max-width: 1280px) {\n  .market-heat-kpis { grid-template-columns: repeat(3, minmax(0, 1fr)); }");
    expect(styles.indexOf(".market-heat-kpis { grid-template-columns: repeat(2")).toBeGreaterThan(styles.indexOf("@media (max-width: 820px)"));
    // 同属性同优先级，后写者胜：3 列档若排在 820 之后，≤820px 会被撑成 3 列，2 列档失效
    expect(styles.indexOf("@media (max-width: 1280px) {\n  .market-heat-kpis")).toBeLessThan(styles.indexOf("@media (max-width: 820px) {"));
  });

  it("风格轮动去壳留核（2026-12-10 进化审）：只留九类行业资金去向，曲线/篮子卸载，历史验收退出", () => {
    // 保留并聚焦：标题、九类阵营分布、组内细分下钻
    expect(techFlow).toContain("九类行业资金去向");
    expect(techFlow).toContain("rotation-camps");
    expect(techFlow).toContain("<IndustryDrilldown group={group} />");
    // 卸载项：多向监测标题、科技/价值双篮子、20日风格强度曲线（ECharts）
    expect(techFlow).not.toContain("风格轮动 · 多向监测");
    expect(techFlow).not.toContain("rotation-basket");
    expect(techFlow).not.toContain("20日风格强度曲线");
    expect(techFlow).not.toContain("echarts-for-react");
    expect(techFlow).not.toContain("风格引擎验收");
  });
});
