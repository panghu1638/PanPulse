import { existsSync, readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

describe("default application view", () => {
  it("uses Zhang as the application brand mark", () => {
    const source = readFileSync(new URL("../app/page.tsx", import.meta.url), "utf8");
    expect(source).toContain('<span className="brand-mark">张</span>');
    expect(source).not.toContain('<span className="brand-mark">养</span>');
    expect(source).toContain('className="brand-positioning"');
    expect(source).toContain("情绪 · 主线 · 资金 · 风险传导");
  });

  it("opens on the market overview", () => {
    const source = readFileSync(new URL("../app/page.tsx", import.meta.url), "utf8");
    expect(source).toContain('useState<AppView>("market")');
  });

  it("does not promise automatic review-pool creation", () => {
    const page = readFileSync(new URL("../app/page.tsx", import.meta.url), "utf8");
    const source = readFileSync(new URL("../components/DailyDecisionBriefing.tsx", import.meta.url), "utf8");
    expect(page).not.toContain("void addReviewPoolItem({");
    expect(source).toContain("手动加入个股");
    expect(source).not.toContain("每日收盘自动入池");
    expect(source).not.toContain("等待收盘自动入池");
  });

  it("removes the standalone strategy statistics view", () => {
    const source = readFileSync(new URL("../app/page.tsx", import.meta.url), "utf8");
    const reviewForm = readFileSync(new URL("../components/ReviewForm.tsx", import.meta.url), "utf8");
    const styles = readFileSync(new URL("../app/globals.css", import.meta.url), "utf8");

    expect(source).not.toContain("策略统计");
    expect(reviewForm).not.toContain("策略统计");
    expect(reviewForm).toContain("结果 R");
    expect(source).not.toContain("ReviewAnalytics");
    expect(source).not.toContain('"stats"');
    expect(existsSync(new URL("../components/ReviewAnalytics.tsx", import.meta.url))).toBe(false);
    expect(styles).not.toContain(".analytics-r-guide");
    expect(styles).not.toContain(".analytics-table");
    expect(styles).not.toContain(".analytics-head");
    expect(styles).not.toContain(".analytics-row");
    expect(styles).toContain(".analytics-metric");
  });

  it("merges the review library into the stock review workspace", () => {
    const source = readFileSync(new URL("../app/page.tsx", import.meta.url), "utf8");
    const styles = readFileSync(new URL("../app/globals.css", import.meta.url), "utf8");

    expect(source).toContain('type ReviewMode = "workspace" | "archive";');
    expect(source).toContain('useState<ReviewMode>("workspace")');
    expect(source).toContain('aria-label="个股复盘视图"');
    expect(source).toContain('reviewMode === "archive"');
    expect(source).toContain('<ReviewLibrary items={history} onOpen={onPickHistory} />');
    expect(source).not.toContain('type AppView = "market" | "today" | "library"');
    expect(source).not.toContain('setAppView("library")');
    expect(source).not.toContain("<HistoryList");
    expect(source).not.toContain('import HistoryList from "@/components/HistoryList"');
    expect(existsSync(new URL("../components/HistoryList.tsx", import.meta.url))).toBe(false);
    expect(styles).not.toContain(".history-row");
    expect(styles).not.toContain(".history-plan-preview");
    expect(styles).not.toContain(".library-entry-button");
    expect(styles).not.toContain(".status-dot");
  });

  it("keeps the review detail action reachable on desktop", () => {
    const styles = readFileSync(new URL("../app/globals.css", import.meta.url), "utf8");

    expect(styles).toContain(".library-detail:not(.compact)");
    expect(styles).toContain("max-height: calc(100vh - 6rem)");
    expect(styles).toContain("overflow-y: auto");
  });

  it("uses the trading discipline as the embedded market heading", () => {
    const source = readFileSync(new URL("../components/market-heat/MarketHeatHeader.tsx", import.meta.url), "utf8");

    expect(source).toContain('className="market-heat-toolbar-intro"');
    expect(source).toContain('className="market-discipline-motto"');
    expect(source).toContain("祖训：高开看承接，弱则卖，双峰破位卖，要信早信，不吃鱼尾，格局发不了财，横盘滞涨套人，错了就认，不摊成本，看不懂就空仓，只讲纪律。");
    expect(source).toContain("<strong>祖训：</strong>");
    expect(source).toContain(">高开看承接</span>");
    expect(source).toContain(">弱则卖</span>");
    expect(source).toContain(">双峰破位卖</span>");
    expect(source).toContain(">要信早信</span>");
    expect(source).toContain(">不吃鱼尾</span>");
    // 2026-08-31 拍板新增：格局发不了财——杀侥幸杀贪，与不吃鱼尾同组
    expect(source).toContain(">格局发不了财</span>");
    expect(source).toContain(">横盘滞涨套人</span>");
    expect(source).toContain(">错了就认，不摊成本</span>");
    expect(source).toContain(">看不懂就空仓</span>");
    expect(source).toContain(">只讲纪律</span>");
    expect(source).not.toContain("买在分歧");
    expect(source).not.toContain("高开要卖");
    expect(source).not.toContain("有T就做");
    expect(source).not.toContain("组训：");
    expect(source).not.toContain("YANGJIA MARKET VIEW");
    expect(source).not.toContain("情绪 · 主线 · 资金 · 风险传导");
  });

  it("replaces the mainline card strip with the family battle map", () => {
    const dashboard = readFileSync(new URL("../components/MarketHeatDashboard.tsx", import.meta.url), "utf8");
    const cockpit = readFileSync(new URL("../components/market-heat/cockpit/OverviewCockpitWorkspace.tsx", import.meta.url), "utf8");
    const nav = readFileSync(new URL("../components/market-heat/MarketSectionNav.tsx", import.meta.url), "utf8");
    const battleMap = readFileSync(new URL("../components/market-heat/MainlineBattleMap.tsx", import.meta.url), "utf8");
    const model = readFileSync(new URL("../components/market-heat/mainlineBattleModel.ts", import.meta.url), "utf8");

    expect(nav).not.toContain('href="#sector-mainline-radar"');
    // 2026-12-09 Wave 2：02 收编为统一终端工作区，主线沙盘进主画布 Tab（雷达仍禁入导航）
    expect(nav).toContain('["decision-workbench", "终端工作区"]');
    expect(nav).not.toContain('["sector-mainline-radar"');
    expect(cockpit).toContain("<MainlineBattleMap");
    expect(dashboard).toContain("workbench={workbenchBySector}");
    expect(dashboard).toContain("buildMainlineBattleCards({");
    expect(dashboard).toContain("      limitUpStocks,");
    expect(dashboard).toContain("      brokenStocks: limitBrokenStocks,");
    expect(dashboard).not.toContain("SectorMainlineRadarSummary");
    expect(dashboard).toContain("<SectorMainlineRadarDetails");
    expect(battleMap).toContain('sectionId = "sector-mainline-radar"');
    // 2026-10-17 联审：传导证据链下线（信息与沙盘卡片重复，用户无阅读价值）
    expect(battleMap).not.toContain("传导证据链");
    expect(model).toContain("buildMainlineBattleCards");
    expect(model).not.toContain("buildMainlineTransmissionChains");
    expect(dashboard).toContain('id="decision-workbench"');
    expect(dashboard).toContain('<div className="market-layer-head"><span>03</span><h2>证据与筛选</h2>');
  });

  it("converges decision workbench onto BalanceBubbles single view (2026-12-09 方案 B)", () => {
    const source = readFileSync(new URL("../components/market-heat/DecisionWorkbench.tsx", import.meta.url), "utf8");

    expect(source).toContain("<BalanceBubbles");
    expect(source).toContain("板块决策视图 · 多空制衡");
    expect(source).not.toContain("<QuadrantChart");
    expect(source).not.toContain("<DecisionMap");
    expect(source).not.toContain("<h2>赚钱效应版图</h2>");
  });

  it("execution sector list removed (2026-10-17 联审)：可执行细分板块清单整面板下线，多空制衡+下钻承担浏览", () => {
    const workbench = readFileSync(new URL("../components/market-heat/DecisionWorkbench.tsx", import.meta.url), "utf8");
    const dashboard = readFileSync(new URL("../components/MarketHeatDashboard.tsx", import.meta.url), "utf8");

    expect(workbench).not.toContain("可执行细分板块清单");
    expect(workbench).not.toContain("搜索板块 / 板块代码 / ETF");
    expect(workbench).not.toContain("<SectorTable");
    // 决策视图与下钻仍在
    expect(workbench).toContain("<BalanceBubbles");
    expect(workbench).toContain("<SelectedSector");
    // 表格相关的死 state 不留
    expect(dashboard).not.toContain("showAllDecisionRows");
    expect(dashboard).not.toContain("decisionTableItems");
    expect(dashboard).not.toContain("setQuery");
  });

  it("板块判词验收卡下线（2026-10-17 联审）：后端 verdict_audit/verdict_stats 字段保留，前端不再消费", () => {
    const workbench = readFileSync(new URL("../components/market-heat/DecisionWorkbench.tsx", import.meta.url), "utf8");
    const dashboard = readFileSync(new URL("../components/MarketHeatDashboard.tsx", import.meta.url), "utf8");
    const types = readFileSync(new URL("../types/index.ts", import.meta.url), "utf8");

    expect(workbench).not.toContain("板块判词验收");
    expect(workbench).not.toContain("历史战绩");
    expect(dashboard).not.toContain("verdictAudit=");
    expect(dashboard).not.toContain("verdictStats=");
    // 后端数据链保留：类型与接口字段不动（留档口径）
    expect(types).toContain("export interface DecisionVerdictAudit");
    expect(types).toContain("verdict_audit?");
  });

  it("inlines risk anchor and tomorrow verification into HUD and VerdictHeroStrip (2026-12-09 Wave 1)", () => {
    const dashboard = readFileSync(new URL("../components/MarketHeatDashboard.tsx", import.meta.url), "utf8");
    const hud = readFileSync(new URL("../components/market-heat/today/MarketTacticalHud.tsx", import.meta.url), "utf8");
    const hero = readFileSync(new URL("../components/market-heat/VerdictHeroStrip.tsx", import.meta.url), "utf8");
    const readout = readFileSync(new URL("../components/market-heat/MarketReadout.tsx", import.meta.url), "utf8");

    // 2026-12-09 Wave 1：风险锚点与明日只验证三件事直嵌 01 紧凑战术 HUD 与判词卡底栏
    expect(dashboard).not.toContain("verdict-detail-drawer");
    expect(dashboard).toContain("<MarketTacticalHud");
    expect(hud).toContain("风险锚点");
    expect(hud).toContain("明日3验证");
    expect(hero).toContain("verdict-readout-inline");
    expect(hero).toContain("风险锚点");
    expect(hero).toContain("明日只验证三件事");
    expect(readout).not.toContain("market-readout-verdict");
    expect(readout).not.toContain("headline");
    expect(readout).not.toContain("市场广度");
    expect(readout).not.toContain("成交变化");
    expect(readout).not.toContain("涨停扩散");
    expect(readout).not.toContain("跌停总量");
    expect(readout).not.toContain("market-readout-deltas");
  });

  it("keeps low-frequency market history and evidence behind collapsed drawers", () => {
    const hud = readFileSync(new URL("../components/market-heat/today/MarketTacticalHud.tsx", import.meta.url), "utf8");
    const technologyFlow = readFileSync(new URL("../components/market-heat/TechnologyFlowPanel.tsx", import.meta.url), "utf8");
    const styles = readFileSync(new URL("../app/globals.css", import.meta.url), "utf8");

    expect(hud).toContain("tactical-hud-drawer");
    expect(hud).toContain("历史检验 · 近20日脉搏与判词验收");
    // 低频历史仍收在 01 战术 HUD 折叠抽屉里（默认收起）
    expect(hud).toContain("<MarketPulseStrip");
    expect(hud).toContain("<VerdictAuditCard");
    expect(technologyFlow).not.toContain('id="industry-heat"');
    // 2026-12-10：九类行业去向去壳后仅余 10 行，改为受控默认摊开（可随时折叠）
    expect(technologyFlow).not.toContain('open={!error && !loading && data != null}');
    expect(technologyFlow).toContain('className="market-heat-panel-head compact market-heat-collapsible-summary"');
    expect(styles).not.toContain(".market-heat-table td:first-child small { display: block; margin-top: 2px; max-width: 280px; overflow: hidden");
    expect(styles).toContain(".market-heat-history-drawer");
    expect(styles).toContain(".market-heat-collapsible");
    expect(styles).toContain(
      ".market-heat-collapsible > .market-heat-collapsible-summary > div:first-child { min-width: 0; flex: 1 1 auto; }",
    );
  });

  it("compresses data trust into an anomaly-first status line", () => {
    const source = readFileSync(new URL("../components/market-heat/DataTrustBar.tsx", import.meta.url), "utf8");
    const dashboard = readFileSync(new URL("../components/MarketHeatDashboard.tsx", import.meta.url), "utf8");

    expect(source).toContain('const [detailsOpen, setDetailsOpen] = useState(false);');
    expect(source).toContain('className="data-trust-line"');
    expect(source).toContain('className="data-coverage-metrics"');
    expect(source).toContain('aria-expanded={detailsOpen}');
    expect(source).toContain('className="data-trust-detail-table"');
    expect(source).toContain("收盘复盘基线");
    expect(source).toContain("{data.trade_date}");
    expect(source).toContain("不适用");
    expect(source).not.toContain("<div><span>工作模式</span>");
    expect(source).not.toContain("<div><span>数据日期</span>");
    expect(dashboard).not.toContain('className="market-baseline-divider"');
  });

  it("flags strong breadth on shrinking volume as a warning", () => {
    const hudModel = readFileSync(new URL("../components/market-heat/today/tacticalHudModel.ts", import.meta.url), "utf8");
    const styles = readFileSync(new URL("../app/globals.css", import.meta.url), "utf8");

    expect(hudModel).toContain("lowVolumeStrongBreadth");
    expect(hudModel).toContain('tone: lowVolumeStrongBreadth\n        ? "warn"');
    expect(styles).toContain(".hud-kpi.tone-warn");
    expect(styles).toContain(".market-heat-kpi.warn");
  });

  it("keeps the ladder and hot money in section navigation (2026-12-09 Wave 2)", () => {
    const dashboard = readFileSync(new URL("../components/MarketHeatDashboard.tsx", import.meta.url), "utf8");
    const nav = readFileSync(new URL("../components/market-heat/MarketSectionNav.tsx", import.meta.url), "utf8");

    expect(nav).toContain('["hot-money", "龙虎榜"]');
    expect(nav).not.toContain('href="/intraday"');
    expect(nav).not.toContain("盘中节奏");
    expect(dashboard).not.toContain('  "intraday-rhythm",');
    expect(dashboard).toContain('"rotation-monitor",');
    expect(nav).toContain('["market-leaders", "梯队图谱"]');
    expect(nav).not.toContain('<a href="#sector-radar-evidence">');
    expect(dashboard).toContain('"market-leaders",');
  });

  it("expands technology and defense into intraday flow subgroups", () => {
    const source = readFileSync(new URL("../components/intraday/IntradayStateBand.tsx", import.meta.url), "utf8");

    expect(source).toContain("campEntry.subgroups");
    expect(source).toContain("intraday-camp-subgroup");
  });

  it("keeps the continuous-session baseline separate from auction data (no dead auction glue)", () => {
    const source = readFileSync(new URL("../components/intraday/IntradayStateBand.tsx", import.meta.url), "utf8");

    // 2026-08-21 审查：_attach_auction_cues 后端死链已删，前端不可达分支一并清理。
    // 竞价信息只在 09:25 独立竞价卡展示；连续资金各时点一律「本段」口径
    // （2026-08-30 时间线表格的「阵营本段资金」重复列已删——顶部阵营行+迷你图
    // 已覆盖同一数据，这里锁表格头的「本段」口径即可）
    expect(source).toContain("本段资金走强");
    // 2026-10-15 节奏带开盘锚修复：首段标注不再锁死 09:35（V1 网格），
    // 换成网格无关的「首个无上一锚」判定
    expect(source).toContain("开盘首段 · 开盘起累计");
    expect(source).not.toContain("cue_basis === \"auction\"");
    expect(source).not.toContain("isOpeningBaseline");
    expect(source).not.toContain("开盘基准 · 不与竞价混算");
    expect(source).not.toContain("本段资金待下一时点");
  });

  it("shows grouped rotation evidence before the fixed direction details", () => {
    const source = readFileSync(new URL("../components/market-heat/TechnologyFlowPanel.tsx", import.meta.url), "utf8");
    const radar = readFileSync(new URL("../components/SectorMainlineRadar.tsx", import.meta.url), "utf8");
    const dashboard = readFileSync(new URL("../components/MarketHeatDashboard.tsx", import.meta.url), "utf8");

    expect(source).not.toContain("行业资金热力 · 九类七日");
    expect(source).not.toContain('aria-label="九类核心行业七日资金轮动"');
    expect(source).not.toContain("displayIndustryDates");
    // 2026-11-03 九类合并：camp_distribution 本由 core_industry_rotation 派生，雷达
    // 「Tushare 九类七日交叉验证」与阵营分布同数双显——收敛到风格轮动阵营行一份
    expect(radar).not.toContain("Tushare 行业口径 · 九类七日交叉验证");
    expect(radar).not.toContain("TushareIndustryCrossCheck");
    expect(dashboard).not.toContain("industryRotation=");
    expect(source).toContain("<IndustryDrilldown group={group} />");
    expect(source).toContain("industryRankText(group)");
    // 2026-12-10 进化审「去壳留核」：风格轮动面板只留九类行业资金去向一份（九类阵营分布 + 组内细分）
    expect(source).toContain("九类行业资金去向 · 互斥全A口径");
    expect(source).toContain("资金阵营分布");
    expect(source).toContain('aria-label="九类资金阵营分布"');
    // 今日热点线已删（2026-08-30 R2）：与板块明细表消费同一份
    // direct_sector_funds.items，top5 概念板的名称+净额+状态在下方全量表逐行
    // 重现，同屏双显
    expect(dashboard).not.toContain("<HotConceptLines");
    expect(existsSync(new URL("../components/market-heat/HotConceptLines.tsx", import.meta.url))).toBe(false);
    // 2026-12-10 卸载项：多向监测标题、20日强度曲线（ECharts/状态色带）、评分摘要五格、双篮子与 ETF 注记
    expect(source).not.toContain("风格轮动 · 多向监测");
    expect(source).not.toContain("20日风格强度曲线");
    expect(source).not.toContain("stateBands");
    expect(source).not.toContain("rotation-baskets");
    expect(source).not.toContain("科技初步占优");
    expect(source).not.toContain("价值篮子");
    expect(source).not.toContain("风险偏好指数管仓位");
    expect(source).not.toContain("风格差值");
    expect(source).not.toContain("标准化强度");
    expect(source).not.toContain("切换频率");
    // 风格引擎验收卡（style-audit）随 2026-10-11 总览精简 R5 退出日常盘面：
    // 历史命中率/逐笔验收不再出现在总览，后端 API 与 client 保留
    expect(source).not.toContain("style-audit-card");
    // 盘中阵营行随 2026-11-03 总览全收盘口径删除
    expect(source).not.toContain("rotation-basket-intraday");
    expect(source).not.toContain("ETF验证");
    expect(source).not.toContain("ETF只作辅助确认，不决定风格状态；价值篮子≠避险，仓位看风险偏好指数。");
    // 2026-10-15 风格面板升级：防守→价值侧命名，第三出口分流退役（确认条件从未触发、groups 前端不渲染）
    expect(source).not.toContain("防守篮子");
    expect(source).not.toContain("防守强度");
    expect(source).not.toContain("第三出口分流");
    // 「防守组成·行业口径表」早在 2026-08-22 删除：旧断言 toContain 只是撞上了组件注释里的
    // 同名说明（意外通过），2026-12-10 去壳后注释一并清掉，此处改为锁定其确实不在
    expect(source).not.toContain("防守组成");
    expect(source).not.toContain("相对赢家");
    expect(source).not.toContain("科技进攻 vs 防守风格");
    expect(source).not.toContain("科技 vs 防守 · 7日资金跷跷板");
    // 科技五链/防守三组表已删（2026-08-26 M2）：与九类七日同源、科技侧4/5单成员
    // 空转、ETF列与篮子卡重复——链级数字看九类下钻，ETF验证看篮子卡
    expect(source).not.toContain("groupTable(");
    expect(source).not.toContain("rotation-group-row");
    expect(source).not.toContain("toggleGroup");
    expect(source).not.toContain("members.map(memberRow)");
    expect(source).not.toContain("科技五链");
    expect(source).not.toContain("防守三组");
    expect(source).not.toContain('className="rotation-evidence-drawer"');
    expect(source).not.toContain("科技六方向原始证据");
    expect(source).not.toContain("防守八方向原始证据");
    expect(source).not.toContain("<SectorMainlineRadarDetails");
    expect(radar).toContain("板块资金证据 · 可用性自适应");
    expect(source).not.toContain("第三出口候选");
  });

  it("keeps evidence and screening as a vertical information flow", () => {
    const dashboard = readFileSync(new URL("../components/MarketHeatDashboard.tsx", import.meta.url), "utf8");
    const cockpit = readFileSync(new URL("../components/market-heat/cockpit/OverviewCockpitWorkspace.tsx", import.meta.url), "utf8");
    const rotationIndex = dashboard.indexOf("<TechnologyFlowPanel");
    const cockpitIndex = dashboard.indexOf("<OverviewCockpitWorkspace");
    const hotMoneyIndex = dashboard.indexOf("<HotMoneyPanel");

    expect(dashboard).not.toContain('type EvidenceView = "decision" | "stocks" | "market"');
    expect(dashboard).not.toContain('aria-label="证据与筛选视图"');
    expect(dashboard).not.toContain("<DecisionEvidencePanel");
    // 热点细分面板已并入 SelectedSector（判词下钻成分股），独立面板不再存在
    expect(dashboard).not.toContain("<DetailedBoardExplorer");
    expect(rotationIndex).toBeGreaterThan(-1);
    // 2026-12-09 Wave 2：涨停梯队收编 02 终端工作区 Tab，位于 03 证据区之前；龙虎榜常驻 03 尾部折叠抽屉
    expect(cockpit).toContain("<MarketCoreLadder");
    expect(cockpitIndex).toBeGreaterThan(-1);
    expect(cockpitIndex).toBeLessThan(dashboard.indexOf('id="evidence"'));
    expect(hotMoneyIndex).toBeGreaterThan(dashboard.indexOf('id="evidence"'));
    expect(hotMoneyIndex).toBeGreaterThan(dashboard.indexOf("<SectorMainlineRadarDetails"));
  });

  it("hides the standalone repair radar and mixed ledger without disconnecting ETF decision inputs", () => {
    const dashboard = readFileSync(new URL("../components/MarketHeatDashboard.tsx", import.meta.url), "utf8");

    expect(dashboard).not.toContain('import LowPositionEtfPanel from "./market-heat/LowPositionEtfPanel"');
    expect(dashboard).not.toContain("<LowPositionEtfPanel");
    expect(dashboard).not.toContain('"low-repair"');
    // 2026-12-10 进化审：/low-etfs 停拉（判词工作台自带 etf_code/recent_etf_flow_yi，实测 58/58 vs 0 条），
    // 总览不再声明修复雷达资源；buildDecisionItems 第 3 参恒为 null，ETF 入口集合改由 decisionItems 的 etfCode 派生
    expect(dashboard).not.toContain("getLowPositionEtfs");
    expect(dashboard).not.toContain("lowEtf.load");
    expect(dashboard).not.toContain("lowEtf");
    expect(dashboard).toContain("void loadEvidence(data.trade_date)");
    expect(dashboard).toContain("data?.sector_flow_validation || [], technologyFlowData, null, null, workbenchBySector");
    expect(dashboard).toContain("decisionItems.filter((item) => item.etfCode).map((item) => item.sector)");
    expect(dashboard).toContain('navigateToPageAnchor("decision-workbench")');
  });
});
