/**
 * /intraday 方案 A 收敛 + P0-2 同族盲区修复（2026-12-11 拍板）：不可退化锁。
 *
 * 方案 A：节奏带（IntradayStateBand）从 /intraday 挂载下线（九锚 → 八锚），两项唯一资产迁出——
 *  ① 09:25 竞价留档条 + 竞价异动三榜 → AuctionArchiveStrip（与竞价预演同槽互斥，纪律卡后常驻）；
 *  ② rhythm_summary 导读 + 板块下钻 → IntradaySectorHeatmap（见 sectorHeatmap.test.ts）。
 * P0-2 同族盲区：camp_flows.members 只含 emerging 阵营 14 个动态概念，60 个核心行业板块无窗口
 *  差分 → 定格组头资金窗缺失、三源串联闸静默落 intersection。修复 = 后端全板块窗口资金单源
 *  board_window_flows + 前端 buildBoardFundMap / resolveGroupFund 两轮解析 / gap·waiting 诚实归因 fund。
 */
import { readFileSync } from "node:fs";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { act, create } from "react-test-renderer";
import { afterEach, describe, expect, it, vi } from "vitest";
import AuctionArchiveStrip from "@/components/intraday/AuctionArchiveStrip";
import {
  SECTOR_CHAIN_BLOCKER_LABEL,
  buildBoardFundMap,
  buildSectorChainGate,
  isFundWindowBroken,
  resolveGroupFund,
} from "@/components/intraday/sectorChainGateModel";
import type {
  IntradayAuctionSnapshot,
  IntradayBoardWindowFlows,
  IntradayStateMonitor,
  MarketLimitStock,
} from "@/types";
import type { FundWindowStatus } from "@/components/intraday/sectorChainGateModel";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const read = (path: string) => readFileSync(new URL(path, import.meta.url), "utf8");
const page = read("../components/IntradayRhythmPage.tsx");
const stripSrc = read("../components/intraday/AuctionArchiveStrip.tsx");
const barSrc = read("../components/intraday/LinkagePlanCheckBar.tsx");
const modelSrc = read("../components/intraday/sectorChainGateModel.ts");
const typesSrc = read("../types/index.ts");

function flatText(node: unknown): string {
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(flatText).join("");
  if (node && typeof node === "object" && "children" in (node as { children?: unknown })) {
    return flatText((node as { children?: unknown }).children);
  }
  return "";
}

type Renderer = ReturnType<typeof create>;
const live = new Set<Renderer>();
async function mount(tree: ReturnType<typeof createElement>): Promise<Renderer> {
  let renderer!: Renderer;
  await act(async () => {
    renderer = create(tree);
  });
  live.add(renderer);
  return renderer;
}
afterEach(async () => {
  for (const renderer of [...live]) {
    live.delete(renderer);
    await act(async () => {
      renderer.unmount();
    });
  }
});

// ---- 夹具 ----
const industry = (name: string, balance: number) => ({
  industry: name, total_amount_yi: Math.abs(balance) * 2 + 1, strong_amount_yi: 3, weak_amount_yi: 1,
  balance_yi: balance, up_count: 12, down_count: 7, flat_count: 1,
});
const boardRow = (code: string, name: string, pct: number, industryName = "测试") => ({
  code, name, industry: industryName, amount_yi: 1.5, pct_chg: pct,
});
const readyAuction: IntradayAuctionSnapshot = {
  status: "ready", status_label: "竞价数据已记录", point_kind: "auction", trade_date: "2026-12-11",
  planned_at: "2026-12-11 09:25", captured_at: "2026-12-11T09:25:03+08:00", backfilled: false,
  total_amount_yi: 80, valid_count: 30, balance_yi: 5, up_count: 1500, down_count: 900,
  sentiment: "balanced", sentiment_label: "竞价均衡",
  strong_industries: [industry("算力", 3.2), industry("半导体", 1.5), industry("消费电子", 1.0), industry("军工", 0.4)],
  weak_industries: [industry("银行", -2.1), industry("煤炭", -1.1), industry("白酒", -0.6), industry("航运", -0.2)],
  boards: {
    grab: [boardRow("000001", "抢筹甲", 3.1), boardRow("000002", "抢筹乙", 2.2)],
    gap_up: [boardRow("600003", "高开丙", 5.5)],
    gap_down: [boardRow("300004", "低开丁", -4.4)],
  },
};

const strip = (overrides: Partial<IntradayAuctionSnapshot>, extra: { stateTradeDate?: string | null; pageDate?: string; onPickStock?: (s: string, n: string) => void } = {}) => createElement(AuctionArchiveStrip, {
  auction: { ...readyAuction, ...overrides },
  stateTradeDate: extra.stateTradeDate === undefined ? "2026-12-11" : extra.stateTradeDate,
  pageDate: extra.pageDate === undefined ? "2026-12-11" : extra.pageDate,
  onPickStock: extra.onPickStock,
});

const pickButtons = (renderer: Renderer) => renderer.root.findAll(
  (n) => n.type === "button" && String(n.props.className ?? "").includes("pickable-stock-name"),
);
const boardToggle = (renderer: Renderer) => renderer.root.find(
  (n) => n.type === "button" && n.props["aria-expanded"] !== undefined && /三榜/.test(flatText(n)),
);

describe("AuctionArchiveStrip · ready/partial：默认折叠的 1 行紧凑留档", () => {
  it("展示 09:25 竞价留档、实采时刻、总额/有效家数、多空/涨跌家数、强势/弱势行业 Top3；三榜默认不渲染", async () => {
    const renderer = await mount(strip({}));
    const text = flatText(renderer.toJSON());
    for (const needle of [
      "09:25 竞价留档", "实采 09:25:03", "竞价总额", "80.0亿", "30只有效",
      "竞价均衡", "+5.0亿", "上涨1500 · 下跌900",
      "算力 +3.2亿", "半导体 +1.5亿", "消费电子 +1.0亿", // 强势 Top3
      "银行 -2.1亿", "煤炭 -1.1亿", "白酒 -0.6亿",       // 弱势 Top3
    ]) {
      expect(text).toContain(needle);
    }
    // 只取前三：第 4 名不进条
    expect(text).not.toContain("军工");
    expect(text).not.toContain("航运");
    // 三榜默认折叠（2026-12-09 瘦身主包口径沿用），只留展开钮
    for (const hidden of ["抢筹榜", "抢筹甲", "高开榜", "高开丙", "低开风险榜", "低开丁"]) {
      expect(text).not.toContain(hidden);
    }
    const toggle = boardToggle(renderer);
    expect(flatText(toggle)).toBe("展开三榜 ▾");
    expect(toggle.props["aria-expanded"]).toBe(false);
    expect(pickButtons(renderer)).toHaveLength(0);
    const root = rootDiv(renderer);
    expect(root.props["aria-label"]).toBe("09:25竞价快照");
    expect(String(root.props.className)).toContain("ird-card");
    expect(String(root.props.className)).toContain("!py-2"); // 紧凑 1 行卡片（同纪律卡规范）
  });

  it("点「展开三榜 ▾」展开抢筹榜/高开榜/低开风险榜，个股名点击回传 (6位码, 名称)；再点收起", async () => {
    const onPickStock = vi.fn();
    const renderer = await mount(strip({}, { onPickStock }));
    await act(async () => { boardToggle(renderer).props.onClick(); });
    expect(boardToggle(renderer).props["aria-expanded"]).toBe(true);
    expect(flatText(boardToggle(renderer))).toBe("收起三榜 ▴");
    const text = flatText(renderer.toJSON());
    for (const shown of ["抢筹榜", "高开 × 竞价额", "高开榜", "低开风险榜", "抢筹甲", "高开丙", "低开丁", "+3.10%", "-4.40%", "1.50亿"]) {
      expect(text).toContain(shown);
    }
    const picks = pickButtons(renderer);
    expect(picks).toHaveLength(4);
    expect(picks.map((b) => flatText(b))).toEqual(["抢筹甲", "抢筹乙", "高开丙", "低开丁"]);
    expect(picks[0].props.title).toContain("点击进个股复盘");
    await act(async () => { picks[0].props.onClick(); });
    expect(onPickStock).toHaveBeenLastCalledWith("000001", "抢筹甲");
    await act(async () => { picks[2].props.onClick(); });
    expect(onPickStock).toHaveBeenLastCalledWith("600003", "高开丙");
    expect(onPickStock).toHaveBeenCalledTimes(2);
    // 再点收起：三榜卸载（数据仍在 09:25 快照里），留档行不变
    await act(async () => { boardToggle(renderer).props.onClick(); });
    const collapsed = flatText(renderer.toJSON());
    expect(collapsed).not.toContain("抢筹甲");
    expect(collapsed).toContain("竞价总额");
    expect(flatText(boardToggle(renderer))).toBe("展开三榜 ▾");
  });

  it("未传 onPickStock：三榜个股名为纯文本（零假按钮）", async () => {
    const renderer = await mount(strip({}));
    await act(async () => { boardToggle(renderer).props.onClick(); });
    expect(flatText(renderer.toJSON())).toContain("抢筹甲");
    expect(pickButtons(renderer)).toHaveLength(0);
  });

  it("partial（覆盖不足）同样按已出定性展示，backfilled 标「补采」", async () => {
    const renderer = await mount(strip({ status: "partial", backfilled: true, captured_at: "2026-12-11T09:31:20+08:00" }));
    const text = flatText(renderer.toJSON());
    expect(text).toContain("补采 09:31:20");
    expect(text).toContain("竞价总额");
    expect(text).toContain("80.0亿");
  });

  it("缺值显 -- 而非伪造 0（计数/金额都走诚实口径）", async () => {
    const renderer = await mount(strip({
      status: "partial", total_amount_yi: undefined, valid_count: undefined, balance_yi: undefined, up_count: undefined,
    }));
    const text = flatText(renderer.toJSON());
    expect(text).toContain("--");
    expect(text).not.toContain("0只");
    expect(text).not.toContain("+0.0亿");
    expect(text).not.toContain("上涨0");
  });
});

describe("AuctionArchiveStrip · 防串日与 fail-closed", () => {
  it("无快照 → 不渲染", async () => {
    const renderer = await mount(createElement(AuctionArchiveStrip, { auction: null, stateTradeDate: "2026-12-11", pageDate: "2026-12-11" }));
    expect(renderer.toJSON()).toBeNull();
    expect(renderToStaticMarkup(createElement(AuctionArchiveStrip, { auction: undefined }))).toBe("");
  });

  it("串日保护：快照归属日 ≠ intraday-state 归属日 → 整条不渲染（不拿别日竞价冒充）", async () => {
    const renderer = await mount(strip({}, { stateTradeDate: "2026-12-12" }));
    expect(renderer.toJSON()).toBeNull();
    // 归属日任一缺失（旧档）不误杀：按原行为展示
    const legacy = await mount(strip({ trade_date: undefined }));
    expect(flatText(legacy.toJSON())).toContain("竞价总额");
  });

  it("节假日/回退日：快照归属日 ≠ 页面日（但与 intraday-state 同日）→ 标「档案日 12/10 竞价 · 非本日环境」，指标照常", async () => {
    const renderer = await mount(strip({ trade_date: "2026-12-10" }, { stateTradeDate: "2026-12-10", pageDate: "2026-12-11" }));
    const text = flatText(renderer.toJSON());
    expect(text).toContain("档案日 12/10 竞价 · 非本日环境"); // 与 disciplineTone 同口径
    expect(text).toContain("竞价总额");
    expect(text).toContain("80.0亿");
    const fresh = await mount(strip({}));
    expect(flatText(fresh.toJSON())).not.toContain("档案日");
  });

  it("降级/不可用/等待态：紧凑 1 行灰字只显后端原话（detail || status_label），不铺指标、不伪造 0", async () => {
    const unavailable = await mount(strip({ status: "unavailable", status_label: "竞价数据不可用", detail: "THSDK竞价查询无有效返回" }));
    const text = flatText(unavailable.toJSON());
    expect(text).toContain("09:25 竞价留档");
    expect(text).toContain("THSDK竞价查询无有效返回");
    for (const fake of ["竞价总额", "竞价多空", "强势行业", "弱势行业", "0只", "+0.0亿", "上涨0", "展开三榜", "抢筹榜"]) {
      expect(text).not.toContain(fake);
    }
    expect(rendererButtons(unavailable)).toHaveLength(0);
    expect(flatText(rootDiv(unavailable))).toBe(text); // 整条只有这一行灰字
    expect(rootDiv(unavailable).props["data-auction-status"]).toBe("unavailable");

    // detail 缺失退回 status_label
    const noDetail = await mount(strip({ status: "unavailable", status_label: "竞价数据不可用", detail: undefined }));
    expect(flatText(noDetail.toJSON())).toContain("竞价数据不可用");
    expect(flatText(noDetail.toJSON())).not.toContain("竞价总额");

    // 盘前等待（尚未到 09:25）：同样只显原话
    const waiting = await mount(strip({ status: "waiting", status_label: "等待09:25竞价", detail: "尚未到09:25。", captured_at: null }));
    expect(flatText(waiting.toJSON())).toContain("尚未到09:25。");
    expect(flatText(waiting.toJSON())).not.toContain("竞价总额");

    // 降级态拿到昨日档案：档案日标注照出，不冒充今日环境
    const staleDegraded = await mount(strip(
      { status: "unavailable", status_label: "竞价数据不可用", detail: "THSDK未安装。", trade_date: "2026-12-10" },
      { stateTradeDate: "2026-12-10", pageDate: "2026-12-11" },
    ));
    expect(flatText(staleDegraded.toJSON())).toContain("档案日 12/10 竞价 · 非本日环境");
  });
});

function rendererButtons(renderer: Renderer) {
  return renderer.root.findAll((n) => n.type === "button");
}

/** 组件根节点（depth-first 首个 div = 留档条卡片本体） */
function rootDiv(renderer: Renderer) {
  return renderer.root.findAllByType("div")[0];
}

describe("AuctionArchiveStrip · 纯展示纪律（SSR 首帧零水合风险）", () => {
  it("折叠态只靠本地 useState：不读时钟、不读写本地存储；两次静态渲染逐字一致", () => {
    const first = renderToStaticMarkup(strip({}));
    const second = renderToStaticMarkup(strip({}));
    expect(first).toBe(second);
    expect(first).toContain("展开三榜 ▾");
    expect(first).not.toContain("抢筹甲");
    for (const forbidden of ["Date.now", "new Date", "dayjs", "localStorage", "sessionStorage", "window."]) {
      expect(stripSrc).not.toContain(forbidden);
    }
    expect(stripSrc).toContain("useState(false)");
    // 深浅色适配：暗色变体类在位
    expect(stripSrc).toContain("dark:text-slate-100");
  });

  it("三榜个股名走 PickableStockName + onPickStock（全站「点名字直达个股复盘」同形态，无 ↗ 图标）", () => {
    expect(stripSrc).toContain('import PickableStockName from "../market-heat/PickableStockName";');
    expect((stripSrc.match(/<PickableStockName\s/g) || []).length).toBe(1);
    expect(stripSrc).toContain("onPickStock={onPickStock}");
    expect(stripSrc).not.toContain("StockReviewLink");
    expect(stripSrc).not.toContain("↗"); // 无 ↗ 图标形态
  });
});

describe("IntradayRhythmPage · 竞价槽位互斥与节奏带下线源码锁", () => {
  it("竞价预演窗与竞价留档条同槽互斥：showAuctionPreview 显式布尔，三元分支一对一", () => {
    expect(page).toContain("const showAuctionPreview = isAuctionWindow && !auctionDismissed && auctionPreviewVisible({");
    expect(page).toMatch(
      /\{showAuctionPreview \? \(\s*<AuctionPreviewPanel[\s\S]*?onDismiss=\{\(\) => setAuctionDismissed\(true\)\}\n\s*onPickStock=\{onPickReviewStock\}\s*\/>\s*\) : \(\s*<AuctionArchiveStrip\s*auction=\{data\?\.auction_snapshot\}\s*stateTradeDate=\{data\?\.trade_date \?\? null\}\s*pageDate=\{date\}\s*onPickStock=\{onPickReviewStock\}\s*\/>\s*\)\}/,
    );
    expect(page).toContain('import AuctionArchiveStrip from "./intraday/AuctionArchiveStrip";');
    expect((page.match(/<AuctionArchiveStrip\b/g) || []).length).toBe(1);
    expect((page.match(/<AuctionPreviewPanel\b/g) || []).length).toBe(1);
  });

  it("槽位：纪律卡之后、MoodTimeline 之前；精简/全览均常驻（不在 !compactCockpit 分支内），不带 intraday-sec-* 锚点 id", () => {
    const disciplineAt = page.indexOf("<IntradayDisciplineCard");
    const stripAt = page.indexOf("<AuctionArchiveStrip");
    const moodAt = page.indexOf("<MoodTimeline");
    expect([disciplineAt, stripAt, moodAt].every((at) => at > -1)).toBe(true);
    expect(disciplineAt).toBeLessThan(stripAt);
    expect(stripAt).toBeLessThan(moodAt);
    // 往前最近的 compactCockpit 条件分支必须在留档条之前已闭合（= 常驻，不随精简模式卸载）
    const prevCondAt = Math.max(
      page.lastIndexOf("{!compactCockpit && (", stripAt),
      page.lastIndexOf("{compactCockpit && (", stripAt),
    );
    expect(prevCondAt).toBeGreaterThan(-1);
    expect(page.slice(prevCondAt, stripAt)).toContain(")}");
    // 留档条是裸组件（无锚点包装 div）：数字键/chip 导航不含竞价留档
    const slot = page.slice(stripAt, moodAt);
    expect(slot).not.toContain("intraday-sec-");
    expect(page).not.toContain("SECTION_ID_OF.auction");
  });

  it("节奏带从页面彻底下线：零 JSX、零 import、零锚点；折叠提示钮文案无「节奏带」", () => {
    expect(page).not.toContain("<IntradayStateBand");
    expect(page).not.toContain('from "./intraday/IntradayStateBand"');
    expect(page).not.toContain("IntradayStateBand");
    expect(page).not.toContain("id={SECTION_ID_OF.band}");
    expect(page).not.toContain("节奏带 / 热力");
    expect(page).not.toContain('"band",');
  });

  it("IntradayStateBand.tsx 留档带弃用头注记（参照 SectorTable / RoundChangeDigest 先例），内部纯函数原样", () => {
    const band = read("../components/intraday/IntradayStateBand.tsx");
    expect(band.indexOf("状态注记（2026-12-11 方案 A 拍板）")).toBeLessThan(band.indexOf("import { memo"));
    expect(band).toContain("export function campFlowDirection");
    expect(band).toContain("export function sectorRotationState");
    expect(band).toContain("export function tierStructureText");
  });
});

// =====================================================================
// P0-2 同族盲区：全板块窗口资金单源 → 定格组头资金窗 / 三源串联闸
// =====================================================================

function stock(code: string, overrides: Partial<MarketLimitStock> = {}): MarketLimitStock {
  return {
    symbol: code, ts_code: `${code}.SZ`, name: `股${code}`, industry: "电子",
    price: 10, pct_chg: 10, amount_yi: 1, turnover_pct: 5, sealed_amount_yi: 1, streak: 1,
    limit_days: 1, limit_count: 1, first_limit_time: "09:31", last_limit_time: "09:31", open_count: 0,
    main_net_yi: 0.3,
    ...overrides,
  } as MarketLimitStock;
}

const windowFlows = (
  items: IntradayBoardWindowFlows["items"],
  status: IntradayBoardWindowFlows["status"] = "ready",
): IntradayBoardWindowFlows => ({ status, from: "2026-12-11 10:00", to: "2026-12-11 10:10", items });

describe("buildBoardFundMap · 全板块窗口资金单源建表", () => {
  it("board_window_flows.items 非空时仅用它：东财原名 + 显示名双键；断档/新入选 window=null 只带当日净额", () => {
    const map = buildBoardFundMap({
      board_window_flows: windowFlows([
        { sector: "银行Ⅱ", sector_display: "银行", today_net_yi: 8, window_net_yi: 3, state_label: "主动回流" },
        { sector: "白酒", sector_display: "白酒", today_net_yi: 6, window_net_yi: null, state_label: "持续流入" },
        { sector: "半导体", today_net_yi: 5, window_net_yi: 1.5 },
      ]),
      camp_flows: [],
    });
    expect(map.size).toBe(4); // 银行Ⅱ/银行（同一 fund 对象）+ 白酒 + 半导体
    expect(map.get("银行Ⅱ")).toEqual({ window: 3, today: 8, state: "主动回流" });
    expect(map.get("银行")).toBe(map.get("银行Ⅱ"));
    expect(map.get("白酒")).toEqual({ window: null, today: 6, state: "持续流入" });
    expect(map.get("半导体")).toEqual({ window: 1.5, today: 5, state: undefined });
  });

  it("单源为空（旧后端 / 尚无留档行）回退 camp_flows.members（显示名+原名双键，旧口径不丢）", () => {
    const legacy = {
      camp: "emerging", camp_label: "动态新方向", flow_yi: 9, window_flow_yi: 4, reflow_count: 1, retreat_count: 0, item_count: 2,
      members: [
        { member_key: "BK1", sector: "CPO概念", sector_display: "共封装光学(CPO)", board_code: "BK1", flow_yi: 5, window_flow_yi: 3.24, pct_chg: 2.1, state: "sustained_inflow", state_label: "持续流入" },
        { member_key: "BK2", sector: "算力", board_code: "BK2", flow_yi: 4, pct_chg: 1, state: "active_reflow", state_label: "主动回流" },
      ],
    } as unknown as IntradayStateMonitor["camp_flows"][number];
    const map = buildBoardFundMap({ board_window_flows: windowFlows([]), camp_flows: [legacy] });
    expect(map.size).toBe(3);
    expect(map.get("共封装光学(CPO)")).toEqual({ window: 3.24, today: 5, state: "持续流入" });
    expect(map.get("CPO概念")?.window).toBe(3.24);
    expect(map.get("算力")).toEqual({ window: null, today: 4, state: "主动回流" });
    // 无单源字段（undefined）与空监控 alike → 空表（串联闸照旧按「资金档缺失」拦截）
    expect(buildBoardFundMap({ board_window_flows: null, camp_flows: [] }).size).toBe(0);
    expect(buildBoardFundMap(null).size).toBe(0);
    expect(buildBoardFundMap(undefined).size).toBe(0);
  });
});

describe("resolveGroupFund · 稠密资金档两轮解析（首候选 window=null 不再挡住后面的有效候选）", () => {
  const group = [stock("000001", { digest_board: "机器人", digest_fund_boards: ["机器人概念", "人形机器人"], main_net_yi: 1.5 })];

  it("首候选在档但 window=null（断档/新入选）→ 次候选的有效窗口照常命中", () => {
    const fund = resolveGroupFund("机器人", group, new Map([
      ["机器人概念", { window: null, today: 2.0 }],
      ["人形机器人", { window: 0.8, today: 2.1 }],
    ]));
    expect(fund).toEqual({ window: 0.8, today: 2.1, source: "人形机器人", level: "board" });
  });

  it("全无窗口 → 取首个 today!=null（无窗口，仅有当日净额）；today 也缺则跳到 boardNetMap → 组内票", () => {
    expect(resolveGroupFund("机器人", group, new Map([
      ["机器人概念", { window: null, today: 2.0 }],
      ["人形机器人", { window: null, today: 1.0 }],
    ]))).toEqual({ window: null, today: 2.0, source: "机器人概念", level: "board" });
    expect(resolveGroupFund("机器人", group, new Map([["机器人概念", { window: null, today: null }]]), new Map([["人形机器人", 5]])))
      .toEqual({ window: null, today: 5, source: "人形机器人", level: "board" });
    expect(resolveGroupFund("机器人", group, new Map(), new Map()))
      .toEqual({ window: null, today: 1.5, source: "组内票", level: "stocks" });
  });

  it("候选顺序仍是优先级：首候选有窗口时不被次候选抢", () => {
    expect(resolveGroupFund("机器人", group, new Map([
      ["机器人概念", { window: 1.2, today: 3.4 }],
      ["人形机器人", { window: 9.9, today: 9.9 }],
    ]))).toEqual({ window: 1.2, today: 3.4, source: "机器人概念", level: "board" });
  });
});

describe("buildSectorChainGate · 核心行业经全板块资金档过闸；gap/waiting 诚实归因 fund", () => {
  const plan = { sector: "电子", plan_state: "加速", state_reason: "", plan_score: 80, live_pct: 2, verdict: "fulfilled" as const };
  const base = {
    date: "2026-12-11", poolTradeDate: "2026-12-11", poolError: "",
    upStocks: [stock("000001"), stock("000002"), stock("000003")],
    prevUpStocks: [stock("000009", { industry: "电子" }), stock("000008", { industry: "银行" })],
    prevFailed: false, planItems: [plan], planLiveAvailable: true, planLiveDate: "2026-12-11",
    planError: "", fundTradeDate: "2026-12-11",
  };
  const emergingOnly = [{
    camp: "emerging", camp_label: "动态新方向", flow_yi: 9, window_flow_yi: 4, reflow_count: 1, retreat_count: 0, item_count: 1,
    members: [{ member_key: "BK1", sector: "算力", board_code: "BK1", flow_yi: 4, window_flow_yi: 3, pct_chg: 1, state: "active_reflow", state_label: "主动回流" }],
  }] as unknown as IntradayStateMonitor["camp_flows"];

  it("盲区对照：只靠 camp_flows.members（仅 emerging 动态概念）时核心行业「电子」不在档 → 静默落 intersection", () => {
    const gate = buildSectorChainGate({ ...base, boardFundMap: buildBoardFundMap({ board_window_flows: windowFlows([]), camp_flows: emergingOnly }) });
    expect(gate).toEqual({ status: "blocked", blockers: ["intersection"], candidates: [] });
  });

  it("修复：board_window_flows（ready）含核心行业 → 电子过闸，窗口/当日取自单源", () => {
    const monitor = {
      board_window_flows: windowFlows([
        { sector: "电子", today_net_yi: 3.4, window_net_yi: 1.2 },
        { sector: "算力", today_net_yi: 4, window_net_yi: 3 },
      ]),
      camp_flows: emergingOnly,
    };
    const gate = buildSectorChainGate({ ...base, boardFundMap: buildBoardFundMap(monitor), fundWindowStatus: "ready" });
    expect(gate).toEqual({
      status: "ready", blockers: [],
      candidates: [{ sector: "电子", planState: "加速", livePct: 2, limitCount: 3, prevLimitCount: 1, fundWindowYi: 1.2, fundTodayYi: 3.4 }],
    });
    // 开盘首档（基线为零）同样视作差分可用
    expect(buildSectorChainGate({ ...base, boardFundMap: buildBoardFundMap(monitor), fundWindowStatus: "baseline_zero" }).status).toBe("ready");
  });

  it("gap：相邻检查点留档缺失（map 仍有当日净额条目）→ 归入 fund 拦截，而非 intersection", () => {
    const gapMonitor = {
      board_window_flows: windowFlows([{ sector: "电子", today_net_yi: 3.4, window_net_yi: null }], "gap"),
      camp_flows: [],
    };
    const map = buildBoardFundMap(gapMonitor);
    expect(map.size).toBeGreaterThan(0); // 旧判定（size>0 且同日）会误判资金档就绪
    expect(buildSectorChainGate({ ...base, boardFundMap: map, fundWindowStatus: "gap" }))
      .toEqual({ status: "blocked", blockers: ["fund"], candidates: [] });
  });

  it("waiting：尚无留档行 → 归入 fund 拦截（即便资金档 Map 非空，也只认状态）", () => {
    expect(buildSectorChainGate({ ...base, boardFundMap: buildBoardFundMap({ board_window_flows: windowFlows([], "waiting"), camp_flows: [] }), fundWindowStatus: "waiting" }))
      .toEqual({ status: "blocked", blockers: ["fund"], candidates: [] });
    // 线上 waiting 恒为空档（后端无留档行即 items=[]）；这里用非空 Map 证明拦截来自状态而非 size
    expect(buildSectorChainGate({
      ...base,
      boardFundMap: buildBoardFundMap({ board_window_flows: windowFlows([{ sector: "电子", today_net_yi: 3.4, window_net_yi: 1.2 }]), camp_flows: [] }),
      fundWindowStatus: "waiting",
    })).toEqual({ status: "blocked", blockers: ["fund"], candidates: [] });
  });

  it("不传 fundWindowStatus（旧调用方/存量单测）保持原行为；未知状态值不误伤", () => {
    const readyMap = buildBoardFundMap({ board_window_flows: windowFlows([{ sector: "电子", today_net_yi: 3.4, window_net_yi: 1.2 }]), camp_flows: [] });
    for (const status of [undefined, null, "ready", "baseline_zero", "something-new"] as const) {
      const gate = buildSectorChainGate({
        ...base, boardFundMap: readyMap, fundWindowStatus: status as FundWindowStatus | null | undefined,
      });
      expect(gate.status, String(status)).toBe("ready");
    }
    // 与既有闸序一致：多源同时缺失时 fund 仍在原位（今日池 → 昨日池 → 计划 → 资金档）
    expect(buildSectorChainGate({
      ...base, poolError: "x", prevUpStocks: null, prevFailed: true, planItems: null, planLiveAvailable: false,
      planLiveDate: "", planError: "x", fundTradeDate: "2026-12-10", boardFundMap: new Map(), fundWindowStatus: "gap",
    }).blockers).toEqual(["live_pool", "prev_pool", "plan", "fund"]);
  });

  it("归因文案与判定函数", () => {
    expect(SECTOR_CHAIN_BLOCKER_LABEL.fund).toBe("资金档缺失、非当日或相邻窗口断档");
    expect(isFundWindowBroken("gap")).toBe(true);
    expect(isFundWindowBroken("waiting")).toBe(true);
    expect(isFundWindowBroken("ready")).toBe(false);
    expect(isFundWindowBroken("baseline_zero")).toBe(false);
    expect(isFundWindowBroken(null)).toBe(false);
    expect(isFundWindowBroken(undefined)).toBe(false);
  });
});

describe("P0-2 接线源码锁（页面 / 联动计划条 / 类型）", () => {
  it("页面：boardFundMap 走 buildBoardFundMap(data) 单源；串联闸输入透传 fundWindowStatus", () => {
    expect(page).toContain('import { buildBoardFundMap } from "./intraday/sectorChainGateModel";');
    expect(page).toContain("const boardFundMap = useMemo(() => buildBoardFundMap(data), [data]);");
    expect(page).toContain("fundWindowStatus: data?.board_window_flows?.status ?? null,");
    expect(page).toContain("boardFundMap={boardFundMap}");
    // 建表规则只在模型里一处（页面不再手搓 Map）
    expect(page).not.toContain("data?.board_window_flows?.items");
  });

  it("联动计划条：ChainInput 透传 fundWindowStatus 给 buildSectorChainGate（展开明细可见归因）", () => {
    expect(barSrc).toContain("fundWindowStatus?: FundWindowStatus | null;");
    expect(barSrc).toContain("type FundWindowStatus,");
    expect(barSrc).toContain("buildSectorChainGate({");
    // 主行胶囊 title 与展开明细都按 blocker 取归因文案（gap/waiting →「…或相邻窗口断档」）
    expect((barSrc.match(/SECTOR_CHAIN_BLOCKER_LABEL\[blocker\]/g) || []).length).toBeGreaterThanOrEqual(2);
    expect(modelSrc).toContain("export function buildBoardFundMap(");
    expect(modelSrc).toContain("&& !isFundWindowBroken(input.fundWindowStatus);");
  });

  it("类型：IntradayBoardWindowFlowItem / IntradayBoardWindowFlows 齐备并挂到 IntradayStateMonitor", () => {
    expect(typesSrc).toContain("export interface IntradayBoardWindowFlowItem {");
    expect(typesSrc).toContain("export interface IntradayBoardWindowFlows {");
    expect(typesSrc).toContain('status: "ready" | "baseline_zero" | "gap" | "waiting";');
    expect(typesSrc).toContain("window_net_yi: number | null;");
    expect(typesSrc).toContain("board_window_flows?: IntradayBoardWindowFlows | null;");
  });
});
