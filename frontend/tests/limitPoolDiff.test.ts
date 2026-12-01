import { describe, expect, it } from "vitest";
import dayjs from "dayjs";
import { isBucketWithinRetention, limitBucketKey5m } from "@/lib/intradaySession";
import { buildSectorSealSegments, diffLimitPools } from "@/components/market-heat/shared";
import type { MarketLimitStock, MarketLimitSnapshotBaseline } from "@/types";

function stock(overrides: Partial<MarketLimitStock> & { ts_code: string }): MarketLimitStock {
  return {
    symbol: overrides.ts_code.split(".")[0],
    name: "样本",
    industry: "测试",
    price: 10,
    pct_chg: 9.98,
    amount_yi: 5,
    turnover_pct: 10,
    sealed_amount_yi: 1,
    streak: 1,
    limit_days: 1,
    limit_count: 1,
    first_limit_time: "09:31",
    last_limit_time: "09:31",
    open_count: 0,
    ...overrides,
  } as MarketLimitStock;
}

function baseline(overrides: Partial<MarketLimitSnapshotBaseline> = {}): MarketLimitSnapshotBaseline {
  return {
    bucket: "2026-08-17 10:00",
    up: ["000936.SZ"],
    down: [],
    broken: ["300862.SZ"],
    streaks: { "000936.SZ": 2 },
    ...overrides,
  };
}

describe("limitBucketKey5m", () => {
  it("分钟向下取整到5分钟", () => {
    expect(limitBucketKey5m(dayjs("2026-08-17 10:03:41"))).toBe("2026-08-17 10:00");
    expect(limitBucketKey5m(dayjs("2026-08-17 10:05:00"))).toBe("2026-08-17 10:05");
    expect(limitBucketKey5m(dayjs("2026-08-17 14:59:59"))).toBe("2026-08-17 14:55");
  });
});

describe("isBucketWithinRetention", () => {
  it("相邻桶内可见，跨两桶后消失", () => {
    expect(isBucketWithinRetention("2026-08-17 10:00", "2026-08-17 10:05")).toBe(true);
    expect(isBucketWithinRetention("2026-08-17 10:00", "2026-08-17 10:10")).toBe(false);
    expect(isBucketWithinRetention("bad", "2026-08-17 10:05")).toBe(false);
  });
});

describe("diffLimitPools", () => {
  it("无基线返回全空（历史回看不亮徽章）", () => {
    const diff = diffLimitPools(null, { up: [stock({ ts_code: "000936.SZ" })], down: [], broken: [] });
    expect(diff.newBroken.size).toBe(0);
    expect(diff.promoted.size).toBe(0);
  });

  it("识别新炸板/新跌停/新首板", () => {
    const diff = diffLimitPools(baseline(), {
      up: [stock({ ts_code: "002632.SZ", streak: 1 })],
      down: [stock({ ts_code: "605179.SH", streak: 1 })],
      broken: [stock({ ts_code: "300862.SZ" }), stock({ ts_code: "301516.SZ" })],
    });
    expect(diff.newBroken.has("301516.SZ")).toBe(true);
    expect(diff.newBroken.has("300862.SZ")).toBe(false);
    expect(diff.newDown.has("605179.SH")).toBe(true);
    expect(diff.newFirstBoard.has("002632.SZ")).toBe(true);
  });

  it("识别晋级（连板数提高）且首板不误判为晋级", () => {
    const diff = diffLimitPools(baseline(), {
      up: [
        stock({ ts_code: "000936.SZ", streak: 3 }),
        stock({ ts_code: "002632.SZ", streak: 1 }),
      ],
      down: [],
      broken: [],
    });
    expect(diff.promoted.get("000936.SZ")).toBe(3);
    expect(diff.promoted.has("002632.SZ")).toBe(false);
  });

  it("连板数不变的票不亮晋级徽章", () => {
    const diff = diffLimitPools(baseline(), {
      up: [stock({ ts_code: "000936.SZ", streak: 2 })],
      down: [],
      broken: [],
    });
    expect(diff.promoted.size).toBe(0);
  });

  it("炸后回封（前一桶不在涨停池）不误报晋级", () => {
    // 3板股前一桶在炸板池：streaks 无记录，回封后连板数仍是 3，
    // 不是「↑3板晋级」——晋级只属于前一桶在池且连板数提高的票
    const diff = diffLimitPools(baseline(), {
      up: [stock({ ts_code: "301111.SZ", streak: 3 })],
      down: [],
      broken: [],
    });
    expect(diff.promoted.size).toBe(0);
  });
});

describe("buildSectorSealSegments", () => {
  const buckets = (entries: Array<[string, string[]]>) =>
    entries.map(([bucket, codes]) => ({ bucket, new_up_symbols: codes }));
  /** 生成 from→to 每5分钟连续桶（真实页面轮询节奏），newAt 指定某些桶的新进 */
  const contiguous = (from: string, to: string, newAt: Record<string, string[]> = {}) => {
    const out: Array<{ bucket: string; new_up_symbols: string[] }> = [];
    let cursor = dayjs(from);
    const end = dayjs(to);
    while (cursor.isBefore(end) || cursor.isSame(end)) {
      const key = cursor.format("YYYY-MM-DD HH:mm");
      out.push({ bucket: key, new_up_symbols: newAt[key] || [] });
      cursor = cursor.add(5, "minute");
    }
    return out;
  };

  it("首桶整池+各桶新进按10分钟段聚合板块，安静窗口不出行", () => {
    const segments = buildSectorSealSegments(
      contiguous("2026-08-17 09:35", "2026-08-17 10:05", {
        "2026-08-17 09:40": ["300001.SZ"],
        "2026-08-17 10:05": ["600001.SH"],
      }),
      {
        up: [
          stock({ ts_code: "000001.SZ", industry: "算力" }),
          stock({ ts_code: "000002.SZ", industry: "半导体" }),
          stock({ ts_code: "300001.SZ", industry: "算力" }),
          stock({ ts_code: "600001.SH", industry: "半导体" }),
        ],
        broken: [],
      },
      { firstUpPool: ["000001.SZ", "000002.SZ"] },
    );
    // 09:45–10:00 之间无新进：10分钟档下这些空段不返回（09:40/09:50 段被过滤）
    expect(segments.map((segment) => segment.label)).toEqual(["09:30", "10:00"]);
    expect(segments[0].stats).toEqual([
      { board: "算力", count: 2, reSealCount: 0 },
      { board: "半导体", count: 1, reSealCount: 0 },
    ]);
    expect(segments[1].stats).toEqual([{ board: "半导体", count: 1, reSealCount: 0 }]);
  });

  it("炸后回封按回封时段再计并标记回流", () => {
    const segments = buildSectorSealSegments(
      contiguous("2026-08-17 09:35", "2026-08-17 10:35", {
        "2026-08-17 10:35": ["000001.SZ"],
      }),
      { up: [stock({ ts_code: "000001.SZ", industry: "算力" })], broken: [] },
      { firstUpPool: ["000001.SZ"] },
    );
    const reflowSegment = segments.find((segment) => segment.label === "10:30");
    expect(reflowSegment?.stats).toEqual([{ board: "算力", count: 1, reSealCount: 1 }]);
  });

  it("午休跳桶不回退：13:00桶新进归13:00段", () => {
    const segments = buildSectorSealSegments(
      [
        ...contiguous("2026-08-17 09:35", "2026-08-17 11:30", { "2026-08-17 11:25": ["000001.SZ"] }),
        ...contiguous("2026-08-17 13:00", "2026-08-17 13:05", {
          "2026-08-17 13:00": ["000002.SZ"],
          "2026-08-17 13:05": ["000003.SZ"],
        }),
      ],
      {
        up: [
          stock({ ts_code: "000001.SZ", industry: "算力" }),
          stock({ ts_code: "000002.SZ", industry: "算力" }),
          stock({ ts_code: "000003.SZ", industry: "算力" }),
        ],
        broken: [],
      },
      { firstUpPool: [] },
    );
    // 10分钟档：11:25 桶新进回退到 11:20 归段；连续安静窗口全部过滤不出行
    expect(segments.map((segment) => segment.label)).toEqual(["11:20", "13:00"]);
    expect(segments.find((segment) => segment.label === "11:20")?.stats).toEqual([{ board: "算力", count: 1, reSealCount: 0 }]);
    expect(segments.find((segment) => segment.label === "13:00")?.stats).toEqual([{ board: "算力", count: 2, reSealCount: 0 }]);
  });

  it("live新进：同桶覆盖已落库桶，更新桶则追加", () => {
    const pools = {
      up: [stock({ ts_code: "000001.SZ", industry: "算力" }), stock({ ts_code: "300001.SZ", industry: "算力" })],
      broken: [],
    };
    const base = contiguous("2026-08-17 09:35", "2026-08-17 10:00", {
      "2026-08-17 09:40": ["000001.SZ"],
    });
    const overridden = buildSectorSealSegments(base, pools, {
      firstUpPool: [],
      liveEntrants: { bucket: "2026-08-17 09:40", codes: ["300001.SZ"] },
    });
    expect(overridden[0].stats).toEqual([{ board: "算力", count: 1, reSealCount: 0 }]);
    const appended = buildSectorSealSegments(base, pools, {
      firstUpPool: [],
      liveEntrants: { bucket: "2026-08-17 10:05", codes: ["300001.SZ"] },
    });
    expect(appended).toHaveLength(2);
    expect(appended[1].label).toBe("10:00");
    expect(appended[1].stats).toEqual([{ board: "算力", count: 1, reSealCount: 0 }]);
  });

  it("集合竞价首桶（09:25一字板）归开盘首段而非09:00", () => {
    const segments = buildSectorSealSegments(
      buckets([["2026-08-20 09:25", []], ["2026-08-20 09:35", ["000001.SZ"]]]),
      { up: [stock({ ts_code: "000001.SZ", industry: "算力" })], broken: [] },
      { firstUpPool: ["000002.SZ"] },
    );
    expect(segments.map((segment) => segment.label)).toEqual(["09:30"]);
    expect(segments[0].total).toBe(2);
  });

  it("晚启动记录日：首池归「早盘」累计段，不冒充首个观察段", () => {
    const segments = buildSectorSealSegments(
      contiguous("2026-08-19 11:05", "2026-08-19 11:25", { "2026-08-19 11:25": ["000001.SZ"] }),
      {
        up: [stock({ ts_code: "000001.SZ", industry: "算力" }), stock({ ts_code: "000002.SZ", industry: "半导体" })],
        broken: [],
      },
      { firstUpPool: ["000002.SZ"] },
    );
    expect(segments[0]).toMatchObject({ label: "早盘", endLabel: "11:05", total: 1 });
    expect(segments[0].gapNote).toContain("开盘至11:05");
    expect(segments[0].stats).toEqual([{ board: "半导体", count: 1, reSealCount: 0 }]);
    expect(segments[1]).toMatchObject({ label: "11:20", total: 1 });
  });

  it("盘中关页重连：断档期间封板归「断档」段，不冒充相邻时段", () => {
    const segments = buildSectorSealSegments(
      buckets([
        ["2026-08-20 09:35", []],
        ["2026-08-20 09:40", ["000001.SZ"]],
        ["2026-08-20 13:40", ["000002.SZ"]],
        ["2026-08-20 13:45", ["000003.SZ"]],
      ]),
      {
        up: [
          stock({ ts_code: "000001.SZ", industry: "算力" }),
          stock({ ts_code: "000002.SZ", industry: "半导体" }),
          stock({ ts_code: "000003.SZ", industry: "算力" }),
        ],
        broken: [],
      },
      { firstUpPool: [] },
    );
    expect(segments.map((segment) => segment.label)).toEqual(["09:30", "断档", "13:40"]);
    expect(segments[1].gapNote).toContain("09:40–13:40");
    expect(segments[1].stats).toEqual([{ board: "半导体", count: 1, reSealCount: 0 }]);
    expect(segments[2].stats).toEqual([{ board: "算力", count: 1, reSealCount: 0 }]);
  });

  it("归属不到当日池的代码只进段总数不进板块统计", () => {
    const segments = buildSectorSealSegments(
      buckets([["2026-08-17 09:35", []], ["2026-08-17 09:40", ["999999.SZ"]]]),
      { up: [], broken: [] },
      { firstUpPool: [] },
    );
    expect(segments[0].total).toBe(1);
    expect(segments[0].stats).toEqual([]);
  });

  /** 双流桶：[bucket, 新进涨停, 新进炸板] */
  const dual = (entries: Array<[string, string[], string[]]>) =>
    entries.map(([bucket, seals, breaks]) => ({
      bucket, new_up_symbols: seals, new_broken_symbols: breaks,
    }));

  it("新炸双流：同段时间轴红绿并列，回封后再炸标「再炸」", () => {
    const segments = buildSectorSealSegments(
      dual([
        ["2026-08-20 09:35", [], []],
        ["2026-08-20 09:40", ["000001.SZ"], []],
        ["2026-08-20 09:45", [], ["300001.SZ", "600001.SH"]],
        ["2026-08-20 09:50", [], ["600001.SH"]],
      ]),
      {
        up: [stock({ ts_code: "000001.SZ", industry: "算力" })],
        broken: [
          stock({ ts_code: "300001.SZ", industry: "半导体" }),
          stock({ ts_code: "600001.SH", industry: "算力" }),
        ],
      },
      { firstUpPool: [], firstBrokenPool: [] },
    );
    // 10分钟档：09:30 段只有新封，09:45 桶的新炸（回退5分钟）归 09:40 段红行
    expect(segments.map((segment) => segment.label)).toEqual(["09:30", "09:40"]);
    expect(segments[0].total).toBe(1);
    expect(segments[0].stats).toEqual([{ board: "算力", count: 1, reSealCount: 0 }]);
    expect(segments[1].brokenTotal).toBe(3);
    expect(segments[1].brokenStats).toEqual([
      { board: "算力", count: 2, reBreakCount: 1 },
      { board: "半导体", count: 1, reBreakCount: 0 },
    ]);
  });

  it("首桶炸板池种子：早盘已炸的票再炸计「再炸」", () => {
    const segments = buildSectorSealSegments(
      dual([
        ["2026-08-20 09:35", [], []],
        ["2026-08-20 09:40", [], ["600001.SH"]],
      ]),
      { up: [], broken: [stock({ ts_code: "600001.SH", industry: "算力" })] },
      { firstUpPool: [], firstBrokenPool: ["600001.SH"] },
    );
    expect(segments[0].brokenTotal).toBe(2);
    expect(segments[0].brokenStats).toEqual([{ board: "算力", count: 2, reBreakCount: 1 }]);
  });

  it("live新炸：同桶覆盖已落库桶，更新桶则追加", () => {
    const pools = {
      up: [],
      broken: [stock({ ts_code: "300001.SZ", industry: "算力" })],
    };
    const base = dual([
      ["2026-08-17 09:35", [], []],
      ["2026-08-17 09:40", [], ["000001.SZ"]],
      ["2026-08-17 09:45", [], []],
      ["2026-08-17 09:50", [], []],
      ["2026-08-17 09:55", [], []],
      ["2026-08-17 10:00", [], []],
    ]);
    const overridden = buildSectorSealSegments(base, pools, {
      firstUpPool: [], firstBrokenPool: [],
      liveBrokenEntrants: { bucket: "2026-08-17 09:40", codes: ["300001.SZ"] },
    });
    expect(overridden[0].brokenStats).toEqual([{ board: "算力", count: 1, reBreakCount: 0 }]);
    const appended = buildSectorSealSegments(base, pools, {
      firstUpPool: [], firstBrokenPool: [],
      liveBrokenEntrants: { bucket: "2026-08-17 10:05", codes: ["300001.SZ"] },
    });
    expect(appended).toHaveLength(2);
    expect(appended[1].label).toBe("10:00");
    expect(appended[1].brokenTotal).toBe(1);
  });

  it("断档段：新封与新炸都归断档段不冒充相邻时段", () => {
    const segments = buildSectorSealSegments(
      dual([
        ["2026-08-20 09:35", [], []],
        ["2026-08-20 09:40", ["000001.SZ"], []],
        ["2026-08-20 13:40", ["000002.SZ"], ["600001.SH"]],
        ["2026-08-20 13:45", [], []],
      ]),
      {
        up: [
          stock({ ts_code: "000001.SZ", industry: "算力" }),
          stock({ ts_code: "000002.SZ", industry: "半导体" }),
        ],
        broken: [stock({ ts_code: "600001.SH", industry: "算力" })],
      },
      { firstUpPool: [], firstBrokenPool: [] },
    );
    expect(segments.map((segment) => segment.label)).toEqual(["09:30", "断档"]);
    expect(segments[1].total).toBe(1);
    expect(segments[1].brokenTotal).toBe(1);
    expect(segments[1].stats).toEqual([{ board: "半导体", count: 1, reSealCount: 0 }]);
    expect(segments[1].brokenStats).toEqual([{ board: "算力", count: 1, reBreakCount: 0 }]);
  });

  it("全天无新炸：每段 brokenTotal=0，红行不渲染", () => {
    const segments = buildSectorSealSegments(
      contiguous("2026-08-17 09:35", "2026-08-17 10:00"),
      { up: [stock({ ts_code: "000001.SZ", industry: "算力" })], broken: [] },
      { firstUpPool: ["000001.SZ"], firstBrokenPool: [] },
    );
    expect(segments.length).toBeGreaterThan(0);
    expect(segments.every((segment) => segment.brokenTotal === 0 && segment.brokenStats.length === 0)).toBe(true);
  });
});
