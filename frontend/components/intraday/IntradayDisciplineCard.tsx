"use client";

// 盘中纪律卡（9/6 拍板方案一，同日拍板改四格一排三色）：
// 颜色=纪律性质（teal 持有观察 / amber 防守观察 / rose 离场信号，全页面既有色
// 不引入新色），浸染=今日适用——竞价高开/低开家数点亮对应格，另一格淡显。
// 双峰破位 rose 常亮；总则深灰底压排尾，竞价偏弱转 amber 警示。
// 收起只剩标题+总则一句；aria-label 口诀全文（祖训条同款习惯）。
import { useState } from "react";
import { ChevronDown, ChevronUp, ScrollText } from "lucide-react";
import type { IntradayAuctionSnapshot } from "@/types";

export interface DisciplineTone {
  /** 高开环境（竞价高开家数 > 低开家数）→ 点亮「高开看承接」 */
  gap: "up" | "down" | null;
  /** 竞价偏弱（sentiment=weak）→ 总则格转警示 */
  weak: boolean;
  /** 标题栏竞价环境摘要，无数据为 null */
  summary: string | null;
}

/** 竞价环境判定（纯函数供单测）：无竞价数据/家数打平 → 不点亮任何格。
 * 2026-09-26 审查 P2-2：归属日校验——auction.trade_date 与页面日不一致
 * （节假日/回退档拿到的昨日 ready 档案）时不冒充今日环境：不点亮、
 * 总则格不转弱警示，summary 换成档案日标注（与开盘仪表盘档案徽标同语义）。
 * 日期缺失（旧存档）按原行为判定，不因加校验误伤历史数据展示。 */
export function disciplineTone(
  auction?: IntradayAuctionSnapshot | null,
  pageDate?: string,
): DisciplineTone {
  const stale = Boolean(
    pageDate && auction?.trade_date && auction.trade_date !== pageDate,
  );
  if (stale) {
    return {
      gap: null,
      weak: false,
      summary: `档案日 ${auction!.trade_date!.slice(5).replace("-", "/")} 竞价 · 非本日环境`,
    };
  }
  const up = auction?.up_count;
  const down = auction?.down_count;
  if (up == null || down == null) {
    return { gap: null, weak: auction?.sentiment === "weak", summary: null };
  }
  const gap = up > down ? "up" : down > up ? "down" : null;
  return {
    gap,
    weak: auction?.sentiment === "weak",
    summary: `今日竞价 高开${up} · 低开${down}${gap === "up" ? " → 高开环境" : gap === "down" ? " → 低开环境" : ""}`,
  };
}

type RowTone = "teal" | "amber" | "rose";

const ROWS: Array<{ key: string; title: string; detail: string; tone: RowTone; always?: boolean }> = [
  { key: "gap-up", title: "高开看承接", detail: "高开高走拿着，高开不冲就走", tone: "teal" },
  { key: "gap-down", title: "低开看修复", detail: "快速补缺口可留，不补就走", tone: "amber" },
  { key: "double-top", title: "双峰破位卖", detail: "分时双顶不过前高 → 卖，破早盘低点 → 卖", tone: "rose", always: true },
];

// Tailwind JIT 不能动态拼类名，色系全量展开
const TONE_CLASSES: Record<RowTone, { bar: string; barDim: string; on: string; dot: string; dotDim: string }> = {
  teal: {
    bar: "bg-teal-600",
    barDim: "bg-teal-600/25",
    on: "bg-teal-50 dark:bg-teal-950/40 text-teal-900 dark:text-teal-200",
    dot: "text-teal-600",
    dotDim: "text-slate-300 dark:text-slate-600",
  },
  amber: {
    bar: "bg-amber-500",
    barDim: "bg-amber-500/25",
    on: "bg-amber-50 dark:bg-amber-950/40 text-amber-900 dark:text-amber-200",
    dot: "text-amber-500",
    dotDim: "text-slate-300 dark:text-slate-600",
  },
  rose: {
    bar: "bg-rose-500",
    barDim: "bg-rose-500/25",
    on: "bg-rose-50 dark:bg-rose-950/40 text-rose-900 dark:text-rose-200",
    dot: "text-rose-500",
    dotDim: "text-slate-300 dark:text-slate-600",
  },
};

export default function IntradayDisciplineCard({
  auction,
  pageDate,
}: {
  auction?: IntradayAuctionSnapshot | null;
  /** 页面当前日期 YYYY-MM-DD：档案日校验（2026-09-26 审查 P2-2） */
  pageDate?: string;
}) {
  const [expanded, setExpanded] = useState(true);
  const tone = disciplineTone(auction, pageDate);

  return (
    <div
      // 2026-09-24 设计系统统一：并入 .ird-card 规范（原 px-4 py-2.5 与
      // 全页 p-3.5 卡片系不统一，问题⑥）；纪律卡语义仍是轻量条，纵距收紧
      className="ird-card !py-2.5"
      aria-label="盘中纪律：高开看承接，高开高走拿着，高开不冲就走；低开看修复，快速补缺口可留，不补就走；双峰破位卖，分时双顶不过前高卖，破早盘低点卖；弱则卖，不犹豫，不留念。"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <ScrollText className="w-4 h-4 text-rose-500" />
          <span className="text-sm font-black tracking-tight">盘中纪律</span>
          {tone.summary && (
            <span className="text-[11px] font-mono text-slate-500">{tone.summary}</span>
          )}
        </div>
        <div className="flex items-center gap-2">
          {!expanded && (
            <span className="text-xs font-bold text-rose-600 dark:text-rose-400">
              弱则卖，不犹豫，不留念
            </span>
          )}
          <button
            type="button"
            onClick={() => setExpanded((v) => !v)}
            className="inline-flex items-center gap-0.5 text-xs font-semibold text-slate-500 hover:text-slate-800 dark:hover:text-slate-200 transition"
            aria-expanded={expanded}
          >
            {expanded ? "收起" : "展开"}
            {expanded ? <ChevronUp className="w-3.5 h-3.5" /> : <ChevronDown className="w-3.5 h-3.5" />}
          </button>
        </div>
      </div>

      {expanded && (
        <div className="mt-2 grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-4 gap-1.5">
          {ROWS.map((row) => {
            const active =
              row.always ||
              (row.key === "gap-up" && tone.gap === "up") ||
              (row.key === "gap-down" && tone.gap === "down");
            const c = TONE_CLASSES[row.tone];
            return (
              <div
                key={row.key}
                data-discipline-row={row.key}
                data-active={active ? "on" : "off"}
                className={`rounded-lg border border-slate-200/70 dark:border-slate-800 overflow-hidden ${
                  active ? c.on : "bg-white dark:bg-slate-900 text-slate-500 dark:text-slate-400"
                }`}
              >
                <div className={`h-[3px] ${active ? c.bar : c.barDim}`} />
                <div className="px-2.5 py-1.5">
                  <div className="flex items-baseline gap-1.5 text-[13px]">
                    <span aria-hidden className={`font-bold ${active ? c.dot : c.dotDim}`}>
                      {active ? "●" : "○"}
                    </span>
                    <b className="font-bold">{row.title}</b>
                  </div>
                  <p className="mt-0.5 text-xs leading-relaxed">{row.detail}</p>
                </div>
              </div>
            );
          })}
          {/* 总则格：深灰底白字压排尾（不计入三色），竞价偏弱转 amber 警示 */}
          <div
            data-discipline-row="creed"
            className={`rounded-lg flex items-center justify-center px-2.5 py-2 text-[13px] font-bold text-center ${
              tone.weak
                ? "bg-amber-100 dark:bg-amber-950/50 text-amber-800 dark:text-amber-300"
                : "bg-slate-800 dark:bg-slate-700 text-white"
            }`}
          >
            <span className="leading-relaxed">
              {tone.weak && <span aria-hidden>⚠ </span>}
              弱则卖，不犹豫，不留念
              {tone.weak && <span className="block font-mono text-[11px] font-medium">今日竞价偏弱</span>}
            </span>
          </div>
        </div>
      )}
    </div>
  );
}
