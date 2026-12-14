"use client";

import { memo } from "react";
import { Check, Plus } from "lucide-react";
import type { DecisionWorkbenchItem, MarketBoardStock } from "@/types";
import { leaderRow } from "@/lib/flowDirection";
import type { BalanceBubbleDatum } from "./balance/balanceModel";
import { flow, signed, type DecisionItem } from "./shared";
import { usePoolAdder } from "./usePoolAdder";

function SelectedSector({
  item,
  fallbackBubble,
  workbenchItem,
  reviewDate,
  stocks,
  stockTotal,
  stockLoading,
  stockError,
  stockBoardName,
  emptyHint,
  onSelectParent,
}: {
  item: DecisionItem | null;
  /** 2026-12-09 L2 进化审 P1-2：子行业（如集成电路封测）或动态板未入主判词表时，展示真实板块实况卡 */
  fallbackBubble?: BalanceBubbleDatum | null;
  workbenchItem?: DecisionWorkbenchItem | null;
  reviewDate?: string;
  /** 跟随选中板块联动的实时成分股（东财口径，匹配不到时为空） */
  stocks: MarketBoardStock[];
  stockTotal: number;
  stockLoading: boolean;
  stockError: string;
  stockBoardName?: string;
  /** item 为 null 时的占位说明（如选中了动态概念板），缺省为分组过滤文案 */
  emptyHint?: string;
  onSelectParent?: (sector: string) => void;
}) {
  const { poolAdded, poolBusy, addToPool } = usePoolAdder(reviewDate);
  if (!item) {
    if (fallbackBubble) {
      const isChild = fallbackBubble.taxonomyLevel === "child";
      const kindLabel = isChild
        ? `细分行业${fallbackBubble.parentSector ? ` · 隶属 ${fallbackBubble.parentSector}` : ""}`
        : fallbackBubble.boardKind === "industry"
          ? "行业板块"
          : "动态概念";
      return (
        <div className="market-heat-selection">
          <div className="market-heat-selection-head">
            <div>
              <span className="market-heat-overline">{isChild ? "细分行业实况" : "板块资金实况"}</span>
              <h3>{fallbackBubble.sectorDisplay}</h3>
              <p>{fallbackBubble.boardCode || "--"} · {kindLabel}</p>
            </div>
            <span className="decision-state watch">{fallbackBubble.sideLabel} · {isChild ? "细分行业" : "未入主判词"}</span>
          </div>
          <div className="market-heat-selection-score market-heat-selection-role">
            <span>实况口径</span>
            <strong>{isChild ? "子行业拆解" : "资金快照"}</strong>
            <small>
              {isChild && fallbackBubble.parentSector
                ? `执行判词归口至父行业「${fallbackBubble.parentSector}」防重叠计账；此处展示本细分板块独立分时资金与峰谷回落。`
                : "动态发现板块未进入固定执行判词表；此处展示本帧真实资金与峰谷回落数据。"}
            </small>
          </div>
          <dl className="market-heat-detail-list">
            <div>
              <dt>当前涨跌</dt>
              <dd className={!fallbackBubble.hasQuote ? "" : fallbackBubble.pctChg >= 0 ? "text-up" : "text-down"}>
                {fallbackBubble.hasQuote ? signed(fallbackBubble.pctChg) : "缺档"}
              </dd>
            </div>
            <div>
              <dt>盘中峰值</dt>
              <dd>
                {fallbackBubble.hasQuote ? `${signed(fallbackBubble.peakPct)}${fallbackBubble.peakTime ? ` @${fallbackBubble.peakTime}` : ""}` : "缺档"}
              </dd>
            </div>
            <div>
              <dt>峰谷回落</dt>
              <dd className={fallbackBubble.pullbackPct >= 0.8 ? "text-down" : ""}>
                {fallbackBubble.hasQuote ? (fallbackBubble.pullbackPct > 0 ? `-${fallbackBubble.pullbackPct.toFixed(2)}%` : "0.00%") : "--"}
              </dd>
            </div>
            <div>
              <dt>板块主力当日</dt>
              <dd className={fallbackBubble.todayNetYi >= 0 ? "text-up" : "text-down"}>{flow(fallbackBubble.todayNetYi)}</dd>
            </div>
            <div>
              <dt>主力净占比</dt>
              <dd className={fallbackBubble.flowRatePct >= 0 ? "text-up" : "text-down"}>{signed(fallbackBubble.flowRatePct)}</dd>
            </div>
            <div>
              <dt>资金回吐</dt>
              <dd>{fallbackBubble.flowGivebackYi > 0 ? `-${fallbackBubble.flowGivebackYi.toFixed(1)}亿` : "0.0亿"}</dd>
            </div>
            <div>
              <dt>板块成交额</dt>
              <dd>{fallbackBubble.amountYi > 0 ? `${fallbackBubble.amountYi.toFixed(1)}亿` : "--"}</dd>
            </div>
            <div>
              <dt>上涨家数</dt>
              <dd>{fallbackBubble.upRatio == null ? "--" : `${fallbackBubble.upRatio.toFixed(0)}%`}</dd>
            </div>
          </dl>
          {isChild && fallbackBubble.parentSector && onSelectParent && (
            <div className="market-heat-selection-note">
              <button
                type="button"
                className="btn btn-light btn-xs"
                onClick={() => onSelectParent(fallbackBubble.parentSector!)}
              >
                查看父行业「{fallbackBubble.parentSector}」完整判词与成分股 →
              </button>
            </div>
          )}
        </div>
      );
    }
    return <div className="market-heat-selection-empty">{emptyHint || "当前分组没有符合条件的板块。"}</div>;
  }
  const directAmountYi = item.directFundItem?.amount_yi ?? null;
  const effectiveFlowRate = item.directFlowRatePct ?? item.largeOrderNetRatio;
  return (
    <div className="market-heat-selection">
      <div className="market-heat-selection-head">
        <div>
          <span className="market-heat-overline">板块角色</span>
          <h3>{item.sectorDisplay}</h3>
          <p>{item.boardCode} · {item.boardKind === "industry" ? "行业板块" : item.boardKind === "theme" ? "概念板块" : "实际板块"}</p>
        </div>
        <span className={`decision-state ${item.decisionState}`}>{item.campLabel} · {item.decisionLabel}</span>
      </div>
      <div className="market-heat-selection-score market-heat-selection-role">
        <span>今日判词</span>
        <strong>{item.decisionLabel}</strong>
        <small>{item.evidence}</small>
      </div>
      <dl className="market-heat-detail-list">
        <div><dt>今日涨跌</dt><dd className={(item.currentSectorPct || 0) >= 0 ? "text-up" : "text-down"}>{signed(item.currentSectorPct)}</dd></div>
        <div><dt>板块强度</dt><dd>{item.actualScore ?? "--"}/100</dd></div>
        <div><dt>板块主力当日</dt><dd className={(item.directTodayNetYi || 0) >= 0 ? "text-up" : "text-down"}>{flow(item.directTodayNetYi)}</dd></div>
        <div><dt>板块主力5日</dt><dd className={(item.directFiveDayNetYi || 0) >= 0 ? "text-up" : "text-down"}>{flow(item.directFiveDayNetYi)}</dd></div>
        <div><dt>板块主力10日</dt><dd className={(item.directTenDayNetYi || 0) >= 0 ? "text-up" : "text-down"}>{flow(item.directTenDayNetYi)}</dd></div>
        <div><dt>主力净占比</dt><dd className={(effectiveFlowRate || 0) >= 0 ? "text-up" : "text-down"}>{signed(effectiveFlowRate)}</dd></div>
        <div><dt>板块成交额</dt><dd>{directAmountYi == null ? "--" : `${directAmountYi.toFixed(1)}亿`}</dd></div>
        <div><dt>上涨家数</dt><dd>{item.currentBreadth == null ? "--" : `${item.currentBreadth.toFixed(0)}%`}</dd></div>
      </dl>
      {(workbenchItem?.divergence_check || workbenchItem?.retreat_warning || workbenchItem?.hot_money_tag || workbenchItem?.intraday_alert) && (
        <div className="market-heat-selection-note selection-verdict-extras">
          <span>判词补充</span>
          {workbenchItem?.divergence_check && (
            <strong className={`divergence-${workbenchItem.divergence_check.quality}`}>{workbenchItem.divergence_check.label}</strong>
          )}
          {workbenchItem?.retreat_warning && (
            <strong className="text-down">退潮前兆：{workbenchItem.retreat_warning.reasons.join("；")}</strong>
          )}
          {workbenchItem?.hot_money_tag && <small>{workbenchItem.hot_money_tag}</small>}
          {workbenchItem?.intraday_alert && <small>{workbenchItem.intraday_alert}</small>}
        </div>
      )}
      {(() => {
        const { list: displayLeaders, mode } = leaderRow(
          workbenchItem?.leaders, workbenchItem?.board_leaders,
        );
        if (displayLeaders.length === 0) {
          if (mode === "verified-empty") {
            return (
              <div className="market-heat-selection-note">
                <span>板块内龙头</span>
                <small>本板成分内今日无涨停票（家族涨停池成员不冒充本板龙头）</small>
              </div>
            );
          }
          return null;
        }
        return (
          <div className="market-heat-selection-note">
            <span>板块内龙头（本板成分核验）</span>
            <div className="selection-leaders">
              {displayLeaders.map((leader) => {
              const state = poolAdded[leader.ts_code];
              return (
                <span key={leader.ts_code} className="selection-leader">
                  <b>{leader.name}</b>
                  {leader.concept && (
                    <small className="selection-leader-concept" title={`行业壳解释不了走势，按 F10 精确概念跟涨 ${leader.concept}`}>
                      跟涨{leader.concept}
                    </small>
                  )}
                  <small>{leader.streak}板{leader.pct_chg != null ? ` ${signed(leader.pct_chg, 1)}` : ""}</small>
                  <button
                    type="button"
                    className={`queue-pool-btn ${state === "ok" ? "is-done" : state === "fail" ? "is-fail" : ""}`}
                    disabled={!reviewDate || poolBusy === leader.ts_code || state === "ok"}
                    onClick={() => void addToPool(leader.ts_code, leader.symbol, leader.name)}
                    title={state === "ok" ? "已加入今日复盘池" : state === "fail" ? "加入失败，点击重试" : "加入今日复盘池（个股复盘页）"}
                    aria-label={`${leader.name}加入复盘池`}
                  >
                    {state === "ok" ? <Check size={13} aria-hidden="true" /> : <Plus size={13} aria-hidden="true" />}
                  </button>
                </span>
              );
            })}
            </div>
            <small>来自今日涨停池并按本板 BK 成分核验；壳行业票按 F10 概念改挂（标注「跟涨」）</small>
          </div>
        );
      })()}
      <div className="market-heat-selection-note selection-stocks">
        <span>
          成分股 · 量比与入池
          {stockBoardName && stockBoardName !== item.sectorDisplay ? `（实时口径：${stockBoardName}）` : ""}
          {stockTotal > stocks.length ? ` · 共${stockTotal}只，示前${stocks.length}只` : ""}
        </span>
        {stockError ? (
          <strong className="text-down">{stockError}</strong>
        ) : stockLoading ? (
          <strong>正在读取成分股行情...</strong>
        ) : stocks.length === 0 ? (
          <strong>该板块未匹配到实时板块行情</strong>
        ) : (
          <div className="selection-stocks-scroll">
            <table className="table table-sm detailed-stock-table">
              <thead><tr><th>个股</th><th>行业</th><th className="text-end">现价</th><th className="text-end">涨跌</th><th className="text-end">成交额</th><th className="text-end">量比</th><th className="text-end">入池</th></tr></thead>
              <tbody>
                {stocks.map((stock) => {
                  const state = poolAdded[stock.ts_code];
                  const isDouble = stock.vol_multiple != null && stock.vol_multiple >= 2;
                  return (
                    <tr key={stock.ts_code}>
                      <td><strong>{stock.name}</strong><small>{stock.ts_code}</small></td>
                      <td>{stock.industry_display || stock.industry || "--"}</td>
                      <td className="text-end font-mono">{stock.price == null ? "--" : stock.price.toFixed(2)}</td>
                      <td className={`text-end font-mono ${(stock.pct_chg || 0) >= 0 ? "text-up" : "text-down"}`}>{signed(stock.pct_chg)}</td>
                      <td className="text-end font-mono">{stock.amount_yi == null ? "--" : `${stock.amount_yi.toFixed(1)}亿`}</td>
                      <td className="text-end font-mono" title="量比 = 当日总量 ÷ 前5日均量，与个股复盘K线倍量柱同口径">
                        {stock.vol_multiple == null ? "--" : (
                          <b className={isDouble ? "text-amber-600" : ""}>{stock.vol_multiple.toFixed(2)}×{isDouble ? " 倍量" : ""}</b>
                        )}
                      </td>
                      <td className="text-end">
                        <button
                          type="button"
                          className="btn btn-light btn-xs"
                          disabled={!reviewDate || poolBusy === stock.ts_code || state === "ok"}
                          onClick={() => void addToPool(stock.ts_code, stock.symbol, stock.name)}
                          title={state === "ok" ? "已加入今日复盘池" : state === "fail" ? "加入失败，点击重试" : "加入今日复盘池（个股复盘页）"}
                        >
                          {state === "ok"
                            ? <><Check size={12} aria-hidden="true" /> 已入池</>
                            : <><Plus size={12} aria-hidden="true" />{state === "fail" ? "重试" : "入池"}</>}
                        </button>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
        <small>量比 = 当日总量 ÷ 前5日均量，≥2× 为倍量（与个股复盘K线倍量柱同口径）；实时行情，不随复盘日期回溯</small>
      </div>
      <div className="market-heat-selection-note">
        <span>ETF辅助验证</span>
        <strong className={item.recentEtfFlowYi == null ? "" : item.recentEtfFlowYi >= 0 ? "text-up" : "text-down"}>
          {item.etfCode ? `${item.etfFlowWindow}资金 ${flow(item.recentEtfFlowYi)}` : "无对应ETF"}
        </strong>
        <small>{item.etfCode ? `${item.etfMatch === "family" ? "家族对应" : item.etfMatch === "theme" ? "主题对应" : "同名行业"} · ${item.etfName || item.etfCode} · 辅助验证，不决定板块判词；流出计入退潮前兆`: "不影响真实板块判词"}</small>
      </div>
    </div>
  );
}

export default memo(SelectedSector);
