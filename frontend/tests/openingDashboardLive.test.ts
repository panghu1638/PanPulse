import { describe, expect, it } from "vitest";
import {
  LIVE_OPEN_COUNT,
  buildLiveHighRisk,
  compareRotation,
  liveIndustryCounts,
  liveSentimentNumbers,
  mergeLiveDay,
  rotationPrevCounts,
  turnoverThresholdLive,
  rotationPrevDate,
} from "@/lib/openingDashboard";
import type { MarketLimitStock, OpeningSentimentDay } from "@/types";

function poolStock(
  symbol: string,
  streak: number,
  turnover: number | null,
  mv: number | null,
  openCount: number,
  board?: string,
): MarketLimitStock {
  return {
    symbol,
    ts_code: `${symbol}.SZ`,
    name: `股${symbol}`,
    industry: "基础行业",
    board_display: board,
    price: 10,
    pct_chg: 10,
    amount_yi: 5,
    turnover_pct: turnover,
    sealed_amount_yi: 1,
    float_mv_yi: mv,
    streak,
    limit_days: streak,
    limit_count: streak,
    first_limit_time: "09:31",
    last_limit_time: "09:31",
    open_count: openCount,
  };
}

describe("turnoverThresholdLive", () => {
  it("mirrors backend thresholds (60亿+ 盘降档)", () => {
    expect(turnoverThresholdLive(30)).toBe(20);
    expect(turnoverThresholdLive(59.9)).toBe(20);
    expect(turnoverThresholdLive(60)).toBe(15);
    expect(turnoverThresholdLive(null)).toBe(20);
  });
});

describe("buildLiveHighRisk", () => {
  it("flags streak>=2 stocks crossing turnover or open-count bar", () => {
    const out = buildLiveHighRisk([
      poolStock("000017", 7, 25.1, 50.5, 14),   // 换手+开板双超标
      poolStock("002742", 4, 42.0, 32.7, 3),    // 换手超标
      poolStock("603011", 2, 16.6, 136.7, 10),  // 大盘低阈值命中+开板
      poolStock("002709", 5, 1.0, 37.4, 0),     // 健康 → 不入
      poolStock("600001", 1, 50.0, 20, 9),      // 首板 → 不入（连板≥2 才盯）
    ]);
    expect(out.map((s) => s.ts_code)).toEqual(["000017.SZ", "002742.SZ", "603011.SZ"]);
    expect(out[0].reasons).toEqual(["换手25%>20", "开板14次"]);
    expect(out[2].reasons).toEqual(["换手17%>15", "开板10次"]);
  });

  it("open-count bar mirrors backend LIVE_OPEN_COUNT=5", () => {
    const only = buildLiveHighRisk([poolStock("600479", 3, 5, 55, LIVE_OPEN_COUNT)]);
    expect(only[0].reasons).toEqual([`开板${LIVE_OPEN_COUNT}次`]);
  });

  it("uses board_display over raw industry (壳行业票跟概念)", () => {
    const out = buildLiveHighRisk([poolStock("600001", 3, 30, 30, 0, "算力概念")]);
    expect(out[0].industry).toBe("算力概念");
  });

  it("sorts by streak desc then turnover desc", () => {
    const out = buildLiveHighRisk([
      poolStock("000002", 2, 50, 30, 0),
      poolStock("000003", 6, 25, 40, 0),
    ]);
    expect(out.map((s) => s.ts_code)).toEqual(["000003.SZ", "000002.SZ"]);
  });
});

describe("liveSentimentNumbers", () => {
  it("derives four numbers from live pools", () => {
    const up = [
      poolStock("a", 7, 10, 50, 0),
      poolStock("b", 2, 10, 50, 0),
      poolStock("c", 1, 10, 50, 0),
    ];
    const broken = [poolStock("d", 1, 10, 50, 0), poolStock("e", 1, 10, 50, 0)];
    const n = liveSentimentNumbers(up, broken);
    expect(n.pool).toBe(3);
    expect(n.top_streak).toBe(7);
    expect(n.lianban).toBe(2);
    expect(n.broken).toBe(2);
    expect(n.broken_rate).toBe(40);
  });

  it("empty pools yield null rate not NaN", () => {
    expect(liveSentimentNumbers([], []).broken_rate).toBeNull();
  });
});

describe("mergeLiveDay", () => {
  const days: OpeningSentimentDay[] = [
    { date: "2026-08-27", pool: 78, top_streak: 6, lianban: 16, broken: 17, broken_rate: 18.1 },
    { date: "2026-08-28", pool: 83, top_streak: 7, lianban: 18, broken: 16, broken_rate: 16.3 },
  ];

  it("appends live day after archive", () => {
    const merged = mergeLiveDay(days, {
      pool: 60, top_streak: 5, lianban: 12, broken: 6, broken_rate: 9.1,
    }, "2026-08-31");
    expect(merged).toHaveLength(3);
    expect(merged[2].date).toBe("2026-08-31");
    expect(merged[2].pool).toBe(60);
  });

  it("replaces last archive day when viewing that same day", () => {
    const merged = mergeLiveDay(days, {
      pool: 85, top_streak: 7, lianban: 19, broken: 15, broken_rate: 15,
    }, "2026-08-28");
    expect(merged).toHaveLength(2);
    expect(merged[1].pool).toBe(85);
  });

  it("empty history still yields the live point", () => {
    const merged = mergeLiveDay([], {
      pool: 10, top_streak: 3, lianban: 2, broken: 1, broken_rate: 9.1,
    }, "2026-08-31");
    expect(merged).toHaveLength(1);
  });
});

describe("rotation compare", () => {
  it("compares today vs prev with arrows and >=2 noise filter", () => {
    const rows = compareRotation(
      { 农药化肥: 3, 种植业: 5, 元器件: 1, 软件服务: 4 },
      { 农药化肥: 5, 种植业: 3, 元器件: 2, 化工原料: 4 },
    );
    const byName = Object.fromEntries(rows.map((r) => [r.industry, r]));
    // 元器件 今1昨2 都 <2? 今1<2 但昨2≥2 → 应入列（≥2 任一侧）
    expect(byName.农药化肥).toMatchObject({ today: 3, prev: 5, arrow: "down" });
    expect(byName.种植业).toMatchObject({ today: 5, prev: 3, arrow: "up" });
    expect(byName.软件服务).toMatchObject({ today: 4, prev: 0, arrow: "up" });
    expect(byName.化工原料).toMatchObject({ today: 0, prev: 4, arrow: "down" });
    expect(byName.元器件).toMatchObject({ today: 1, prev: 2, arrow: "down" });
    // 排序：今日降序
    expect(rows[0].industry).toBe("种植业");
  });

  it("drops industries never reaching 2 on either side", () => {
    const rows = compareRotation({ 独行: 1 }, { 独行: 1 });
    expect(rows).toEqual([]);
  });

  it("liveIndustryCounts groups by board_display first", () => {
    const counts = liveIndustryCounts([
      poolStock("a", 1, 1, 10, 0, "算力概念"),
      poolStock("b", 1, 1, 10, 0, "算力概念"),
      poolStock("c", 1, 1, 10, 0),
    ]);
    expect(counts).toEqual({ 算力概念: 2, 基础行业: 1 });
  });

  it("rotationPrevCounts picks last column strictly before viewing date", () => {
    const rotation = {
      dates: ["2026-08-26", "2026-08-27", "2026-08-28"],
      rows: [
        { industry: "农药化肥", counts: [1, 1, 5] },
        { industry: "元器件", counts: [3, 6, 3] },
      ],
    };
    // 看今天（live 8/31）：基准=08-28 列
    expect(rotationPrevCounts(rotation, "2026-08-31")).toEqual({ 农药化肥: 5, 元器件: 3 });
    // 看历史日 08-27：基准=08-26 列
    expect(rotationPrevCounts(rotation, "2026-08-27")).toEqual({ 农药化肥: 1, 元器件: 3 });
    // 比窗口首日更早 → 空
    expect(rotationPrevCounts(rotation, "2026-08-25")).toEqual({});
  });
});

describe("rotationPrevDate", () => {
  it("returns last date strictly before viewing date", () => {
    const rotation = { dates: ["2026-08-26", "2026-08-27", "2026-08-28"] };
    expect(rotationPrevDate(rotation, "2026-08-31")).toBe("2026-08-28");
    expect(rotationPrevDate(rotation, "2026-08-27")).toBe("2026-08-26");
    expect(rotationPrevDate(rotation, "2026-08-25")).toBeNull();
    expect(rotationPrevDate(null, "2026-08-31")).toBeNull();
  });
});
