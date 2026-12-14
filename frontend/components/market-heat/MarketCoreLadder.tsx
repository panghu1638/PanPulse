"use client";

import { memo, useEffect, useMemo, useRef, useState } from "react";
import dayjs from "dayjs";
import type { MarketLimitSnapshotsResponse, MarketLimitStock, MarketOverview } from "@/types";
import LimitStockColumn, { type LimitStockBadge } from "./LimitStockColumn";
import PickableStockName from "./PickableStockName";
import { isBucketWithinRetention } from "@/lib/intradaySession";
import { buildLiveHighRisk, highRiskReasonText } from "@/lib/openingDashboard";
import LadderBattleMap from "./ladder/LadderBattleMap";
import { stockSectorKey, type LadderPoolKind } from "./ladder/ladderMapModel";
import { buildSectorSealSegments, diffLimitPools } from "./shared";

export type LadderViewMode = "columns" | "map" | "both";

type BadgeKind = "newBroken" | "newDown" | "newFirstBoard" | "promoted";
type BadgeMemory = Map<string, { bucket: string; kind: BadgeKind; label: string }>;
type VisibleBadges = Record<BadgeKind, Map<string, string>>;

const EMPTY_BADGES: VisibleBadges = {
  newBroken: new Map(),
  newDown: new Map(),
  newFirstBoard: new Map(),
  promoted: new Map(),
};

function MarketCoreLadder({
  upStocks,
  downStocks,
  brokenStocks,
  upTotal,
  downTotal,
  brokenTotal,
  loading,
  error,
  relay,
  reviewDate,
  snapshots,
  poolFetchedAt,
  currentBucket,
  title = "市场核心梯队",
  maxRows = 8,
  multiMaxRows,
  summaryMode = "full",
  showBrokenRateTrend = true,
  showHighRiskStrip = false,
  defaultView = "columns",
  compactInCockpit = false,
  sectionId = "market-leaders",
  selectedStockCode,
  onSelectStock,
  onSelectSector,
  onPickStock,
}: {
  upStocks: MarketLimitStock[];
  downStocks: MarketLimitStock[];
  brokenStocks: MarketLimitStock[];
  upTotal: number;
  downTotal: number;
  brokenTotal: number;
  loading: boolean;
  error: string;
  relay?: MarketOverview["short_term_relay"];
  reviewDate?: string;
  /** 盘中5分钟桶快照：全天趋势 + 前一桶 diff 基线 */
  snapshots?: MarketLimitSnapshotsResponse | null;
  poolFetchedAt?: string | null;
  currentBucket?: string | null;
  /** 面板标题：盘中节奏页传"盘中市场核心梯队"，总览保持默认 */
  title?: string;
  /** 各栏默认显示上限：盘中监控传更大值（收盘复盘保持 8 条紧凑） */
  maxRows?: number;
  /** 连板核心栏上限：天梯结构是主证据，总览放宽到 16（近15日2板以上中位数），栏内「+N」可再展开 */
  multiMaxRows?: number;
  /** 概要条口径（2026-11-12 去重）：lean 只留首板；高度/炸板/跌停当前值
   *  由页面级驾驶舱展示。full 仅显式全量档保留，当前无调用方 */
  summaryMode?: "full" | "lean";
  /** 炸板率5分钟趋势带开关（2026-10-17 与情绪心跳去重，用户拍板方案A）：盘中
   *  节奏页传 false——全天情绪心跳三色堆叠柱的 amber 段占比+悬停读数已表达同一
   *  每桶炸板率与三池读数（同源 market_limit_snapshots，双重编码冗余）；总览热
   *  度页无情绪心跳陪伴，保持默认 true。新封板带是增量视角，不受此开关影响 */
  showBrokenRateTrend?: boolean;
  /** 2026-12-09 方案 B：总览撤掉独立 HighRiskPanel/SentimentCyclePanel 后，
   *  在梯队内以紧凑一行展示同源断板高危（盘中页已有 BreakWarningPanel 故默认 false） */
  showHighRiskStrip?: boolean;
  /** 2026-12-09 Wave 1：默认视图模式，默认 "columns" 保护盘中页 LiveCoreLadder 零扰动；总览传 "map" */
  defaultView?: LadderViewMode;
  /** 2026-12-09 L2 审查方案 A：嵌入总览终端工作区 Tab 时压缩顶部冗余标题与重复溢价块，释放纵高给名片矩阵 */
  compactInCockpit?: boolean;
  /** 容器锚点 id（默认 "market-leaders"；外层已挂锚点时可传 undefined 防双 ID） */
  sectionId?: string;
  /** 当前高亮选中的个股 ts_code（联动右侧检查器） */
  selectedStockCode?: string;
  /** 点击图谱节点或高危票时联动右侧个股快查卡 */
  onSelectStock?: (stock: MarketLimitStock, pool: LadderPoolKind) => void;
  /** 点击板块攻防药丸时联动右侧板块检查器 */
  onSelectSector?: (sector: string) => void;
  /** ↗ 直达个股复盘（透传给四栏行内；不传零视觉变化） */
  onPickStock?: (symbol: string, name: string) => void;
}) {
  // 连板栏排序：amount=成交额降序（资金权重默认）；sealTime=同板层首封时间升序
  // （先封=先手核心、后封=补涨跟风，即梯队「时间线」口径）
  const [multiSort, setMultiSort] = useState<"amount" | "sealTime">("amount");
  const [viewMode, setViewMode] = useState<LadderViewMode>(defaultView);
  const [sectorFilter, setSectorFilter] = useState("");
  const multiBoards = useMemo(
    () =>
      upStocks
        .filter((stock) => stock.streak >= 2 && (!sectorFilter || stockSectorKey(stock) === sectorFilter))
        .sort((a, b) => {
          if (a.streak !== b.streak) return b.streak - a.streak;
          if (multiSort === "sealTime") {
            const bySeal = (a.first_limit_time || "99:99").localeCompare(b.first_limit_time || "99:99");
            if (bySeal) return bySeal;
          }
          return (b.amount_yi || 0) - (a.amount_yi || 0);
        }),
    [upStocks, multiSort, sectorFilter],
  );
  // 天梯分层与截断/展开逻辑内聚在 LimitStockColumn（tiered 栏），
  // 这里只负责排序口径（成交额/首封时间）
  const multiCap = multiMaxRows ?? maxRows;
  // 板块→今日涨停聚集家数（全 up 池按展示板块口径）：行内「×N」的涨停原因等价物
  const boardCounts = useMemo(() => {
    const counts = new Map<string, number>();
    for (const stock of upStocks) {
      const key = stock.board_display || stock.industry;
      if (key) counts.set(key, (counts.get(key) || 0) + 1);
    }
    return counts;
  }, [upStocks]);
  const firstBoards = useMemo(
    () => upStocks
      .filter((stock) => stock.streak === 1 && (!sectorFilter || stockSectorKey(stock) === sectorFilter))
      .sort((a, b) => (b.amount_yi || 0) - (a.amount_yi || 0)),
    [upStocks, sectorFilter],
  );
  const risks = useMemo(
    () => downStocks
      .filter((stock) => !sectorFilter || stockSectorKey(stock) === sectorFilter)
      .sort((a, b) => b.streak - a.streak || (b.amount_yi || 0) - (a.amount_yi || 0)),
    [downStocks, sectorFilter],
  );
  // 炸板池按收盘涨跌升序：亏钱效应最重的排最前
  const broken = useMemo(
    () => brokenStocks
      .filter((stock) => !sectorFilter || stockSectorKey(stock) === sectorFilter)
      .sort((a, b) => (a.pct_chg || 0) - (b.pct_chg || 0)),
    [brokenStocks, sectorFilter],
  );
  const highRiskStocks = useMemo(
    () => (showHighRiskStrip ? buildLiveHighRisk(upStocks) : []),
    [showHighRiskStrip, upStocks],
  );
  const brokenRate = upTotal + brokenTotal > 0 ? brokenTotal / (upTotal + brokenTotal) : null;
  const highestBoard = multiBoards[0]?.streak || (upStocks.length ? 1 : 0);
  const relayReady = relay?.status === "ready";
  const premium = relayReady ? relay!.next_day_premium_pct : null;
  const promotionMatrix = (relayReady && relay!.promotion_matrix) || [];
  const ladder = (relayReady && relay!.ladder) || [];

  const diff = useMemo(
    () => diffLimitPools(snapshots?.baseline ?? null, { up: upStocks, down: downStocks, broken: brokenStocks }),
    [snapshots, upStocks, downStocks, brokenStocks],
  );

  // 徽章两桶时效的记忆：当前 diff 亮起时登记首次出现桶，之后一桶内仍然可见，
  // 防止「炸了又秒回封」式闪断误报瞬间消失，也防止旧事件长期挂着。
  const badgeMemoryRef = useRef<BadgeMemory>(new Map());
  const [stickyBadges, setStickyBadges] = useState<VisibleBadges>(EMPTY_BADGES);
  useEffect(() => {
    const memory = badgeMemoryRef.current;
    if (!currentBucket) {
      memory.clear();
      setStickyBadges(EMPTY_BADGES);
      return;
    }
    for (const [code, entry] of [...memory]) {
      if (!isBucketWithinRetention(entry.bucket, currentBucket)) memory.delete(code);
    }
    const register = (codes: Iterable<string>, kind: BadgeKind, label: (code: string) => string) => {
      for (const code of codes) {
        if (!memory.has(code)) memory.set(code, { bucket: currentBucket, kind, label: label(code) });
      }
    };
    register(diff.newBroken, "newBroken", () => "新炸板");
    register(diff.newDown, "newDown", () => "新跌停");
    register(diff.newFirstBoard, "newFirstBoard", () => "NEW");
    register(diff.promoted.keys(), "promoted", (code) => `↑${diff.promoted.get(code)}板`);
    const visible: VisibleBadges = {
      newBroken: new Map(),
      newDown: new Map(),
      newFirstBoard: new Map(),
      promoted: new Map(),
    };
    for (const [code, entry] of memory) {
      if (!isBucketWithinRetention(entry.bucket, currentBucket)) continue;
      visible[entry.kind].set(code, entry.label);
    }
    setStickyBadges(visible);
  }, [diff, currentBucket]);

  const multiBadges = useMemo(() => {
    const out: Record<string, LimitStockBadge> = {};
    for (const [code, label] of stickyBadges.promoted) out[code] = { kind: "promo", label };
    return out;
  }, [stickyBadges]);
  const firstBadges = useMemo(() => {
    const out: Record<string, LimitStockBadge> = {};
    for (const [code, label] of stickyBadges.newFirstBoard) out[code] = { kind: "new", label };
    return out;
  }, [stickyBadges]);
  const brokenBadges = useMemo(() => {
    const out: Record<string, LimitStockBadge> = {};
    for (const [code, label] of stickyBadges.newBroken) out[code] = { kind: "risk", label };
    return out;
  }, [stickyBadges]);
  const riskBadges = useMemo(() => {
    const out: Record<string, LimitStockBadge> = {};
    for (const [code, label] of stickyBadges.newDown) out[code] = { kind: "risk", label };
    return out;
  }, [stickyBadges]);

  // 本桶变化摘要：环比上一记录桶的跌停/炸板率 + 当前 diff 计数
  const bucketSummary = useMemo(() => {
    if (!currentBucket) return null;
    const previous = (snapshots?.buckets || [])
      .filter((entry) => entry.bucket < currentBucket)
      .slice(-1)[0] || null;
    const nextBucket = dayjs(currentBucket).add(5, "minute").format("HH:mm");
    const currentBrokenRate = brokenRate == null ? null : Math.round(brokenRate * 100);
    return {
      promoted: stickyBadges.promoted.size,
      newFirstBoard: stickyBadges.newFirstBoard.size,
      newBroken: stickyBadges.newBroken.size,
      downFrom: previous?.down ?? null,
      downTo: downTotal,
      brokenRateFrom: previous?.broken_rate == null ? null : Math.round(previous.broken_rate * 100),
      brokenRateTo: currentBrokenRate,
      fetchedAt: poolFetchedAt || null,
      nextBucket,
      live: true,
    };
  }, [currentBucket, snapshots, brokenRate, downTotal, stickyBadges, poolFetchedAt]);

  const trendBuckets = useMemo(
    () => (snapshots?.buckets || []).filter((entry) => entry.broken_rate != null),
    [snapshots],
  );

  // 时段板块新进带：与「新封板」柱同口径（池间 diff），按当日池板块归属聚合 10 分钟段；
  // 双流——绿=新进涨停池、红=新进炸板池（新炸）。live 场景当前桶可能与并发
  // 落库竞态，用「当前池 − 前一桶基线」的新进覆盖/追加
  const sectorSealSegments = useMemo(() => {
    const buckets = snapshots?.buckets || [];
    if (!buckets.length) return [];
    let liveEntrants: { bucket: string; codes: string[] } | null = null;
    let liveBrokenEntrants: { bucket: string; codes: string[] } | null = null;
    if (currentBucket && snapshots?.baseline) {
      const prevUp = new Set(snapshots.baseline.up);
      const codes = upStocks.map((stock) => stock.ts_code).filter((code) => !prevUp.has(code));
      if (codes.length) liveEntrants = { bucket: currentBucket, codes };
      const prevBroken = new Set(snapshots.baseline.broken);
      const brokenCodes = brokenStocks.map((stock) => stock.ts_code).filter((code) => !prevBroken.has(code));
      if (brokenCodes.length) liveBrokenEntrants = { bucket: currentBucket, codes: brokenCodes };
    }
    return buildSectorSealSegments(
      buckets,
      { up: upStocks, broken: brokenStocks },
      {
        liveEntrants,
        liveBrokenEntrants,
        firstUpPool: snapshots?.first_up_pool,
        firstBrokenPool: snapshots?.first_broken_pool,
      },
    );
  }, [snapshots, upStocks, brokenStocks, currentBucket]);

  return (
    <section id={sectionId} className={`market-heat-panel market-core-panel${compactInCockpit ? " is-compact-in-tab" : ""}`}>
      <div className="market-heat-panel-head compact">
        <div>
          {!compactInCockpit && <span className="market-heat-overline">核心梯队 × 风险传导</span>}
          <h2>{title}</h2>
          {!compactInCockpit && <p>看真实涨跌停个股：空间高度、首封时间先手、成交体量与板块三池攻防。</p>}
        </div>
        <div className="market-core-summary" aria-label="涨跌停梯队概览">
          {summaryMode === "full" && (
            <>
              <span>高度 <b>{highestBoard}板</b></span>
              <span>2板以上 <b>{multiBoards.length}</b></span>
            </>
          )}
          <span>首板 <b>{Math.max(upTotal - multiBoards.length, firstBoards.length)}</b></span>
          {summaryMode === "full" && (
            <span
              className={brokenRate != null && brokenRate >= 0.3 ? "risk" : ""}
              title={`真炸板率 = 炸板${brokenTotal} ÷ (${currentBucket ? "当前" : "收盘"}涨停${upTotal} + 炸板${brokenTotal})；≥30% 分歧过大，接力谨慎`}
            >
              炸板 <b>{brokenTotal}</b>
              {brokenRate != null && ` · ${(brokenRate * 100).toFixed(0)}%`}
            </span>
          )}
          {summaryMode === "full" && (
            <span className={downTotal >= 30 ? "risk" : ""}>跌停 <b>{downTotal}</b></span>
          )}
          <div
            className="core-sort-toggle"
            role="group"
            aria-label="梯队视图切换"
            title="切换板层×首封×成交面积图谱与传统四栏明细，板块过滤同步联动"
          >
            <i>视图</i>
            <button type="button" className={viewMode === "map" ? "is-on" : ""} onClick={() => setViewMode("map")}>
              图谱
            </button>
            <button type="button" className={viewMode === "columns" ? "is-on" : ""} onClick={() => setViewMode("columns")}>
              四栏
            </button>
            <button type="button" className={viewMode === "both" ? "is-on" : ""} onClick={() => setViewMode("both")}>
              双视
            </button>
          </div>
          {viewMode !== "map" && (
            <div
              className="core-sort-toggle"
              role="group"
              aria-label="连板核心栏排序方式"
              title="只影响「连板与空间核心」栏：成交额=资金权重默认；首封=同板层先封先手、后封补涨（时间线口径）"
            >
              <i>连板排序</i>
              <button type="button" className={multiSort === "amount" ? "is-on" : ""} onClick={() => setMultiSort("amount")}>
                成交额
              </button>
              <button type="button" className={multiSort === "sealTime" ? "is-on" : ""} onClick={() => setMultiSort("sealTime")}>
                首封
              </button>
            </div>
          )}
        </div>
      </div>
      {bucketSummary && (
        <div className="core-bucket-strip" aria-label="本桶变化">
          <span className="core-bucket-tag">本桶变化</span>
          <span className="is-promo" title="连板数比上一桶提高的个股数：梯队扩容">晋级+{bucketSummary.promoted}</span>
          <span className="is-new" title="新上榜首板家数">新首板+{bucketSummary.newFirstBoard}</span>
          <span className={bucketSummary.newBroken > 0 ? "is-risk" : ""} title="上一桶不在炸板池、当前在的家数：陷阱实时报警">新炸板+{bucketSummary.newBroken}</span>
          {bucketSummary.downFrom != null && (
            <span className={bucketSummary.downTo > bucketSummary.downFrom ? "is-risk" : ""}>
              跌停 {bucketSummary.downFrom}→{bucketSummary.downTo}
            </span>
          )}
          {bucketSummary.brokenRateFrom != null && bucketSummary.brokenRateTo != null && (
            <span className={bucketSummary.brokenRateTo > bucketSummary.brokenRateFrom ? "is-risk" : ""}>
              炸板率 {bucketSummary.brokenRateFrom}%→{bucketSummary.brokenRateTo}%
            </span>
          )}
          {bucketSummary.fetchedAt && (
            <span className="core-bucket-meta">数据 {bucketSummary.fetchedAt} · 下桶 {bucketSummary.nextBucket}</span>
          )}
        </div>
      )}
      {trendBuckets.length >= 2 && (
        <div className="core-bucket-trend" aria-label="盘中封板节奏5分钟序列">
          <span className="core-bucket-trend-label">新封板</span>
          {trendBuckets.map((entry) => {
            const pace = entry.new_up;
            const maxPace = Math.max(...trendBuckets.map((b) => b.new_up || 0), 1);
            // 15:00 后的桶来自收盘补采窗口：差额是数据源盘后校正（如 14:59 封板
            // 姗姗来迟），不是「收盘后又新封板」——标注盘后防误读
            const postClose = entry.bucket.slice(11, 16) > "15:00";
            return (
              <i
                key={entry.bucket}
                className={(pace || 0) >= maxPace * 0.7 ? "is-pace-hot" : (pace || 0) > 0 ? "is-pace" : "is-pace-idle"}
                style={{ height: `${Math.max(4, Math.round((pace || 0) / maxPace * 42))}px` }}
                title={`${entry.bucket.slice(11)}${postClose ? "（盘后校正）" : ""} 新封板${pace ?? "--"} 退出${entry.gone_up ?? "--"}（净${pace == null ? "--" : (pace ?? 0) - (entry.gone_up ?? 0) >= 0 ? "+" : ""}${pace == null ? "" : (pace ?? 0) - (entry.gone_up ?? 0)}）`}
              />
            );
          })}
        </div>
      )}
      {showBrokenRateTrend && trendBuckets.length >= 2 && (
        <div className="core-bucket-trend" aria-label="盘中炸板率5分钟序列">
          <span className="core-bucket-trend-label">炸板率</span>
          {trendBuckets.map((entry) => (
            <i
              key={entry.bucket}
              className={
                (entry.broken_rate || 0) >= 0.3 ? "is-risk" : (entry.broken_rate || 0) >= 0.2 ? "is-warn" : "is-ok"
              }
              style={{ height: `${Math.round(6 + (entry.broken_rate || 0) * 36)}px` }}
              title={`${entry.bucket.slice(11)}${entry.bucket.slice(11, 16) > "15:00" ? "（盘后校正）" : ""} 涨停${entry.up} 炸板${entry.broken} 跌停${entry.down} 炸板率${Math.round((entry.broken_rate || 0) * 100)}%（全天累计口径）${entry.highest_board ? ` 高度${entry.highest_board}板` : ""}${entry.new_up != null ? ` 新封板${entry.new_up}` : ""}${entry.new_broken != null ? ` 新炸${entry.new_broken}` : ""}`}
            />
          ))}
        </div>
      )}
      {sectorSealSegments.length > 0 && (
        <div className="core-sector-band" aria-label="时段板块新进带">
          <span className="core-bucket-trend-label">板块新进</span>
          <div className="core-sector-segments">
            {sectorSealSegments.map((segment) => (
              <div
                key={`${segment.label}-${segment.endLabel}`}
                className={`core-sector-segment${segment.gapNote ? " is-pre" : ""}`}
                title={segment.gapNote
                  ? `${segment.gapNote}：新进${segment.total}家${segment.stats.length ? `（${segment.stats.map((stat) => `${stat.board}${stat.count - stat.reSealCount}${stat.reSealCount ? `（回流${stat.reSealCount}）` : ""}`).join(" ")}）` : ""}${segment.brokenTotal ? `｜新炸${segment.brokenTotal}家${segment.brokenStats.length ? `（${segment.brokenStats.map((stat) => `${stat.board}${stat.count - stat.reBreakCount}${stat.reBreakCount ? `（再炸${stat.reBreakCount}）` : ""}`).join(" ")}）` : ""}` : ""}`
                  : `${segment.label}-${segment.endLabel} 新进涨停池${segment.total}家${segment.stats.length ? `：${segment.stats.map((stat) => `${stat.board}${stat.count - stat.reSealCount}${stat.reSealCount ? `（回流${stat.reSealCount}）` : ""}`).join(" ")}` : ""}${segment.brokenTotal ? `｜新进炸板池${segment.brokenTotal}家${segment.brokenStats.length ? `：${segment.brokenStats.map((stat) => `${stat.board}${stat.count - stat.reBreakCount}${stat.reBreakCount ? `（再炸${stat.reBreakCount}）` : ""}`).join(" ")}` : ""}` : ""}｜口径：池间 diff（非首封时间），炸后回封按回封时段再计、回封后再炸再计；板块按当日池归属`}
              >
                <span className="core-sector-segment-time">{segment.label}</span>
                {segment.stats.slice(0, 3).map((stat) => {
                  // ×N 只计新进家数，回流单列「+回N」——总数含回流双计，
                  // 旧「×4回1」读起来像 4 新进+1 回流（实际 3+1），8/24 拍板改拆开；
                  // 该板块只剩回流时省掉「×0」直接「+回N」
                  const fresh = stat.count - stat.reSealCount;
                  return (
                    <span
                      key={stat.board}
                      className={`core-sector-chip${stat.count >= 3 ? " is-hot" : ""}${stat.reSealCount > 0 ? " has-reseal" : ""}`}
                    >
                      {stat.board}
                      {stat.reSealCount > 0
                        ? fresh > 0 ? `×${fresh}` : ""
                        : stat.count > 1 ? `×${stat.count}` : ""}
                      {stat.reSealCount > 0 ? <i>+回{stat.reSealCount}</i> : null}
                    </span>
                  );
                })}
                {segment.stats.length === 0 && <span className="core-sector-empty">无新进</span>}
                {segment.brokenTotal > 0 && (
                  <span className="core-sector-break-line">
                    <b>炸{segment.brokenTotal}</b>
                    {segment.brokenStats.slice(0, 2).map((stat) => {
                      const fresh = stat.count - stat.reBreakCount;
                      return (
                        <span key={stat.board} className={`core-break-chip${stat.count >= 3 ? " is-hot" : ""}`}>
                          {stat.board}
                          {stat.reBreakCount > 0
                            ? fresh > 0 ? `×${fresh}` : ""
                            : stat.count > 1 ? `×${stat.count}` : ""}
                          {stat.reBreakCount > 0 ? <i>+再{stat.reBreakCount}</i> : null}
                        </span>
                      );
                    })}
                  </span>
                )}
              </div>
            ))}
          </div>
        </div>
      )}
      {relayReady && (
        <div className={`core-relay-strip${compactInCockpit ? " is-compact" : ""}`} aria-label="接力反馈与晋级结构">
          {!compactInCockpit && (
            <div className={`core-relay-premium ${premium == null ? "" : premium >= 1 ? "up" : premium < 0 ? "down" : ""}`}>
              <span>昨日涨停今日溢价</span>
              <strong>{premium == null ? "样本不足" : `${premium >= 0 ? "+" : ""}${premium.toFixed(2)}%`}</strong>
              <small>
                {/* 晋级率/分子分母已归 01 判词 KPI（2026-08-30 同页去重），此处只留溢价样本量 */}
                {relay!.premium_sample_count ? `样本 ${relay!.premium_sample_count} 家` : "样本不足"}
              </small>
            </div>
          )}
          <div className="core-relay-matrix" aria-label="分梯队晋级率">
            {promotionMatrix.length ? promotionMatrix.map((row) => (
              <span
                key={row.from_board}
                className={row.rate >= 30 ? "strong" : row.rate < 10 ? "weak" : ""}
                title={`昨日${row.from_board}板 ${row.base_count} 家中 ${row.promoted_count} 家今日继续涨停`}
              >
                {row.from_board}进{row.from_board + 1}
                <b>{row.rate.toFixed(0)}%</b>
                <small>{row.promoted_count}/{row.base_count}</small>
              </span>
            )) : <em>晋级结构暂无数据</em>}
          </div>
          {ladder.length > 0 && (
            <div className="core-relay-ladder" aria-label="今日连板分布">
              {[...ladder].sort((a, b) => b.board - a.board).map((step) => (
                <span key={step.board} className={step.board >= 4 ? "space" : ""}>
                  {step.board}板 <b>{step.count}</b>
                </span>
              ))}
            </div>
          )}
        </div>
      )}
      {error && upStocks.length + downStocks.length + brokenStocks.length === 0 ? (
        <div className="market-core-loading text-destructive">{error}</div>
      ) : loading && upStocks.length + downStocks.length + brokenStocks.length === 0 ? (
        <div className="market-core-loading">正在读取真实涨跌停个股池...</div>
      ) : (
        <>
          {/* 刷新不拆四栏（8/23 审计#1，8/25 提速到分钟轮询后更关键）：盘中
              每分钟自动刷新若整梯闪成加载条会断看盘连续性——有数据时保留渲染，
              只留一条刷新提示；换日由 LiveCoreLadder 先清空旧池走整块加载 */}
          {/* P2-3（2026-09-18）：9/16 保旧池修复只到 state 层，error 分支
              整梯替换为错误行仍会白屏——有保留数据时错误降级为顶部提示条 */}
          {error && (
            <div className="market-core-loading text-destructive" role="status">
              本桶刷新失败，下方仍为最近成功数据：{error}
            </div>
          )}
          {loading && (
            <div className="market-core-refreshing" role="status">正在刷新本桶数据，下方仍为上一桶内容…</div>
          )}
          {showHighRiskStrip && (
            <div className={`core-high-risk-strip${highRiskStocks.length > 0 ? " has-risk" : ""}`} aria-label="断板高危竞价预警">
              <span className="core-high-risk-label" title="连板≥2 且 末板换手超阈值（<60亿盘>20%、60亿+盘>15%）或 开板≥5次">
                断板高危{highRiskStocks.length > 0 ? ` · ${highRiskStocks.length}` : ""}
              </span>
              {highRiskStocks.length === 0 ? (
                <small className="core-high-risk-empty">当前连板梯队换手与开板均在阈值内</small>
              ) : (
                <div className="core-high-risk-chips">
                  {highRiskStocks.map((stock) => (
                    <span
                      key={stock.ts_code}
                      className="core-high-risk-chip"
                      title={`${stock.industry || "板块未知"} · 换手${stock.turnover_rate == null ? "—" : `${stock.turnover_rate.toFixed(1)}%`} · 流通${stock.circ_mv_yi == null ? "—" : `${stock.circ_mv_yi.toFixed(0)}亿`} · ${highRiskReasonText(stock.reasons)}`}
                    >
                      <b>{stock.streak}板</b>
                      <PickableStockName name={stock.name || stock.ts_code} tsCode={stock.ts_code} onPickStock={onPickStock} />
                      <em>{highRiskReasonText(stock.reasons)}</em>
                    </span>
                  ))}
                </div>
              )}
            </div>
          )}
          {(viewMode === "map" || viewMode === "both") && (
            <LadderBattleMap
              upStocks={upStocks}
              brokenStocks={brokenStocks}
              downStocks={downStocks}
              relay={relay}
              sectorFilter={sectorFilter}
              selectedStockCode={selectedStockCode}
              onSectorFilterChange={setSectorFilter}
              onSelectStock={onSelectStock}
              onSelectSector={onSelectSector}
            />
          )}
          {viewMode === "columns" && sectorFilter && (
            <div className="ladder-active-filter-bar">
              <span>当前板块过滤：<b>{sectorFilter}</b></span>
              <button type="button" onClick={() => setSectorFilter("")}>清除过滤</button>
            </div>
          )}
          {(viewMode === "columns" || viewMode === "both") && (
            <div className={`market-core-grid${maxRows > 20 ? " is-live" : ""}`}>
              <LimitStockColumn title="连板与空间核心" items={multiBoards} direction="up" empty="当前没有2板以上梯队" reviewDate={reviewDate} badges={multiBadges} tiered maxRows={multiCap} boardCounts={boardCounts} onPickStock={onPickStock} />
              <LimitStockColumn title="首板（成交额排序）" items={firstBoards} direction="up" empty="当前没有首板数据" reviewDate={reviewDate} badges={firstBadges} maxRows={maxRows} boardCounts={boardCounts} onPickStock={onPickStock} />
              <LimitStockColumn title="炸板与亏钱效应" items={broken} direction="broken" empty="当前没有炸板样本，封板质量高" reviewDate={reviewDate} badges={brokenBadges} maxRows={maxRows} boardCounts={boardCounts} onPickStock={onPickStock} />
              <LimitStockColumn title="跌停与风险传导" items={risks} direction="down" empty="当前没有跌停风险样本" reviewDate={reviewDate} badges={riskBadges} maxRows={maxRows} boardCounts={boardCounts} onPickStock={onPickStock} />
            </div>
          )}
        </>
      )}
    </section>
  );
}

export default memo(MarketCoreLadder);
