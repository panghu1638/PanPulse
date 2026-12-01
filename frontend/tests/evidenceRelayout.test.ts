import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

const read = (path: string) => readFileSync(fileURLToPath(new URL(path, import.meta.url)), "utf8");

const dashboard = read("../components/MarketHeatDashboard.tsx");
const page = read("../app/page.tsx");
const nav = read("../components/AppNav.tsx");

describe("龙虎榜总览常驻 + 主页视图 /?view=hotmoney（11-04 用户回补）", () => {
  const view = read("../components/market-heat/seats/HotMoneyView.tsx");

  it("主导航不重复展示「游资龙虎榜」，总览常驻模块保留深钻视图入口", () => {
    expect(nav).not.toContain('key: "hotmoney"');
    expect(nav).not.toContain('label: "游资龙虎榜"');
  });

  it("主页：AppView 含 hotmoney，?view= 落地白名单含 hotmoney，渲染 HotMoneyView", () => {
    expect(page).toMatch(/type AppView = [^;]*"hotmoney"/);
    expect(page).toContain('target === "hotmoney"');
    expect(page).toContain("<HotMoneyView reviewDate={date} onPickStock={onPickNewsStock} onSelectSector={onPickNewsSector} />");
  });

  it("视图自取数据并保留全部功能：主线标记、重新核验、加入股票池、跳个股复盘、点板块", () => {
    expect(view).toContain("getHotMoneyOverview(d, 6)");
    expect(view).toContain("refreshHotMoneyOverview(");
    expect(view).toContain("getBattlePlan");
    expect(view).toContain("<PoolAdderProvider reviewDate={reviewDate}>");
    for (const prop of ["mainlinePicks={mainlinePicks}", "onRefresh={refresh}", "onPickStock={onPickStock}", "onSelectSector={onSelectSector}", "reviewDate={reviewDate}"]) {
      expect(view).toContain(prop);
    }
  });

  it("总览恢复常挂龙虎榜，并随证据懒加载同一数据链", () => {
    expect(dashboard).toContain("<HotMoneyPanel");
    expect(dashboard).toContain("getHotMoneyOverview(tradeDate, 6)");
    expect(dashboard).toContain('"hot-money", fetchHotMoneyOverview');
    expect(dashboard).toContain("loadHotMoney(tradeDate)");
    expect(dashboard.indexOf("<SectorMainlineRadarDetails")).toBeLessThan(dashboard.indexOf("<HotMoneyPanel"));
  });
});

describe("涨停梯队并入 01 + 页内导航重排（11-04 子任务 5 · D2/R6）", () => {
  const sectionNav = read("../components/market-heat/MarketSectionNav.tsx");
  const strip = read("../components/market-heat/BattlePlanStrip.tsx");

  it("梯队位于 01 情绪罗盘之后、风险抽屉之前，且不再在 03", () => {
    const ladder = dashboard.indexOf("<MarketCoreLadder");
    expect(ladder).toBeGreaterThan(dashboard.indexOf('className="od-opening-grid"'));
    expect(ladder).toBeLessThan(dashboard.indexOf('className="verdict-detail-drawer"'));
    expect(ladder).toBeLessThan(dashboard.indexOf('id="evidence"'));
  });

  it("模块导航按页面顺序：判词 → 涨停梯队 → 主线决策 → 证据 → 龙虎榜（scrollspy 依赖数组序）", () => {
    const order = ["market-verdict", "market-leaders", "decision-workbench", "evidence", "hot-money"].map((id) => sectionNav.indexOf(`["${id}"`));
    expect(order.every((i) => i > -1)).toBe(true);
    expect([...order].sort((a, b) => a - b)).toEqual(order);
    expect(sectionNav).toContain('["hot-money", "龙虎榜"]');
  });

  it("「打什么」指向龙虎榜视图：传回调时页内切换，未传时链接落地 /?view=hotmoney（不再指向已迁走的 #hot-money）", () => {
    expect(strip).toContain("onOpenHotMoney");
    expect(strip).toContain('href="/?view=hotmoney"');
    expect(strip).not.toContain('href="#hot-money"');
    expect(dashboard).toContain("onOpenHotMoney={onOpenHotMoney}");
    expect(page).toContain('onOpenHotMoney={() => changeAppView("hotmoney")}');
  });
});

describe("03 核验矩阵面板（11-04 子任务 5 · R1/R2）", () => {
  const panelSrc = read("../components/market-heat/evidence/VerificationMatrixPanel.tsx");

  it("层状态与结论映射为固定文案与色阶 class", async () => {
    const { LAYER_LABELS, VERDICT_CLASS, matrixEmptyText } = await import("../components/market-heat/evidence/VerificationMatrixPanel");
    expect(LAYER_LABELS).toEqual({ support: "支持", neutral: "中性", oppose: "反对", missing: "缺数据" });
    expect(VERDICT_CLASS).toEqual({ 反证: "vm-verdict-refute", 存疑: "vm-verdict-doubt", 成立: "vm-verdict-hold" });
    expect(matrixEmptyText({ loading: true, error: "", data: null })).toBe("正在核验 02 参与向...");
    expect(matrixEmptyText({ loading: false, error: "boom", data: null })).toBe("核验矩阵暂时不可用：boom");
    expect(matrixEmptyText({ loading: false, error: "", data: { available: false, warnings: [{ code: "SOURCE_FAILED", message: "判词工作台不可用" }], rows: [] } as never })).toBe("判词工作台不可用");
    expect(matrixEmptyText({ loading: false, error: "", data: { available: true, warnings: [], rows: [] } as never })).toBe("今日 02 无参与向方向（可攻/试错）");
  });

  it("紧凑自适应表格；个股整日缺档时移除个股列并全局披露三层口径", () => {
    expect(panelSrc).toContain('<table className="table table-sm vm-table">');
    expect(panelSrc).toContain("LAYER_COLUMNS.filter(([key]) => key !== \"stock\"");
    expect(panelSrc).toContain("个股层整日未归档");
    expect(panelSrc).toContain("`三层${verdict}`");
    expect(panelSrc).toContain("个股层无归档时不再逐行刷「缺数据」");
    expect(panelSrc).toContain("个股资金确认不冒充已完成");
    expect(panelSrc).toContain("layer.basis");
    expect(panelSrc).toContain("onClick={() => onSelectSector?.(item.sector)}");
    expect(panelSrc).toContain("source_dates");
    expect(panelSrc).toContain("描述性核验，不构成买点");
    expect(panelSrc).toContain("rule_version");
  });

  it("03 挂载矩阵面板于最前，并随证据懒加载拉取", () => {
    expect(dashboard).toContain("verificationMatrix.load(tradeDate)");
    const evidence = dashboard.indexOf('id="evidence"');
    const panel = dashboard.indexOf("<VerificationMatrixPanel");
    expect(panel).toBeGreaterThan(evidence);
    expect(panel).toBeLessThan(dashboard.indexOf("<TechnologyFlowPanel"));
    expect(panel).toBeLessThan(dashboard.indexOf("<SectorMainlineRadarDetails"));
  });
});

describe("03 折叠与降噪（11-04 子任务 5 · R1-R3）", () => {
  const flowPanel = read("../components/market-heat/TechnologyFlowPanel.tsx");
  const radar = read("../components/SectorMainlineRadar.tsx");
  const css = read("../app/globals.css");

  it("风格轮动有档默认展开，缺档保持折叠；板块明细仍默认折叠", () => {
    expect(flowPanel).toContain('open={!error && !loading && data != null}');
    expect(flowPanel).toContain("有档默认展开；缺档/读取失败保持折叠诚实态");
    expect(radar).toContain('<details className="sector-radar-detail-drawer">');
  });

  it("联动风险条随明细表折叠（其口径属明细表），03 区头只留矩阵健康条", () => {
    expect(radar).toContain("{header}");
    expect(dashboard).toMatch(/header=\{<LinkageEvidenceBar/);
    expect(dashboard).not.toMatch(/\n\s*<LinkageEvidenceBar data=\{linkage\.data\}/);
    expect(dashboard).toContain("stockDrillAvailable={linkageStockDrillAvailable}");
  });

  it("ETF 验证无有效 ETF 时不占位", () => {
    expect(flowPanel).toContain("basket.valid_etf_count > 0 && (");
  });

  it("未过审计的描述性标签降为次级样式：六态进攻态 + 加速度", () => {
    expect(radar).toContain("radar-flow-accel");
    expect(css).toMatch(/\.sector-radar-v3-details \.lfr-state-chip\.lfr-state-accel/);
    expect(css).toMatch(/\.sector-radar-v3-details \.radar-flow-accel/);
  });
});
