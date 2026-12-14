"use client";
/**
 * 市场GPS（01 市场GPS，2026-10-01 立项）：情绪相位罗盘 + 相似日推演。
 *
 * - 相位权威源：market_pulse_history 判词列（后端 market_gps 只读复用
 *   market_verdict 落库结果，不复算相位）——本面板是盘面总览 01 区的
 *   权威展示位；其余 4 处局部情绪展示由后续任务收口。
 * - 相似日推演：13 维日特征 z-score 最近邻 Top5 + T+1/T+3 结果富化 +
 *   判词验收聚合。维度缺失显性透出（coverage 摘要 / 缺失标记 / 低置信档），
 *   不补零、不伪造（market-source-degradation spec）。
 * - 零渲染期读钟（static-prerender-deploy spec 三禁）：日期一律来自响应
 *   数据，本组件不读钟不读 URL；数据获取由父级（总览 useResource 机制）
 *   挂载后驱动，日级数据不做高频轮询。
 * - 档位参考只陈述证据与「以现有相位档位为基」，不给操作指令（模型不给
 *   指令边界，prd R3）。
 */
import { memo } from "react";
import type { MarketGpsAnalog, MarketGpsPhase, MarketGpsResponse, MarketGpsToday } from "@/types";
import { sentimentPhases, signed } from "./shared";

/** 相位配色（design.md 前端节）：冰点=中性灰蓝、修复=绿(--down 系)、
 *  发酵=青、高潮=红(--up 系)、分歧/退潮=琥珀。每格必带 2 字相位词，
 *  颜色只是辅助编码，不单独承载语义。 */
const PHASE_CLASS: Record<MarketGpsPhase, string> = {
  ice: "gps-phase-ice",
  repair: "gps-phase-repair",
  ferment: "gps-phase-ferment",
  climax: "gps-phase-climax",
  divergence: "gps-phase-divergence",
  retreat: "gps-phase-retreat",
};

/** 降级原因 → 中文说明（后端 reason 枚举，market_gps._degraded_payload）。 */
const DEGRADED_LABELS: Record<string, string> = {
  no_data: "本地无已持久化的市场脉搏数据（market_pulse_history 为空）",
  no_data_for_date: "该日期之前没有任何本地数据档",
  insufficient_samples: "历史样本不足，可用样本日低于下限",
  query_coverage_low: "查询日特征维度覆盖过低，无法构造可靠查询向量",
  no_comparable_days: "窗口内没有可比较的历史交易日",
  intraday_partial: "盘中半日特征未定型，收盘后（15:05）恢复推演",
};

function phaseClass(phase: MarketGpsPhase | null): string {
  return phase ? PHASE_CLASS[phase] : "gps-phase-unknown";
}

/** 相似日 T+1 接力降温统计：cooled=涨停数回落的相似日，measured=有 T+1
 *  读数可评价的相似日（缺档不计分母，不伪造）。纯函数（测试锁口径）。 */
export function analogCoolingSummary(analogs: MarketGpsAnalog[]): { cooled: number; measured: number } {
  const measured = analogs.filter((a) => a.t1_limit_change != null);
  const cooled = measured.filter((a) => (a.t1_limit_change ?? 0) < 0);
  return { cooled: cooled.length, measured: measured.length };
}

/** 相似日 T+1 跌停扩散统计（2026-12-04 补）：spread=次日跌停 ≥ threshold 的相似日数，
 *  measured=有 T+1 跌停读数可评价的相似日（缺档不计分母，不伪造）。纯函数（测试锁口径）。 */
export function analogLimitDownSummary(
  analogs: MarketGpsAnalog[],
  threshold = 15,
): { spread: number; measured: number } {
  const measured = analogs.filter((a) => a.t1_limit_down != null);
  const spread = measured.filter((a) => (a.t1_limit_down ?? 0) >= threshold);
  return { spread: spread.length, measured: measured.length };
}

function analogMetaTitle(a: MarketGpsAnalog): string | undefined {
  const parts: string[] = [];
  if (a.limit_down != null) parts.push(`当日跌停 ${a.limit_down} 家`);
  if (a.main_net_ratio != null) parts.push(`当日主力净占比 ${signed(a.main_net_ratio, 2)}`);
  return parts.length > 0 ? `${a.date} · ${parts.join(" · ")}` : undefined;
}

/** 今日相位一句话：confirmed / candidate（防抖挂起，生效口径按已确认相位）/
 *  unknown（判词缺档）。纯函数（测试锁口径）。 */
export function todayPhaseNote(today: MarketGpsToday | null): string {
  if (!today) return "";
  if (today.status === "unknown" || !today.phase_label) {
    return "今日相位：判词缺档（判词列未落库，不伪造）";
  }
  if (today.status === "candidate" && today.candidate_label) {
    return `今日相位：${today.phase_label}（候选中：${today.candidate_label} 连续第 ${today.candidate_streak ?? 0} 日，需连续 ${today.debounce_days} 日确认，生效口径仍按${today.phase_label}）`;
  }
  return `今日相位：${today.phase_label}（已确认）`;
}

function changeTone(value: number | null): string {
  if (value == null) return "";
  return value > 0 ? "text-up" : value < 0 ? "text-down" : "";
}

function shortDate(date: string): string {
  return date.slice(5).replace("-", "/");
}

function MarketGpsPanel({
  data,
  loading,
  error,
  sectionId = "market-gps",
}: {
  data: MarketGpsResponse | null;
  loading: boolean;
  error: string;
  sectionId?: string;
}) {
  if (loading && !data) {
    return <div id={sectionId} className="market-core-loading">正在读取市场GPS...</div>;
  }
  if (!data) {
    return <div id={sectionId} className="notice" role="alert">{error || "市场GPS数据暂不可用"}</div>;
  }

  const degraded = data.degraded;
  const coverage = data.coverage;
  const stats = data.verdict_stats;
  const cooling = analogCoolingSummary(data.analogs);
  const ldSpread = analogLimitDownSummary(data.analogs);
  const bandAria = data.phase_band
    .map((cell) => `${shortDate(cell.date)}${cell.phase_label ?? "缺档"}${cell.status === "candidate" ? "候选" : ""}`)
    .join("、");

  return (
    <section id={sectionId} className="gps-panel market-heat-panel" aria-label="市场GPS 情绪罗盘与相似日推演">
      <div className="market-heat-panel-head compact">
        <div>
          <h2>市场 GPS · 情绪罗盘与相似日推演<span className="gps-source-badge">相位权威源</span></h2>
          <p>
            相位=market_pulse_history 判词列 · 相似日=13 维日特征最近邻 Top5（等权 v1）·
            数据全部来自本地持久化表与 index_daily 缓存，零上游采集
          </p>
        </div>
      </div>
      <div className="gps-body">
        <div className="gps-compass">
          {data.phase_band.length > 0 ? (
            <>
              <div className="gps-block-label">情绪相位 · 近 {data.phase_band.length} 日</div>
              <div className="gps-band" role="img" aria-label={`近${data.phase_band.length}日情绪相位：${bandAria}`}>
                {data.phase_band.map((cell, i) => (
                  <div
                    key={cell.date}
                    title={`${cell.date} ${cell.phase_label ?? "缺档"}${cell.status === "candidate" ? "（候选）" : ""}`}
                    className={[
                      "gps-cell",
                      phaseClass(cell.phase),
                      i === data.phase_band.length - 1 ? "is-today" : "",
                    ].join(" ")}
                  >
                    {cell.status === "candidate" && <em>候选</em>}
                    <b>{cell.phase_label ?? "缺档"}</b>
                    <i>{shortDate(cell.date)}</i>
                  </div>
                ))}
              </div>
            </>
          ) : (
            <>
              <div className="gps-block-label">情绪相位</div>
              <div className="gps-band-empty">无相位档案（本地无判词落库）</div>
            </>
          )}
          <div className="gps-legend" aria-hidden="true">
            {sentimentPhases.map((p) => (
              <span key={p.value}><i className={`gps-legend-chip ${PHASE_CLASS[p.value]}`} />{p.label}</span>
            ))}
          </div>
          {data.today && <p className="gps-today-note">{todayPhaseNote(data.today)}</p>}
        </div>
        {degraded ? (
          <div className="gps-degraded" role="status">
            <b>相似日推演降级：{DEGRADED_LABELS[degraded.reason] ?? degraded.reason}</b>
            <p>
              可用样本日 {degraded.sample_days} 天
              {degraded.min_sample_days != null ? `（推演下限 ${degraded.min_sample_days} 天）` : ""}
              ，不显示推演结论；相位罗盘（左）来自判词落库列，不受影响。
            </p>
          </div>
        ) : (
          <div className="gps-analogs">
            <div className="gps-block-label">
              今日相似日 Top {data.analogs.length}（仅取严格早于查询日，已排除查询日 ±2 交易日）
            </div>
            <div className="gps-analog-wrap">
              <table className="gps-analog-table">
                <thead>
                  <tr><th>日期</th><th>相似度</th><th>相位</th><th>T+1 涨停</th><th>T+1 跌停</th><th>T+1 上证</th></tr>
                </thead>
                <tbody>
                  {data.analogs.map((a) => (
                    <tr key={a.date}>
                      <td className="gps-analog-date" title={analogMetaTitle(a)}>
                        {shortDate(a.date)}
                        {a.confidence === "partial" && (
                          <em className="gps-lowconf" title={`共同可用维度 ${a.common_dims}/${coverage.dims_total}，覆盖不足降档`}>低置信</em>
                        )}
                      </td>
                      <td>
                        <span className="gps-sim" aria-hidden="true">
                          <span className="gps-simbar" style={{ width: `${Math.round(Math.max(0, Math.min(1, a.similarity)) * 100)}%` }} />
                        </span>
                        <b>{Math.round(a.similarity * 100)}%</b>
                      </td>
                      <td title={analogMetaTitle(a)}>{a.phase_label ?? "—"}</td>
                      <td className={changeTone(a.t1_limit_change)}>
                        {a.t1_limit_change == null ? "—" : signed(a.t1_limit_change, 0, "")}
                      </td>
                      <td className={a.t1_limit_down != null && a.t1_limit_down >= 15 ? "text-down" : ""}>
                        {a.t1_limit_down == null ? "—" : `${a.t1_limit_down}家`}
                      </td>
                      <td className={changeTone(a.t1_index_chg)}>
                        {a.t1_index_missing ? "缺失" : signed(a.t1_index_chg, 1)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}
      </div>
      {!degraded && data.analogs.length > 0 && (
        <div className="gps-evidence">
          <span>相似日 T+1 接力降温 <b>{cooling.cooled}/{cooling.measured}</b></span>
          <span>
            相似日 T+1 跌停扩散(≥15) <b>{ldSpread.measured > 0 ? `${ldSpread.spread}/${ldSpread.measured}` : "—"}</b>
          </span>
          <span>
            相似日判词命中 <b>{stats.hit}/{stats.evaluable}</b>
            {stats.evaluable === 0 && "（相似日无可验收判词）"}
          </span>
          <span className="gps-evidence-tier">
            明日预案档位参考：以今日相位（{data.today?.phase_label ?? "—"}）现有档位为基；
            上述相似日证据仅作校准参考，不构成操作指令。
          </span>
        </div>
      )}
      <small className="gps-coverage" title={coverage.source_note ?? coverage.source.join(" / ")}>
        样本 {coverage.sample_days} 天 · 维度 {coverage.dims_used}/{coverage.dims_total}
        {coverage.candidates_evaluated != null ? ` · 候选评估 ${coverage.candidates_evaluated} 天` : ""}
        {" · 数据源："}{coverage.source.join(" / ")}（本地表，零上游采集）
      </small>
    </section>
  );
}

export default memo(MarketGpsPanel);
