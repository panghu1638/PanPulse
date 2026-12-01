import type { VerdictStatsResponse, WatchLeaderMeta } from "@/types";

const ORDER = ["real", "trap", "doubt", "dump", "washout", "pullback_doubt"] as const;

/** 判词战绩一行：只展示有样本的档；零已结算显示「待结算」，不编造胜率。 */
export function formatVerdictStats(stats: VerdictStatsResponse | null): string {
  if (!stats) return "判词战绩暂不可用";
  const parts: string[] = [];
  let pending = 0;
  for (const key of ORDER) {
    const bucket = stats.by_verdict[key];
    if (!bucket) continue;
    pending += bucket.n_pending;
    if (bucket.n_settled === 0 || bucket.mean_t1_net == null) continue;
    const mean = `${bucket.mean_t1_net > 0 ? "+" : ""}${bucket.mean_t1_net.toFixed(2)}%`;
    const win = bucket.win_rate == null ? "" : ` 胜${bucket.win_rate.toFixed(0)}%`;
    parts.push(`${bucket.label} n=${bucket.n_settled} T+1净${mean}${win}`);
  }
  if (parts.length === 0) return pending > 0 ? `判词待结算 ${pending}` : "判词暂无样本";
  return `${parts.join(" · ")}${pending > 0 ? ` · 待结算${pending}` : ""}（扣往返${stats.cost_pct}%）`;
}

/** 龙头行标签：板块 · 涨停家数 · 连板/首封 · 炸板标记。 */
export function formatLeaderTag(meta: WatchLeaderMeta): string {
  const streak = meta.streak > 1 ? `${meta.streak}连板` : "首板";
  const seal = meta.first_limit_time ? ` ${meta.first_limit_time.slice(0, 5)}首封` : "";
  const broken = meta.state === "broken" ? " · 已炸板" : "";
  return `${meta.sector} ${meta.sector_count}家 · ${streak}${seal}${broken}`;
}
