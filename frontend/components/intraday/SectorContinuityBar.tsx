"use client";

// 新旧板块对照条（9/4 创新C，用户拍板）：今日涨停板块簇 vs 昨日比对——
// 续（接力）/新（新起）/消（昨日主线今日消失）三色统计，服务「续板率判
// 高低切换」：开盘头 10 分钟就知道今天是接力日还是切换日。
// 口径：簇名 = 池内每票定格分组键 digest_board（2026-11-10 子任务 C，与定格同名；
// 旧档缺省回退 board_display——后端盘中概念预热富化后的显示板块）
// distinct——与定格分组的簇名近似一致（对照条只要宏观集合比对）。
// 新增式落地：默认一条统计行，点开看三组名单，不侵入定格本体。
// 2026-09-23 审查 P3#5 改受控纯展示：昨日池由页面级按 pools.prevTradeDate
// 单源拉取（此前对照条/竞价预演/情绪面板三处各拉一次同参数），本组件不再
// 自带请求与 onPrevLoaded 上抛，失败态语义（不出接力判词）由 prevFailed 传入。
import { useMemo, useState } from "react";
import { ArrowLeftRight, ChevronDown, ChevronUp } from "lucide-react";
import type { MarketLimitStock } from "@/types";

function clusterNames(stocks: MarketLimitStock[]): Set<string> {
  const set = new Set<string>();
  for (const s of stocks) {
    const name = s.digest_board || s.board_display || s.industry;
    if (name) set.add(name);
  }
  return set;
}

/** 接力比对构造器（纯函数）：回退态（池归属日≠请求日，盘前 live 池回退为
 * 昨日档案）返回 null 不输出判词——同日自比必然 100% 接力是假判词。
 * 原守卫按自然日减一判定「昨日」，周一/节假日必失效（盘中节奏审查
 * 2026-09-10 缺陷3），改为池归属日语义。 */
export function buildContinuity(
  todayUp: MarketLimitStock[],
  prevUp: MarketLimitStock[] | null,
  ctx: { date: string; poolTradeDate?: string },
): { carry: string[]; fresh: string[]; gone: string[]; todayCount: number } | null {
  if (!prevUp) return null;
  if (ctx.poolTradeDate && ctx.poolTradeDate !== ctx.date) return null;
  const today = clusterNames(todayUp);
  const yesterday = clusterNames(prevUp);
  const carry = [...today].filter((n) => yesterday.has(n)).sort();
  const fresh = [...today].filter((n) => !yesterday.has(n)).sort();
  const gone = [...yesterday].filter((n) => !today.has(n)).sort();
  return { carry, fresh, gone, todayCount: today.size };
}

export default function SectorContinuityBar({
  todayUp,
  date,
  poolTradeDate,
  prevUp,
  prevFailed,
}: {
  todayUp: MarketLimitStock[];
  date: string;
  /** 今日池真实交易日（盘前 9:25 前 live 池回退为昨日档案） */
  poolTradeDate?: string;
  /** 昨日涨停池（页面级单源拉取，锚定后端交易日历的 prevTradeDate）：null=未就绪 */
  prevUp: MarketLimitStock[] | null;
  /** 昨日池拉取失败（9/16 审查 #11 语义：失败≠空池，不出接力判词） */
  prevFailed: boolean;
}) {
  const [expanded, setExpanded] = useState(false);

  // 盘前 live 池回退态：池归属日≠请求日（周一回退上周五、节前回退节前，
  // 自然日减一判定不了），不输出接力判词
  const poolIsFallback = Boolean(poolTradeDate && poolTradeDate !== date);
  const comparison = useMemo(
    () => buildContinuity(todayUp, prevUp, { date, poolTradeDate }),
    [todayUp, prevUp, date, poolTradeDate],
  );

  if (!comparison) {
    return (
      <div className="flex items-center gap-2 text-[11px] text-slate-400 px-1 pb-1">
        <ArrowLeftRight className="w-3.5 h-3.5" />
        <span>
          {prevFailed
            ? "昨日池读取失败，暂不输出接力判词"
            : poolIsFallback
              ? "今日池尚未开盘定型（当前为昨日档案），开盘后比对"
              : "正在比对昨日板块…"}
        </span>
      </div>
    );
  }

  const { carry, fresh, gone, todayCount } = comparison;
  // 接力率=延续簇/今日簇：>50% 接力日（主线未断），低则切换/退潮日
  const carryRate = todayCount > 0 ? Math.round((carry.length / todayCount) * 100) : 0;
  const verdict = carryRate >= 60 ? "接力日" : carryRate >= 35 ? "半切换" : "切换/退潮";
  const verdictTone =
    carryRate >= 60 ? "text-rose-600" : carryRate >= 35 ? "text-amber-600" : "text-slate-500";

  return (
    <div className="px-1 pb-1">
      <button
        type="button"
        onClick={() => setExpanded((v) => !v)}
        className="w-full flex flex-wrap items-center gap-2 text-xs group"
        title="点击展开续/新/消三组名单"
      >
        <ArrowLeftRight className="w-3.5 h-3.5 text-indigo-500" />
        <span className="font-bold text-slate-600 dark:text-slate-300">新旧对照</span>
        <span className="font-mono text-rose-600 dark:text-rose-400">续 {carry.length}</span>
        <span className="font-mono text-sky-600 dark:text-sky-400">新 {fresh.length}</span>
        <span className="font-mono text-slate-400">消 {gone.length}</span>
        <span className={`font-mono font-bold ${verdictTone}`}>接力率 {carryRate}% · {verdict}</span>
        <span className="ml-auto flex items-center gap-1 text-[11px] text-slate-400 group-hover:text-slate-600 dark:group-hover:text-slate-200">
          {expanded ? <ChevronUp className="w-3.5 h-3.5" /> : <ChevronDown className="w-3.5 h-3.5" />}
        </span>
      </button>

      {expanded && (
        <div className="grid grid-cols-1 md:grid-cols-3 gap-2 mt-1.5">
          <div className="rounded-lg border border-rose-200/70 dark:border-rose-900/50 p-2">
            <div className="text-[11px] font-bold text-rose-600 dark:text-rose-400 mb-1">续（昨日延续 {carry.length}）</div>
            <div className="flex flex-wrap gap-1">
              {carry.map((n) => (
                <span key={n} className="px-1.5 py-0.5 rounded bg-rose-50 dark:bg-rose-950/40 text-[10px] text-rose-700 dark:text-rose-300">{n}</span>
              ))}
              {carry.length === 0 && <span className="text-[10px] text-slate-400">无</span>}
            </div>
          </div>
          <div className="rounded-lg border border-sky-200/70 dark:border-sky-900/50 p-2">
            <div className="text-[11px] font-bold text-sky-600 dark:text-sky-400 mb-1">新（今日新起 {fresh.length}）</div>
            <div className="flex flex-wrap gap-1">
              {fresh.map((n) => (
                <span key={n} className="px-1.5 py-0.5 rounded bg-sky-50 dark:bg-sky-950/40 text-[10px] text-sky-700 dark:text-sky-300">{n}</span>
              ))}
              {fresh.length === 0 && <span className="text-[10px] text-slate-400">无</span>}
            </div>
          </div>
          <div className="rounded-lg border border-slate-200 dark:border-slate-800 p-2">
            <div className="text-[11px] font-bold text-slate-500 mb-1">消（昨日消失 {gone.length}）</div>
            <div className="flex flex-wrap gap-1">
              {gone.map((n) => (
                <span key={n} className="px-1.5 py-0.5 rounded bg-slate-100 dark:bg-slate-800 text-[10px] text-slate-500 line-through">{n}</span>
              ))}
              {gone.length === 0 && <span className="text-[10px] text-slate-400">无</span>}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
