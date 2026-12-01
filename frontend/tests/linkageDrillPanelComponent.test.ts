/**
 * P2-3 / A 步收尾（2026-11-03 用户拍板 /linkage 全退役）+ R2 板块表合并：
 * 联动三件套契约由本文件承接，按总览真实接线组装（useLinkageFundRadar →
 * LinkageEvidenceBar + SectorMainlineRadarDetails key={date}）：
 * - 六态标签带 state_reason 渲染进雷达明细表的「六态」列（board_code 对齐）；
 * - 行内展开 → 调 getLinkageFundRadarStocks（个股层 fail-closed 由后端承载）；
 * - as_of 单源披露；date 变化重拉（回放随总览日期），换日不残留展开态。
 */
import React from "react";
import { act, create, type ReactTestRenderer } from "react-test-renderer";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import LinkageEvidenceBar, { isLinkageStockDrillAvailable, useLinkageFundRadar, type LinkageBoardContext } from "@/components/linkage/LinkageDrillPanel";
import { SectorMainlineRadarDetails } from "@/components/SectorMainlineRadar";
import * as api from "@/lib/api";
import type { DirectSectorFundSnapshot, LinkageFundRadarResponse, LinkageSectorStocksResponse } from "@/types";

vi.mock("next/dynamic", () => ({ default: () => () => null }));
vi.mock("next/link", () => ({
  default: ({ href, children }: { href: string; children: React.ReactNode }) =>
    React.createElement("a", { href }, children),
}));
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn() }),
  redirect: vi.fn(),
}));
vi.mock("@/lib/api", () => ({
  getLinkageFundRadar: vi.fn(),
  getLinkageFundRadarStocks: vi.fn(),
}));

const radar: LinkageFundRadarResponse = {
  trade_date: "2026-11-03",
  as_of: "2026-11-03 15:02",
  data_scope: "close",
  available: true,
  source_time: { market: "15:00", sector_fund: "14:41", stock_fund: "15:00", board_member: "15:00" },
  risk_warnings: [],
  market_layer: null,
  sector_layer: [
    {
      sector_code: "BK1033",
      sector_name: "电池",
      board_kind: "industry",
      change_pct: 2.1,
      main_net_inflow: 25.47e8,
      inflow_to_turnover: 0.072,
      turnover: 3.53e10,
      up_ratio: 0.76,
      limit_up_count: 3,
      consecutive_inflow_days: 4,
      five_day_net_inflow: 8e9,
      turnover_pct: 2.65,
      fund_strength_score: 96,
      price_confirm_score: 88,
      total_score: 88.3,
      effective_weight: 0.9,
      confidence: 0.9,
      sector_state: "扩散",
      state_reason: "资金流入且板块内多股同步上涨",
      score_breakdown: [
        { key: "net_inflow", label: "主力净流入强度", weight: 0.25, raw: 4.25e9, score: 96, status: "ok" },
        { key: "stock_diffusion", label: "个股扩散度", weight: 0.1, raw: null, score: null, status: "missing" },
      ],
    },
  ],
} as unknown as LinkageFundRadarResponse;

const stocks: LinkageSectorStocksResponse = {
  trade_date: "2026-11-03",
  as_of: null,
  data_scope: "close",
  available: true,
  sector: { sector_code: "BK1033", sector_name: "电池", sector_state: "扩散", total_score: null, confidence: null },
  stocks: [
    { symbol: "300750", name: "宁德时代", change_pct: 3.2, main_net_inflow: 8.1e8 },
  ],
  risk_warnings: [],
} as unknown as LinkageSectorStocksResponse;

const snapshot = {
  trade_date: "2026-11-03",
  status: "ready",
  items: [
    { sector: "电池", board_code: "BK1033", side: "technology", score: 80, cluster: "新能源链", conclusion: "资金回流", lifecycle: "rising", lifecycle_label: "启动", state_label: "回流", today_net_yi: 25.5, pct_chg: 2.1, up_ratio: 76 },
    { sector: "统计板", board_code: "BK9999", side: "technology", score: 40, cluster: "-", conclusion: "-", lifecycle: "dormant", lifecycle_label: "休眠", state_label: "观望", today_net_yi: 1, pct_chg: 0.1, up_ratio: 50 },
  ],
} as unknown as DirectSectorFundSnapshot;

function Harness({ date }: { date: string }) {
  const linkage = useLinkageFundRadar(date);
  const board: LinkageBoardContext = { rowsByCode: linkage.rowsByCode, loadStocks: linkage.loadStocks, onOpenStock: () => {} };
  return React.createElement(React.Fragment, null,
    React.createElement(LinkageEvidenceBar, { data: linkage.data, loading: linkage.loading, error: linkage.error }),
    React.createElement(SectorMainlineRadarDetails, {
      key: date,
      snapshot,
      linkage: board,
      stockDrillAvailable: isLinkageStockDrillAvailable(linkage.data),
    }),
  );
}

let tree: ReactTestRenderer | null = null;

beforeEach(() => {
  vi.clearAllMocks();
});

afterEach(() => {
  if (tree) {
    tree.unmount();
    tree = null;
  }
});

async function flush() {
  await act(async () => {
    await Promise.resolve();
  });
}

async function renderPanel(date = "2026-11-03", fixture: LinkageFundRadarResponse = radar) {
  vi.mocked(api.getLinkageFundRadar).mockResolvedValue(fixture);
  let mounted: ReactTestRenderer | null = null;
  await act(async () => {
    mounted = create(React.createElement(Harness, { date }));
  });
  await flush();
  tree = mounted;
}

async function changeDate(date: string, fixture: LinkageFundRadarResponse) {
  vi.mocked(api.getLinkageFundRadar).mockResolvedValue(fixture);
  await act(async () => {
    tree!.update(React.createElement(Harness, { date }));
  });
  await flush();
}

function allText(): string {
  return JSON.stringify(tree!.toJSON());
}

function expandButton(name: string) {
  return tree!.root
    .findAll((n) => n.type === "button")
    .find((n) => String(n.props["aria-label"] ?? "").includes(`${name}个股资金`));
}

describe("联动六态并入雷达明细表（/linkage 退役后的唯一联动入口）", () => {
  it("三件套①：六态标签与 state_reason 渲染进雷达行（board_code 对齐）", async () => {
    await renderPanel();
    const text = allText();
    expect(text).toContain("六态 · 个股共振");
    expect(text).toContain("扩散");
    expect(text).toContain("资金流入且板块内多股同步上涨");
    expect(text).toContain("连续流入4日");
  });

  it("联动档无该板块：六态列显示「—」且不给展开钮", async () => {
    await renderPanel();
    expect(expandButton("电池")).toBeTruthy();
    expect(expandButton("统计板")).toBeFalsy();
  });

  it("三件套③：as_of 与数据日单源披露", async () => {
    await renderPanel();
    const text = allText();
    expect(text).toContain("as_of 15:02");
    expect(text).toContain("数据日 2026-11-03");
    expect(text.split("as_of").length - 1).toBe(1);
  });

  it("三件套②：行内展开 → 调个股钻探端点并渲染个股", async () => {
    vi.mocked(api.getLinkageFundRadarStocks).mockResolvedValue(stocks);
    await renderPanel();
    await act(async () => {
      expandButton("电池")!.props.onClick?.();
    });
    await flush();
    expect(api.getLinkageFundRadarStocks).toHaveBeenCalledWith("BK1033", "2026-11-03");
    expect(allText()).toContain("宁德时代");
  });

  it("date 变化重拉（回放随总览日期透传）", async () => {
    await renderPanel("2026-11-03");
    await changeDate("2026-10-30", { ...radar, trade_date: "2026-10-30", data_scope: "replay" as const });
    expect(api.getLinkageFundRadar).toHaveBeenCalledWith("2026-10-30");
    expect(allText()).toContain("回放档");
  });

  it("不可用档：拒因透传不静默", async () => {
    const broken: LinkageFundRadarResponse = {
      ...radar, available: false, sector_layer: [],
      risk_warnings: [{ level: "warn", message: "板块资金档缺失（东财族封锁）" } as never],
    };
    await renderPanel("2026-11-03", broken);
    expect(allText()).toContain("联动六态不可用");
    expect(allText()).toContain("板块资金档缺失");
  });

  it("date 重挂防泄漏：换日后展开态与旧日个股档不复现（key={date} 守卫，DS 挑刺）", async () => {
    vi.mocked(api.getLinkageFundRadarStocks).mockResolvedValue(stocks);
    await renderPanel("2026-11-03");
    await act(async () => {
      expandButton("电池")!.props.onClick?.();
    });
    await flush();
    expect(allText()).toContain("宁德时代");
    await changeDate("2026-10-30", { ...radar, trade_date: "2026-10-30", data_scope: "replay" as const });
    expect(allText()).not.toContain("宁德时代");
  });

  it("缺逐股档：顶部明示关闭展开，不给按钮、不发个股请求", async () => {
    const degraded = {
      ...radar,
      source_time: { ...radar.source_time, stock_fund: null },
      risk_warnings: [
        { code: "SECTOR_OK_STOCK_MISSING", level: "warn", message: "回放档无逐股资金归档，个股层不可展开（仅最新交易日可用）" },
      ],
    } as LinkageFundRadarResponse;
    vi.mocked(api.getLinkageFundRadarStocks).mockResolvedValue(stocks);
    await renderPanel("2026-11-03", degraded);
    const text = allText();
    expect(text).toContain("本档无逐股资金，个股展开已关闭");
    expect(text).toMatch(/缺失披露.*1.*项/);
    expect(text).toContain("六态（个股档缺失）");
    expect(expandButton("电池")).toBeFalsy();
    expect(api.getLinkageFundRadarStocks).not.toHaveBeenCalled();
  });
});
