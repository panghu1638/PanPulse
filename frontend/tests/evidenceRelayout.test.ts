import { existsSync, readFileSync } from "node:fs";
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

  it("总览保留龙虎榜挂载：默认摊开但受 evidenceActivated 懒加载门控，可随时折叠（2026-12-10）", () => {
    expect(dashboard).toContain("<HotMoneyPanel");
    expect(dashboard).toContain("getHotMoneyOverview(tradeDate, 6)");
    expect(dashboard).toContain('"hot-money", fetchHotMoneyOverview');
    expect(dashboard).toContain("const [hotMoneyOpen, setHotMoneyOpen] = useState(true);");
    expect(dashboard).toContain("if (!evidenceActivated || !hotMoneyOpen || !data) return;");
    expect(dashboard).toContain("loadHotMoney(data.trade_date)");
    expect(dashboard.indexOf("<SectorMainlineRadarDetails")).toBeLessThan(dashboard.indexOf("<HotMoneyPanel"));
  });

  // 2026-12-10 进化审（方案一）：保留龙虎榜，但抽屉内组件走 embedded 消除双标题套娃，
  // 选板统一回跳 02 多空制衡 Tab；全部战绩与选股功能 prop 一个不少
  it("龙虎榜抽屉 embedded 去套娃 + 选板回跳 02，战绩与选股功能完整保留（2026-12-10 进化审）", () => {
    const panel = read("../components/market-heat/seats/HotMoneyPanel.tsx");
    expect(dashboard).toContain('id="hot-money"');
    expect(dashboard).toContain("<h2>游资龙虎榜核验 · 席位战绩与明日清单</h2>");
    const mount = dashboard.slice(dashboard.indexOf("<HotMoneyPanel"), dashboard.indexOf("/>", dashboard.indexOf("<HotMoneyPanel")));
    expect(mount).toContain("embedded");
    for (const prop of [
      "data={hotMoneyData}", "loading={hotMoneyLoading}", "refreshing={hotMoneyRefreshing}", "error={hotMoneyError}",
      "mainlinePicks={mainlinePickBySymbol}", "onSelectSector={handleSelectSectorFromEvidence}",
      "onRefresh={refreshHotMoney}", "reviewDate={data?.trade_date || date}", "onPickStock={onPickStock}",
    ]) {
      expect(mount, prop).toContain(prop);
    }
    // 组件侧：embedded 时不渲染重复 <h2>，但数据概览（截至/活跃席位/原始记录/战绩窗口）保留为紧凑状态条
    expect(panel).toContain("embedded?: boolean;");
    expect(panel).toContain("embedded = false,");
    expect(panel).toContain('className={embedded ? "hot-money-panel is-embedded" : "market-heat-panel hot-money-panel"}');
    expect(panel).toContain('<div className="hot-money-embedded-bar">{headline}</div>');
    expect(panel).toContain('<h2>游资龙虎榜核验</h2>');   // 独立全屏视图 HotMoneyView 仍走默认（非 embedded）标题行
    for (const kept of ["席位显微镜", "明日清单", "今日合力票", "候选池 · 按超额战绩排名", "陌生席位异动个股", "onRefresh"]) {
      expect(panel, kept).toContain(kept);
    }
  });
});

describe("梯队收编 02 终端驾驶舱 + 页内导航重排（2026-12-09 Wave 2）", () => {
  const sectionNav = read("../components/market-heat/MarketSectionNav.tsx");
  const strip = read("../components/market-heat/BattlePlanStrip.tsx");
  const hud = read("../components/market-heat/today/MarketTacticalHud.tsx");
  const cockpit = read("../components/market-heat/cockpit/OverviewCockpitWorkspace.tsx");

  it("梯队与市场 GPS 收进 02 一屏终端工作区 Tab，位于 03 证据区之前（2026-12-09 Wave 2）", () => {
    expect(cockpit).toContain("<MarketCoreLadder");
    expect(cockpit).toContain("<MarketGpsPanel");
    expect(dashboard.indexOf("<OverviewCockpitWorkspace")).toBeGreaterThan(dashboard.indexOf("<MarketTacticalHud"));
    expect(dashboard.indexOf("<OverviewCockpitWorkspace")).toBeLessThan(dashboard.indexOf('id="evidence"'));
  });

  it("模块导航按页面顺序：大盘HUD → 终端工作区 → 梯队图谱 → 证据 → 龙虎榜（scrollspy 依赖数组序）", () => {
    const order = ["market-verdict", "decision-workbench", "market-leaders", "evidence", "hot-money"].map((id) => sectionNav.indexOf(`["${id}"`));
    expect(order.every((i) => i > -1)).toBe(true);
    expect([...order].sort((a, b) => a - b)).toEqual(order);
    expect(sectionNav).toContain('["hot-money", "龙虎榜"]');
  });

  it("「打什么」指向龙虎榜视图：传回调时页内切换，未传时链接落地 /?view=hotmoney（不再指向已迁走的 #hot-money）", () => {
    expect(strip).toContain("onOpenHotMoney");
    expect(strip).toContain('href="/?view=hotmoney"');
    expect(strip).not.toContain('href="#hot-money"');
    expect(hud).toContain("onOpenHotMoney");
    expect(hud).toContain('href="/?view=hotmoney"');
    expect(dashboard).toContain("onOpenHotMoney={onOpenHotMoney}");
    expect(page).toContain('onOpenHotMoney={() => changeAppView("hotmoney")}');
  });
});

describe("03 核验矩阵面板（11-04 子任务 5 · R1/R2；2026-12-10 起组件保留、总览卸载）", () => {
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

  it("2026-12-10 进化审：02 参与向核验面板从 03 卸载，异动发现并入板块资金核验明细抽屉（最小回滚契约）", () => {
    // 总览不再挂载/声明/请求核验矩阵：VerificationMatrixPanel 与 getVerificationMatrix 一律不出现在 Dashboard
    expect(dashboard).not.toContain("VerificationMatrixPanel");
    expect(dashboard).not.toContain("VerificationMatrixResponse");
    expect(dashboard).not.toContain("getVerificationMatrix");
    expect(dashboard).not.toContain("verificationMatrix");
    expect(dashboard).not.toContain("核验矩阵 → 异动发现");
    // 最小回滚契约：组件文件、API client 与后端模块原样保留
    expect(existsSync(fileURLToPath(new URL("../components/market-heat/evidence/VerificationMatrixPanel.tsx", import.meta.url)))).toBe(true);
    expect(read("../lib/api.ts")).toContain("export function getVerificationMatrix");
    expect(existsSync(fileURLToPath(new URL("../../backend/verification_matrix.py", import.meta.url)))).toBe(true);
    // 原「异动发现」唯一仍有信息量的部分，改由雷达明细抽屉从快照+判词纯前端派生
    const radar = read("../components/SectorMainlineRadar.tsx");
    expect(radar).toContain("pickUncoveredAnomalies(");
    expect(radar).toContain("02 未覆盖异动 (");
    expect(dashboard).toMatch(/<em>九类行业去向 → 板块全量明细与异动 → 主力资金 → ETF 份额 → 游资龙虎榜<\/em>/);
    // 03 区内顺序：九类行业去向 → 主力资金 → ETF 份额 → 板块资金核验 → 龙虎榜
    const order = ["<TechnologyFlowPanel", "<MainFundFlowPanel", "<EtfShareReviewPanel", "<SectorMainlineRadarDetails", "<HotMoneyPanel"]
      .map((token) => dashboard.indexOf(token));
    expect(order.every((index) => index > dashboard.indexOf('id="evidence"'))).toBe(true);
    expect([...order].sort((a, b) => a - b)).toEqual(order);
  });
});

describe("03 折叠与降噪（11-04 子任务 5 · R1-R3）", () => {
  const flowPanel = read("../components/market-heat/TechnologyFlowPanel.tsx");
  const radar = read("../components/SectorMainlineRadar.tsx");
  const css = read("../app/globals.css");

  it("03 板块明细保持默认折叠；九类行业去向去壳后改为受控默认摊开（可随时折叠，2026-12-10）", () => {
    expect(flowPanel).not.toContain('open={!error && !loading && data != null}');
    expect(flowPanel).toContain("const [open, setOpen] = useState(true);");
    expect(flowPanel).toContain("onToggle={(event) => setOpen(event.currentTarget.open)}");
    expect(flowPanel).toContain('id="rotation-monitor"');
    expect(flowPanel).toContain('className="market-heat-panel tech-flow-panel market-heat-collapsible"');
    expect(radar).toContain('<details className="sector-radar-detail-drawer">');
  });

  it("联动风险条随明细表折叠（其口径属明细表）", () => {
    expect(radar).toContain("{header}");
    expect(dashboard).toMatch(/header=\{<LinkageEvidenceBar/);
    expect(dashboard).not.toMatch(/\n\s*<LinkageEvidenceBar data=\{linkage\.data\}/);
    expect(dashboard).toContain("stockDrillAvailable={linkageStockDrillAvailable}");
  });

  it("2026-12-10 去壳留核：科技/价值双篮子与 ETF 注记整块卸载，「ETF验证」占位问题随之消失", () => {
    expect(flowPanel).not.toContain("rotation-baskets");
    expect(flowPanel).not.toContain("basket.valid_etf_count");
    expect(flowPanel).not.toContain("ETF验证");
    expect(flowPanel).not.toContain("rotation-etf-note");
    expect(flowPanel).not.toContain("technology_basket");
    expect(flowPanel).not.toContain("defense_basket");
  });

  it("02 未覆盖异动并入雷达明细抽屉：summary 胶囊 + 筛选页签 + 快捷芯片条 + 异动板块表与样式齐备（2026-12-10 进化审）", () => {
    expect(radar).toContain("含 {anomalies.length} 个02未覆盖异动");
    expect(radar).toContain("02 未覆盖异动 ({anomalies.length})");
    expect(radar).toContain('aria-label="02 未覆盖异动快捷入口"');
    expect(radar).toContain("{anomalies.length > 0 && !showAnomalies && (");
    expect(radar).toContain('title={`02 未覆盖异动：${anomalyReason(item)} · 点击回 02 查看`}');
    expect(radar).toContain("onClick={() => actions.onSelectSector?.(item.sector)}");
    expect(radar).toContain('<RadarTable title="02 未覆盖异动" side="anomalies" items={anomalies}');
    // 副注文案随九类行业资金去向改名同步
    expect(radar).toContain("九类行业看上方九类行业资金去向");
    expect(radar).not.toContain("九类行业看上方风格轮动");
    // 七列明细表仍是组件内第一张表（列宽锁 sectorRadarDetailColumns 不受异动表影响）
    expect(radar.indexOf('<RadarTable title="02 未覆盖异动"')).toBeGreaterThan(radar.indexOf("<thead><tr>"));
    for (const rule of [
      ".radar-detail-summary-pills {",
      ".radar-anomaly-pill {",
      ".radar-camp-filter button.radar-anomaly-tab.active {",
      ".radar-anomaly-strip { display: flex; flex-wrap: nowrap;",
      ".radar-anomaly-chip {",
      ".direct-fund-grid.is-anomalies { grid-template-columns: minmax(0, 1fr); }",
      ".direct-fund-side.anomalies {",
    ]) {
      expect(css, rule).toContain(rule);
    }
  });

  it("未过审计的描述性标签降为次级样式：六态进攻态 + 加速度", () => {
    expect(radar).toContain("radar-flow-accel");
    expect(css).toMatch(/\.sector-radar-v3-details \.lfr-state-chip\.lfr-state-accel/);
    expect(css).toMatch(/\.sector-radar-v3-details \.radar-flow-accel/);
  });
});
