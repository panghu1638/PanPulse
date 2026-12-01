// 选股跟踪纯逻辑：状态判定与日批次分组。
// 从 ScreenerTracker.tsx 抽出（组件文件只留接线），供单测直接 import。
import dayjs from "dayjs";
import type { ScreenerPick, ScreenerScanStatus } from "@/types";

// ---- 入选票决策化状态：基于逐日累计涨幅(day_returns)实时判断 ----
// day_returns 元素可为 null（10-05 口径：停牌/缺价日位置保留不压缩）——
// 一切统计只在有效值上做，位置仅用于 T+N 序号
export const PICK_BREAK_PCT = -5; // 破位线：低于入选价 5%

export type PickStatus = "pending" | "break" | "hit" | "gain" | "loss" | "void" | "nodata";

export function pickStatus(p: ScreenerPick, target: number): PickStatus {
  if (p.unbuyable) return "void";                                       // 一字未买：T+1竞价封死，作废不计战绩
  const values = (p.day_returns || []).filter((v): v is number => v != null);
  if (values.length === 0) {
    // 已满观察期却拿不到有效逐日收益（评估网络长期失败/全窗口停牌占位）：
    // 与「待次日」区分，点「刷新统计」强制重算可治愈
    return p.settled ? "nodata" : "pending";
  }
  if (Math.min(...values) <= PICK_BREAK_PCT) return "break";           // 期内破位过
  const maxRet = p.max_return_pct ?? Math.max(...values);
  if (maxRet >= target) return "hit";                                   // 已摸到达标阈值
  const current = values[values.length - 1];                            // 末个有效值（尾部null不算）
  return current >= 0 ? "gain" : "loss";                                // 当前浮盈/浮亏
}

export function bestDayOf(p: ScreenerPick): number | null {
  if (!p.day_returns || p.day_returns.length === 0) return null;
  const values = p.day_returns.filter((v): v is number => v != null);
  if (values.length === 0) return null;
  const maxRet = Math.max(...values);
  const idx = p.day_returns.indexOf(maxRet); // 原数组位置（含null槽），保证 T+N 序号真实
  return idx + 1; // T+idx
}

export const STATUS_META: Record<PickStatus, { label: string; dot: string; text: string }> = {
  pending: { label: "待次日", dot: "#9aa3ab", text: "text-gray-600" },
  break:   { label: "破位",   dot: "#dc2626", text: "text-red-600 font-semibold" },
  hit:     { label: "已达标", dot: "#b7791f", text: "text-amber-700 font-semibold" },
  gain:    { label: "浮盈",   dot: "#d84a4a", text: "text-red-600" },
  loss:    { label: "浮亏",   dot: "#168c7c", text: "text-green-600" },
  void:    { label: "一字未买", dot: "#8b7ec8", text: "text-purple-700" },
  nodata:  { label: "数据缺失", dot: "#64748b", text: "text-gray-700" },
};

// ---- 按选股日期分组的日批次：组头即当日结算汇总，默认仅最新一日展开 ----
const WEEK_LABELS = ["周日", "周一", "周二", "周三", "周四", "周五", "周六"];

export interface PickDayGroup {
  date: string;
  week: string;
  items: ScreenerPick[];
  counts: Record<PickStatus, number>;
  settledCount: number;
  countableCount: number; // 计入组头汇总的样本数（items 仍展示影子/旧规行）——
                          // 达标率/已结算的分母用它，勿再拿 items.length
  avgEnd: number | null;        // 当日批次平均累计涨幅%
  avgExcess: number | null;     // 当日批次平均超额%（终局 T+N）
  avgNextExcess: number | null; // T+1 退出对照：次日超额均值——家族第2持有日普遍
                                // 吐回（9/22 审查：除#17外 T+1 均值全好于 T+2），
                                // 组头并列呈现供「拿到次日就走」的直觉校验
}

// 旧规样本（note 以「旧规·」开头）不进批次汇总口径——与后端统计分轨一致
// （后端 _compute_stats 剔除旧规行，前端日批次均值曾全量混入）
// 影子票（「影子·」前缀，2026-09-16 拍板A）同款剔除（2026-09-18 P2-10 前端侧：
// 组头均值/破位达标不得混入防守日影子样本，与右侧战绩面板对齐）
const isLegacyPick = (p: ScreenerPick) => (p.note ?? "").startsWith("旧规·");
const isShadowPick = (p: ScreenerPick) => (p.note ?? "").startsWith("影子·");

export function buildDayGroups(list: ScreenerPick[], target: number): PickDayGroup[] {
  // 后端已按 pick_date DESC, id DESC 返回，首现顺序即日期降序
  const map = new Map<string, ScreenerPick[]>();
  for (const p of list) {
    const arr = map.get(p.pick_date);
    if (arr) arr.push(p);
    else map.set(p.pick_date, [p]);
  }
  return Array.from(map.entries()).map(([date, items]) => {
    const counts: Record<PickStatus, number> = { pending: 0, break: 0, hit: 0, gain: 0, loss: 0, void: 0, nodata: 0 };
    let settledCount = 0;
    let countableCount = 0;
    let sumEnd = 0; let endN = 0;
    let sumExcess = 0; let excessN = 0;
    let sumNextExcess = 0; let nextExcessN = 0;
    for (const p of items) {
      if (isLegacyPick(p) || isShadowPick(p)) continue; // 旧规/影子行仍展示（items 原样），只是不计入组头汇总
      countableCount += 1;
      counts[pickStatus(p, target)] += 1;
      if (p.settled) settledCount += 1;
      if (p.end_return_pct != null) { sumEnd += p.end_return_pct; endN += 1; }
      if (p.end_excess_pct != null) { sumExcess += p.end_excess_pct; excessN += 1; }
      if (p.next_day_excess_pct != null) { sumNextExcess += p.next_day_excess_pct; nextExcessN += 1; }
    }
    return {
      date,
      week: WEEK_LABELS[dayjs(date).day()] ?? "",
      items,
      counts,
      settledCount,
      countableCount,
      avgEnd: endN ? sumEnd / endN : null,
      avgExcess: excessN ? sumExcess / excessN : null,
      avgNextExcess: nextExcessN ? sumNextExcess / nextExcessN : null,
    };
  });
}

// ---- 行业同火（#23 右坡专用呈现层增强，2026-09-22 B2）----
// 9/16 深审实证：同行业当日确认票≥2 只的票胜率 50% vs 独火 32%，是全部候选
// 维度里分离度最强的——但只做呈现分层（置顶+徽标），不做过滤不加判据，
// 出票量与数据库不动。其它器未经实证不启用（组件按 screener_id===23 接线）。

export function sameFireSectors(items: ScreenerPick[]): Set<string> {
  const cnt = new Map<string, number>();
  for (const p of items) {
    const s = (p.sector ?? "").trim();
    if (s) cnt.set(s, (cnt.get(s) ?? 0) + 1);
  }
  return new Set([...cnt.entries()].filter(([, n]) => n >= 2).map(([s]) => s));
}

export function sortPicksSameFireFirst(items: ScreenerPick[]): ScreenerPick[] {
  const hot = sameFireSectors(items);
  // Array.prototype.sort 稳定（ES2019 保证）：组内原有相对顺序（后端 V 起幅度降序）不乱
  return [...items].sort(
    (a, b) => Number(hot.has((b.sector ?? "").trim())) - Number(hot.has((a.sector ?? "").trim())),
  );
}

/** 调度链正文刷新签名：只看 last_runs，状态文案/updated_at 抖动不触发重拉。 */
export function scanRunsSignature(
  status: {
    signal_chain: { last_runs?: Record<string, string> };
    decision_chain: { last_runs?: Record<string, string> };
  },
): string {
  const runs = [
    Object.entries(status.signal_chain.last_runs ?? {}).sort(([a], [b]) => a.localeCompare(b)),
    Object.entries(status.decision_chain.last_runs ?? {}).sort(([a], [b]) => a.localeCompare(b)),
  ];
  return JSON.stringify(runs);
}

/** 今日仍缺批次的选股器：后端 scanned_today 已覆盖「完成但零出票」的器。 */
export function staleScreeners(
  screeners: ScreenerScanStatus["screeners"],
  today: string,
): ScreenerScanStatus["screeners"] {
  return screeners.filter(
    (s) => !s.archived && Boolean(s.latest_pick_date) && s.latest_pick_date < today && !s.scanned_today,
  );
}

// ---- 证据层（2026-10-02）：总览候选分层排序 + 徽标元数据（纯函数） ----
// 口径与后端 screener_intelligence 预注册一致：强=A级器且档切片n≥10胜≥50%中位>0；
// 正=档切片达标或全样本n≥30达标；弱=其余。多器命中只作次键线索，不加分。

export type EvidenceTier = "strong" | "positive" | "weak";

export const EVIDENCE_TIER_META: Record<EvidenceTier, { label: string; cls: string }> = {
  strong: { label: "强证据", cls: "text-red-700 font-semibold" },
  positive: { label: "正证据", cls: "text-amber-700" },
  weak: { label: "弱证据", cls: "text-gray-600" },
};

export const TIER_RANK: Record<string, number> = { A: 0, B: 1, C: 2 };

export const TIER_META: Record<string, { label: string; cls: string }> = {
  A: { label: "A·现役", cls: "text-red-700 font-semibold" },
  B: { label: "B·观察", cls: "text-gray-600" },
  C: { label: "C·退役", cls: "text-gray-400" },
};

/** 证据分层排序：分层 → 最优器分级(A先于B) → 多器命中数(线索) → 代码序稳定。 */
export function sortOverviewSmart<T extends {
  symbol: string;
  evidence_tier?: string;
  strategies: { tier?: string }[];
}>(items: T[]): T[] {
  const tierRank = (t: string | undefined) => TIER_RANK[t ?? "B"] ?? 1;
  const evidenceRank = (t: string | undefined) =>
    t === "strong" ? 0 : t === "positive" ? 1 : 2;
  return [...items].sort((a, b) => {
    const byEvidence = evidenceRank(a.evidence_tier) - evidenceRank(b.evidence_tier);
    if (byEvidence !== 0) return byEvidence;
    const bestTier = (x: T) => Math.min(...x.strategies.map((s) => tierRank(s.tier)));
    const byTier = bestTier(a) - bestTier(b);
    if (byTier !== 0) return byTier;
    const byHits = b.strategies.length - a.strategies.length;
    if (byHits !== 0) return byHits;
    return a.symbol.localeCompare(b.symbol);
  });
}

// 跨器能力互通契约函数（10-02）：转发供既有 import 路径与契约测试命名空间取用
export * from "./screenerInteropModel";
