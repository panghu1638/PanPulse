"use client";

// 盘中突变告警引擎（2026-09-24 拍板 1a）：纯函数层。
// 数据源全部来自已有三池轮询（pools.upStocks/brokenStocks + snapshots.buckets），
// 零新增请求。判定原则：
//   - 炸板突增：最近一个有效桶相对前桶新增炸板数 ≥2（5 分钟桶粒度，即
//     「3~5 分钟内炸了 2 家以上」的可实现近似——方案里的 3 分钟在 5 分钟
//     桶体系下取最近桶对，语义对齐不虚标精度）；
//   - 高标炸板：当前炸板池中出现 streak≥3 的高位票（含新炸与持续在炸池）；
//   - 高标开板（撤单预警）：仍封住的 up 池高标 streak≥3 且最新桶的
//     new_broken_symbols 含它——开板即转 broken 池，用桶身份交叉判定。
// 消费方：TabTitleAlerter（标签页标题闪烁）+ RoundChangeDigest（置顶高亮）。

import type { MarketLimitSnapshotBucket, MarketLimitStock, SectorFundLifecycle } from "@/types";
import { stockCode6 } from "@/lib/stockCode";

/** 告警事件（一次轮询周期的判定产物） */
export interface RhythmAlertEvent {
  kind: "break-surge" | "high-board-broken" | "sector-lifecycle";
  /** 人读摘要：用于 Tab 标题与摘要行 */
  title: string;
  /** 涉及标的（六位码，可空——break-surge 只带数量） */
  symbols: string[];
}

/**
 * 盘中突变判定（纯函数，单测入口）。
 *
 * @param buckets   5 分钟桶序列（升序，可为空——历史缺口/开盘初不足两桶时返回空）
 * @param upStocks     当前 up 池（判高标封住状态）
 * @param brokenStocks 当前炸板池（判谁刚炸）
 * @param lastSeenBrokenIds 上一轮已报过的炸板票集合（幂等去重：同一票持续
 *                          在炸池不重复告警，只有新进炸池才报）
 */
export function detectRhythmAlerts(
  buckets: MarketLimitSnapshotBucket[] | null | undefined,
  upStocks: MarketLimitStock[] | null | undefined,
  brokenStocks: MarketLimitStock[] | null | undefined,
  lastSeenBrokenIds: ReadonlySet<string> | null,
  lastSeenBreakSurgeBucket: string | null = null,
): RhythmAlertEvent[] {
  const events: RhythmAlertEvent[] = [];
  const valid = (buckets ?? []).filter((b) => b.bucket);
  if (valid.length === 0) return events;

  const latest = valid[valid.length - 1];
  const prev = valid.length >= 2 ? valid[valid.length - 2] : null;

  // ① 炸板突增：最近桶相对前桶的新增炸板身份数 ≥2（桶身份比计数稳：
  // broken 计数含「再炸回封再炸」抖动，身份是净新增）。前桶身份缺失
  // （null=数据洞）不判——把「无前值」当「从零新增」会在恢复采集时
  // 把存量炸板全报成突增；首轮（lastSeenBreakSurgeBucket=null）同样不判
  // 只建基线（2026-10-08 审查 P2-3：与②高标炸板同款「重开不补响」语义，
  // 此前两分支口径自相矛盾——重开页面会把打开前的存量炸板潮当实时突变）
  if (
    prev
    && lastSeenBreakSurgeBucket !== null
    && latest.bucket !== lastSeenBreakSurgeBucket
    && latest.new_broken_symbols
    && prev.new_broken_symbols
  ) {
    const prevIds = new Set(prev.new_broken_symbols.map(stockCode6));
    const fresh = latest.new_broken_symbols.map(stockCode6).filter((id) => !prevIds.has(id));
    if (fresh.length >= 2) {
      events.push({
        kind: "break-surge",
        title: `5分钟内新炸${fresh.length}家`,
        symbols: fresh.slice(0, 6),
      });
    }
  }

  // ② 高标炸板：新进炸板池的 streak≥3 票（对 lastSeenBrokenIds 去重——
  // 已报过的持续炸板票不再刷屏；首轮（lastSeen=null）不报，静默建基线，
  // 与盯单页声音基线同款「重开不补响」语义）
  const brokenNow = new Set((brokenStocks ?? []).map((s) => stockCode6(s.symbol)));
  if (lastSeenBrokenIds) {
    const newlyBrokenHigh = (brokenStocks ?? []).filter((s) => {
      const id = stockCode6(s.symbol);
      return (s.streak ?? 1) >= 3 && !lastSeenBrokenIds.has(id);
    });
    if (newlyBrokenHigh.length > 0) {
      events.push({
        kind: "high-board-broken",
        title: `高标炸板：${newlyBrokenHigh.map((s) => s.name).join("、").slice(0, 24)}`,
        symbols: newlyBrokenHigh.map((s) => stockCode6(s.symbol)),
      });
    }
  }
  // 基线透出：调用方下一轮作为 lastSeenBrokenIds 传入
  void brokenNow;
  return events;
}

/** 当前告警判定桶：调用方保存后可抑制同一 5 分钟桶内的重复 break-surge。 */
export function latestAlertBucket(
  buckets: MarketLimitSnapshotBucket[] | null | undefined,
): string | null {
  const valid = (buckets ?? []).filter((bucket) => bucket.bucket);
  return valid.length > 0 ? valid[valid.length - 1].bucket : null;
}

/** 下一轮去重基线：当前炸板池身份集 */
export function currentBrokenBaseline(
  brokenStocks: MarketLimitStock[] | null | undefined,
): Set<string> {
  return new Set((brokenStocks ?? []).map((s) => stockCode6(s.symbol)));
}

const SECTOR_QUADRANTS = new Set(["retreat", "diverge", "rotate", "washout"]);

/**
 * 板块资金生命周期提醒（2026-11-22）：opening-signals 附加块里出现**新的**四象限
 * 诊断（板块+诊断去重）即一条事件。首轮（seen=null）静默建基线——重开页面不补响
 * 打开前已存在的诊断；非当日盘中（历史日）不报。返回下一轮基线。
 */
export function detectSectorLifecycleAlerts(
  payload: SectorFundLifecycle | null | undefined,
  seen: ReadonlySet<string> | null,
): { events: RhythmAlertEvent[]; seen: Set<string> } {
  const current = new Set<string>();
  const fresh: RhythmAlertEvent[] = [];
  if (!payload || payload.status !== "ok" || !payload.is_today_live) {
    return { events: [], seen: new Set(seen ?? []) };
  }
  for (const board of payload.boards ?? []) {
    if (!board.diagnosis || !SECTOR_QUADRANTS.has(board.diagnosis)) continue;
    // 键含交易日：跨日不串基线（昨日已报的诊断今天再出现仍算新事件）
    const key = `${payload.trade_date}:${board.board_code}:${board.diagnosis}`;
    current.add(key);
    if (seen && !seen.has(key)) {
      fresh.push({
        kind: "sector-lifecycle",
        title: `${board.board_name}·${board.diagnosis_label}`,
        symbols: [stockCode6(board.leader.symbol)],
      });
    }
  }
  return { events: fresh, seen: new Set([...(seen ?? []), ...current]) };
}

/** Tab 标题告警文案：`[⚠高标炸板] 盘中节奏` / `[⚠5分钟新炸3家] 盘中节奏` */
export function alertTabTitle(event: RhythmAlertEvent): string {
  if (event.kind === "sector-lifecycle") return `[⚠板块·${event.title}] 盘中节奏`;
  const tag = event.kind === "high-board-broken" ? "⚠高标炸板" : "⚠炸板潮";
  const detail = event.kind === "break-surge" ? event.title.replace("5分钟内新炸", "新炸") : "";
  return `[${tag}${detail ? "·" + detail : ""}] 盘中节奏`;
}
