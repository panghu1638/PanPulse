"use client";
/**
 * 转折窗口首板观察池（10-17-turning-point-pool MVP）。
 *
 * 大佬依据：淘股吧语料——新龙首板/二板诞生在情绪转折窗口（冰转暖/二冰/
 * 共振强阳）；转折日首板 = 次日 1进2 观察池。
 *
 * 联审修正案落实：
 * ①规则阈值由后端 design.md 固化，本组件只展示 factors；
 * ②与梯队「时段新进带」重叠的标的显式打「梯」徽章双标记（两处各自口径）；
 * ③collecting 期只出池列表+攒样本进度，不出任何晋级率百分比结论。
 */
import { memo } from "react";
import type { MarketLimitStock, TurningPointPoolResponse, TurningPointPoolRow } from "@/types";
import { signed } from "@/lib/format";

type Props = {
  data: TurningPointPoolResponse | null;
  loading: boolean;
  error: string;
  /** 当日涨停池（用于双标记：池内标的若在涨停梯队=同时是新进涨停股） */
  limitUpStocks: MarketLimitStock[];
  onPickStock?: (symbol: string, name: string) => void;
};

const OUTCOME_LABELS: Record<TurningPointPoolRow["outcome"], string> = {
  pending: "待出",
  promoted: "晋级",
  failed: "未晋级",
};

function factorLine(data: TurningPointPoolResponse): string {
  const f = data.factors as Record<string, unknown> | null;
  if (!f || typeof f !== "object") return "因子待判定";
  const parts: string[] = [];
  const pct = (v: unknown) => typeof v === "number" ? `${Math.round(v * 100)}%` : "--";
  if (f.up_ratio != null) parts.push(`红盘占比 ${pct(f.up_ratio)}（昨 ${pct(f.up_ratio_prev)}）`);
  if (f.highest_board != null) parts.push(`最高高度 ${f.highest_board}板（昨 ${f.highest_board_prev ?? "--"}）`);
  if (f.broken_rate != null) parts.push(`炸板率 ${pct(f.broken_rate)}`);
  if (f.skip_reason) parts.push(`缺料跳过：${f.skip_reason}`);
  return parts.length > 0 ? parts.join(" · ") : "因子待判定";
}

function TurningPointPoolPanelInner({ data, loading, error, limitUpStocks, onPickStock }: Props) {
  if (loading && !data) {
    return (
      <details id="turning-point-pool" className="market-heat-panel turning-point-panel market-heat-collapsible" aria-label="转折窗口首板观察池">
        <summary className="market-heat-panel-head compact market-heat-collapsible-summary">
          <div><h2>转折窗口首板观察池</h2><p>正在读取转折判定……</p></div>
        </summary>
      </details>
    );
  }
  if (error && !data) return null; // 非核心面板：失败静默，不打扰主流程
  if (!data) return null;

  const ladderSymbols = new Set(limitUpStocks.map((s) => s.ts_code));
  const isCollecting = data.phase === "collecting";
  const promotedCount = data.rows.filter((r) => r.outcome === "promoted").length;
  const pendingCount = data.rows.filter((r) => r.outcome === "pending").length;

  return (
    <details id="turning-point-pool" className="market-heat-panel turning-point-panel market-heat-collapsible" aria-label="转折窗口首板观察池">
      <summary className="market-heat-panel-head compact market-heat-collapsible-summary">
        <div>
          <h2>转折窗口首板观察池</h2>
          <p>
            {data.is_turning
              ? <>今日为转折窗口（{data.turn_type_label}）——首板即次日 1进2 观察池。{factorLine(data)}</>
              : <>今日非转折窗口（{factorLine(data)}）——池子只收转折日首板，下方展示近轮转折日档案。</>}
          </p>
        </div>
        <div className="turning-point-phase" aria-label="样本阶段">
          {isCollecting ? (
            <b className="phase-collecting" title={`规则 v${data.rule_version}；转折日累计 ${data.turning_day_count}/${data.min_stat_days} 前不出统计结论`}>
              攒样本期 {data.turning_day_count}/{data.min_stat_days}
            </b>
          ) : (
            <b className="phase-statistical" title="转折日样本已足，晋级率结论可用">
              池晋级 {data.pool_promotion_pct ?? "--"}% · 基准 {data.baseline_promotion_pct ?? "--"}%
            </b>
          )}
        </div>
      </summary>

      <div className="turning-point-body">
        {data.is_turning && (
          <div className="turning-point-table-wrap table-responsive">
            <table className="table table-sm turning-point-table">
              <thead>
                <tr><th>首板股</th><th>归属</th><th>首封</th><th>开盘涨幅</th><th>次日结果</th></tr>
              </thead>
              <tbody>
                {data.rows.map((row) => {
                  const dual = ladderSymbols.has(row.ts_code);
                  return (
                    <tr key={row.ts_code} className={`outcome-${row.outcome}`}>
                      <td>
                        <button
                          type="button"
                          className="market-heat-sector-button"
                          onClick={() => onPickStock?.(row.ts_code.split(".")[0], row.name)}
                          disabled={!onPickStock}
                        >
                          {row.name}
                        </button>
                        {dual && (
                          <i className="turning-point-dual-tag" title="同日也在涨停梯队（时段新进）：两处各自口径，非重复计数">梯</i>
                        )}
                      </td>
                      <td><small>{row.industry || "--"}</small></td>
                      <td className="font-mono">{row.first_limit_time || "--"}</td>
                      <td className="font-mono">{row.open_pct == null ? "--" : signed(row.open_pct)}</td>
                      <td>
                        <em>{OUTCOME_LABELS[row.outcome]}</em>
                        {row.next_streak != null && row.outcome === "promoted" && <small> {row.next_streak}板</small>}
                      </td>
                    </tr>
                  );
                })}
                {data.rows.length === 0 && (
                  <tr><td colSpan={5} className="turning-point-empty">转折日无首板入池（数据异常或涨停池为空）</td></tr>
                )}
              </tbody>
            </table>
            {isCollecting ? (
              <p className="turning-point-note">
                攒样本期：已入池 {data.rows.length} 只（晋级 {promotedCount} · 待出 {pendingCount}）。
                转折日累计 {data.turning_day_count}/{data.min_stat_days}，样本充足前不展示晋级率结论——小样本百分比只会误导。
              </p>
            ) : (
              <p className="turning-point-note">
                池累计晋级率 {data.pool_promotion_pct}%，对照同期自然晋级基准 {data.baseline_promotion_pct}%——
                只有持续跑赢基准，转折窗口假设才算被数据作证。
              </p>
            )}
          </div>
        )}

        {data.history.length > 0 && (
          <details className="turning-point-history">
            <summary>近 {data.history.length} 轮转折日档案</summary>
            <div className="turning-point-history-list">
              {data.history.map((h) => (
                <span key={h.trade_date} className="turning-point-history-item">
                  <b>{h.trade_date.slice(5)}</b>
                  <em>{h.turn_type_label}</em>
                  <small>{h.pool_size}只 · 晋级{h.promoted} · 未晋级{h.failed} · 待出{h.pending}</small>
                </span>
              ))}
            </div>
          </details>
        )}
      </div>
    </details>
  );
}

const TurningPointPoolPanel = memo(TurningPointPoolPanelInner);
export default TurningPointPoolPanel;
