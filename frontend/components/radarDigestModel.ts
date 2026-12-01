import type { MarketRadarDigest, RadarDigestItem } from "@/types";

export type RadarDigestGroupKey = "mainlines" | "watch" | "risks";

export type RadarDigestGroup = {
  key: RadarDigestGroupKey;
  title: string;
  items: RadarDigestItem[];
  empty: string;
};

function unique(items: RadarDigestItem[], limit: number, assigned: Set<string>) {
  const seen = new Set<string>();
  return items.filter((item) => {
    const key = item.board_code || item.name;
    if (!key || seen.has(key) || assigned.has(key)) return false;
    seen.add(key);
    assigned.add(key);
    return true;
  }).slice(0, limit);
}

export function buildRadarDigestGroups(digest: MarketRadarDigest | null | undefined, limit = 3): RadarDigestGroup[] {
  const assigned = new Set<string>();
  const risks = unique(digest?.risks || [], limit, assigned);
  const mainlines = unique(digest?.mainlines || [], limit, assigned);
  const watch = unique(digest?.watch || [], limit, assigned);
  return [
    { key: "mainlines", title: "确认主线", items: mainlines, empty: "暂无确认主线" },
    { key: "watch", title: "回流观察", items: watch, empty: "暂无回流观察" },
    { key: "risks", title: "兑现 / 撤退", items: risks, empty: "暂无重点风险" },
  ];
}

export function radarDigestState(digest: MarketRadarDigest | null | undefined) {
  return digest?.status || "unavailable";
}

import { flow, signed as _signed } from "@/lib/format";

// 雷达摘要口径：百分比固定 1 位小数
const signed = (value: number | null | undefined, digits = 1, suffix = "%") => _signed(value, digits, suffix);

export function radarDigestEvidence(item: RadarDigestItem) {
  const breadth = item.up_ratio == null ? "上涨 --" : `上涨 ${item.up_ratio.toFixed(0)}%`;
  return `今日主动资金 ${flow(item.today_net_yi)} · 5日资金 ${flow(item.five_day_net_yi)} · ${breadth} · 成交额 ${item.amount_yi.toFixed(0)}亿 · 价格 ${signed(item.pct_chg)}`;
}
