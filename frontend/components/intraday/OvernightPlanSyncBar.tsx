"use client";

/**
 * 昨夜规划实时对照与 Plan A/B1/B2/C 应对条（2026-12-14 Shape B 双向闭环）。
 *
 * 复用 /api/stocks/market/daily-plan-sync 唯一真源：
 * - 默认折叠为一行摘要，不撑高 /intraday 首屏；
 * - 跟随页面 refreshTick（planCheckTick）同步重拉，不自建定时器；
 * - 零渲染期时钟/URL 读取，完全兼容静态预渲染（防 React #418）。
 */
import { useCallback, useEffect, useState } from "react";
import { getDailyPlanSync } from "@/lib/api";
import { useRequestVersionGuard } from "../useRequestVersionGuard";
import type { DailyPlanSyncView } from "@/types";

function pctText(value: number | null | undefined): string {
  if (value == null || Number.isNaN(value)) return "—";
  return `${value > 0 ? "+" : ""}${value.toFixed(2)}%`;
}

function routePillClass(code: string): string {
  switch (code) {
    case "plan_a":
      return "border-emerald-300 bg-emerald-50 text-emerald-700 dark:border-emerald-800 dark:bg-emerald-950/40 dark:text-emerald-300";
    case "plan_b1":
      return "border-indigo-300 bg-indigo-50 text-indigo-700 dark:border-indigo-800 dark:bg-indigo-950/40 dark:text-indigo-300";
    case "plan_b2":
      return "border-amber-300 bg-amber-50 text-amber-700 dark:border-amber-800 dark:bg-amber-950/40 dark:text-amber-300";
    case "plan_c":
      return "border-rose-300 bg-rose-50 text-rose-700 dark:border-rose-800 dark:bg-rose-950/40 dark:text-rose-300";
    default:
      return "border-slate-300 bg-white text-slate-600 dark:border-slate-700 dark:bg-slate-950 dark:text-slate-300";
  }
}

function stockStateClass(state: string): string {
  switch (state) {
    case "triggered":
      return "bg-emerald-50 text-emerald-700 border-emerald-200 dark:bg-emerald-950/40 dark:text-emerald-300 dark:border-emerald-800";
    case "one_word_blocked":
      return "bg-indigo-50 text-indigo-700 border-indigo-200 dark:bg-indigo-950/40 dark:text-indigo-300 dark:border-indigo-800";
    case "invalidated":
      return "bg-rose-50 text-rose-700 border-rose-200 dark:bg-rose-950/40 dark:text-rose-300 dark:border-rose-800";
    default:
      return "bg-slate-100 text-slate-600 border-slate-200 dark:bg-slate-800 dark:text-slate-300 dark:border-slate-700";
  }
}

export default function OvernightPlanSyncBar({
  refreshTick = 0,
  onPickStock,
}: {
  refreshTick?: number;
  onPickStock?: (code: string, name: string) => void;
}) {
  const [view, setView] = useState<DailyPlanSyncView | null>(null);
  const [error, setError] = useState("");
  const [expanded, setExpanded] = useState(false);
  const { begin, isLatest } = useRequestVersionGuard();

  const load = useCallback(async () => {
    const token = begin("daily-plan-sync");
    try {
      const next = await getDailyPlanSync();
      if (!isLatest(token)) return;
      setView(next);
      setError("");
    } catch (err) {
      if (!isLatest(token)) return;
      setView(null);
      setError(err instanceof Error ? err.message : "昨夜规划同步获取失败");
    }
  }, [begin, isLatest]);

  useEffect(() => {
    void load();
  }, [load, refreshTick]);

  const route = view?.route;
  const counts = view?.plan_a?.counts;
  const planStocks = view?.plan_a?.stocks || [];
  const ma5Picks = view?.plan_b?.screener_ma5_picks || [];
  const ma5BrokenCount = ma5Picks.filter((m) => m.ma5_broken).length;
  const battleTargets = view?.plan_b?.gpgzt_battle_targets || [];
  const linkageFulfilled = view?.plan_b?.linkage_fulfilled || [];
  const avoidList = view?.avoid_list || [];

  return (
    <section className="linkage-plan-check-bar" aria-label="昨夜规划实时对照与应对路由">
      <div className="bar-head">
        <b>昨夜规划</b>
        <span className="bar-chip">{view?.plan_date || "—"}</span>
        {route ? (
          <span
            className={`rounded-full border px-2 py-0.5 text-[11px] font-semibold whitespace-nowrap ${routePillClass(route.code)}`}
            title={route.summary}
          >
            {route.label}
          </span>
        ) : (
          <span className="bar-chip chip-missing">{error ? "接口异常" : "加载中"}</span>
        )}
        {view?.status === "ok" && counts && (
          <>
            <span className="bar-chip">一字 {counts.one_word_blocked ?? 0}</span>
            <span className="bar-chip chip-fulfilled">可跟 {counts.triggered ?? 0}</span>
            <span className="bar-chip chip-weakening">证伪 {counts.invalidated ?? 0}</span>
          </>
        )}
        {ma5BrokenCount > 0 && (
          <span className="bar-chip chip-weakening">#31破MA5 {ma5BrokenCount}</span>
        )}
        {avoidList.length > 0 && (
          <span className="bar-chip" title="已接入跨日作战计划硬回避拦截名单">
            硬回避 {avoidList.length}
          </span>
        )}
        <button
          type="button"
          onClick={() => setExpanded((open) => !open)}
          aria-expanded={expanded}
          className="ml-auto rounded-full border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-900 px-2.5 py-0.5 text-[11px] font-semibold text-slate-600 dark:text-slate-300 hover:border-indigo-400 transition whitespace-nowrap"
        >
          {expanded ? "收起应对 ▴" : "展开应对 ▾"}
        </button>
      </div>

      {expanded && (
        <div className="mt-2 space-y-2.5 text-xs">
          {error && <p className="linkage-dim">{error}</p>}
          {!error && view?.status === "no_plan" && (
            <p className="linkage-dim">尚未同步昨夜作战计划（通过 /api/stocks/market/daily-plan 写入后自动展示）。</p>
          )}
          {!error && route && view?.status !== "no_plan" && (
            <>
              <div className="rounded-lg border border-slate-200/80 dark:border-slate-800 bg-slate-50/80 dark:bg-slate-900/40 px-2.5 py-2 space-y-1">
                <div className="flex flex-wrap items-center gap-2">
                  <b className="text-slate-700 dark:text-slate-200">{route.label}</b>
                  <span className="text-slate-600 dark:text-slate-300">{route.summary}</span>
                  {view?.source_label && (
                    <span className="text-[11px] text-slate-400">来源：{view.source_label}</span>
                  )}
                </div>
                {route.next_actions.length > 0 && (
                  <ul className="list-disc pl-4 space-y-0.5 text-slate-700 dark:text-slate-200">
                    {route.next_actions.map((act, idx) => (
                      <li key={idx}>{act}</li>
                    ))}
                  </ul>
                )}
                {route.empirical_note && (
                  <p className="text-[11px] text-slate-400">{route.empirical_note}</p>
                )}
              </div>

              {planStocks.length > 0 && (
                <div className="space-y-1">
                  <div className="font-semibold text-slate-700 dark:text-slate-200">
                    Plan A 重点观察对照（{planStocks.length} 只，全量实时核价）
                  </div>
                  <div className="grid grid-cols-1 md:grid-cols-2 gap-1.5">
                    {planStocks.map((st) => (
                      <div
                        key={`${st.code || st.name}-${st.priority}`}
                        className="flex flex-wrap items-center justify-between gap-1.5 rounded border border-slate-200/80 dark:border-slate-800 bg-white dark:bg-slate-950/60 px-2 py-1"
                      >
                        <div className="flex items-center gap-1.5 min-w-0">
                          {st.code && onPickStock ? (
                            <button
                              type="button"
                              onClick={() => onPickStock(st.code, st.name)}
                              className="font-semibold text-slate-800 dark:text-slate-100 hover:text-indigo-600 underline-offset-2 hover:underline"
                            >
                              {st.name}
                            </button>
                          ) : (
                            <span className="font-semibold text-slate-800 dark:text-slate-100">{st.name}</span>
                          )}
                          <span className="text-[11px] text-slate-400">{st.code || "—"}</span>
                          {st.prev_streak && (
                            <span className="text-[11px] text-slate-500">{st.prev_streak}</span>
                          )}
                        </div>
                        <div className="flex items-center gap-1.5 shrink-0">
                          <span className="text-[11px] text-slate-500">开 {pctText(st.open_pct)}</span>
                          <span className="text-[11px] font-medium text-slate-700 dark:text-slate-200">现 {pctText(st.now_pct)}</span>
                          <span
                            className={`rounded border px-1.5 py-0.5 text-[10px] font-semibold ${stockStateClass(st.state)}`}
                            title={st.state_note || ""}
                          >
                            {st.state_label}
                          </span>
                        </div>
                      </div>
                    ))}
                  </div>
                </div>
              )}

              {(battleTargets.length > 0 || linkageFulfilled.length > 0 || ma5Picks.length > 0) && (
                <div className="rounded-lg border border-slate-200/80 dark:border-slate-800 bg-white dark:bg-slate-950/40 px-2.5 py-2 space-y-1.5">
                  <div className="font-semibold text-slate-700 dark:text-slate-200">
                    Plan B 备选池（工作台试错方向 × #31 贴线低吸）
                  </div>
                  {(battleTargets.length > 0 || linkageFulfilled.length > 0) && (
                    <div className="flex flex-wrap items-center gap-1.5">
                      {linkageFulfilled.map((f) => (
                        <span
                          key={`lf-${f.sector}`}
                          className="rounded-full border border-emerald-200 bg-emerald-50 px-2 py-0.5 text-[11px] text-emerald-700 dark:border-emerald-800 dark:bg-emerald-950/40 dark:text-emerald-300"
                        >
                          联动兑现·{f.sector} {pctText(f.live_pct)}
                        </span>
                      ))}
                      {battleTargets.map((t) => (
                        <span
                          key={`bt-${t.sector}`}
                          className="rounded-full border border-indigo-200 bg-indigo-50 px-2 py-0.5 text-[11px] text-indigo-700 dark:border-indigo-800 dark:bg-indigo-950/40 dark:text-indigo-300"
                        >
                          试错·{t.sector}{t.decision_label ? `(${t.decision_label})` : ""}
                        </span>
                      ))}
                    </div>
                  )}
                  {ma5Picks.length > 0 && (
                    <div className="flex flex-wrap items-center gap-1.5">
                      {ma5Picks.map((m) => (
                        <span
                          key={`ma5-${m.code}`}
                          className={`rounded border px-1.5 py-0.5 text-[11px] ${
                            m.ma5_broken
                              ? "border-rose-300 bg-rose-50 text-rose-700 dark:border-rose-800 dark:bg-rose-950/40 dark:text-rose-300"
                              : "border-slate-200 bg-slate-50 text-slate-700 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-300"
                          }`}
                        >
                          {m.name} {pctText(m.now_pct)} · {m.defense_label}
                        </span>
                      ))}
                    </div>
                  )}
                </div>
              )}

              {avoidList.length > 0 && (
                <div className="text-[11px] text-slate-500 dark:text-slate-400">
                  <b className="text-rose-600 dark:text-rose-400">硬回避黑名单（已拦 GO/可上车）：</b>
                  {avoidList.slice(0, 12).map((a) => `${a.name}${a.now_pct != null ? `(${pctText(a.now_pct)})` : ""}`).join("、")}
                  {avoidList.length > 12 ? ` 等 ${avoidList.length} 只` : ""}
                </div>
              )}
            </>
          )}
        </div>
      )}
    </section>
  );
}
