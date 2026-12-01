"use client";

import { memo } from "react";
import type { EntryGateResponse } from "@/lib/api";

/**
 * 明日开仓闸预览卡（P2-3 / C1+C2+C5，2026-11-03 联审拍板）。
 *
 * 契约（.claude_ruling.md 拍板1）：
 * - 只渲染 /api/reviews/entry-gate 的返回值（permission/base_cap_pct/
 *   cap_pct/reasons/sentiment），前端不重算任何闸值或情绪因子；
 * - fail-closed 展示：接口失败/缺数据 → 「闸状态不可用」，绝不显示为可开仓；
 * - 措辞遵从六态审计结论：只描述闸的数值与拒因，不加判断词。
 */

export interface EntryGateViewModel {
  /** fail-closed：加载中/报错/无数据/permission=unavailable 一律 true */
  unavailable: boolean;
  blocked: boolean;
  badgeText: string;
  noteText: string;
  showBody: boolean;
  baseCapText: string;
  capText: string;
  /** 情绪系数作用前后不一致时才有值（如「减半 ½ → 实际限仓 20%」） */
  factorAppliedText: string;
  reasons: string[];
  sentiment: EntryGateResponse["sentiment"] | undefined;
}

const FACTOR_LABELS: Record<number, string> = { 0: "冰点 0", 0.5: "减半 ½", 1: "满格 1" };

export function buildEntryGateViewModel(
  data: EntryGateResponse | null,
  loading: boolean,
  error: string,
): EntryGateViewModel {
  const unavailable = loading || !!error || !data || data.permission === "unavailable";
  const blocked = !unavailable && (data!.permission === "blocked" || data!.cap_pct <= 0);
  const factor = data?.sentiment?.factor;
  const factorLabel = FACTOR_LABELS[factor as number] ?? "--";
  const fmtPct = (v: number | null | undefined) => (v == null ? "--" : `${v.toFixed(0)}%`);
  return {
    unavailable,
    blocked,
    badgeText: unavailable
      ? "闸状态不可用"
      : blocked
        ? "禁开"
        : `限仓 ${fmtPct(data!.cap_pct)}`,
    noteText: loading ? "闸状态读取中…" : error || "闸状态不可用（按不可开仓处理）",
    showBody: !unavailable,
    baseCapText: `基础限仓 ${fmtPct(data?.base_cap_pct)}`,
    factorAppliedText:
      !unavailable
      && data!.base_cap_pct != null
      && data!.cap_pct !== data!.base_cap_pct
        ? `情绪系数 ${factorLabel} → 实际限仓 ${fmtPct(data!.cap_pct)}`
        : "",
    capText: fmtPct(data?.cap_pct),
    reasons: unavailable ? [] : data!.reasons,
    sentiment: data?.sentiment,
  };
}

function EntryGatePreviewCard({
  date,
  data,
  loading,
  error,
}: {
  date: string;
  data: EntryGateResponse | null;
  loading: boolean;
  error: string;
}) {
  const vm = buildEntryGateViewModel(data, loading, error);
  const sentiment = vm.sentiment;
  const fmtNum = (v: number | null | undefined, suffix = "") =>
    v == null ? "--" : `${v}${suffix}`;
  const fmtRate = (v: number | null | undefined) =>
    v == null ? "--" : `${(v as number).toFixed(1)}%`;

  return (
    <section className="entry-gate-card" aria-label="明日开仓闸预览" data-date={date}>
      <header className="entry-gate-head">
        <h3>明日开仓闸 · 服务端口径</h3>
        <span
          className={`entry-gate-badge ${vm.unavailable ? "is-off" : vm.blocked ? "is-blocked" : "is-open"}`}
          data-testid="entry-gate-badge"
        >
          {vm.badgeText}
        </span>
      </header>
      {!vm.showBody ? (
        <p className="entry-gate-note" data-testid="entry-gate-fallback">
          {vm.noteText}
        </p>
      ) : (
        <>
          <div className="entry-gate-row">
            {/* D3（2026-11-04）：英文「大盘权限 {permission}」行退役——权限词看
                判词卡，数字看闸卡；闸输入行为 2026-11-03 拍板 1 要求，保留 */}
            <span>{vm.baseCapText}</span>
            {vm.factorAppliedText && <span>{vm.factorAppliedText}</span>}
          </div>
          {vm.reasons.length > 0 && (
            <ul className="entry-gate-reasons" data-testid="entry-gate-reasons">
              {vm.reasons.map((reason) => (
                <li key={reason}>{reason}</li>
              ))}
            </ul>
          )}
          <div className="entry-gate-sentiment" data-testid="entry-gate-sentiment">
            {sentiment?.available ? (
              <>
                <span>闸输入 · 涨停池 {fmtNum(sentiment.pool)}</span>
                <span>最高板 {fmtNum(sentiment.top_streak)}</span>
                <span>炸板率 {fmtRate(sentiment.broken_rate)}</span>
                <span>板高变动 {fmtNum(sentiment.streak_delta, "板")}</span>
                <span>（日档 {sentiment.trade_date}）</span>
                {sentiment.factor_reasons && sentiment.factor_reasons.length > 0 && (
                  <em>{sentiment.factor_reasons.join("；")}</em>
                )}
              </>
            ) : (
              <span>{sentiment?.reason || "情绪日档缺失或未收档"}</span>
            )}
          </div>
        </>
      )}
    </section>
  );
}

export default memo(EntryGatePreviewCard);
