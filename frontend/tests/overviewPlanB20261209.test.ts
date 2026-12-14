/**
 * 盘面总览方案 B 瘦身回归测试（2026-12-09）：
 * 1. BalanceBubbles 补「承」角标（isDipAbsorption，承接原价格×主力左上象限语义），DecisionWorkbench 收口为单核多空制衡；
 * 2. DataTrustBar 零渲染期读钟（防静态预渲染水合偏移）+ 并入 SchedulerTrustChip 同行展示；
 * 3. VerdictHeroStrip 内联风险锚点与明日只验证三件事；
 * 4. MarketCoreLadder 同源派生断板高危条（showHighRiskStrip=false 时不渲染，保护盘中页）；
 * 5. MainlineBattleMap 非主升日自动折叠为单行紧凑摘要，主升/确认日自动展开；
 * 6. VerificationMatrixPanel 异常优先：默认折叠大批量「存疑」行，保留「反证/成立」与汇总；
 * 7. MarketHeatDashboard 移除空转 loadSectorRadar 与 opening-dashboard，03 联动/主力资金/ETF份额/龙虎榜全部真懒加载。
 */
import { readFileSync } from "node:fs";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { act, create, type ReactTestRenderer } from "react-test-renderer";
import { describe, expect, it } from "vitest";
import {
  buildBalanceBubbles,
  isDipAbsorption,
  isPriceFlowDivergence,
} from "@/components/market-heat/balance/balanceModel";
import DataTrustBar from "@/components/market-heat/DataTrustBar";
import type { DecisionItem } from "@/components/market-heat/shared";
import VerdictHeroStrip from "@/components/market-heat/VerdictHeroStrip";
import MarketCoreLadder from "@/components/market-heat/MarketCoreLadder";
import MainlineBattleMap from "@/components/market-heat/MainlineBattleMap";
import VerificationMatrixPanel from "@/components/market-heat/evidence/VerificationMatrixPanel";
import type { MainlineBattleCard } from "@/components/market-heat/mainlineBattleModel";
import type {
  MarketLimitStock,
  MarketOverview,
  MarketVerdictResponse,
  SectorBalanceTimelineItem,
  VerificationMatrixResponse,
} from "@/types";

describe("方案 B · 1. 多空制衡「承」角标（跌中主动承接）", () => {
  it("isDipAbsorption 与 isPriceFlowDivergence 对偶且互斥", () => {
    expect(isDipAbsorption(-0.8, 5.2, 1.8)).toBe(true);
    expect(isDipAbsorption(-0.6, 1.5, 1.5)).toBe(true);
    expect(isDipAbsorption(-0.2, 5.0, 2.0)).toBe(false);
    expect(isDipAbsorption(0.8, 5.0, 2.0)).toBe(false);
    expect(isDipAbsorption(null, 5.0, 2.0)).toBe(false);
    expect(isPriceFlowDivergence(-0.8, 5.2, 1.8)).toBe(false);
    expect(isPriceFlowDivergence(1.2, -5.2, -1.8)).toBe(true);
    expect(isDipAbsorption(1.2, -5.2, -1.8)).toBe(false);
  });

  it("buildBalanceBubbles 正确标记 isAbsorbing 并在行情缺档时 fail-closed", () => {
    const item = (overrides: Partial<SectorBalanceTimelineItem>): SectorBalanceTimelineItem => ({
      sector: "电力",
      sector_display: "电力",
      board_code: "BK0428",
      board_kind: "industry",
      side: "defense",
      taxonomy_level: "root",
      parent_sector: null,
      is_dynamic: false,
      is_broad_concept: false,
      pct_chg: -0.9,
      today_net_yi: 6.4,
      flow_rate_pct: 2.1,
      amount_yi: 300,
      up_ratio: 42,
      peak_pct: 0.2,
      peak_time: "09:40",
      pullback_pct: 1.1,
      peak_net_yi: 7.0,
      flow_giveback_yi: 0.6,
      ...overrides,
    });

    const normal = buildBalanceBubbles({
      frameItems: [
        item({ sector: "电力", pct_chg: -0.9, today_net_yi: 6.4, flow_rate_pct: 2.1 }),
        item({ sector: "消费", board_code: "BK0438", pct_chg: 1.4, today_net_yi: -8.5, flow_rate_pct: -2.0 }),
      ],
      decisionItems: [],
      visibleItems: [],
      group: "all",
      scope: "pure_industry",
      sizeMode: "amount",
      colorMode: "pct_chg",
    });
    expect(normal.bubbles[0].isAbsorbing).toBe(true);
    expect(normal.bubbles[0].isDivergent).toBe(false);
    expect(normal.bubbles[1].isAbsorbing).toBe(false);
    expect(normal.bubbles[1].isDivergent).toBe(true);

    const degraded = buildBalanceBubbles({
      frameItems: [item({ pct_chg: null, today_net_yi: 6.4 })],
      decisionItems: [],
      visibleItems: [],
      group: "all",
      scope: "pure_industry",
      sizeMode: "amount",
      colorMode: "pct_chg",
      quoteDegraded: true,
    });
    expect(degraded.bubbles[0].isAbsorbing).toBe(false);
  });

  it("canvas 与图例接线完整：承角标与背角标成对呈现", () => {
    const canvas = readFileSync(new URL("../components/market-heat/balance/balanceCanvas.ts", import.meta.url), "utf8");
    const ui = readFileSync(new URL("../components/market-heat/balance/BalanceBubbles.tsx", import.meta.url), "utf8");
    expect(canvas).toContain("d.isAbsorbing");
    expect(canvas).toContain('isDiv ? "背" : "承"');
    expect(ui).toContain("跌中主动承接");
    expect(ui).toContain("balance-legend-abs");
  });
});

describe("方案 B · 2. DataTrustBar 零渲染期读钟 + 合并调度芯片", () => {
  it("渲染期不直接调用 dayjs()，通过 useEffect 落定今日日期，并同行渲染 schedulerChip", () => {
    const src = readFileSync(new URL("../components/market-heat/DataTrustBar.tsx", import.meta.url), "utf8");
    expect(src).not.toContain("const now = dayjs()");
    expect(src).toContain('const [today, setToday] = useState("")');

    const html = renderToStaticMarkup(createElement(DataTrustBar, {
      data: { trade_date: "2026-12-08", generated_at: "2026-12-08T15:10:00+08:00" } as MarketOverview,
      items: [],
      deferred: true,
      technologyData: null,
      lowEtfData: null,
      technologyLoading: false,
      lowEtfLoading: false,
      technologyError: "",
      lowEtfError: "",
      schedulerChip: createElement("span", { "data-testid": "chip" }, "调度 5 链在线"),
    }));
    expect(html).toContain("调度 5 链在线");
    expect(html).toContain("data-trust-scheduler");
  });

  it("P0-1：ETF 整档缺不再算「存在缺口」（中性待清算），硬故障走行内告警而非自动撑开详情", () => {
    const etfMissing = {
      directFundItem: { state: "ready" },
      largeOrderNetYi: 1,
      largeOrderNetRatio: 1,
      sector_etf_count: 1,
      recentEtfFlowYi: null,
    } as unknown as DecisionItem;
    const html = renderToStaticMarkup(createElement(DataTrustBar, {
      data: { trade_date: "2026-12-08", generated_at: "2026-12-08T15:10:00+08:00" } as MarketOverview,
      items: [etfMissing, etfMissing],
      deferred: false,
      technologyData: { trade_date: "2026-12-08" } as never,
      lowEtfData: { trade_date: "2026-12-08" } as never,
      technologyLoading: false,
      lowEtfLoading: false,
      technologyError: "",
      lowEtfError: "",
    }));
    expect(html).toContain("state-ready");
    expect(html).toContain("三源已对齐");
    expect(html).toContain("待清算");
    expect(html).not.toContain("存在缺口");
    expect(html).not.toContain("state-warning");
    // 详情默认不挂载：SSR 输出里不得出现详情面板本体（按钮的 aria-controls 只引用 id，不算挂载）
    expect(html).not.toContain('id="data-trust-details"');
    // 详情底部的注记不随首屏渲染；覆盖区胶囊只以 title 提示（不计入今日判定）
    expect(html).not.toContain('class="data-trust-note');
    expect(html).toContain('title="ETF份额晚间清算中，不计入今日判定"');
  });

  it("P0-1：详情浮层不再自动展开，样式改为不推挤 HUD 的轻量浮层", () => {
    const src = readFileSync(new URL("../components/market-heat/DataTrustBar.tsx", import.meta.url), "utf8");
    const styles = readFileSync(new URL("../app/globals.css", import.meta.url), "utf8");
    expect(src).not.toContain("setDetailsOpen(true)");
    expect(src).toContain("data-trust-inline-alert");
    expect(src).not.toContain("etfSourceError");
    expect(styles).toContain(".data-trust-line { min-height: 34px;");
    expect(styles).toContain("padding: 3px 8px;");
    expect(styles).toMatch(/\.data-trust-bar \{\s*position: relative;/);
    expect(styles).toContain("top: calc(100% + 4px); left: 0; right: 0; z-index: 30;");
    expect(styles).toContain("box-shadow: 0 8px 24px rgba(15, 23, 42, 0.12);");
    expect(styles).toContain("border: 1px solid #d5dce1; border-radius: 6px;");
    expect(styles).toMatch(/\.data-trust-details \{[^}]*grid-template-columns: minmax\(0, 1fr\);[^}]*align-items: start;/);
    expect(styles).not.toContain("minmax(460px, 1.1fr)");
    // 移动端回落流式展开：该规则必须落在 820px 媒体块内（块开于规则之前、其间无别的 @media）
    const ruleIndex = styles.indexOf(".data-trust-details { position: static;");
    expect(ruleIndex).toBeGreaterThan(-1);
    const mediaIndex = styles.lastIndexOf("@media (max-width: 820px)", ruleIndex);
    expect(mediaIndex).toBeGreaterThan(-1);
    expect(styles.indexOf("@media", mediaIndex + 7)).toBe(styles.indexOf("@media", ruleIndex));
  });
});

describe("方案 B · 3. VerdictHeroStrip 内联风险锚点与明日验证", () => {
  it("在判词卡底栏直接渲染风险锚点与明日只验证三件事", () => {
    const verdict = {
      trade_date: "2026-12-08",
      phase: "ferment",
      phase_label: "发酵",
      streak: 2,
      title: "发酵窗口",
      action: "围绕强势主线择强试仓",
      avoid: "不追缩量脉冲杂毛",
      effective_permission: "trial",
      permission_gates: [],
      unlock_conditions: [],
      transition_stats: [],
      posture_stats: [],
      up_ratio: 85,
      down_ratio: 15,
      summary: "摘要",
      scope: "范围",
      posture: "trial",
      regime: { phase: "修复期", transition: "阶段延续" },
      stats_note: "",
    } as unknown as MarketVerdictResponse;
    const html = renderToStaticMarkup(createElement(VerdictHeroStrip, {
      verdict,
      readout: {
        verdict: "偏强",
        scope: "全市场",
        riskNames: ["跌停甲", "跌停乙"],
        verification: "1. 看连板高度；2. 看主线承接；3. 看跌停收敛",
        repairFailed: false,
      } as never,
    }));
    expect(html).toContain("风险锚点");
    expect(html).toContain("跌停甲 · 跌停乙");
    expect(html).toContain("明日只验证三件事");
    expect(html).toContain("看连板高度");
  });
});

describe("方案 B · 4. MarketCoreLadder 同源断板高危条", () => {
  const upStocks = [
    {
      ts_code: "002268.SZ",
      symbol: "002268",
      name: "电科网安",
      industry: "软件开发",
      streak: 4,
      turnover_pct: 19.3,
      float_mv_yi: 172.9,
      open_count: 0,
      amount_yi: 32.1,
    },
    {
      ts_code: "002855.SZ",
      symbol: "002855",
      name: "捷荣技术",
      industry: "消费电子",
      streak: 3,
      turnover_pct: 14.5,
      float_mv_yi: 35.5,
      open_count: 5,
      amount_yi: 11.4,
    },
    {
      ts_code: "600000.SH",
      symbol: "600000",
      name: "稳健连板",
      industry: "电力",
      streak: 2,
      turnover_pct: 8.0,
      float_mv_yi: 90,
      open_count: 1,
      amount_yi: 9.0,
    },
  ] as unknown as MarketLimitStock[];

  it("showHighRiskStrip=true 时从 upStocks 同源派生断板高危名单", () => {
    const html = renderToStaticMarkup(createElement(MarketCoreLadder, {
      upStocks,
      downStocks: [],
      brokenStocks: [],
      upTotal: 3,
      downTotal: 0,
      brokenTotal: 0,
      loading: false,
      error: "",
      showHighRiskStrip: true,
    }));
    expect(html).toContain("断板高危 · 2");
    expect(html).toContain("电科网安");
    expect(html).toContain("捷荣技术");
    expect(html).toContain("开板5次");
    expect(html).not.toContain("稳健连板</em>");
  });

  it("showHighRiskStrip 默认 false 不渲染（保护盘中页 LiveCoreLadder 防重复）", () => {
    const html = renderToStaticMarkup(createElement(MarketCoreLadder, {
      upStocks,
      downStocks: [],
      brokenStocks: [],
      upTotal: 3,
      downTotal: 0,
      brokenTotal: 0,
      loading: false,
      error: "",
    }));
    expect(html).not.toContain("core-high-risk-strip");
  });
});

describe("方案 B · 5. MainlineBattleMap 非主升日自动折叠", () => {
  const baseCard: MainlineBattleCard = {
    family: "汽车",
    stage: "brewing",
    stateLabel: "主动回流",
    previousStateLabel: "等待确认",
    previousKnown: true,
    representativeSector: "汽车零部件",
    members: ["汽车零部件"],
    directTodayNetYi: 12.1,
    directFiveDayNetYi: 20.5,
    sectorPct: 3.2,
    breadth: 85,
    score: 70,
    leaders: [],
    riskLeaders: [],
    execTierLabel: null,
    capNote: null,
    invalidationReasons: [],
    degraded: false,
    evidence: "观察回流",
  };

  it("仅含发酵/回流确认观察族（无共振加速主线）时默认压成紧凑一行，不铺开五条泳道", () => {
    const html = renderToStaticMarkup(createElement(MainlineBattleMap, {
      cards: [baseCard, { ...baseCard, family: "半导体", stage: "confirming", stateLabel: "主动回流" }],
      loading: false,
      error: "",
      selectedSector: "",
      onSelectSector: () => {},
    }));
    expect(html).toContain("今日无确认/加速主线，沙盘已自动折叠");
    expect(html).toContain("展开沙盘（2组）");
    expect(html).not.toContain("mainline-battle-lanes");
  });

  it("存在共振加速主线（accelerating）时自动展开全量泳道", () => {
    const html = renderToStaticMarkup(createElement(MainlineBattleMap, {
      cards: [{ ...baseCard, stage: "accelerating", stateLabel: "共振确认" }],
      loading: false,
      error: "",
      selectedSector: "",
      onSelectSector: () => {},
    }));
    expect(html).toContain("mainline-battle-lanes");
    expect(html).toContain("收起沙盘");
  });
});

describe("方案 B · 6. VerificationMatrixPanel 异常优先默认折叠存疑行", () => {
  const mkRow = (
    code: string,
    sector: string,
    verdict: "成立" | "存疑" | "反证",
  ): VerificationMatrixResponse["rows"][number] => ({
    board_code: code,
    sector,
    camp_key: "technology",
    decision_state: "reflow",
    decision_label: "主动回流",
    exec_tier: 1,
    score_pctile: 65,
    verdict,
    note: "测试注记",
    layers: {
      style: { status: "support", basis: "科技偏强" },
      board: { status: "support", basis: "净流入" },
      stock: { status: "missing", basis: "无逐股档" },
      data: { status: "support", basis: "源齐备" },
    },
  });

  it("全为存疑时不铺长表，仅显汇总与展开按钮", () => {
    const data: VerificationMatrixResponse = {
      trade_date: "2026-12-08",
      available: true,
      rule_version: "2026-11-04",
      source_dates: { workbench: "2026-12-08", radar: "2026-12-08", camp: "2026-12-08", stock_archive: null },
      warnings: [],
      anomalies: [],
      rows: [mkRow("BK01", "半导体", "存疑"), mkRow("BK02", "软件", "存疑")],
    };
    const html = renderToStaticMarkup(createElement(VerificationMatrixPanel, {
      data,
      loading: false,
      error: "",
    }));
    expect(html).toContain("三层存疑 2");
    expect(html).toContain("展开全部 2 项三层存疑");
    expect(html).not.toContain("vm-table");
  });

  it("存在反证或成立时立即展示异常表，同时折叠存疑项", () => {
    const data: VerificationMatrixResponse = {
      trade_date: "2026-12-08",
      available: true,
      rule_version: "2026-11-04",
      source_dates: { workbench: "2026-12-08", radar: "2026-12-08", camp: "2026-12-08", stock_archive: null },
      warnings: [],
      anomalies: [],
      rows: [mkRow("BK01", "半导体", "反证"), mkRow("BK02", "软件", "存疑")],
    };
    const html = renderToStaticMarkup(createElement(VerificationMatrixPanel, {
      data,
      loading: false,
      error: "",
    }));
    expect(html).toContain("vm-table");
    expect(html).toContain("半导体");
    expect(html).not.toContain(">软件<");
    expect(html).toContain("展开全部 1 项三层存疑");
  });
});

describe("方案 B · 7. MarketHeatDashboard 零僵尸请求与真懒加载守卫", () => {
  const dashboard = readFileSync(new URL("../components/MarketHeatDashboard.tsx", import.meta.url), "utf8");

  it("移除空转 loadSectorRadar 与 opening-dashboard，03 三大参考面板与联动均走真懒加载", () => {
    expect(dashboard).not.toContain("loadSectorRadar");
    expect(dashboard).not.toContain("getSectorMainlineRadar");
    expect(dashboard).not.toContain("getOpeningDashboard");
    expect(dashboard).toContain("useLinkageFundRadar(date, evidenceActivated)");
    expect(dashboard).toContain("schedulerChip={<SchedulerTrustChip />}");
    expect(dashboard).toContain("{evidenceActivated && mainFundFlowOpen && (");
    expect(dashboard).toContain("{evidenceActivated && etfShareOpen && (");
    expect(dashboard).toContain("{evidenceActivated && hotMoneyOpen && (");
    expect(dashboard).toContain("const [mainFundFlowOpen, setMainFundFlowOpen] = useState(true);");
    expect(dashboard).toContain("const [etfShareOpen, setEtfShareOpen] = useState(true);");
    expect(dashboard).toContain("const [hotMoneyOpen, setHotMoneyOpen] = useState(true);");
    // 2026-12-09：01 首屏撤掉第 7 格「宽基ETF资金」KPI（恢复整齐 6 列单行），宽基归 03 折叠区 ETF 份额复盘
    expect(dashboard).not.toContain('label="宽基ETF资金"');
    expect(dashboard).not.toContain("buildBroadEtfKpi");
  });

  it("P1-2：三池收敛为单次 limit-pools-bundle 请求，03 懒加载阈值收紧到 120px", () => {
    expect(dashboard).toContain("await getMarketLimitPoolsBundle(tradeDate)");
    expect(dashboard).not.toContain("getMarketLimitPool(");
    expect(dashboard).toContain('useNearViewport<HTMLElement>("120px 0px")');
    // 仍只有一处懒加载门控，且 03 联动继续共享同一激活态
    expect(dashboard.match(/useNearViewport<HTMLElement>/g)?.length).toBe(1);
    expect(dashboard).toContain("useLinkageFundRadar(date, evidenceActivated)");
  });
});

/**
 * 2026-12-10 进化审（方案一）：03 证据区瘦身——02 参与向核验卸载、修复雷达停拉、抽屉内嵌去套娃、
 * 03 选板统一回跳 02。结构锁见 evidenceRelayout / defaultView / marketHeatSync / overviewSimplification，
 * 此处补齐跨组件的行为级守卫。
 */
describe("2026-12-10 进化审 · 03 证据区瘦身收口", () => {
  const dashboard = readFileSync(new URL("../components/MarketHeatDashboard.tsx", import.meta.url), "utf8");
  const read = (path: string) => readFileSync(new URL(path, import.meta.url), "utf8");

  it("DataTrustBar 省略 lowEtf 三件套：只核对「盘面基准 + 板块资金」双源，显示「双源已对齐」，详情不再出现空洞的「修复雷达 --」行", async () => {
    let renderer: ReactTestRenderer | null = null;
    const ready = { directFundItem: { state: "ready" } } as unknown as DecisionItem;
    await act(async () => {
      renderer = create(createElement(DataTrustBar, {
        data: { trade_date: "2026-12-08", generated_at: "2026-12-08T15:10:00+08:00" } as MarketOverview,
        items: [ready],
        deferred: false,
        technologyData: { trade_date: "2026-12-08" } as never,
        technologyLoading: false,
        technologyError: "",
      }));
    });
    const text = () => JSON.stringify(renderer!.toJSON());
    expect(text()).toContain("双源已对齐");
    expect(text()).not.toContain("三源已对齐");
    expect(text()).not.toContain("交易日不一致");
    expect(text()).not.toContain("修复雷达");
    // 点开详情：日期表只剩盘面基准 + 板块资金两行
    await act(async () => {
      renderer!.root.findByProps({ className: "data-trust-toggle" }).props.onClick();
    });
    const detail = text();
    expect(detail).toContain("盘面基准");
    expect(detail).toContain("板块资金");
    expect(detail).not.toContain("修复雷达");
    await act(async () => renderer!.unmount());
    // 总览实际调用点：已不再传 lowEtfData / lowEtfLoading / lowEtfError
    const mount = dashboard.slice(dashboard.indexOf("<DataTrustBar"), dashboard.indexOf("/>", dashboard.indexOf("<DataTrustBar")));
    expect(mount).not.toContain("lowEtfData");
    expect(mount).not.toContain("lowEtfLoading");
    expect(mount).not.toContain("lowEtfError");
  });

  it("03 三个折叠抽屉（主力资金 / ETF 份额 / 龙虎榜）内嵌组件一律 embedded，标题由外层 summary 承接", () => {
    expect(dashboard).toMatch(/<MainFundFlowPanel\s+date=\{data\?\.trade_date \|\| date\}\s+embedded\s/);
    expect(dashboard).toMatch(/<EtfShareReviewPanel\s+date=\{data\?\.trade_date \|\| date\}\s+embedded\s/);
    expect(dashboard).toMatch(/<HotMoneyPanel\s+sectionId=\{undefined\}\s+embedded\s/);
    const embeddedPanels: Array<[string, string]> = [
      ["EtfShareReviewPanel", read("../components/market-heat/today/EtfShareReviewPanel.tsx")],
      ["MainFundFlowPanel", read("../components/market-heat/today/MainFundFlowPanel.tsx")],
      ["HotMoneyPanel", read("../components/market-heat/seats/HotMoneyPanel.tsx")],
    ];
    for (const [name, src] of embeddedPanels) {
      // embedded 默认 false：独立全屏/独立挂载路径（如 HotMoneyView）零视觉变化
      expect(src, name).toContain("embedded = false");
      expect(src, name).toContain("is-embedded");
    }
    // ETF 抽屉改名与副标
    expect(dashboard).toContain("<h2>ETF 份额复盘 · 宽基与主题申赎</h2>");
    expect(dashboard).toContain("<p>T+1 交易所/Tushare 份额口径 · 只展示、不入闸 · 滚到本区自动加载（可折叠）</p>");
    expect(dashboard).not.toContain("汇金指数与主题份额");
    // 内层宽基区块去锚定改名 + 诚实披露（as_of 本身即「2025年报」，不得再渲染成「2025 年报样本（2025年报）」）
    const etfPanel = embeddedPanels[0][1];
    expect(etfPanel).toContain("<h3>核心宽基 ETF 份额 · 20只代表篮子</h3>");
    expect(etfPanel).not.toContain("国家队宽基");
    expect(etfPanel).toContain("篮子沿用 {data.huijin.as_of} 样本，为全市场投资者合计申赎，不代表单一机构交易。");
    expect(etfPanel).not.toContain("2025 年报样本（{data.huijin.as_of}）");
    // P0 锚点 + P1 剔除口径 + 来源说明
    expect(etfPanel).toContain("huijinSummary(data.huijin, data.trade_date)");
    expect(etfPanel).toContain("当日剔除 {excludedToday} 条假跳变");
    expect(etfPanel).toContain("区间累计 ${excludedTotal} 条");
    expect(etfPanel).toContain("Tushare fund_share / 沪深交易所官网口径");
    expect(embeddedPanels[1][1]).toContain('"main-fund-panel is-embedded"');
    expect(embeddedPanels[2][1]).toContain('"hot-money-panel is-embedded"');
  });

  it("03 选板统一回跳 02：选中 + 分组复位「全部」+ 多空制衡 Tab + 滚到终端工作区，雷达与龙虎榜共用", () => {
    const start = dashboard.indexOf("const handleSelectSectorFromEvidence = useCallback");
    const handler = dashboard.slice(start, dashboard.indexOf("}, []);", start));
    expect(handler).toContain("setSelectedSector(sector);");
    expect(handler).toContain('setGroup("all");');
    expect(handler).toContain('setCockpitTab("balance");');
    expect(handler).toContain('navigateToPageAnchor("decision-workbench");');
    // 雷达明细（板块名/观察/异动芯片）与龙虎榜（主线√徽标）共用同一回调
    expect(dashboard.match(/onSelectSector=\{handleSelectSectorFromEvidence\}/g)).toHaveLength(2);
    expect(dashboard).toContain("onObserveSector={handleSelectSectorFromEvidence}");
    expect(dashboard).toContain("onOpenEtf={openRadarEtf}");
    expect(dashboard).toContain("handleSelectSectorFromEvidence(item.sector)");
    // 03 区内不再有「只写 selectedSector」的半截回调（02 工作区内部的行点击不在此列，也不该复位分组）
    const evidence = dashboard.slice(dashboard.indexOf('id="evidence"'));
    expect(evidence).not.toContain("onSelectSector={setSelectedSector}");
    // 同文件其余跨区点名看板入口（领涨 / 01 HUD 选板 / 深链 prop）同样复位分组，免得检查器被分组过滤成空壳
    expect(dashboard.match(/setGroup\("all"\);/g)).toHaveLength(4);
    // 领涨按钮原有直达 / 动态板回落逻辑不动
    expect(dashboard).toContain('navigateToPageAnchor("sector-radar-evidence");');
    expect(dashboard).toContain('navigateToPageAnchor("decision-sector-detail");');
  });
});
