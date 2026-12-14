/** 板块轮动热力面板（2026-10-14 C案联审定稿）：
 *  行=当日累计|today_net_yi| top10 动态排序；格=window_net_yi 颜色归一；
 *  未进cue榜=灰+斜线 vs 数据缺失/未来档=骨白 三态区分；标签抽稀；
 *  落位=天眼之后、情绪之前（2026-12-11 方案 A 节奏带下线，chip「热力」/数字键 7）；PNG 导出兼容（CSS 渐变纹理）。 */
import { readFileSync } from "node:fs";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { act, create } from "react-test-renderer";
import { describe, expect, it, vi } from "vitest";
import IntradaySectorHeatmap from "@/components/intraday/IntradaySectorHeatmap";
import type { IntradayStateMonitor, IntradayStatePoint } from "@/types";

const source = readFileSync(
  new URL("../components/intraday/IntradaySectorHeatmap.tsx", import.meta.url),
  "utf8",
);
const page = readFileSync(
  new URL("../components/IntradayRhythmPage.tsx", import.meta.url),
  "utf8",
);

function point(time: string, cues: Array<{ sector: string; win: number; today: number }>): IntradayStatePoint {
  const mk = (s: string, w: number, t: number, rising: boolean) => ({
    sector: s, sector_display: s, side: rising ? "technology" : "defense",
    state: "active_reflow", state_label: "主动回流",
    pct_chg: 1, today_net_yi: t, window_net_yi: w,
  });
  return {
    snapshot_at: `2026-10-14 ${time}`, planned_at: `2026-10-14 ${time}`,
    captured_at: `2026-10-14T${time}:06+08:00`,
    point_kind: "checkpoint", trading_minutes: 30,
    compare_from: null, missing: false, gap_kind: null,
    market_state: "technology_rotation", market_state_label: "科技轮动",
    leader_camps: [], laggard_camps: [], camp_flows: [],
    tier_totals: null, tier_source: null,
    window_complete: true, previous_snapshot_at: null,
    rising: cues.filter((c) => c.win > 0).map((c) => mk(c.sector, c.win, c.today, true)),
    falling: cues.filter((c) => c.win <= 0).map((c) => mk(c.sector, c.win, c.today, false)),
    rising_total: 0, falling_total: 0,
    state_changes: [], state_changes_total: 0,
    cue_basis: "window",
  } as IntradayStatePoint;
}

describe("buildHeatMatrix 行集排序与格值", () => {
  it("行按当日|today_net_yi|降序、top10 截断", async () => {
    const { buildHeatMatrix } = await import("../components/intraday/IntradaySectorHeatmap");
    const sectors = Array.from({ length: 15 }, (_, i) => ({
      sector: `板块${i}`, win: i, today: 100 - i * 10,
    }));
    const tl = [point("10:00", sectors)];
    const heat = buildHeatMatrix(tl);
    expect(heat.rows).toHaveLength(10);
    expect(heat.rows[0].sector).toBe("板块0");   // |today| 最大
    expect(heat.rows[0].rank).toBe(1);
    // top10 含 |today| 反超的后续板块（如板块14=40 > 板块9=10）
  });

  it("格值：rising+falling 合并取 window_net_yi；未进榜=undefined", async () => {
    const { buildHeatMatrix } = await import("../components/intraday/IntradaySectorHeatmap");
    const tl = [
      point("10:00", [{ sector: "半导体", win: 5, today: 50 }, { sector: "白酒", win: -3, today: 30 }]),
      point("10:10", [{ sector: "半导体", win: 8, today: 60 }]),  // 白酒该档未进
    ];
    const heat = buildHeatMatrix(tl);
    const semi = heat.matrix.get("半导体");
    const wine = heat.matrix.get("白酒");
    expect(semi?.[0]?.value).toBe(5);
    expect(semi?.[1]?.value).toBe(8);
    expect(wine?.[0]?.value).toBe(-3);
    expect(wine?.[1]?.value).toBeUndefined(); // 未进该档 cue 榜
  });

  it("missing 档格值=null（数据缺失/未来档）", async () => {
    const { buildHeatMatrix } = await import("../components/intraday/IntradaySectorHeatmap");
    const tl = [
      point("10:00", [{ sector: "半导体", win: 5, today: 50 }]),
      { ...point("15:00", []), missing: true },
    ];
    const heat = buildHeatMatrix(tl);
    const cells = heat.matrix.get("半导体");
    expect(cells?.[0]?.value).toBe(5);
    expect(cells?.[1]?.value).toBeNull(); // missing → null
  });
});

describe("heatColor 颜色归一", () => {
  it("正值橙红系、负值冷绿系、量级按 maxAbs 归一", async () => {
    const { heatColor } = await import("../components/intraday/IntradaySectorHeatmap");
    const pos = heatColor(8, 10);
    const neg = heatColor(-8, 10);
    expect(pos).toContain("rgb");
    expect(neg).toContain("rgb");
    expect(pos).not.toEqual(neg);
    // 零值=最浅
    expect(heatColor(0.1, 10)).toContain("rgb(25");  // 最浅橙（0.1/10=1%强度）
    expect(heatColor(-0.1, 10)).toContain("rgb");  // 冷绿系 // 浅绿
    // maxAbs=0 不炸
    expect(heatColor(5, 0)).toContain("#");
  });
});

describe("三态视觉区分", () => {
  it("未进榜=灰斜线纹理（CSS 渐变），数据缺失=骨白，有色=实际值", () => {
    expect(source).toContain("repeating-linear-gradient");
    expect(source).toContain("该时段未进榜");
    expect(source).toContain("数据缺失/未来档");
    expect(source).toContain("#fbfcfd");  // 骨白
  });

  it("格内有值时显示数字（≥1亿显整数）", () => {
    expect(source).toContain("Math.abs(v) >= 1");
  });
});

describe("列标签抽稀", () => {
  it("只显整点半点标签，其余空串", () => {
    expect(source).toContain("GRID_COLS_LABELS");
    for (const t of ["09:30", "10:00", "10:30", "11:30", "13:00", "14:00", "15:00"]) {
      expect(source).toContain(`"${t}"`);
    }
    expect(source).toMatch(/GRID_COLS_LABELS\.has\(time\) \? time : ""/);
  });
});

describe("页面接线与落位", () => {
  it("热力面板在天眼之后、情绪之前；节奏带已从页面下线（2026-12-11 方案 A）", () => {
    // 查 JSX 渲染位置（import 在文件头部不影响）：天眼 → 热力 → 情绪（= STAGE_TABS 序 6→7→8）
    const skyeyeAt = page.indexOf('<SkyeyeFeedPanel');
    const heatAt = page.indexOf('<IntradaySectorHeatmap');
    const sentimentAt = page.indexOf('<IntradaySentimentPanel');
    expect(skyeyeAt).toBeGreaterThan(-1);
    expect(heatAt).toBeGreaterThan(skyeyeAt);
    expect(sentimentAt).toBeGreaterThan(heatAt);
    // 节奏带不再挂载/导入（文件保留供纯函数单测与回退，锚点 id 一并退场）
    expect(page).not.toContain("<IntradayStateBand");
    expect(page).not.toContain('from "./intraday/IntradayStateBand"');
    expect(page).not.toContain("id={SECTION_ID_OF.band}");
  });

  it("60s 轮询共用同一条数据管道（零额外请求）", () => {
    // 组件接收 data/loading 同源 props，不自带 fetch；行名下钻回调由页面供给（稳定 useCallback）
    expect(page).toContain("<IntradaySectorHeatmap data={data} loading={loading} onSelect={onSelectHeatmapSector} />");
    expect(page).toContain("const onSelectHeatmapSector = useCallback((sector: string, family?: string) => {");
    expect(page).toContain('router.push(`/?${params.toString()}#decision-workbench`);');
    expect(source).not.toContain("fetch");
    expect(source).not.toContain("getIntradayState");
  });

  it("PNG 导出兼容：斜线纹理用 CSS 渐变（不用 SVG/canvas）", () => {
    expect(source).toContain("repeating-linear-gradient");
    expect(source).not.toContain("<svg");
    expect(source).not.toContain("canvas");
  });
});

// ---- 2026-12-11 方案 A：节奏带从 /intraday 下线，热力面板承接两项唯一资产 ----
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

function monitorOf(timeline: IntradayStatePoint[], rhythmSummary?: string): IntradayStateMonitor {
  return {
    status: "ready", status_label: "盘中状态已记录", trade_date: "2026-12-11",
    current_snapshot: { status_label: "正常", items: [] } as unknown as IntradayStateMonitor["current_snapshot"],
    snapshot_count: timeline.length, latest_snapshot_at: timeline.at(-1)?.snapshot_at ?? null,
    previous_snapshot_at: null, market_state: "mixed", market_state_label: "平衡", market_conclusion: "",
    rhythm_summary: rhythmSummary,
    camp_flows: [], overall_change: null, changes: [], timeline,
    source_routing: [], is_intraday_session: true, refresh_interval_minutes: 10,
  } as IntradayStateMonitor;
}

describe("方案 A · buildHeatMatrix 行元数据（行名显示 + 下钻家族）", () => {
  it("rows 每项携带 { sector, displayName, family, rank }：displayName=sector_display||sector，family=首个非空 cue.family", async () => {
    const { buildHeatMatrix } = await import("../components/intraday/IntradaySectorHeatmap");
    const base = point("10:00", [{ sector: "CPO概念", win: 5, today: 50 }, { sector: "白酒", win: -3, today: 30 }]);
    const cues = [...base.rising, ...base.falling];
    const enriched: IntradayStatePoint = {
      ...base,
      rising: [{ ...cues[0], sector_display: "共封装光学(CPO)", family: "算力" }],
      falling: [{ ...cues[1] }], // 无显示名/家族 → 回退原名、family=null
    };
    const heat = buildHeatMatrix([enriched]);
    expect(heat.rows).toHaveLength(2);
    expect(heat.rows[0]).toEqual({ sector: "CPO概念", displayName: "共封装光学(CPO)", family: "算力", rank: 1 });
    expect(heat.rows[1]).toEqual({ sector: "白酒", displayName: "白酒", family: null, rank: 2 });
    // 矩阵仍以东财原名（sector）为键——显示名不参与取数
    expect(heat.matrix.get("CPO概念")?.[0]?.value).toBe(5);
    expect(heat.matrix.has("共封装光学(CPO)")).toBe(false);
  });
});

describe("方案 A · 「全天节奏」导读条（rhythm_summary 自节奏带迁入）", () => {
  const summary = "09:30 防守退潮 · 科技回流 → 10:00 科技、动态新方向 领涨 · 核心主线 承压";

  it("有矩阵行时：导读条在面板头与矩阵之间展示全文，不带 role=status（只读导读不做实时播报区）", () => {
    const html = renderToStaticMarkup(createElement(IntradaySectorHeatmap, {
      data: monitorOf([point("10:00", [{ sector: "半导体", win: 5, today: 50 }])], summary),
      loading: false,
    }));
    expect(html).toContain('aria-label="全天节奏"');
    expect(html).toContain(`<strong>${summary}</strong>`);
    expect(html).not.toContain('role="status"');
    // 位置：面板头之后、矩阵滚动区之前
    const barAt = html.indexOf('aria-label="全天节奏"');
    expect(barAt).toBeGreaterThan(html.indexOf("<h2>板块轮动热力</h2>"));
    expect(html.indexOf("intraday-heatmap-scroll")).toBeGreaterThan(barAt);
  });

  it("早盘空态（rows=[]）：矩阵尚无行，导读条照常展示（与 timeline 同源，不依赖矩阵）", () => {
    const emptyPoint: IntradayStatePoint = { ...point("09:31", []), missing: true, gap_kind: "gap" };
    const html = renderToStaticMarkup(createElement(IntradaySectorHeatmap, {
      data: monitorOf([emptyPoint], summary),
      loading: false,
    }));
    expect(html).toContain("暂无板块轮动数据");
    expect(html).toContain('aria-label="全天节奏"');
    expect(html).toContain(`<strong>${summary}</strong>`);
    expect(html).not.toContain('role="status"');
  });

  it("rhythm_summary 为空/空白时不渲染导读条；加载首帧（data=null）也不渲染", () => {
    const blank = renderToStaticMarkup(createElement(IntradaySectorHeatmap, {
      data: monitorOf([point("10:00", [{ sector: "半导体", win: 5, today: 50 }])], "  "),
      loading: false,
    }));
    expect(blank).not.toContain('aria-label="全天节奏"');
    expect(blank).not.toContain("全天节奏");
    const loading = renderToStaticMarkup(createElement(IntradaySectorHeatmap, { data: null, loading: true }));
    expect(loading).toContain("正在读取...");
    expect(loading).not.toContain("全天节奏");
  });
});

describe("方案 A · 行名点击下钻判词工作台（onSelect 可选）", () => {
  const rowOf = (sector: string) => point("10:00", [{ sector, win: 5, today: 50 }]).rising[0];

  it("传 onSelect：行名渲染为 button，点击回传 (sector 原名, family)；无家族回传 undefined", async () => {
    const base = rowOf("CPO概念");
    const timeline: IntradayStatePoint[] = [{
      ...point("10:00", []),
      rising: [{ ...base, sector_display: "共封装光学(CPO)", family: "算力" }],
      falling: [],
    }, {
      ...point("10:10", []),
      rising: [rowOf("白酒")],
      falling: [],
    }];
    let renderer!: ReturnType<typeof create>;
    const onSelect = vi.fn();
    await act(async () => {
      renderer = create(createElement(IntradaySectorHeatmap, { data: monitorOf(timeline), loading: false, onSelect }));
    });
    try {
      const rowButtons = renderer.root.findAll(
        (n) => n.type === "button" && n.props.title === "点击进入判词工作台",
      );
      expect(rowButtons).toHaveLength(2);
      // 行名显示显示名（sector_display），下钻参数用东财原名
      expect(rowButtons.map((b) => flatText(b))).toEqual(["共封装光学(CPO)", "白酒"]);
      await act(async () => { rowButtons[0].props.onClick(); });
      expect(onSelect).toHaveBeenLastCalledWith("CPO概念", "算力");
      await act(async () => { rowButtons[1].props.onClick(); });
      expect(onSelect).toHaveBeenLastCalledWith("白酒", undefined);
      expect(onSelect).toHaveBeenCalledTimes(2);
    } finally {
      await act(async () => { renderer.unmount(); });
    }
  });

  it("未传 onSelect：行名保持纯文本 span，面板内零 button（不渲染空回调的假按钮）", () => {
    const html = renderToStaticMarkup(createElement(IntradaySectorHeatmap, {
      data: monitorOf([point("10:00", [{ sector: "半导体", win: 5, today: 50 }])]),
      loading: false,
    }));
    expect(html).not.toContain("<button");
    expect(html).not.toContain("点击进入判词工作台");
    expect(html).toContain("半导体");
  });

  it("SSR 首帧零水合风险：纯展示，不读时钟/本地存储，导读条与行名首帧即定", () => {
    const first = renderToStaticMarkup(createElement(IntradaySectorHeatmap, {
      data: monitorOf([point("10:00", [{ sector: "半导体", win: 5, today: 50 }])], "10:00 科技领涨"),
      loading: false,
      onSelect: () => {},
    }));
    const second = renderToStaticMarkup(createElement(IntradaySectorHeatmap, {
      data: monitorOf([point("10:00", [{ sector: "半导体", win: 5, today: 50 }])], "10:00 科技领涨"),
      loading: false,
      onSelect: () => {},
    }));
    expect(first).toBe(second);
    for (const forbidden of ["Date.now", "dayjs", "new Date", "window.", "localStorage"]) {
      expect(source).not.toContain(forbidden);
    }
  });
});

function flatText(node: unknown): string {
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(flatText).join("");
  if (node && typeof node === "object" && "children" in (node as { children?: unknown })) {
    return flatText((node as { children?: unknown }).children);
  }
  return "";
}
