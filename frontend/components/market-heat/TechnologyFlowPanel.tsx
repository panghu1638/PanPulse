"use client";

import { memo, useMemo, useState, type CSSProperties } from "react";
import type { CoreIndustryRotationGroup, TechnologyFlowOverview } from "@/types";
import { toneClass } from "@/lib/format";
import { flow, signed } from "./shared";

// 原「决策chip/资金分歧badge/五链三组表」随 2026-08-26 M2 删除：口径分歧标注
// 与 ETF/大单反向证据已收敛到九类七日与板块明细表（同源同区）。
//
// 2026-12-10 进化审「去壳留核」：20日强度曲线（ECharts）、轮动判词、评分摘要五格、明日确认与失效门槛、
// 科技/价值双篮子及 ETF 注记、summary 上的两块逐日抖动指标全部卸载——它们与 01 战术 HUD、
// 02 判词同屏多口径打架。本面板只留信噪比最高的一份：「九类行业资金去向 · 互斥全A口径」。
// 后端 style_rotation 与 /technology-flow-7d 接口不动（向后兼容：其余字段仍随响应下发，只是不再在此渲染）。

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
}: {
  data: TechnologyFlowOverview | null;
  loading: boolean;
  error: string;
}) {
  // 2026-12-10：去壳后仅余 10 行紧凑阵营条，改为默认摊开（受控可随时折叠，避免重渲染弹回）
  const [open, setOpen] = useState(true);
  const camps = data?.camp_distribution?.camps ?? [];
  // 盘中阵营行随总览全收盘口径退出（2026-11-03 拍板）；九类组内细分迁自板块
  // 雷达「Tushare 九类七日」——camp_distribution 本由 core_industry_rotation 派生，
  // 两处 3日/7日/趋势同数双显，收敛为阵营行一份（按 key 对齐取排名与细分）
  const industryByKey = useMemo(
    () => new Map((data?.core_industry_rotation?.groups ?? []).map((group) => [group.key as string, group])),
    [data],
  );
  // summary 右侧只放高信噪比摘要：最强阵营 + 近3日净流入阵营数（看钱实际流没流进来，
  // 不看逐日抖动的风格分）；口径取后端 camp_distribution.method（自带评分说明）
  const dominantLabel = data?.camp_distribution?.dominant_label ?? null;
  const inflow3dCount = camps.filter((camp) => camp.flow_3d_yi != null && camp.flow_3d_yi > 0).length;
  const method = data?.camp_distribution?.method || data?.group_method || "";

  return (
    <details
      id="rotation-monitor"
      className="market-heat-panel tech-flow-panel market-heat-collapsible"
      open={open}
      onToggle={(event) => setOpen(event.currentTarget.open)}
    >
      <summary className="market-heat-panel-head compact market-heat-collapsible-summary">
        <div>
          <h2>九类行业资金去向 · 互斥全A口径</h2>
          <p>Tushare 全市场个股大单净额汇总（无概念重叠）· 回答「钱往哪去」，不替代主线判词</p>
        </div>
        {data && (
          <div className="tech-flow-digest" aria-label="九类行业资金去向摘要">
            <span title={dominantLabel ? "当日阵营评分最高的行业" : "阵营分布无数据"}>
              <small>最强阵营</small><strong>{dominantLabel || "--"}</strong>
            </span>
            <span title="近3日大单主动净额为正（净流入）的阵营数 / 全部阵营数">
              <small>近3日净流入</small><strong>{inflow3dCount}/{camps.length}</strong><em>类</em>
            </span>
          </div>
        )}
      </summary>
      {error ? (
        <div className="market-core-loading text-destructive">{error}</div>
      ) : loading || !data ? (
        <div className="market-core-loading">正在汇总九类行业资金去向...</div>
      ) : camps.length > 0 ? (
        <section className="rotation-camps" aria-label="九类资金阵营分布">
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
          {/* 底部精简口径行：数据日 + 后端口径说明（含评分成分），不再重复罗列 ETF/篮子注记 */}
          <div className="tech-flow-source tech-flow-source-inline">
            <span>{data.trade_date} · {method}</span>
          </div>
        </section>
      ) : (
        <div className="market-core-loading">九类行业资金去向暂不可用</div>
      )}
    </details>
  );
}

export default memo(TechnologyFlowPanel);
