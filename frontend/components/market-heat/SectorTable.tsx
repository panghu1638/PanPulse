"use client";

// 状态注记（2026-10-17 目录化审查）：本组件已被 DecisionWorkbench 弃用（tests/defaultView.test.ts
// 反断言锁定 not.toContain("<SectorTable")），当前零产品消费者——留档观察，勿新增引用。

import { memo } from "react";
import type { BattlePlanItem, DecisionWorkbenchItem, SectorLifecycleInfo } from "@/types";
import { radarInvalidation, radarStructureSummary } from "../sectorRadarModel";
import { flow, signed, type DecisionItem, type DecisionState } from "./shared";

const STATE_RANK: Record<DecisionState, number> = {
  retreat: 0,
  distribution: 1,
  watch: 2,
  absorption: 3,
  repair: 4,
  reflow: 5,
  mainline: 6,
};

function stateChangeArrow(item: DecisionItem, extra?: DecisionWorkbenchItem) {
  const previous = extra?.previous_state as DecisionState | undefined;
  if (!previous || previous === item.decisionState) return null;
  const upgraded = (STATE_RANK[item.decisionState] ?? 2) > (STATE_RANK[previous] ?? 2);
  return (
    <i
      className={`decision-change-arrow ${upgraded ? "is-up" : "is-down"}`}
      title={`昨日 ${extra?.previous_label || previous} → 今日 ${item.decisionLabel}`}
    >
      {upgraded ? "↑" : "↓"}
    </i>
  );
}

function battleTags(info?: BattlePlanItem) {
  if (!info) return null;
  const tags = [];
  if (info.capped && info.cap_note) {
    tags.push(
      <small key="cap" className="decision-tag tag-capped" title={info.cap_note}>
        执行{info.exec_tier_label}·盖帽
      </small>,
    );
  }
  if (info.contrarian) {
    tags.push(
      <small key="contra" className="decision-tag tag-contrarian" title="大盘防守日板块逆市上涨，历史战绩见作战单">
        逆势抗跌
      </small>,
    );
  }
  return tags.length ? tags : null;
}

function verdictTags(extra?: DecisionWorkbenchItem) {
  if (!extra) return null;
  const tags = [];
  if (extra.retreat_warning) {
    tags.push(
      <small key="warn" className="decision-tag tag-warning" title={extra.retreat_warning.reasons.join("；")}>
        退潮前兆·{extra.retreat_warning.signal_count}信号
      </small>,
    );
  }
  if (extra.divergence_check) {
    tags.push(
      <small
        key="div"
        className={`decision-tag tag-divergence-${extra.divergence_check.quality}`}
        title={extra.divergence_check.reasons.join("；")}
      >
        {extra.divergence_check.label.split(" · ")[0]}
      </small>,
    );
  }
  if (extra.hot_money_tag) {
    tags.push(
      <small key="hot" className="decision-tag tag-hotmoney" title={extra.hot_money_tag}>游资合力</small>,
    );
  }
  if (extra.intraday_alert) {
    tags.push(
      <small key="intraday" className="decision-tag tag-intraday" title={extra.intraday_alert}>盘中流出</small>,
    );
  }
  return tags.length ? tags : null;
}

function boardKindLabel(kind: DecisionItem["boardKind"]) {
  if (kind === "industry") return "行业板块";
  if (kind === "theme") return "概念板块";
  return "实际板块";
}

function riskCondition(item: DecisionItem, extra?: DecisionWorkbenchItem) {
  if (extra?.retreat_warning) {
    return { title: "退潮前兆", detail: extra.retreat_warning.reasons.join("；"), tone: "text-down" };
  }
  if (extra?.divergence_check) {
    return {
      title: extra.divergence_check.label.split(" · ")[0],
      detail: extra.divergence_check.reasons.join("；"),
      tone: extra.divergence_check.quality === "malign" ? "text-down" : "",
    };
  }
  if (extra?.intraday_alert) {
    return { title: "盘中资金转弱", detail: extra.intraday_alert, tone: "text-down" };
  }
  if (item.directFundItem) {
    return {
      title: item.decisionState === "retreat" || item.decisionState === "distribution" ? "解除条件" : "失效条件",
      detail: radarInvalidation(item.directFundItem).replace(/^(解除|失效|观察)条件：/, ""),
      tone: item.decisionState === "retreat" || item.decisionState === "distribution" ? "text-down" : "",
    };
  }
  return { title: "等待数据", detail: "真实板块证据不完整", tone: "" };
}

function SectorTable({ items, lifecycles, workbench, battle, selectedSector, onSelect }: {
  items: DecisionItem[];
  lifecycles?: Record<string, SectorLifecycleInfo>;
  workbench?: Record<string, DecisionWorkbenchItem>;
  battle?: Record<string, BattlePlanItem>;
  selectedSector: string;
  onSelect: (sector: string) => void;
}) {
  return (
    <div className="table-responsive">
      <table className="table table-sm market-heat-table">
        <thead>
          <tr>
            <th>板块</th>
            <th>今日判词</th>
            <th>实际强度</th>
            <th>资金共振</th>
            <th>连续性</th>
            <th>板块龙头</th>
            <th>ETF验证</th>
            <th>风险条件</th>
          </tr>
        </thead>
        <tbody>
          {items.map((item) => {
            const extra = workbench?.[item.sector];
            const direct = item.directFundItem;
            // 板块龙头优先用「本板 BK 成分核验」结果（贝瑞基因不是铜缆股，
            // 家族池会把改挂票塞进同族每个板块）；接口失败(字段缺失)才回落
            // 家族池，改挂票带概念依据标注可追溯
            const familyLeaders = extra?.leaders || [];
            const boardVerified = Array.isArray(extra?.board_leaders);
            const leaders = boardVerified ? extra?.board_leaders || [] : familyLeaders;
            const leaderLabel = leaders.length
              ? leaders.slice(0, 2).map((leader) => leader.name).join("、")
              : boardVerified ? "暂无本板涨停" : "暂无涨停龙头";
            const leaderNote = boardVerified
              ? (leaders.length ? "本板成分核验 · 今日涨停池" : "本板成分内今日无涨停")
              : (familyLeaders.length
                ? `家族前排（成分核验不可用）：${familyLeaders.slice(0, 2).map((leader) => leader.name + (leader.concept ? `·改挂${leader.concept}` : "")).join("、")}`
                : "");
            const risk = riskCondition(item, extra);
            const structure = direct ? radarStructureSummary(direct) : "";
            return (
              <tr key={item.sector} className={selectedSector === item.sector ? "is-selected" : ""} onClick={() => onSelect(item.sector)}>
                <td className="decision-board-cell">
                  <button type="button" className="market-heat-sector-button">{item.sectorDisplay}</button>
                  <small>
                    {item.boardCode} · {boardKindLabel(item.boardKind)} · {item.campLabel}
                    {item.isDynamic && (
                      <i className="sector-dynamic-chip" title="动态概念板块：按当日资金行为临时聚合的主题池，成分逐日变化、无ETF代理；判词与战绩照常入账">
                        动态
                      </i>
                    )}
                    {item.familyMemberCount > 1 && (
                      <i className="sector-family-chip" title={`同主题家族「${item.family}」共 ${item.familyMemberCount} 板，默认视图只露最强一板；计数与验收以家族为单位`}>
                        +{item.familyMemberCount - 1}同族
                      </i>
                    )}
                    {extra?.family_quota_demoted && (
                      <i className="sector-quota-chip" title="家族名额降级：当日确认主线已满2个，本族降为回流观察；仓位决策以家族级为准">
                        名额降级
                      </i>
                    )}
                  </small>
                  {direct?.cluster && <small>{direct.cluster}</small>}
                </td>
                <td className="decision-verdict-cell">
                  <span className={`decision-state ${item.decisionState}`}>{item.decisionLabel}</span>
                  {stateChangeArrow(item, extra)}
                  {lifecycles?.[item.sector] && (
                    <small
                      className={`lifecycle-tag stage-${lifecycles[item.sector].stage}`}
                      title={lifecycles[item.sector].start_date ? `主线起始 ${lifecycles[item.sector].start_date}` : undefined}
                    >
                      {lifecycles[item.sector].label}
                    </small>
                  )}
                  {battleTags(battle?.[item.sector])}
                  {verdictTags(extra)}
                </td>
                <td className="font-mono decision-metric-cell">
                  <strong className={(item.currentSectorPct || 0) >= 0 ? "text-up" : "text-down"}>{signed(item.currentSectorPct)}</strong>
                  <small>上涨 {item.currentBreadth == null ? "--" : `${item.currentBreadth.toFixed(0)}%`} · 强度 {item.actualScore ?? "--"}</small>
                </td>
                <td className="font-mono decision-metric-cell">
                  <strong className={item.directTodayNetYi == null ? "" : item.directTodayNetYi >= 0 ? "text-up" : "text-down"}>{flow(item.directTodayNetYi)}</strong>
                  <small>
                    {item.largeOrderNetYi == null
                      ? `占成交 ${signed(item.directFlowRatePct)}`
                      : `大单 ${flow(item.largeOrderNetYi)} · ${signed(item.largeOrderNetRatio)}`}
                  </small>
                </td>
                <td className="decision-metric-cell">
                  <strong>{item.actualStateLabel}</strong>
                  <small className="font-mono">5日 {flow(item.directFiveDayNetYi)} · 10日 {flow(item.directTenDayNetYi)}</small>
                </td>
                <td className="decision-leader-cell">
                  <strong title={leaderNote || undefined}>{leaderLabel}</strong>
                  <small>{structure || leaderNote || "等待领涨确认"}</small>
                </td>
                <td className="decision-etf-cell">
                  {item.etfCode ? (
                    <>
                      <strong className={item.recentEtfFlowYi == null ? "" : item.recentEtfFlowYi >= 0 ? "text-up" : "text-down"}>{flow(item.recentEtfFlowYi)}</strong>
                      <small title={item.etfName}>
                        {item.etfMatch === "family" ? "家族对应 · " : item.etfMatch === "theme" ? "主题对应 · " : ""}
                        {item.etfFlowWindow} · {item.etfName || item.etfCode}
                      </small>
                    </>
                  ) : (
                    <><strong>无对应ETF</strong><small>不影响板块判词</small></>
                  )}
                </td>
                <td className="decision-risk-cell">
                  <strong className={risk.tone}>{risk.title}</strong>
                  <small>{risk.detail}</small>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

export default memo(SectorTable);
