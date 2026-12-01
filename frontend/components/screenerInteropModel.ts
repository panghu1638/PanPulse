// 跨选股器能力互通 · 纯函数模型（10-02 契约，design.md v1 2026-10-12 定稿）。
//
// 五个契约函数全部纯函数：不 mutate 输入、保原相对序、确定性并列规则。
// 由 screenerTrackerModel.ts `export *` 转发，测试经
// frontend/tests/screenerInteropSignals.test.ts 锁契约（16 例，实现阶段转绿）。
//
// - 契约1 annotateOverviewSameFire：overview 行级跨器同火富化（signals 块）
// - 契约2 marketRegimeOfBenchPct / rankOverviewByRegime：盘面感知排序
//   （regime_stats 四档口径：沪深300 信号日涨跌幅，器×当前档战绩，n<30 样本门）
// - 契约3 bindChainStates / bindAttributionToStrategies：链路状态按名对齐、
//   归因/兑现率按器 id 对齐进 strategies[]
import type { TodayOverviewItem, TodayOverviewStrategy } from "@/lib/api";

/** 盘面档位（镜像后端 regime_stats.regime_of_pct 的沪深300 四档） */
export type MarketRegime = "deep_drop" | "weak" | "range" | "rally";

/** 样本门：镜像后端 regime_stats.SAMPLE_FLOOR——样本不足不冒充战绩 */
export const REGIME_SAMPLE_FLOOR = 30;

/** 器×档位战绩记录（镜像后端 screener_regime_stats 的 {n, win, avg, med}） */
export interface RegimeWinRecord {
  n: number;
  win: number;
  avg: number;
  med: number;
}

/** {screener_id: {档位: 战绩}}（数据源由接线层注入，模型不拉数） */
export type ScreenerRegimeStatsMap = Record<number, Partial<Record<MarketRegime, RegimeWinRecord>>>;

/** 沪深300 当日涨跌幅 → 四档：大跌≤-1 / 弱势(-1,0] / 震荡(0,+1] / 普涨>1 */
export function marketRegimeOfBenchPct(pct: number): MarketRegime {
  if (pct <= -1) return "deep_drop";
  if (pct <= 0) return "weak";
  if (pct <= 1) return "range";
  return "rally";
}

/** 契约1：按 sector 聚合整个 overview（跨全部器），命中 ≥2 标同火。
 *  空行业不参与统计（count=0）；每行都产出 signals 块；不 mutate、保原序。 */
export function annotateOverviewSameFire(items: TodayOverviewItem[]): TodayOverviewItem[] {
  const countBySector = new Map<string, number>();
  for (const item of items) {
    const sector = (item.sector ?? "").trim();
    if (!sector) continue;
    countBySector.set(sector, (countBySector.get(sector) || 0) + 1);
  }
  return items.map((item) => {
    const sector = (item.sector ?? "").trim();
    const count = sector ? countBySector.get(sector) || 0 : 0;
    return { ...item, signals: { same_fire: count >= 2, same_fire_count: count } };
  });
}

interface RegimeScore { win: number; avg: number }

/** 契约2：盘面感知排序。
 *  票的档位分 = 命中各器在当前档位战绩的最优（n<REGIME_SAMPLE_FLOOR 不参与）；
 *  有分票按 win 降序 → avg 降序 → symbol 升序排前；无分票保持原相对序殿后；
 *  不 mutate 输入。 */
export function rankOverviewByRegime(
  items: TodayOverviewItem[],
  regime: MarketRegime,
  stats: ScreenerRegimeStatsMap,
): TodayOverviewItem[] {
  const bestScoreOf = (item: TodayOverviewItem): RegimeScore | null => {
    let best: RegimeScore | null = null;
    for (const strategy of item.strategies || []) {
      const record = stats?.[strategy.screener_id]?.[regime];
      if (!record || record.n < REGIME_SAMPLE_FLOOR) continue;
      if (!best || record.win > best.win || (record.win === best.win && record.avg > best.avg)) {
        best = { win: record.win, avg: record.avg };
      }
    }
    return best;
  };
  const scored = items.map((item) => ({ item, score: bestScoreOf(item) }));
  const ranked = scored
    .filter((entry): entry is { item: TodayOverviewItem; score: RegimeScore } => entry.score !== null)
    .sort((a, b) =>
      b.score.win - a.score.win
      || b.score.avg - a.score.avg
      || a.item.symbol.localeCompare(b.item.symbol));
  const unranked = scored.filter((entry) => entry.score === null); // 保原相对序
  return [...ranked, ...unranked].map((entry) => entry.item);
}

/** scan-status 的器行（接线层只需喂 {id, name, state}） */
export interface OverviewChainStatusRow {
  id: number;
  name: string;
  state: string;
}

/** 契约3：scan-status 器状态按 screener 名对齐进 strategies[].chain_state；
 *  未匹配的策略不塞字段（undefined）。不 mutate。 */
export function bindChainStates(
  items: TodayOverviewItem[],
  scanStatus: { screeners?: OverviewChainStatusRow[] },
): TodayOverviewItem[] {
  const stateByName = new Map((scanStatus?.screeners || []).map((row) => [row.name, row.state]));
  return items.map((item) => ({
    ...item,
    strategies: (item.strategies || []).map((strategy: TodayOverviewStrategy) => {
      const state = stateByName.get(strategy.screener_name);
      return state === undefined ? { ...strategy } : { ...strategy, chain_state: state };
    }),
  }));
}

/** 器级归因行（/attribution 口径的最小子集） */
export interface OverviewAttributionRow {
  id: number;
  name?: string;
  win_end_excess?: number | null;
  avg_end_excess?: number | null;
}

/** 契约3：器级归因按 screener_id（唯一对齐键，名字不参与）绑定兑现率进
 *  strategies[]；未匹配留空；缺失值归一为 null。不 mutate。 */
export function bindAttributionToStrategies(
  items: TodayOverviewItem[],
  attribution: OverviewAttributionRow[],
): TodayOverviewItem[] {
  const byId = new Map((attribution || []).map((row) => [row.id, row]));
  return items.map((item) => ({
    ...item,
    strategies: (item.strategies || []).map((strategy: TodayOverviewStrategy) => {
      const row = byId.get(strategy.screener_id);
      return row
        ? { ...strategy, win_end_excess: row.win_end_excess ?? null, avg_end_excess: row.avg_end_excess ?? null }
        : { ...strategy };
    }),
  }));
}
