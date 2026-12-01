"use client";

import { memo, useCallback, useMemo, useState } from "react";
import { flow, signed } from "@/lib/format";
import {
  MAINLINE_BATTLE_STAGES,
  type MainlineBattleCard,
} from "./mainlineBattleModel";

type Props = {
  cards: MainlineBattleCard[];
  loading?: boolean;
  error?: string;
  selectedSector?: string;
  onSelectSector: (sector: string) => void;
  onPickStock?: (symbol: string, name: string) => void;
};

function MainlineBattleMapInner({
  cards,
  loading = false,
  error = "",
  selectedSector = "",
  onSelectSector,
  onPickStock,
}: Props) {
  const [expandedStages, setExpandedStages] = useState<Record<string, boolean>>({});
  // 空串防御（2026-10 联审）：representativeSector 为空（家族无精确归属板块）时
  // 不回调——onSelectSector("") 会清空当前选中，点卡片/按钮反而丢上下文
  const selectRepresentative = useCallback((sector: string) => {
    if (sector) onSelectSector(sector);
  }, [onSelectSector]);
  const cardsByStage = useMemo(() => {
    const map = new Map<string, MainlineBattleCard[]>();
    for (const stage of MAINLINE_BATTLE_STAGES) map.set(stage.key, []);
    for (const card of cards) {
      const group = map.get(card.stage);
      if (group) group.push(card);
    }
    return map;
  }, [cards]);

  const hasData = cards.length > 0;

  return (
    <section id="sector-mainline-radar" className="mainline-battle-map" aria-labelledby="mainline-battle-map-title">
      <div className="mainline-battle-head">
        <div>
          <span className="market-heat-overline">家族 × 生命周期</span>
          <h2 id="mainline-battle-map-title">主线作战沙盘</h2>
          <p>同族只留最强代表板；卡片直连判词、资金、梯队与失效条件。</p>
        </div>
        <div className="mainline-battle-health" aria-label="主线作战数据状态">
          <span><small>家族</small><strong>{cards.length}</strong><em>{cards.length > 0 ? "组" : "--"}</em></span>
        </div>
      </div>

      {error && hasData && <div className="notice" role="alert">{error}</div>}
      {loading && !hasData ? (
        <div className="mainline-battle-state">正在读取主线作战数据……</div>
      ) : error && !hasData ? (
        <div className="mainline-battle-state" role="alert">主线作战数据暂不可用：{error}</div>
      ) : !loading && !hasData ? (
        <div className="mainline-battle-state">暂无可作战主线，等待判词引擎给出确认方向。</div>
      ) : (
        <>
          <div className="mainline-battle-lanes" aria-label="主线生命周期沙盘">
            {MAINLINE_BATTLE_STAGES.map((stage) => {
              const stageCards = cardsByStage.get(stage.key) || [];
              const expanded = Boolean(expandedStages[stage.key]);
              const visibleStageCards = expanded ? stageCards : stageCards.slice(0, 3);
              return (
                <section key={stage.key} className={`mainline-battle-lane ${stage.key}`}>
                  <header>
                    <strong>{stage.label}</strong>
                    <b>{stageCards.length}</b>
                    <small>{stage.action}</small>
                  </header>
                  <div role="list" aria-label={`${stage.label}阶段主线`}>
                    {visibleStageCards.map((card) => (
                      <article
                        key={card.family}
                        role="listitem"
                        className={`mainline-battle-card ${card.stage}${selectedSector === card.representativeSector ? " selected" : ""}${card.degraded ? " degraded" : ""}`}
                      >
                        <button
                          type="button"
                          className="mainline-battle-card-main"
                          onClick={() => selectRepresentative(card.representativeSector)}
                          aria-label={`${card.family}，${stage.label}，${card.stateLabel}，${card.evidence}`}
                        >
                          <span className="mainline-battle-name">
                            <strong>{card.family}</strong>
                            <small>{card.members.slice(0, 3).join(" / ")}{card.members.length > 3 ? ` 等${card.members.length}板` : ""}</small>
                          </span>
                          <span className={`mainline-battle-stage ${card.stage}`}>{stage.label}</span>
                        </button>

                        <p className="mainline-battle-transition">
                          {card.previousStateLabel
                            ? `${card.previousStateLabel} → ${card.stateLabel}`
                            : card.stateLabel}
                          {card.degraded && <em>证据降级</em>}
                        </p>

                        <dl className="mainline-battle-metrics">
                          <div><dt>今日直连</dt><dd className={card.directTodayNetYi == null ? "" : card.directTodayNetYi >= 0 ? "text-up" : "text-down"}>{flow(card.directTodayNetYi)}</dd></div>
                          <div><dt>5日直连</dt><dd className={card.directFiveDayNetYi == null ? "" : card.directFiveDayNetYi >= 0 ? "text-up" : "text-down"}>{flow(card.directFiveDayNetYi)}</dd></div>
                          <div><dt>板块涨幅</dt><dd className={card.sectorPct == null ? "" : card.sectorPct >= 0 ? "text-up" : "text-down"}>{signed(card.sectorPct)}</dd></div>
                          <div><dt>上涨宽度</dt><dd>{card.breadth == null ? "--" : `${card.breadth.toFixed(0)}%`}</dd></div>
                          <div><dt>雷达评分</dt><dd>{card.score == null ? "--" : card.score.toFixed(0)}</dd></div>
                          <div><dt>作战档</dt><dd>{card.execTierLabel || "--"}</dd></div>
                        </dl>

                        <div className="mainline-battle-leaders" aria-label="核心梯队">
                          {card.leaders.length > 0 ? card.leaders.slice(0, 3).map((leader) => (
                            <button
                              key={leader.tsCode || leader.symbol}
                              type="button"
                              onClick={() => onPickStock?.(leader.symbol, leader.name)}
                              disabled={!onPickStock}
                            >
                              <b>{leader.name}</b><span>{leader.streak}板</span>
                            </button>
                          )) : <small>暂无精确归属核心股</small>}
                        </div>

                        <div className="mainline-battle-invalid">
                          {card.capNote && <p>{card.capNote}</p>}
                          {card.invalidationReasons.length > 0
                            ? <small>失效：{card.invalidationReasons.slice(0, 2).join(" / ")}</small>
                            : <small>失效条件以作战单为准</small>}
                        </div>

                        <div className="mainline-battle-actions">
                          <a
                            href="#decision-workbench-content"
                            onClick={() => selectRepresentative(card.representativeSector)}
                            title={card.representativeSector
                              ? `选中「${card.representativeSector}」并定位判词工作台`
                              : "该家族暂无精确归属板块：仅滚动定位，不改当前选中"}
                          >看判词</a>
                          <a
                            href="#sector-radar-evidence"
                            onClick={() => selectRepresentative(card.representativeSector)}
                            title={card.representativeSector
                              ? `选中「${card.representativeSector}」并定位板块雷达全量证据`
                              : "该家族暂无精确归属板块：仅滚动定位，不改当前选中"}
                          >看资金</a>
                          {/* 看梯队（2026-10 联审）：MarketCoreLadder 不消费 selectedSector
                              （三池行无板块字段可比对，板块只进时段新进带）——去掉无效
                              onSelectSector 调用，语义=查看全市场梯队，锚点仍触发懒加载 */}
                          <a
                            href="#market-leaders"
                            title="查看全市场涨停/跌停/炸板梯队——梯队池不按板块联动，保持当前选中"
                          >看梯队</a>
                        </div>
                      </article>
                    ))}
                    {stageCards.length === 0 && <p className="mainline-battle-empty">暂无</p>}
                  </div>
                  {stageCards.length > 3 && (
                    <button
                      type="button"
                      className="mainline-battle-more"
                      aria-expanded={expanded}
                      onClick={() => setExpandedStages((current) => ({ ...current, [stage.key]: !expanded }))}
                    >
                      {expanded ? "收起" : <>其余 {stageCards.length - 3} 组</>}
                    </button>
                  )}
                </section>
              );
            })}
          </div>
        </>
      )}
    </section>
  );
}

const MainlineBattleMap = memo(MainlineBattleMapInner);
export default MainlineBattleMap;
