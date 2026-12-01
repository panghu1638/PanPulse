"use client";

import dynamic from "next/dynamic";
import { memo, useCallback, useMemo, type CSSProperties } from "react";
import type { CoreIndustryRotationGroup, StyleRotationEngine, TechnologyFlowOverview } from "@/types";
import { toneClass } from "@/lib/format";
import { flow, signed, styleScoreTooltip } from "./shared";

const ReactECharts = dynamic(
  () => import("echarts-for-react").then((mod) => mod.default),
  { ssr: false, loading: () => null },
);
import echartsCore, { CHART_THEME } from "@/lib/echartsCore";

// 原「决策chip/资金分歧badge/五链三组表」随 2026-08-26 M2 删除：口径分歧标注
// 与 ETF/大单反向证据已收敛到九类七日与板块明细表（同源同区）。

function styleStateLabel(engine: StyleRotationEngine) {
  if (engine.current_state === "technology_rotation") {
    return engine.state_duration_days < 2 ? "科技初步占优" : "科技接管确认";
  }
  if (engine.current_state === "defense_rotation") {
    return engine.state_duration_days < 2 ? "价值侧初步占优" : "价值侧接管确认";
  }
  return engine.current_state_label;
}

function previousStyleStateLabel(label: string | null) {
  if (!label) return "暂无对照";
  return label.replace("科技接管", "科技占优").replace("价值侧接管", "价值侧占优");
}

function styleConclusion(engine: StyleRotationEngine, fallback: string) {
  if (engine.state_duration_days >= 2) return engine.conclusion || fallback;
  if (engine.current_state !== "technology_rotation" && engine.current_state !== "defense_rotation") {
    return engine.conclusion || fallback;
  }
  const winner = engine.current_state === "technology_rotation" ? "科技" : "价值侧";
  const spread = engine.technology.score - engine.defense.score;
  return `${winner}相对占优，但仅持续1个交易日，暂不确认接管。风格差值${signed(spread, 1, "")}，信号可信度${engine.confidence.toFixed(0)}%。`;
}

function industryRankText(group: CoreIndustryRotationGroup) {
  if (group.rank_today == null) return "--";
  const change = group.rank_change;
  const changeLabel = change == null || change === 0
    ? ""
    : change > 0 ? ` ↑${change}` : ` ↓${Math.abs(change)}`;
  return `今日${group.rank_today} · 3日${group.rank_3d ?? "--"}${changeLabel}`;
}

/** 九类组内细分（Tushare 行业，迁自板块雷达，2026-11-03 九类合并）。 */
function IndustryDrilldown({ group }: { group: CoreIndustryRotationGroup }) {
  const drill = group.drilldown;
  if (!drill || (drill.industries.length === 0 && drill.rest_count === 0)) return null;
  return (
    <div className="radar-tushare-drilldown">
      <div className="radar-tushare-drilldown-head">
        <strong>{group.label} · 组内细分（Tushare行业）</strong>
        <small>{group.stock_count}只 · 按7日大单净额取前{drill.industries.length}，其余可展开</small>
      </div>
      {drill.industries.map((row) => (
        <div key={`${group.key}-${row.industry}`} className="radar-tushare-drill-row">
          <span className="radar-tushare-drill-name"><strong>{row.industry}</strong><small>{row.stock_count}只</small></span>
          <span className={toneClass(row.flow_3d_yi)}><strong>3日 {flow(row.flow_3d_yi)}</strong></span>
          <span className={toneClass(row.flow_7d_yi)}><strong>7日 {flow(row.flow_7d_yi)}</strong></span>
        </div>
      ))}
      {drill.rest_count > 0 && (
        <details className="radar-tushare-drill-rest">
          <summary className="radar-tushare-drill-row is-rest">
            <span className="radar-tushare-drill-name">
              <strong>其余{drill.rest_count}个行业合计</strong>
              {drill.rest_industries?.length ? <small>展开看全部 ▾</small> : null}
            </span>
            <span className={toneClass(drill.rest_flow_3d_yi)}><strong>3日 {flow(drill.rest_flow_3d_yi)}</strong></span>
            <span className={toneClass(drill.rest_flow_7d_yi)}><strong>7日 {flow(drill.rest_flow_7d_yi)}</strong></span>
          </summary>
          {(drill.rest_industries || []).map((row) => (
            <div key={`${group.key}-rest-${row.industry}`} className="radar-tushare-drill-row is-rest-item">
              <span className="radar-tushare-drill-name"><strong>{row.industry}</strong><small>{row.stock_count}只</small></span>
              <span className={toneClass(row.flow_3d_yi)}><strong>3日 {flow(row.flow_3d_yi)}</strong></span>
              <span className={toneClass(row.flow_7d_yi)}><strong>7日 {flow(row.flow_7d_yi)}</strong></span>
            </div>
          ))}
        </details>
      )}
    </div>
  );
}

function TechnologyFlowPanel({
  data,
  loading,
  error,
  onSelectDate,
}: {
  data: TechnologyFlowOverview | null;
  loading: boolean;
  error: string;
  onSelectDate?: (date: string) => void;
}) {
  const valueTone = (value: number | null) => value == null ? "" : value >= 0 ? "text-up" : "text-down";
  const engine = data?.style_engine;
  const risk = engine?.risk_appetite;
  const riskZoneClass = risk?.zone || "neutral";
  const camps = data?.camp_distribution?.camps ?? [];
  const displayStyleState = engine ? styleStateLabel(engine) : data?.rotation_state_label;
  const displayStyleConclusion = engine && data ? styleConclusion(engine, data.rotation_conclusion) : data?.rotation_conclusion;
  const evidenceByDate = useMemo(
    () => new Map((data?.rotation_days || []).map((day) => [day.trade_date, day])),
    [data],
  );
  // 状态背景带：同状态连续区间着色，让"接管持续了哪几天"在曲线上一眼可见
  const stateBands = useMemo(() => {
    if (!engine) return [];
    const bandColors: Record<string, string> = {
      technology_rotation: "rgba(49,95,134,0.09)",
      defense_rotation: "rgba(160,107,25,0.10)",
      joint_risk_on: "rgba(169,52,52,0.05)",
      joint_risk_off: "rgba(19,115,99,0.05)",
    };
    const labels = engine.score_days.map((day) => day.trade_date.slice(5).replace("-", "/"));
    const bands: Array<[{ xAxis: string; itemStyle: { color: string } }, { xAxis: string }]> = [];
    let start = 0;
    while (start < engine.score_days.length) {
      const state = engine.score_days[start].state;
      let end = start;
      while (end + 1 < engine.score_days.length && engine.score_days[end + 1].state === state) end++;
      const color = bandColors[state];
      if (color) bands.push([{ xAxis: labels[start], itemStyle: { color } }, { xAxis: labels[end] }]);
      start = end + 1;
    }
    return bands;
  }, [engine]);
  const handleScoreChartClick = useCallback((params: { componentType?: string; seriesType?: string; dataIndex?: number }) => {
    if (!engine || !onSelectDate) return;
    if (params.componentType !== "series" || params.seriesType !== "line" || typeof params.dataIndex !== "number") return;
    const day = engine.score_days[params.dataIndex];
    if (day) onSelectDate(day.trade_date);
  }, [engine, onSelectDate]);
  const scoreChartOption = useMemo(() => engine ? {
    animation: false,
    grid: { left: 44, right: 26, top: 34, bottom: 42 },
    tooltip: {
      trigger: "axis",
      renderMode: "richText",
      formatter: (params: Array<{ dataIndex?: number }>) => {
        const dataIndex = params[0]?.dataIndex;
        if (typeof dataIndex !== "number") return "";
        const day = engine.score_days[dataIndex];
        if (!day) return "";
        const raw = evidenceByDate.get(day.trade_date);
        const isRecentEvidenceDay = dataIndex >= Math.max(0, engine.score_days.length - 7);
        return styleScoreTooltip(day, raw, isRecentEvidenceDay);
      },
    },
    legend: { top: 2, right: 8, textStyle: { color: "#56616c", fontSize: 11 } },
    xAxis: {
      type: "category",
      boundaryGap: false,
      data: engine.score_days.map((day) => day.trade_date.slice(5).replace("-", "/")),
      axisLabel: { color: "#75808a", fontSize: 10, interval: Math.max(0, Math.floor(engine.score_days.length / 8) - 1) },
      axisLine: { lineStyle: { color: "#d7dde1" } },
    },
    yAxis: {
      type: "value",
      min: -100,
      max: 100,
      interval: 50,
      axisLabel: { color: "#75808a", fontSize: 10 },
      splitLine: { lineStyle: { color: "#e7ebee", type: "dashed" } },
    },
    series: [
      {
        name: "科技强度",
        type: "line",
        smooth: 0.25,
        symbolSize: 5,
        lineStyle: { width: 2, color: "#315f86" },
        itemStyle: { color: "#315f86" },
        data: engine.score_days.map((day) => day.technology_score),
        markLine: {
          silent: true,
          symbol: "none",
          label: { show: false },
          lineStyle: { color: "#cfd6db", type: "dashed" },
          data: [{ yAxis: 20 }, { yAxis: 0 }, { yAxis: -20 }],
        },
        markArea: {
          silent: true,
          data: stateBands,
        },
      },
      {
        name: "价值侧强度",
        type: "line",
        smooth: 0.25,
        symbolSize: 5,
        lineStyle: { width: 2, color: "#a06b19" },
        itemStyle: { color: "#a06b19" },
        data: engine.score_days.map((day) => day.defense_score),
      },
      {
        name: "轮动差值",
        type: "line",
        smooth: 0.2,
        symbol: "none",
        lineStyle: { width: 1, color: "#717b84", type: "dotted" },
        data: engine.score_days.map((day) => day.spread),
      },
    ],
  } : null, [engine, evidenceByDate, stateBands]);

  // 五链/三组方向表已删（2026-08-26 M2 拍板）：与九类七日同源（半导体
  // 7日-556.4亿两处同数）、科技侧4/5单成员链=链行与成员行同数空转、ETF列
  // 与篮子卡「ETF验证」行重复——链级数字看九类下钻，ETF验证看篮子卡。
  // 今日热点线原迁自本区，2026-08-30 已整块删除（与板块明细表同数组双显）。

  // 盘中阵营行随总览全收盘口径退出（2026-11-03 拍板）；九类组内细分迁自板块
  // 雷达「Tushare 九类七日」——camp_distribution 本由 core_industry_rotation 派生，
  // 两处 3日/7日/趋势同数双显，收敛为阵营行一份（按 key 对齐取排名与细分）
  const industryByKey = useMemo(
    () => new Map((data?.core_industry_rotation?.groups ?? []).map((group) => [group.key as string, group])),
    [data],
  );
  const chartEvents = useMemo(
    () => ({ click: handleScoreChartClick }),
    [handleScoreChartClick],
  );

  return (
    <>
      {/* 2026-11-05 用户拍板：风格轮动是 03 主证据，有档默认展开；缺档/读取失败保持折叠诚实态 */}
      <details
        id="rotation-monitor"
        className="market-heat-panel tech-flow-panel market-heat-collapsible"
        open={!error && !loading && data != null}
      >
        <summary className="market-heat-panel-head compact market-heat-collapsible-summary">
          <div>

            <h2>风格轮动 · 多向监测</h2>
            <p title="行业成分股口径 · 风险偏好指数管仓位，科技/价值侧两篮子看相对强弱，九类阵营分布看资金去向；不参加九类行业资金合计，也不直接替代主线判词。">行业成分股口径 · 不替代主线判词 ⓘ</p>
          </div>
          {data && (
            <div className={`tech-flow-verdict ${data.rotation_state}`}>
              <span>风格状态</span>
              <strong>{displayStyleState}</strong>
              <small>{data.history_start.slice(5)} 至 {data.trade_date.slice(5)}{engine ? ` · 已持续 ${engine.state_duration_days} 日` : ""}</small>
            </div>
          )}
          {data && risk && (
            <div className={`tech-flow-risk ${riskZoneClass}`} title={risk.method}>
              <span>风险偏好</span>
              <strong>{risk.value == null ? "--" : signed(risk.value, 0, "")}</strong>
              <small>{risk.value == null ? "数据不足" : `${risk.zone_label}区 · 较昨日${risk.trend}`}</small>
            </div>
          )}
        </summary>
        {error ? (
          <div className="market-core-loading text-destructive">{error}</div>
        ) : loading || !data ? (
          <div className="market-core-loading">正在计算风格轮动评分序列...</div>
        ) : (
          <>
            <div className="rotation-command">
              <span>养家判词</span>
              <strong>{displayStyleConclusion}</strong>
            </div>

            {engine && (
              <>
                {/* 风险偏好/当前状态两格已并入折叠 summary（2026-11-03 去重） */}
                <div className="rotation-engine-summary" aria-label="风格轮动评分摘要">
                  <div><span>风格差值</span><strong>{signed(engine.technology.score - engine.defense.score, 1, "")}</strong><small>科技评分 - 价值侧评分</small></div>
                  <div><span>标准化强度</span><strong>{engine.rotation_strength.toFixed(0)}<em>/100</em></strong><small>{engine.trend_label}</small></div>
                  <div><span>信号可信度</span><strong>{engine.confidence.toFixed(0)}<em>%</em></strong><small>覆盖率 + 价格 / 广度 / 主动资金联合评分</small></div>
                  <div><span>切换频率</span><strong>{engine.switch_count}<em>次</em></strong><small>近{engine.history_days}日 · 平均持续 {engine.avg_state_duration_days} 日</small></div>
                  <div><span>昨日状态</span><strong>{previousStyleStateLabel(engine.previous_state_label)}</strong><small>当前版本 {engine.version}</small></div>
                </div>
                <div className="rotation-action-gates">
                  <div className="confirm"><span>明日确认条件</span><strong>{engine.confirmation}</strong></div>
                  <div className="invalidate"><span>失效条件</span><strong>{engine.invalidation}</strong></div>
                </div>
              </>
            )}

            {/* 风格引擎历史验收卡已随 2026-10-11 总览精简（R5）停用：历史
                命中率/逐笔核验不再出现在日常盘面路径，后端接口与 client 保留 */}

            <div className="rotation-baskets">
              {([data.technology_basket, data.defense_basket] as const).map((basket) => {
                const side = basket.side;
                return (
                  <section key={side} className={`rotation-basket ${side}`} aria-label={`${side === "technology" ? "科技" : "价值侧"}篮子`}>
                    <div className="rotation-basket-head">
                      <div><span>{side === "technology" ? "进攻端" : "对手盘"}</span><h3>{side === "technology" ? "科技篮子" : "价值篮子"}</h3></div>
                      <strong className={`tech-flow-state ${basket.state}`}>{basket.state_label}</strong>
                    </div>
                    <div className="rotation-basket-metrics">
                      <div><span>篮子评分</span><strong className={valueTone(basket.style_score)}>{signed(basket.style_score, 0, "")}</strong><small>{basket.lifecycle_label} · 可信 {basket.score_confidence.toFixed(0)}%</small></div>
                      <div><span>今日涨跌</span><strong className={valueTone(basket.latest_sector_pct)}>{signed(basket.latest_sector_pct)}</strong></div>
                      <div><span>上涨家数</span><strong>{basket.latest_up_ratio == null ? "--" : `${basket.latest_up_ratio.toFixed(0)}%`}</strong></div>
                      <div><span>大单主动率</span><strong className={valueTone(basket.latest_large_order_net_ratio)}>{signed(basket.latest_large_order_net_ratio)}</strong><small>{flow(basket.latest_large_order_net_yi)} · 覆盖 {basket.large_order_coverage == null ? "--" : `${basket.large_order_coverage.toFixed(0)}%`}</small></div>
                      {/* 2026-11-04：无有效 ETF 时不占位（原恒显「-- · 0只有效」） */}
                      {basket.valid_etf_count > 0 && (
                        <div><span>ETF验证</span><strong className={valueTone(basket.latest_etf_flow_yi)}>{flow(basket.latest_etf_flow_yi)}</strong><small>7日 {flow(basket.etf_flow_7d_yi)} · {basket.valid_etf_count}只有效</small></div>
                      )}
                      <div><span>相对全A</span><strong className={valueTone(basket.relative_strength_7d)}>{signed(basket.relative_strength_7d)}</strong><small>20日 {signed(basket.relative_strength_20d)}</small></div>
                    </div>
                    {/* 篮子构成表两轮收敛：防守组成·行业口径表删于 2026-08-22（同一
                        篮子两张皮且口径数字矛盾：消费-17.79 vs 消费防守-6.58）；
                        五链/三组方向表删于 2026-08-26 M2（与九类七日同源、ETF列与
                        篮子卡重复）。行业口径看板块雷达区的九类七日 */}
                  </section>
                );
              })}
            </div>
            <div className="rotation-etf-note">ETF只作辅助确认，不决定风格状态；价值篮子≠避险，仓位看风险偏好指数。</div>

            {camps.length > 0 && (
              <section className="rotation-camps" aria-label="九类资金阵营分布">
                <div className="rotation-camps-head">
                  <div><strong>资金阵营分布 · 九类互斥行业</strong><span>回答「钱往哪去」：大单主动率/当日涨跌/上涨广度三成分等权，评分-100~+100；3日均分防单日噪声；3日/7日为大单主动净额。点行展开组内细分行业，板级明细看下方板块雷达。</span></div>
                  <small>最强阵营：{data?.camp_distribution?.dominant_label ?? "--"}</small>
                </div>
                <div className="rotation-camps-list">
                  {camps.map((camp) => {
                    const group = industryByKey.get(camp.key);
                    return (
                    <details key={camp.key} className={`rotation-camp-group camp-${camp.key}`}>
                    <summary className="rotation-camp-row" title={`${camp.label}：今日大单${flow(camp.flow_yi)} · 3日${flow(camp.flow_3d_yi)} · 7日${flow(camp.flow_7d_yi)} · ${camp.trend_label} · 成分股${camp.stock_count}只${group ? ` · 流入${group.inflow_days}/流出${group.outflow_days}日` : ""}`}>
                      <span className="rotation-camp-name">{camp.label}</span>
                      <span className="rotation-camp-bar">
                        <i className="rotation-camp-bar-axis" />
                        <i
                          className={`rotation-camp-bar-fill ${camp.score >= 0 ? "pos" : "neg"}`}
                          style={{ width: `${Math.min(50, Math.abs(camp.score) / 2)}%`, [camp.score >= 0 ? "left" : "right"]: "50%" } as CSSProperties}
                        />
                      </span>
                      <strong className={`rotation-camp-score ${camp.score >= 0 ? "text-up" : "text-down"}`}>{signed(camp.score, 0, "")}</strong>
                      <small>{flow(camp.flow_yi)} · {signed(camp.sector_pct)}</small>
                      <em>{camp.score_3d != null ? `3日均${signed(camp.score_3d, 0, "")}` : ""}</em>
                      <span className={`rotation-camp-trend ${camp.trend}`}>{camp.trend_label}</span>
                      <small className="rotation-camp-flows"><b className={toneClass(camp.flow_3d_yi)}>3日 {flow(camp.flow_3d_yi)}</b> · <b className={toneClass(camp.flow_7d_yi)}>7日 {flow(camp.flow_7d_yi)}</b></small>
                      <span className="rotation-camp-rank">{group ? industryRankText(group) : "--"}</span>
                    </summary>
                    {group && <IndustryDrilldown group={group} />}
                    </details>
                    );
                  })}
                </div>
              </section>
            )}

            {engine && scoreChartOption && (
              <div className="rotation-score-panel">
                <div className="rotation-score-head"><div><strong>20日风格强度曲线</strong><span>方向接管确认需强度≥15且两侧差≥25；mixed 兼容区延续前序状态直到失效（滞后防抖）；±20为科技/价值双强双弱的界线；背景色带=状态区间</span></div><small>{onSelectDate ? "点曲线某日切换复盘日期 · " : ""}差值为科技强度－价值侧强度</small></div>
                <ReactECharts echarts={echartsCore} theme={CHART_THEME} option={scoreChartOption} onEvents={chartEvents} style={{ height: 280, width: "100%" }} notMerge lazyUpdate />
              </div>
            )}

            <div className="tech-flow-source">
              <span>{data.trade_date} · {data.group_method} · 已剔除 {data.filtered_anomaly_count} 条异常ETF份额记录</span>
              <strong>{data.method}</strong>
            </div>
          </>
        )}
      </details>
    </>
  );
}

export default memo(TechnologyFlowPanel);
