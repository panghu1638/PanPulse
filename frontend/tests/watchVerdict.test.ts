import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

import { formatLeaderTag, formatVerdictStats } from "@/components/watch/watchVerdict";
import type { VerdictStatsBucket, VerdictStatsResponse } from "@/types";

/** 盘中判词 + 板块龙头区（2026-11-03 上线，2026-12-09 下线渲染与轮询）：
 *  1. 战绩行零样本不编造胜率；
 *  2. 龙头区曾是宿主外包层，复用 WatchTable 不给共享组件加 props（文件保留、纯函数仍锁）；
 *  3. 数据层单例轮询，不在页面裸 setInterval；
 *  4. 盯单页已不再挂载 <WatchLeadersPanel（下线锁：不得复现）。 */

const read = (path: string) => readFileSync(new URL(path, import.meta.url), "utf8");

const bucket = (over: Partial<VerdictStatsBucket>): VerdictStatsBucket => ({
  label: "", n_settled: 0, n_pending: 0, n_total: 0, days: 0,
  mean_t1_net: null, win_rate: null, mean_obs_close: null, ...over,
});

const stats = (over: Partial<VerdictStatsResponse["by_verdict"]>): VerdictStatsResponse => ({
  by_verdict: {
    real: bucket({ label: "真拉" }),
    doubt: bucket({ label: "存疑" }),
    trap: bucket({ label: "疑似诱多" }),
    unknown: bucket({ label: "判不了" }),
    flat: bucket({ label: "未拉升" }),
    dump: bucket({ label: "疑似出货" }),
    washout: bucket({ label: "疑似洗盘" }),
    pullback_doubt: bucket({ label: "回落存疑" }),
    ...over,
  },
  cost_pct: 0.3,
});

describe("判词战绩格式化", () => {
  it("零已结算：只报待结算数，不出胜率", () => {
    const text = formatVerdictStats(stats({ trap: bucket({ label: "疑似诱多", n_pending: 3 }) }));
    expect(text).toBe("判词待结算 3");
    expect(text).not.toContain("胜");
  });

  it("无任何样本 / 接口失败", () => {
    expect(formatVerdictStats(stats({}))).toBe("判词暂无样本");
    expect(formatVerdictStats(null)).toBe("判词战绩暂不可用");
  });

  it("已结算档：样本数、扣成本 T+1 均值、胜率、待结算与成本口径", () => {
    const text = formatVerdictStats(stats({
      real: bucket({ label: "真拉", n_settled: 12, mean_t1_net: 0.8, win_rate: 58.3, n_pending: 2 }),
      trap: bucket({ label: "疑似诱多", n_settled: 9, mean_t1_net: -1.1, win_rate: 33.3 }),
    }));
    expect(text).toBe("真拉 n=12 T+1净+0.80% 胜58% · 疑似诱多 n=9 T+1净-1.10% 胜33% · 待结算2（扣往返0.3%）");
  });

  it("回落判词（2026-11-11 P2）接在拉升判词后，待结算一并计入", () => {
    const text = formatVerdictStats(stats({
      dump: bucket({ label: "疑似出货", n_settled: 5, mean_t1_net: -0.9, win_rate: 20 }),
      washout: bucket({ label: "疑似洗盘", n_pending: 1 }),
    }));
    expect(text).toBe("疑似出货 n=5 T+1净-0.90% 胜20% · 待结算1（扣往返0.3%）");
  });
});

describe("龙头标签", () => {
  it("连板/首封/炸板", () => {
    expect(formatLeaderTag({
      code: "000001", name: "甲", sector: "军工", sector_count: 4, streak: 3,
      first_limit_time: "09:31:05", state: "broken",
    })).toBe("军工 4家 · 3连板 09:31首封 · 已炸板");
    expect(formatLeaderTag({
      code: "000002", name: "乙", sector: "AI", sector_count: 2, streak: 1,
      first_limit_time: null, state: "sealed",
    })).toBe("AI 2家 · 首板");
  });
});

describe("龙头区源码契约", () => {
  const page = () => read("../components/watch/WatchlistMonitorPage.tsx");
  const panel = () => read("../components/watch/WatchLeadersPanel.tsx");
  const table = () => read("../components/watch/WatchTable.tsx");

  it("页面已下线 <WatchLeadersPanel 渲染且不再轮询龙头区（2026-12-09 下线锁）", () => {
    const source = page();
    expect(source).toContain("<WatchTable");
    // 渲染与 import 一并下线（文件保留）：页面源码不得再出现龙头面板标记
    expect(source).not.toContain("<WatchLeadersPanel");
    expect(source).not.toMatch(/^import\s+WatchLeadersPanel\s+from/m);
    // 规则提醒流仍在自选表之后（页尾布局不因下线漂移）
    const table_ = source.indexOf("<WatchTable");
    const feed = source.indexOf("watch-rule-feed");
    expect(table_).toBeGreaterThan(-1);
    expect(feed).toBeGreaterThan(table_);
  });

  it("页面不再轮询龙头区：不引 useWatchLeaders / getWatchlistLeaders", () => {
    const source = page();
    expect(source).not.toContain("useWatchLeaders");
    expect(source).not.toContain("getWatchlistLeaders");
  });

  it("龙头区复用 WatchTable，共享组件 props 不变", () => {
    expect(panel()).toContain("<WatchTable");
    const props = table().match(/export default function WatchTable\(\{([\s\S]*?)\}:/)?.[1] ?? "";
    const names = props.split(",").map((s) => s.trim()).filter(Boolean);
    expect(names).toEqual([
      "header", "rows", "loading", "emptyText", "isTradingDay", "boardSourceDown",
      "onGoReview", "renderActions",
    ]);
  });

  it("轮询走单例 store，面板与页面不裸 setInterval", () => {
    expect(panel()).toContain("useWatchLeaders");
    expect(panel()).not.toContain("setInterval");
    expect(page()).not.toContain("getWatchlistLeaders");
  });
});
