"use client";

// 全天情绪心跳时间轴（9/4 创新，新增模块可收起——用户拍板：新增功能保留旧形态+可切换）：
// 把 5 分钟桶快照压成一条横贯全宽的柱带——堆叠三色柱（2026-10-16 用户拍板
// 「一个柱体三个颜色」，与 claude-partner 联审定稿）：柱总高=涨停+炸板+跌停
// 合计（情绪总活跃度），rose 底段=涨停数、amber 中段=炸板数、emerald 顶段=
// 跌停数，段高按柱内占比分配；炸板率改由红/黄段视觉比例自解释（原
// brokenRateTone 色档废弃）。非零段给 4px 像素硬底（联审结论：不用占比
// 膨胀，那会失真炸板率视觉比例）防 0-2 只跌停在 80px 图里被吃掉。
// 缺数据桶（broken_rate=null=炸板行未采集）不整柱变灰：段照常渲染，柱体
// 降透明+灰虚线描边提示「炸板维度缺失」。交易轴跳过午休
// （09:30-11:30 + 13:00-15:00 压成连续 240 分钟），live 模式最新桶脉动。
// 回答一个问题：今天情绪何时启动、何时变质、空头何时压上来。
//
// 2026-10-15 柱高塌陷根治（用户报「功能失效」，无头浏览器实测 50 柶全高 0）：
// 原柱体 height:X% 挂在 absolute bottom-0 无高 button（auto）里，百分比
// 高度对 auto 父级解析为 0——柱带自 9/4 上线从未真正可见。修法（与
// claude-partner 联审定稿）：柱列 button 改 inset-y-0 占满图表全高
// （整列可点可悬停，矮柱不再难点），柱体 absolute bottom-0 + origin-bottom
// （scale-y-105 默认中心缩放会让柱底穿出图表底线）。顺带升级：图表
// h-12→h-20 提升动态范围；悬停十字参考线+头部摘要临时切悬停桶读数。
//
// 时间机器回放（2026-09-24 拍板 1b）：历史日拖动「回放游标」重现该时点
// 计数读数与新封/新炸名单——后端 5 分钟桶（market_limit_snapshots）自
// 上线起就在落档，本能力零新增请求；当日 live 也可回看上午。
import { useMemo, useState } from "react";
import { Activity, ChevronDown, ChevronUp, X, History } from "lucide-react";
import type { MarketLimitSnapshotBucket, MarketLimitStock } from "@/types";
import PickableStockName from "../market-heat/PickableStockName";
import { stockCode6 } from "@/lib/stockCode";

/** 交易分钟映射：上午 0-120、下午 120-240；盘前/午休/盘后桶不入轴。
 * 盘中节奏审查 #1（2026-09-08）：后端桶键是完整 "YYYY-MM-DD HH:MM"
 * （limit_pool_snapshots.bucket_of），原正则只认裸 HH:mm 会把全部真实快照
 * 过滤成"暂无桶快照"——取尾部 HH:MM，两种格式都收。 */
export function tradeMinuteOfDay(hhmm: string): number | null {
  const m = /(\d{2}):(\d{2})\s*$/.exec(hhmm || "");
  if (!m) return null;
  const minutes = Number(m[1]) * 60 + Number(m[2]);
  if (minutes >= 570 && minutes <= 690) return minutes - 570;
  if (minutes >= 780 && minutes <= 900) return minutes - 780 + 120;
  return null;
}

const AXIS_MINUTES = 240;
/** 柱宽（轴百分比）：末桶 15:00=100% 位置右缘会溢出图表，钳到
 * 100-BAR_WIDTH_PCT 让末柱完整落在图内（2026-10-15 柱可见后新暴露） */
const BAR_WIDTH_PCT = 1.4;

/** 堆叠段配色（2026-10-16 三色柱）：A股红涨绿跌直觉——rose=涨停、
 * amber=炸板（变质）、emerald=跌停；dim=全零桶占位。头部读数/回放行
 * 的跌停读数历来就是 emerald，配色口径统一 */
const SEG_CLASS: Record<string, string> = {
  up: "bg-rose-500/85 dark:bg-rose-500/70",
  broken: "bg-amber-500/85 dark:bg-amber-500/70",
  down: "bg-emerald-500/85 dark:bg-emerald-500/70",
  dim: "bg-slate-300/40 dark:bg-slate-700/40", // 全零桶占位（三池皆空）
};

export interface StackedSegment {
  key: "up" | "broken" | "down";
  label: string;
  count: number;
  /** 段高（柱内百分比，Σ≈100；0.1 步进取整防段间漂移） */
  pct: number;
  /** 非零段像素硬底（联审定稿）：防小计数段在 80px 图里不可见；
   * count=0 段前端不渲染 */
  minPx: number;
}

/** 堆叠三色柱分段（纯函数，供测试锁行为）：柱总高=涨停+炸板+跌停合计，
 * 段序固定 涨停底→炸板中→跌停顶（多头→裂缝→空头渐变，联审认可）。
 * 三个池同一时点定义上互斥（炸板=曾触板未封住，已离涨停池），无重复计数 */
export function stackedSegments(
  up: number | null | undefined,
  broken: number | null | undefined,
  down: number | null | undefined,
): { total: number; segments: StackedSegment[] } {
  const u = up || 0;
  const b = broken || 0;
  const d = down || 0;
  const total = u + b + d;
  if (total <= 0) return { total: 0, segments: [] };
  const mk = (key: StackedSegment["key"], label: string, count: number): StackedSegment => ({
    key,
    label,
    count,
    pct: Math.round((count / total) * 1000) / 10,
    minPx: count > 0 ? 4 : 0,
  });
  return {
    total,
    segments: [mk("up", "涨停", u), mk("broken", "炸板", b), mk("down", "跌停", d)],
  };
}

const TICKS: Array<[string, number]> = [
  ["09:30", 0],
  ["10:30", 25],
  ["11:30/13:00", 50],
  ["14:00", 75],
  ["15:00", 100],
];

/** 钻取名板映射（纯函数）：键=六位代码（stockCode6）——桶快照 new_up_symbols
 * 是带后缀 ts_code、池内 symbol 是六位，查找方同走 stockCode6 统一口径
 * （盘中节奏审查 2026-09-10 方案4：原六位键对带后缀代码恒不命中）
 * 2026-10-16 取名范围扩到三池：仅靠当前涨停池时，新封后又炸板/回落的票
 * 已离池只剩代码（用户报障：只出代码不出名字）。合并顺序 up 优先、
 * broken/down set-if-absent 补位——回封票（涨停→炸→回封）同时在意
 * 涨停池与炸板池，up 优先天然给出正确归属，勿改顺序。
 * 已知限制：曾涨停后完全退出三池的极少数票（历史桶回放时）仍查不到名，
 * 显示六位代码（与回放行兜底同口径） */
export function buildNameBoardMap(
  upStocks: MarketLimitStock[] | null | undefined,
  ...extraPools: Array<MarketLimitStock[] | null | undefined>
): Map<string, { name: string; board: string }> {
  const map = new Map<string, { name: string; board: string }>();
  const add = (stocks: MarketLimitStock[] | null | undefined) => {
    for (const s of stocks ?? []) {
      if (s.symbol) {
        const key = stockCode6(s.symbol);
        if (!map.has(key)) map.set(key, { name: s.name, board: s.digest_board || s.board_display || s.industry || "" });
      }
    }
  };
  add(upStocks);
  for (const pool of extraPools) add(pool);
  return map;
}

export default function MoodTimeline({
  buckets,
  isLive,
  upStocks,
  brokenStocks,
  downStocks,
  onPickStock,
}: {
  buckets?: MarketLimitSnapshotBucket[] | null;
  isLive?: boolean;
  /** 桶钻取用：new_up_symbols 代码 → 名称/板块归属（取名主源，优先级最高） */
  upStocks?: MarketLimitStock[] | null;
  /** 桶钻取取名补源：新封后炸板/回落的票必在炸板池（2026-10-16 报障修复） */
  brokenStocks?: MarketLimitStock[] | null;
  /** 桶钻取取名补源：同名回封/跌停场景兑底（一般查不到，完整性兑底） */
  downStocks?: MarketLimitStock[] | null;
  /** 钻取名单行内 ↗ 直达个股复盘（盘中页跨页通道，未传不渲染） */
  onPickStock?: (symbol: string, name: string) => void;
}) {
  // 新增模块按「旧形态保留+可切换」原则：默认展开，标题栏一键收起只剩摘要行
  const [expanded, setExpanded] = useState(true);
  // 桶钻取（9/4 创新B）：点柱子看该桶新封板名单+板块——「10:20 那波是谁带的」
  const [drillBucket, setDrillBucket] = useState<MarketLimitSnapshotBucket | null>(null);
  // 时间机器回放游标（2026-09-24 1b）：cursorIndex=柱数组下标；null=未启用
  // （默认不启用不占视口——点「回放」按钮开启，拖动滑块选时点）
  const [cursorIndex, setCursorIndex] = useState<number | null>(null);
  // 悬停桶下标（2026-10-15 升级）：十字参考线+头部摘要临时切悬停桶读数；
  // null=不显示读数，避免复制顶栏当前值。柱列全高可悬停，矮柱也容易命中
  const [hoveredIndex, setHoveredIndex] = useState<number | null>(null);

  const nameBoardMap = useMemo(
    () => buildNameBoardMap(upStocks, brokenStocks, downStocks),
    [upStocks, brokenStocks, downStocks],
  );

  const { bars, symbolsByBucket } = useMemo(() => {
    const valid = (buckets ?? []).filter((b) => tradeMinuteOfDay(b.bucket) != null);
    // 柱高基准=三池合计（柱高语义从纯涨停数改为情绪总活跃度——2026-10-16
    // 用户拍板三色堆叠柱；副标题同步标明新语义防旧校准失效，联审要求）
    const totals = valid.map((b) => (b.up || 0) + (b.broken || 0) + (b.down || 0));
    const maxTotal = Math.max(1, ...totals);
    const symbols = new Map<string, string[]>();
    for (const b of valid) {
      if (b.new_up_symbols && b.new_up_symbols.length > 0) symbols.set(b.bucket, b.new_up_symbols);
    }
    return {
      bars: valid.map((b) => {
        const { total, segments } = stackedSegments(b.up, b.broken, b.down);
        return {
          bucket: b.bucket,
          up: b.up,
          down: b.down,
          broken: b.broken,
          broken_rate: b.broken_rate,
          highest_board: b.highest_board,
          leftPct: Math.min(((tradeMinuteOfDay(b.bucket) as number) / AXIS_MINUTES) * 100, 100 - BAR_WIDTH_PCT),
          heightPct: total > 0 ? Math.max(8, (total / maxTotal) * 100) : 6,
          total,
          segments,
          // 缺数据=炸板行未采集（broken_rate=null）：段照常渲染，柱体降透明+
          // 灰虚线描边提示，不整柱变灰（联审定稿：保留可读性）
          dataMissing: b.broken_rate == null,
          new_up_symbols: b.new_up_symbols ?? [],
          new_broken_symbols: b.new_broken_symbols ?? [],
        };
      }),
      symbolsByBucket: symbols,
    };
  }, [buckets]);

  const drillBar = drillBucket ? bars.find((b) => b.bucket === drillBucket.bucket) ?? null : null;

  // 头部摘要只做悬停读数（2026-11-12 去重）：默认不复制顶栏当前值，避免
  // 最新桶比实时池慢 5 分钟造成两套“当前盘面”
  const hoveredBar = hoveredIndex != null ? bars[hoveredIndex] ?? null : null;

  return (
    // 2026-09-24 设计系统统一：并入 .ird-card（原 px-4 py-2.5，问题⑥）
    <div className="ird-card !py-2.5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <Activity className="w-4 h-4 text-rose-500" />
          <span className="text-sm font-black tracking-tight">全天情绪心跳</span>
          <span className="text-[11px] text-slate-400">
            柱高=涨停+炸板+跌停 · <span className="text-rose-500">红=涨停</span> <span className="text-amber-500">黄=炸板</span> <span className="text-emerald-500">绿=跌停</span>{isLive ? " · 最新桶脉动" : ""}
          </span>
        </div>
        {hoveredBar && (
          <div className="flex items-center gap-3 text-xs font-mono">
            <span className="text-slate-400">{hoveredBar.bucket}</span>
            <span className="text-[10px] font-bold text-indigo-500">悬停读数</span>
            <span className="text-rose-600 dark:text-rose-400 font-bold">{hoveredBar.up} 涨停</span>
            <span className="text-amber-600 dark:text-amber-400 font-bold">{hoveredBar.broken} 炸</span>
            <span className="text-emerald-600 dark:text-emerald-400 font-bold">{hoveredBar.down} 跌停</span>
            {hoveredBar.broken_rate != null && (
              <span className={`font-bold ${hoveredBar.broken_rate > 0.35 ? "text-slate-500" : hoveredBar.broken_rate > 0.2 ? "text-amber-600" : "text-rose-600"}`}>
                {(hoveredBar.broken_rate * 100).toFixed(0)}%
              </span>
            )}
            {hoveredBar.highest_board != null && (
              <span className="text-indigo-600 dark:text-indigo-400 font-bold">{hoveredBar.highest_board}板</span>
            )}
          </div>
        )}

        <button
          type="button"
          onClick={() => setExpanded((v) => !v)}
          title={expanded ? "收起时间轴" : "展开时间轴"}
          className="px-2 py-1 rounded-md bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-300 hover:bg-slate-200 dark:hover:bg-slate-700 transition"
        >
          {expanded ? <ChevronUp className="w-3.5 h-3.5" /> : <ChevronDown className="w-3.5 h-3.5" />}
        </button>

        {/* 时间机器开关（1b）：开启后出滑块行，拖动重现任意时点读数 */}
        {bars.length >= 2 && (
          <button
            type="button"
            onClick={() => setCursorIndex((v) => (v == null ? bars.length - 1 : null))}
            title={cursorIndex == null ? "时间机器：拖动回放当日任意时点" : "退出回放"}
            aria-pressed={cursorIndex != null}
            className={`px-2 py-1 rounded-md text-[11px] font-semibold transition inline-flex items-center gap-1 ${
              cursorIndex != null
                ? "bg-indigo-600 text-white"
                : "bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-300 hover:bg-slate-200 dark:hover:bg-slate-700"
            }`}
          >
            <History className="w-3.5 h-3.5" />
            回放
          </button>
        )}
      </div>

      {expanded && (
        <>
          <div className="relative h-20 mt-1.5">
        {/* 网格基线与刻度 */}
        {TICKS.map(([label, pct]) => (
          <div key={label} className="absolute inset-y-0 flex flex-col justify-between" style={{ left: `${pct}%` }}>
            <div className="w-px h-full bg-slate-100 dark:bg-slate-800" />
          </div>
        ))}
        {/* 悬停十字参考线（2026-10-15 升级）：整列可悬停后矮柱也易命中，
            竖线锁定悬停时点，头部摘要同步切该桶读数 */}
        {hoveredBar && (
          <div
            className="absolute inset-y-0 w-px bg-indigo-400/50 dark:bg-indigo-500/40 pointer-events-none"
            style={{ left: `${hoveredBar.leftPct}%` }}
          />
        )}
        {bars.length === 0 ? (
          <div className="absolute inset-0 flex items-center justify-center text-[11px] text-slate-300 dark:text-slate-600">
            暂无桶快照（开盘后自动生成）
          </div>
        ) : (
          bars.map((bar, index) => {
            const isLast = index === bars.length - 1;
            const isDrilled = drillBucket?.bucket === bar.bucket;
            return (
              <button
                type="button"
                key={bar.bucket}
                className="group absolute inset-y-0 p-0 m-0 bg-transparent cursor-pointer"
                style={{ left: `${bar.leftPct}%`, width: `${BAR_WIDTH_PCT}%` }}
                onMouseEnter={() => setHoveredIndex(index)}
                onMouseLeave={() => setHoveredIndex(null)}
                onClick={() =>
                  setDrillBucket((prev) =>
                    prev?.bucket === bar.bucket
                      ? null
                      : {
                          bucket: bar.bucket,
                          up: bar.up,
                          down: bar.down,
                          broken: bar.broken,
                          broken_rate: bar.broken_rate,
                          highest_board: bar.highest_board,
                          new_up_symbols: symbolsByBucket.get(bar.bucket) ?? [],
                        },
                  )
                }
                title={`${bar.bucket} · 涨停${bar.up} · 炸${bar.broken} · 跌停${bar.down}${bar.broken_rate != null ? ` · 炸板率${(bar.broken_rate * 100).toFixed(0)}%` : " · 炸板数据缺失"}${bar.highest_board != null ? ` · 最高${bar.highest_board}板` : ""}（点击看新封名单）`}
                aria-label={`${bar.bucket}：涨停${bar.up} 炸${bar.broken} 跌停${bar.down}，查看新封名单`}
              >
                {/* 堆叠三色柱（2026-10-16）：wrapper=柱总高（三池合计），内部
                    三段按占比自底向上堆——rose 涨停底/amber 炸板中/emerald
                    跌停顶，顶段圆角；段间 +0.15% 重叠压 sub-pixel 缝隙。
                    ring/pulse/hover 全挂 wrapper（作用于整柱，联审：回放/
                    钻取态不能只高亮某一段） */}
                <div
                  className={`absolute bottom-0 left-0 w-full origin-bottom ${
                    isLast && isLive && cursorIndex == null ? "animate-pulse ring-1 ring-rose-400" : ""
                  } ${isDrilled ? "ring-2 ring-indigo-500" : cursorIndex === index ? "ring-2 ring-indigo-500 scale-y-105" : "group-hover:opacity-80"} ${
                    bar.dataMissing ? "opacity-60 outline outline-1 outline-dashed outline-slate-400/70 outline-offset-[-1px]" : ""
                  }`}
                  style={{ height: `${bar.heightPct}%` }}
                >
                  {bar.total === 0 ? (
                    <div className={`absolute inset-0 rounded-t-sm ${SEG_CLASS.dim}`} />
                  ) : (
                    (() => {
                      const visible = bar.segments.filter((s) => s.count > 0);
                      const topKey = visible.length > 0 ? visible[visible.length - 1].key : null;
                      let offset = 0;
                      return visible.map((seg) => {
                        const bottom = offset;
                        offset += seg.pct;
                        return (
                          <div
                            key={seg.key}
                            className={`absolute left-0 w-full ${SEG_CLASS[seg.key]} ${seg.key === topKey ? "rounded-t-sm" : ""}`}
                            style={{
                              bottom: `${bottom}%`,
                              // 非首段微量加高盖住段间缝隙（0.15%≈亚像素级）
                              height: `${seg.pct + (bottom > 0 ? 0.15 : 0)}%`,
                              minHeight: seg.minPx > 0 ? `${seg.minPx}px` : undefined,
                            }}
                          />
                        );
                      });
                    })()
                  )}
                </div>
              </button>
            );
          })
        )}
      </div>

      <div className="relative h-4 text-[10px] text-slate-400 font-mono">
        {TICKS.map(([label, pct]) => (
          <span key={label} className="absolute -translate-x-1/2" style={{ left: `${pct}%` }}>
            {label}
          </span>
        ))}
      </div>

      {/* 时间机器回放行（1b，2026-09-24）：滑块=柱下标（与柱带同轴同序），
          读数=该桶计数快照——涨停/炸板/跌停/炸板率/最高板 + 新封/新炸名单。
          历史复盘答「上午 10 点资金打的谁、几点开始退潮」；live 日也可回看上午 */}
      {cursorIndex != null && bars.length >= 2 && (() => {
        const idx = Math.min(cursorIndex, bars.length - 1);
        const bar = bars[idx];
        const cursor = bar;
        return (
          <div className="mt-1.5 rounded-lg border border-indigo-200 dark:border-indigo-900/60 bg-indigo-50/40 dark:bg-indigo-950/20 px-2.5 py-2">
            <div className="flex items-center gap-2 text-xs">
              <History className="w-3.5 h-3.5 text-indigo-500 shrink-0" />
              <span className="font-bold text-indigo-700 dark:text-indigo-300 font-mono">{bar.bucket.slice(-5)}</span>
              <span className="text-rose-600 dark:text-rose-400 font-bold font-mono">{cursor.up} 涨停</span>
              <span className="text-amber-600 dark:text-amber-400 font-bold font-mono">{cursor.broken} 炸</span>
              <span className="text-emerald-600 dark:text-emerald-400 font-bold font-mono">{cursor.down ?? "--"} 跌停</span>
              {cursor.broken_rate != null && (
                <span className={`font-bold font-mono ${cursor.broken_rate > 0.35 ? "text-slate-500" : cursor.broken_rate > 0.2 ? "text-amber-600" : "text-rose-600"}`}>
                  炸板率{(cursor.broken_rate * 100).toFixed(0)}%
                </span>
              )}
              {cursor.highest_board != null && (
                <span className="text-indigo-600 dark:text-indigo-400 font-bold font-mono">最高{cursor.highest_board}板</span>
              )}
              <button
                type="button"
                onClick={() => setCursorIndex(null)}
                className="ml-auto p-1 rounded hover:bg-slate-200 dark:hover:bg-slate-700 text-slate-400"
                title="退出回放"
              >
                <X className="w-3 h-3" />
              </button>
            </div>
            <input
              type="range"
              min={0}
              max={bars.length - 1}
              step={1}
              value={idx}
              onChange={(e) => setCursorIndex(Number(e.target.value))}
              className="w-full mt-1.5 accent-indigo-600"
              aria-label="时间机器：拖动选择回放时点"
            />
            <div className="flex flex-wrap gap-x-3 gap-y-1 mt-1 text-[10px]">
              <span className="text-rose-500">
                该桶新封 {cursor.new_up_symbols?.length ?? 0}
                {cursor.new_up_symbols && cursor.new_up_symbols.length > 0 && (
                  <span className="text-slate-500">（{(nameBoardMap.get(stockCode6(cursor.new_up_symbols[0]))?.name) ?? stockCode6(cursor.new_up_symbols[0])} 等）</span>
                )}
              </span>
              <span className="text-amber-600 dark:text-amber-400">
                该桶新炸 {cursor.new_broken_symbols?.length ?? 0}
                {cursor.new_broken_symbols && cursor.new_broken_symbols.length > 0 && (
                  <span className="text-slate-500">（{(nameBoardMap.get(stockCode6(cursor.new_broken_symbols[0]))?.name) ?? stockCode6(cursor.new_broken_symbols[0])} 等）</span>
                )}
              </span>
              <span className="text-slate-400 font-mono">桶 {idx + 1}/{bars.length} · ←→ 微调可拖</span>
            </div>
          </div>
        );
      })()}

      {drillBar && (
        <div className="mt-1.5 rounded-lg border border-indigo-200 dark:border-indigo-900/60 bg-indigo-50/50 dark:bg-indigo-950/20 px-2.5 py-2">
          <div className="flex items-center gap-2 text-xs">
            <span className="font-bold text-indigo-700 dark:text-indigo-300 font-mono">{drillBar.bucket}</span>
            <span className="text-slate-500">新进涨停 {drillBar.new_up_symbols.length} 只</span>
            <span className="text-[10px] text-slate-400">（名称取涨停/炸板池，已退三池的票显示代码）</span>
            <button
              type="button"
              onClick={() => setDrillBucket(null)}
              className="ml-auto p-1 rounded hover:bg-slate-200 dark:hover:bg-slate-700 text-slate-400"
              title="关闭"
            >
              <X className="w-3 h-3" />
            </button>
          </div>
          <div className="flex flex-wrap gap-1 mt-1.5">
            {drillBar.new_up_symbols.length === 0 && (
              <span className="text-[11px] text-slate-400">该桶无新进——存量封板为主，情绪平稳段</span>
            )}
            {drillBar.new_up_symbols.map((sym) => {
              const info = nameBoardMap.get(stockCode6(sym));
              // 2026-10-16 报障修复：无名字时只显示一次六位代码（与回放行兑底
              // 同口径）——旧版 PickableStockName 渲染 tsCode + 兑底 span 再
              // 渲染一次 tsCode，双重拼接成「000503.SZ000503.SZ」
              return (
                <span
                  key={sym}
                  className="px-1.5 py-0.5 rounded-md bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-700 text-[11px]"
                >
                  <PickableStockName className="font-semibold text-slate-800 dark:text-slate-100" name={info?.name || stockCode6(sym)} tsCode={sym} onPickStock={onPickStock} />
                  {info?.board && <span className="ml-1 text-indigo-500 font-medium">{info.board}</span>}
                </span>
              );
            })}
          </div>
        </div>
      )}
        </>
      )}
    </div>
  );
}
