/**
 * 2026-12-10 进化审（方案一）行为级回归：盘面总览 03 证据区瘦身 + ETF 份额复盘 P0/P1。
 *
 * 分工：结构锁见 evidenceRelayout / defaultView / marketHeatSync / overviewSimplification /
 * overviewPlanB20261209；纯函数见 sectorRadarModel / etfShareReviewModel。本文件只做「真渲染」验证：
 * 1. 02 未覆盖异动并入雷达明细抽屉：summary 胶囊 / 筛选页签 / 快捷芯片条 → 点击回跳 onSelectSector；
 *    切到异动页签后出异动板块表（跨阵营单表），快捷条让位；
 * 2. ETF 份额复盘 stale 回落：加仓指数 / 份额 / 金额三读数取自同一锚点并标注日期，
 *    不再出现「横幅写 12-08、指数有值、份额却缺档」的自相矛盾；embedded 不渲染 <h2>；
 * 3. 03 三个折叠抽屉内嵌组件（主力资金 / 龙虎榜 / 九类行业资金去向）embedded 与独立挂载双形态。
 */
import React from "react";
import { act, create, type ReactTestRenderer, type ReactTestInstance } from "react-test-renderer";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, describe, expect, it, vi } from "vitest";
import { SectorMainlineRadarDetails } from "@/components/SectorMainlineRadar";
import EtfShareReviewPanel from "@/components/market-heat/today/EtfShareReviewPanel";
import MainFundFlowPanel from "@/components/market-heat/today/MainFundFlowPanel";
import HotMoneyPanel from "@/components/market-heat/seats/HotMoneyPanel";
import TechnologyFlowPanel from "@/components/market-heat/TechnologyFlowPanel";
import * as api from "@/lib/api";
import type { DirectSectorFundItem, DirectSectorFundSnapshot, EtfShareReviewResponse } from "@/types";

vi.mock("next/dynamic", () => ({ default: () => () => null }));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn() }), redirect: vi.fn() }));
vi.mock("@/lib/echartsCore", () => ({ default: {}, CHART_THEME: "gpgzt" }));
vi.mock("@/lib/api", () => ({
  getEtfShareReview: vi.fn(),
  getMainFundFlow: vi.fn(),
  getTrackedSeats: vi.fn(),
  addReviewPoolItem: vi.fn(),
}));

/** 递归取渲染树文本（ReactTestInstance / JSON 节点 / 字符串数组通吃） */
function textOf(node: unknown): string {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(textOf).join("");
  if (typeof node === "object" && "children" in (node as { children?: unknown })) {
    return textOf((node as { children?: unknown }).children);
  }
  return "";
}

let tree: ReactTestRenderer | null = null;

async function mount(element: React.ReactElement): Promise<ReactTestRenderer> {
  // act 非泛型（只回 Promise<undefined>）：实例经闭包带出，再以抛错收窄成非空类型，
  // 避免 null 流进各用例的回调参数类型
  let created: ReactTestRenderer | null = null;
  await act(async () => {
    created = create(element);
  });
  if (!created) throw new Error("react-test-renderer 未完成挂载");
  tree = created;
  return created;
}

async function click(node: ReactTestInstance) {
  await act(async () => {
    node.props.onClick();
  });
}

const buttonsWithText = (root: ReactTestInstance, label: string) => root
  .findAll((node) => node.type === "button" && textOf(node.children) === label);

afterEach(async () => {
  vi.clearAllMocks();
  if (tree) {
    const current = tree;
    tree = null;
    await act(async () => current.unmount());
  }
});

// ---------------- 1. 02 未覆盖异动并入雷达明细抽屉 ----------------

const radarItem = (sector: string, boardCode: string, overrides: Partial<DirectSectorFundItem> = {}): DirectSectorFundItem => ({
  sector,
  side: "technology",
  cluster: "测试簇",
  conclusion: "测试结论",
  board_code: boardCode,
  board_name: sector,
  board_kind: "theme",
  today_net_yi: 10,
  five_day_net_yi: 20,
  ten_day_net_yi: 30,
  pct_chg: 2,
  amount_yi: 100,
  turnover_pct: 6,
  up: 8,
  down: 2,
  flat: 0,
  up_ratio: 80,
  state: "active_reflow",
  state_label: "主动回流",
  is_dynamic: true,
  flow_rate_pct: 10,
  flow_delta_yi: 2,
  score: 80,
  lifecycle: "launch",
  lifecycle_label: "启动",
  is_new_entry: true,
  score_pctile: 70,
  consecutive_days: 1,
  ...overrides,
} as DirectSectorFundItem);

const anomalySnapshot = {
  trade_date: "2026-12-08",
  status: "ready",
  items: [
    // 异动甲：分位 96、当日净流入、连续 3 日，且 02 判词为观望 → 未覆盖异动
    radarItem("异动甲", "BK9001", { score_pctile: 96, today_net_yi: 25.5, five_day_net_yi: 40, consecutive_days: 3 }),
    // 异动乙：分位 90、当日净流入、连续 2 日（5 日为负），无判词 → 未覆盖异动；属防守阵营
    radarItem("异动乙", "BK9002", { side: "defense", score_pctile: 90, today_net_yi: 12, five_day_net_yi: -5, consecutive_days: 2 }),
    // 主线丙：分位 99 但 02 判词为主线（参与向）→ 已被 02 覆盖，不算异动
    radarItem("主线丙", "BK9003", { score_pctile: 99, today_net_yi: 60, consecutive_days: 5 }),
    // 弱势丁：分位 60 不达门槛，只在普通阵营表里出现
    radarItem("弱势丁", "BK9004", { score_pctile: 60, today_net_yi: -1 }),
  ],
  radar: {},
} as unknown as DirectSectorFundSnapshot;

describe("02 未覆盖异动并入板块资金核验明细抽屉", () => {
  it("默认视角：summary 胶囊提示 + 筛选页签计数 + 工具栏下快捷芯片条，点击芯片回跳 onSelectSector", async () => {
    const onSelectSector = vi.fn();
    const renderer = await mount(React.createElement(SectorMainlineRadarDetails, {
      snapshot: anomalySnapshot,
      sourceRouting: [],
      workbench: {
        异动甲: { decision_state: "watch", decision_label: "观望" },
        主线丙: { decision_state: "mainline", decision_label: "共振确认" },
      } as never,
      onSelectSector,
    }));
    const text = () => textOf(renderer.toJSON());

    expect(text()).toContain("含 2 个02未覆盖异动");
    expect(text()).toContain("02 未覆盖异动 (2)");
    expect(text()).toContain("九类行业看上方九类行业资金去向");
    // 普通阵营表照常（主线丙、弱势丁仍在各自的阵营表里）
    expect(text()).toContain("主线丙");
    expect(text()).toContain("弱势丁");

    const chips = renderer.root.findAll((node) => node.type === "button" && node.props.className === "radar-anomaly-chip");
    expect(chips.map((chip) => textOf(chip.children))).toEqual(["异动甲分位 96", "异动乙分位 90"]);
    expect(chips[0].props.title).toBe("02 未覆盖异动：分位 96 · 当日 +25.5亿 · 连续 3 日 · 点击回 02 查看");
    expect(chips[1].props.title).toBe("02 未覆盖异动：分位 90 · 当日 +12.0亿 · 连续 2 日 · 点击回 02 查看");

    await click(chips[0]);
    expect(onSelectSector).toHaveBeenCalledTimes(1);
    expect(onSelectSector).toHaveBeenCalledWith("异动甲");
  });

  it("切到「02 未覆盖异动」页签：出跨阵营异动板块表（仅未被 02 覆盖的两板），快捷条让位；行内「观察」走 onObserveSector", async () => {
    const onSelectSector = vi.fn();
    // 「观察」与「点板块名」是组件 API 上两个独立入口（Dashboard 把两者都接到同一统一回调）：分别锁定
    const onObserveSector = vi.fn();
    const renderer = await mount(React.createElement(SectorMainlineRadarDetails, {
      snapshot: anomalySnapshot,
      sourceRouting: [],
      workbench: { 主线丙: { decision_state: "mainline", decision_label: "共振确认" } } as never,
      onSelectSector,
      onObserveSector,
    }));
    const tabs = renderer.root.findAll((node) => node.type === "button" && String(node.props.className).includes("radar-anomaly-tab"));
    expect(tabs).toHaveLength(1);
    expect(textOf(tabs[0].children)).toBe("02 未覆盖异动 (2)");
    expect(tabs[0].props["aria-selected"]).toBe(false);

    await click(tabs[0]);
    expect(tabs[0].props["aria-selected"]).toBe(true);

    // 快捷条只在非异动视角出现
    expect(renderer.root.findAll((node) => node.props?.className === "radar-anomaly-strip")).toHaveLength(0);
    // 异动板块表：跨阵营单表铺满，只含未被 02 覆盖的异动板
    const anomalyTable = renderer.root.findAll((node) => node.type === "div" && node.props.className === "direct-fund-side anomalies");
    expect(anomalyTable).toHaveLength(1);
    const tableText = textOf(anomalyTable[0].children);
    expect(tableText).toContain("02 未覆盖异动");
    expect(tableText).toContain("2 个板块");
    expect(tableText).toContain("异动甲");
    expect(tableText).toContain("异动乙");
    expect(tableText).not.toContain("主线丙");
    expect(tableText).not.toContain("弱势丁");
    // 七列明细表头与普通阵营表同一套（强度/主动资金/边际变化/价格广度/六态/动作）
    expect(tableText).toContain("方向 / 阶段");
    expect(tableText).toContain("主动资金");
    expect(tableText).toContain("六态（个股档缺失）");

    const observeButtons = buttonsWithText(renderer.root, "观察");
    expect(observeButtons).toHaveLength(2);
    await click(observeButtons[1]);
    expect(onObserveSector).toHaveBeenCalledTimes(1);
    expect(onObserveSector).toHaveBeenCalledWith("异动乙");
    expect(onSelectSector).not.toHaveBeenCalled();

    // 异动表里的板块名按钮走 onSelectSector
    const sectorButtons = renderer.root.findAll((node) => node.type === "button" && node.props.className === "market-heat-sector-button");
    expect(sectorButtons.map((button) => textOf(button.children))).toEqual(["异动甲", "异动乙"]);
    await click(sectorButtons[0]);
    expect(onSelectSector).toHaveBeenCalledTimes(1);
    expect(onSelectSector).toHaveBeenCalledWith("异动甲");
    expect(onObserveSector).toHaveBeenCalledTimes(1);
  });

  it("无异动时不显示胶囊与快捷条；页签计数为 0，点进去是明确的空态而非空表", async () => {
    const renderer = await mount(React.createElement(SectorMainlineRadarDetails, {
      snapshot: { ...anomalySnapshot, items: [anomalySnapshot.items[2], anomalySnapshot.items[3]] } as DirectSectorFundSnapshot,
      sourceRouting: [],
      workbench: { 主线丙: { decision_state: "mainline", decision_label: "共振确认" } } as never,
    }));
    const text = () => textOf(renderer.toJSON());
    expect(text()).not.toContain("个02未覆盖异动");
    expect(text()).toContain("02 未覆盖异动 (0)");
    expect(renderer.root.findAll((node) => node.props?.className === "radar-anomaly-chip")).toHaveLength(0);

    await click(buttonsWithText(renderer.root, "02 未覆盖异动 (0)")[0]);
    expect(text()).toContain("今日无 02 未覆盖异动");
    expect(renderer.root.findAll((node) => node.props?.className === "direct-fund-side anomalies")).toHaveLength(0);
  });
});

// ---------------- 2. ETF 份额复盘 P0/P1 ----------------

/** stale 回落：请求 12-09 当日未就绪，series 末点是 12-09 的全 null 占位，最新完整日为 12-08 */
const staleReview: EtfShareReviewResponse = {
  status: "partial",
  trade_date: "20261208",
  requested_date: "20261209",
  stale: true,
  gaps: ["20261209"],
  coverage: { mapped_amount_pct: 81.5, unmapped_count: 3 },
  huijin: {
    as_of: "2025年报",
    note: "名单只是历史标签",
    members: [],
    series: [
      { trade_date: "20261205", flow_share_yi: null, flow_amt_yi: null, index_level: 74.2 },
      { trade_date: "20261208", flow_share_yi: 3.4, flow_amt_yi: 11.2, index_level: 75.4 },
      { trade_date: "20261209", flow_share_yi: null, flow_amt_yi: null, index_level: null },
    ],
  },
  themes: { "1d": { inflow: [], outflow: [] }, "5d": null },
  divergence: { status: "ready", threshold_yi: 5, items: [] },
  excluded: { count: 0, today_count: 0, total_count: 7, items: [] },
  source: "tushare_fund_share",
};

describe("ETF 份额复盘 P0/P1（stale 回落）", () => {
  it("P0：横幅日期、加仓指数、份额、金额四处同源——都落在最新完整日 12-08，不再「指数有值、份额缺档」", async () => {
    vi.mocked(api.getEtfShareReview).mockResolvedValue(staleReview);
    const renderer = await mount(React.createElement(EtfShareReviewPanel, { date: "2026-12-09", embedded: true }));
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });

    expect(api.getEtfShareReview).toHaveBeenCalledWith("2026-12-09");
    const text = () => textOf(renderer.toJSON());
    expect(text()).toContain("当日缺档，显示最新完整日 2026-12-08");

    const chips = renderer.root.findAll((node) => node.type === "div" && node.props.className === "etf-share-chips");
    expect(chips).toHaveLength(1);
    const chipRows = chips[0].findAll((node) => node.type === "span").map((row) => textOf(row.children));
    expect(chipRows).toEqual([
      "12-08 加仓指数 75.4",
      "12-08 份额变化 +3.4亿份",
      "12-08 净申赎金额 +11.2亿",
    ]);
    expect(chipRows.join("|")).not.toContain("缺档");
  });

  it("P1：口径栏区分「当日剔除」与「区间累计」；来源写清 Tushare fund_share / 沪深交易所官网口径", async () => {
    vi.mocked(api.getEtfShareReview).mockResolvedValue(staleReview);
    const renderer = await mount(React.createElement(EtfShareReviewPanel, { date: "2026-12-09", embedded: true }));
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
    const text = () => textOf(renderer.toJSON());

    expect(text()).toContain("当日剔除 0 条假跳变 · 区间累计 7 条");
    expect(text()).not.toMatch(/剔除 7 条/);
    expect(text()).toContain("Tushare fund_share / 沪深交易所官网口径");
    // 老接口只回 count（无 today_count/total_count）时仍按当日口径展示，不报错
    expect(text()).toContain("指数映射覆盖 81.5%（按成交额）· 未映射 3 只");
  });

  it("embedded：只留紧凑口径条、不渲染 <h2>；宽基区块去锚定改名且 as_of 不再重复渲染", async () => {
    vi.mocked(api.getEtfShareReview).mockResolvedValue(staleReview);
    const renderer = await mount(React.createElement(EtfShareReviewPanel, { date: "2026-12-09", embedded: true }));
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
    const text = () => textOf(renderer.toJSON());

    expect(renderer.root.findAllByType("h2")).toHaveLength(0);
    expect(text()).toContain("T+1 份额（Tushare fund_share / 沪深交易所官网口径）· 2026-12-08 · 只展示，不入闸");
    expect(text()).toContain("核心宽基 ETF 份额 · 20只代表篮子");
    expect(text()).not.toContain("国家队宽基");
    expect(text()).toContain("篮子沿用 2025年报 样本，为全市场投资者合计申赎，不代表单一机构交易。");
    expect(text()).not.toContain("2025 年报样本（2025年报）");
  });

  it("独立挂载（默认 embedded=false）：外框与 <h2> 标题行照旧，零视觉变化", () => {
    const html = renderToStaticMarkup(React.createElement(EtfShareReviewPanel, { date: "2026-12-09" }));
    expect(html).toContain('class="market-heat-panel etf-share-panel"');
    expect(html).toContain("<h2>ETF 份额复盘 · 按跟踪指数归并</h2>");
    const embedded = renderToStaticMarkup(React.createElement(EtfShareReviewPanel, { date: "2026-12-09", embedded: true }));
    expect(embedded).toContain('class="etf-share-panel is-embedded"');
    expect(embedded).toContain('class="etf-share-meta"');
    expect(embedded).not.toContain("<h2");
  });
});

// ---------------- 3. 03 抽屉内嵌组件 embedded 双形态 ----------------

describe("03 折叠抽屉内嵌组件 embedded 双形态", () => {
  it("全市场主力资金：embedded 只留一行口径说明（截至日期与口径），独立挂载保留 <h2>", () => {
    const embedded = renderToStaticMarkup(React.createElement(MainFundFlowPanel, { date: "2026-12-09", embedded: true }));
    expect(embedded).toContain('class="main-fund-panel is-embedded"');
    expect(embedded).toContain("Tushare 盘后口径（主力=特大单+大单，全市场逐股加总）· 截至 -- · 只展示，不入闸");
    expect(embedded).not.toContain("<h2");
    const standalone = renderToStaticMarkup(React.createElement(MainFundFlowPanel, { date: "2026-12-09" }));
    expect(standalone).toContain('class="market-heat-panel main-fund-panel"');
    expect(standalone).toContain("<h2>全市场主力资金 · 7/20/60日</h2>");
  });

  it("游资龙虎榜：embedded 隐藏重复 <h2>/副标题，数据概览收成紧凑顶部状态条（截至/活跃席位/原始记录/战绩窗口）", () => {
    const data = {
      trade_date: "2026-12-08",
      capture: { state: "ready", latest_captured_date: "2026-12-08" },
      today_active_seat_count: 3,
      today_record_count: 12,
      stats_window_sessions: 20,
      seats: [],
      notes: [],
    } as never;
    const embedded = renderToStaticMarkup(React.createElement(HotMoneyPanel, {
      data, loading: false, error: "", embedded: true, sectionId: undefined, reviewDate: "2026-12-08",
    } as never));
    expect(embedded).toContain('class="hot-money-panel is-embedded"');
    expect(embedded).toContain('class="hot-money-embedded-bar"');
    expect(embedded).toContain('class="hot-money-headline"');
    for (const kept of ["截至", "2026-12-08", "今日活跃", "3/0", "原始记录", "12", "战绩窗口", "20"]) {
      expect(embedded, kept).toContain(kept);
    }
    expect(embedded).not.toContain("<h2");
    expect(embedded).not.toContain("原始席位明细 + 超额口径战绩：看谁在买");
    // 席位显微镜入口等常驻功能仍在
    expect(embedded).toContain("席位显微镜");

    const standalone = renderToStaticMarkup(React.createElement(HotMoneyPanel, {
      data, loading: false, error: "", reviewDate: "2026-12-08",
    } as never));
    expect(standalone).toContain('class="market-heat-panel hot-money-panel"');
    expect(standalone).toContain('id="hot-money"');
    expect(standalone).toContain("<h2>游资龙虎榜核验</h2>");
    expect(standalone).toContain("原始席位明细 + 超额口径战绩：看谁在买、跟他有没有用，并输出明日清单。");
  });

  it("九类行业资金去向：summary 右侧高信噪比摘要（最强阵营 / 近3日净流入类数），展开只有阵营表 + 口径行，无曲线无篮子", () => {
    const flow = {
      trade_date: "20261208",
      group_method: "组口径",
      camp_distribution: {
        available: true,
        dominant_label: "科技",
        method: "九类互斥行业口径+三成分等权",
        camps: [
          { key: "technology", label: "科技", score: 30, score_3d: 10, flow_yi: 5, flow_3d_yi: 20, flow_7d_yi: 35, sector_pct: 1.2, up_ratio: 60, trend: "inflow", trend_label: "流入", stock_count: 800 },
          { key: "finance", label: "大金融", score: -10, score_3d: -5, flow_yi: -2, flow_3d_yi: -8, flow_7d_yi: 3, sector_pct: -0.3, up_ratio: 40, trend: "outflow", trend_label: "流出", stock_count: 120 },
          { key: "military", label: "军工", score: 5, score_3d: null, flow_yi: 1, flow_3d_yi: 4, flow_7d_yi: null, sector_pct: 0.4, up_ratio: 55, trend: "reflow", trend_label: "回流", stock_count: 90 },
        ],
      },
      core_industry_rotation: { trade_dates: [], groups: [], method: "" },
    } as never;
    const html = renderToStaticMarkup(React.createElement(TechnologyFlowPanel, { data: flow, loading: false, error: "" }));
    expect(html).toContain("<h2>九类行业资金去向 · 互斥全A口径</h2>");
    expect(html).toContain("Tushare 全市场个股大单净额汇总（无概念重叠）· 回答「钱往哪去」，不替代主线判词");
    expect(html).toContain('class="tech-flow-digest"');
    for (const digest of ["最强阵营", "科技", "近3日净流入", "2/3", "类"]) {
      expect(html, digest).toContain(digest);
    }
    expect(html).toContain('aria-label="九类资金阵营分布"');
    for (const camp of ["科技", "大金融", "军工"]) {
      expect(html, camp).toContain(camp);
    }
    // 底部精简口径行：数据日 + 后端口径
    expect(html).toContain("20261208 · 九类互斥行业口径+三成分等权");
    // 卸载项
    for (const gone of ["风格状态", "风险偏好", "20日风格强度曲线", "养家判词", "科技篮子", "价值篮子", "明日确认条件", "失效条件"]) {
      expect(html, gone).not.toContain(gone);
    }
    // 加载态 / 错误态 / 无阵营态都有明确文案，不留空壳
    expect(renderToStaticMarkup(React.createElement(TechnologyFlowPanel, { data: null, loading: true, error: "" })))
      .toContain("正在汇总九类行业资金去向...");
    expect(renderToStaticMarkup(React.createElement(TechnologyFlowPanel, { data: null, loading: false, error: "boom" })))
      .toContain("boom");
    expect(renderToStaticMarkup(React.createElement(TechnologyFlowPanel, { data: { trade_date: "20261208" } as never, loading: false, error: "" })))
      .toContain("九类行业资金去向暂不可用");
  });
});
