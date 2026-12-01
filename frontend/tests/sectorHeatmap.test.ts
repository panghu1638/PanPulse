/** 板块轮动热力面板（2026-10-14 C案联审定稿）：
 *  行=当日累计|today_net_yi| top10 动态排序；格=window_net_yi 颜色归一；
 *  未进cue榜=灰+斜线 vs 数据缺失/未来档=骨白 三态区分；标签抽稀；
 *  落位=节奏带与资金分层之间；PNG 导出兼容（CSS 渐变纹理）。 */
import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import type { IntradayStatePoint } from "@/types";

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
  it("热力面板在节奏带之后、情绪之前", () => {
    // 查 JSX 渲染位置（import 在文件头部不影响）
    const bandAt = page.indexOf('<IntradayStateBand');
    const heatAt = page.indexOf('<IntradaySectorHeatmap');
    const sentimentAt = page.indexOf('<IntradaySentimentPanel');
    expect(bandAt).toBeGreaterThan(-1);
    expect(heatAt).toBeGreaterThan(bandAt);
    expect(sentimentAt).toBeGreaterThan(heatAt);
  });

  it("60s 轮询共用同一条数据管道（零额外请求）", () => {
    // 组件接收 data/loading 同源 props，不自带 fetch
    expect(page).toContain("<IntradaySectorHeatmap data={data} loading={loading}");
    expect(source).not.toContain("fetch");
    expect(source).not.toContain("getIntradayState");
  });

  it("PNG 导出兼容：斜线纹理用 CSS 渐变（不用 SVG/canvas）", () => {
    expect(source).toContain("repeating-linear-gradient");
    expect(source).not.toContain("<svg");
    expect(source).not.toContain("canvas");
  });
});
