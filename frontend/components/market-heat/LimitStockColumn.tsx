"use client";

import { Fragment, memo, useState } from "react";
import { Check, Plus } from "lucide-react";
import type { MarketLimitStock } from "@/types";
import { usePoolAdder } from "./usePoolAdder";
import { signed } from "./shared";
import PickableStockName from "./PickableStockName";

/** 盘中桶 diff 徽章：promo=晋级 / new=新上榜 / risk=新炸板·新跌停（两桶时效） */
export type LimitStockBadge = { kind: "promo" | "new" | "risk"; label: string };

/** 连板核心天梯层：同板数一层；gap=true 表示该板层全池为零（高度断层，非截断） */
export type LimitTierLayer = { streak: number; items: MarketLimitStock[]; total?: number; gap?: boolean };

/** 天梯分层：shown 为当前展示切片，full 供全池层员判断（截断造成的不算断档） */
function buildTierLayers(shown: MarketLimitStock[], full: MarketLimitStock[]): LimitTierLayer[] {
  if (!shown.length) return [];
  const byLevel = new Map<number, MarketLimitStock[]>();
  const totals = new Map<number, number>();
  for (const stock of full) totals.set(stock.streak, (totals.get(stock.streak) || 0) + 1);
  for (const stock of shown) {
    const bucket = byLevel.get(stock.streak);
    if (bucket) bucket.push(stock);
    else byLevel.set(stock.streak, [stock]);
  }
  const levels = [...byLevel.keys()].sort((a, b) => b - a);
  const layers: LimitTierLayer[] = [];
  for (let level = levels[0]; level >= levels[levels.length - 1]; level--) {
    const bucket = byLevel.get(level);
    if (bucket) layers.push({ streak: level, items: bucket, total: totals.get(level) });
    else if (!totals.has(level)) layers.push({ streak: level, items: [], gap: true });
  }
  return layers;
}

function LimitStockColumn({
  title,
  items,
  direction,
  empty,
  reviewDate,
  badges,
  maxRows,
  tiered,
  boardCounts,
  onPickStock,
}: {
  title: string;
  /** 全量个股：栏内自行按 maxRows 截断，尾部「+N 显示全部」按需展开；栏头家数恒为全量 */
  items: MarketLimitStock[];
  direction: "up" | "down" | "broken";
  empty: string;
  reviewDate?: string;
  badges?: Record<string, LimitStockBadge>;
  /** 默认展示上限（不传=全量展示） */
  maxRows?: number;
  /** 连板核心栏：按板数逐层展示（含断档层） */
  tiered?: boolean;
  /** 板块→今日涨停聚集家数（全 up 池按展示板块口径）：行内「×N」即涨停原因等价物 */
  boardCounts?: Map<string, number>;
  /** ↗ 直达个股复盘（盘面总览嵌入时传入；盘中页嵌入不传零视觉变化） */
  onPickStock?: (symbol: string, name: string) => void;
}) {
  const { poolAdded, poolBusy, addToPool } = usePoolAdder(reviewDate);
  const [expanded, setExpanded] = useState(false);
  const capped = maxRows ? items.slice(0, maxRows) : items;
  const shown = expanded ? items : capped;
  const layers = tiered ? buildTierLayers(shown, items) : undefined;

  const renderRow = (stock: MarketLimitStock, index: number) => {
    const status = direction === "up"
      ? `${stock.streak}板`
      : direction === "broken"
        ? `炸板${Math.max(stock.open_count, 1)}次`
        : stock.streak >= 2 ? `${stock.streak}日跌停` : "今日跌停";
    // 封成比 = 封单额 ÷ 当日成交额：≥1.0 硬封、0.3~1.0 一般、<0.3 薄膜
    // （阈值取自 8/17 盘中 + 8/14 收盘两日真实分布：硬≈前10%、薄膜弱市占七成）
    const sealRatio = stock.sealed_amount_yi != null && stock.amount_yi
      ? stock.sealed_amount_yi / stock.amount_yi
      : null;
    const sealTier = sealRatio == null ? "" : sealRatio >= 1 ? " is-hard-seal" : sealRatio < 0.3 ? " is-thin-seal" : "";
    const sealLabel = stock.sealed_amount_yi == null
      ? "--"
      : `${stock.sealed_amount_yi.toFixed(2)}亿`;
    const sealTitle = sealRatio == null
      ? "封单数据暂缺"
      : `封成比 ${sealRatio.toFixed(2)} = 封单${stock.sealed_amount_yi?.toFixed(2)}亿 ÷ 成交${stock.amount_yi?.toFixed(1)}亿${sealRatio >= 1 ? " · 硬封" : sealRatio < 0.3 ? " · 薄膜板，谨防炸板" : " · 一般"}`;
    const poolState = poolAdded[stock.ts_code];
    const boardLabel = stock.board_display || stock.industry || "行业待分类";
    // 聚集家数：概念票用后端 concept_count（权威池内口径），行业票由父组件全池计数
    const boardCount = stock.concept_count ?? boardCounts?.get(boardLabel) ?? null;
    const badge = badges?.[stock.ts_code];
    // 主力净流入徽章三栏共用，解读按组改写：涨停问锁仓、炸板问谁在卖、跌停问主力逃没逃
    const mainFlowTitle = direction === "broken"
      ? "主力净流入=超大单+大单净额（东财口径）：炸板后净流出=主力出货实锤、回封概率低；净流入=洗盘/回封候选，区别对待"
      : direction === "down"
        ? "主力净流入=超大单+大单净额（东财口径）：跌停中净流出=封跌停出货、风险传导确认；净流入=逆势承接（地天板观察点）"
        : "主力净流入=超大单+大单净额（东财口径）：正=主力锁仓助攻，负=涨停仍净卖出（拉高出货警惕）";
    const mainFlow = stock.main_net_yi == null ? null : (
      <b
        className={`limit-main-flow${stock.main_net_yi >= 0 ? " is-in" : " is-out"}`}
        title={mainFlowTitle}
      >
        主力{signed(stock.main_net_yi, 1, "亿")}
      </b>
    );
    return (
      <div key={stock.ts_code} className={`limit-stock-row ${direction === "broken" && Math.max(stock.open_count, 1) >= 2 ? "is-heavy-break" : ""}`}>
        <span className="limit-stock-rank">{String(index + 1).padStart(2, "0")}</span>
        <div className="limit-stock-main">
          {/* 身份行=段级标签流：名称+徽章+板数+代码·板块×N 一行放下，放不下整段折行 */}
          <div className="limit-stock-headline">
            <strong className="limit-stock-name">
              <PickableStockName name={stock.name} tsCode={stock.ts_code} onPickStock={onPickStock} />
            </strong>
            {badge && <em className={`limit-stock-badge is-${badge.kind}`}>{badge.label}</em>}
            <b className="limit-stock-status">{status}</b>
            <small
              className={`limit-stock-board ${stock.concept ? "is-concept" : ""}`}
              title={stock.concept
                ? `行业壳：${stock.shell_industry || stock.industry} 当日无同行业涨停，按同概念涨停聚集归属 ${stock.concept}${stock.concept_count ? `（今日该概念涨停${stock.concept_count}家）` : ""}`
                : `${stock.ts_code} · ${boardLabel}${boardCount != null && boardCount >= 2 ? `（今日该板块涨停${boardCount}家）` : ""}`}
            >
              <span className="limit-stock-board-name">{(stock.ts_code || "").split(".")[0]} · {boardLabel}</span>
              {boardCount != null && boardCount >= 2 && (
                <b
                  className={`limit-board-count${boardCount >= 3 ? " is-hot" : ""}`}
                  title={`今日该板块涨停${boardCount}家：聚集度是涨停原因的等价信号，≥3家为板块效应`}
                >
                  ×{boardCount}
                </b>
              )}
            </small>
          </div>
          {/* 反馈行=段级标签流：每段整段折行（段内 nowrap），宽度不够时换行展示、绝不 ellipsis 硬切 */}
          <small className="limit-stock-feedback">
            {direction === "up" && stock.board_type && (
              <b
                className={`limit-board-type ${
                  stock.board_type === "一字" || stock.board_type === "T字"
                    ? "is-strong-board"
                    : stock.board_type === "尾盘"
                      ? "is-late-board"
                      : "is-mid-board"
                }`}
                title="板形态：一字=竞价封死未开板 / T字=竞价封后炸开回封 / 秒板=9:31前 / 尾盘=14:30后偷袭"
              >
                {stock.board_type}
              </b>
            )}
            {direction === "up" && stock.open_pct != null && <span>{`开${signed(stock.open_pct, 1)}`}</span>}
            {direction === "up" && (
              <>
                <span>{stock.open_count > 0 ? `开${stock.open_count}次 ${stock.last_limit_time || "--"}` : `封板${stock.first_limit_time || "--"}`}</span>
                <b className={`limit-seal${sealTier}`} title={sealTitle}>封单{sealLabel}</b>
                {stock.float_mv_yi != null && (
                  <span title="流通市值：小盘更易走出连板（妖股基因）；封单含金量看封成比">
                    流通{stock.float_mv_yi.toFixed(1)}亿
                  </span>
                )}
                {mainFlow}
              </>
            )}
            {direction === "broken" && (
              <>
                <span>封板 {stock.first_limit_time || "--"}</span>
                <span>炸开后{signed(stock.pct_chg)}</span>
                {mainFlow}
              </>
            )}
            {direction === "down" && (
              <>
                <span>成交 {stock.amount_yi == null ? "--" : `${stock.amount_yi.toFixed(1)}亿`}</span>
                <span>换手 {stock.turnover_pct == null ? "--" : `${stock.turnover_pct.toFixed(1)}%`}</span>
                {mainFlow}
              </>
            )}
          </small>
        </div>
        <strong className={`limit-stock-pct ${direction === "up" ? "text-up" : "text-down"}`}>{signed(stock.pct_chg, 1)}</strong>
        <button
          type="button"
          className={`queue-pool-btn ${poolState === "ok" ? "is-done" : poolState === "fail" ? "is-fail" : ""}`}
          disabled={!reviewDate || poolBusy === stock.ts_code || poolState === "ok"}
          onClick={() => void addToPool(stock.ts_code, stock.symbol, stock.name)}
          title={poolState === "ok" ? "已加入今日复盘池" : poolState === "fail" ? "加入失败，点击重试" : "加入复盘池（个股复盘页）"}
          aria-label={`${stock.name}加入复盘池`}
        >
          {poolState === "ok" ? <Check size={13} aria-hidden="true" /> : <Plus size={13} aria-hidden="true" />}
        </button>
      </div>
    );
  };

  return (
    <div className={`limit-stock-column ${direction}`}>
      <div className="limit-stock-column-head">
        <div><h3>{title}</h3></div>
        <b>{items.length} 家</b>
      </div>
      {items.length === 0 ? (
        <div className="limit-stock-empty">{empty}</div>
      ) : (
        <div className="limit-stock-list">
          {layers && layers.length > 0
            ? (() => {
                let rank = 0;
                return layers.map((layer) => (
                  <Fragment key={layer.streak}>
                    {layer.gap ? (
                      <div
                        className="limit-tier-gap"
                        title={`${layer.streak}板层今日无一只：高度断层，空间承压，接力谨慎`}
                      >
                        {layer.streak}板 断档
                      </div>
                    ) : (
                      <div className="limit-tier-head" title={`${layer.streak}板层共${layer.total ?? layer.items.length}只`}>
                        <b>{layer.streak}板</b>
                        <span>
                          {layer.items.length}
                          {layer.total != null && layer.total > layer.items.length ? `/${layer.total}` : ""}
                          只
                        </span>
                      </div>
                    )}
                    {layer.items.map((stock) => renderRow(stock, rank++))}
                  </Fragment>
                ));
              })()
            : shown.map((stock, index) => renderRow(stock, index))}
          {maxRows != null && items.length > capped.length && !expanded && (
            <button type="button" className="limit-stock-more" onClick={() => setExpanded(true)}>
              +{items.length - capped.length} 只 · 显示全部
            </button>
          )}
          {maxRows != null && expanded && items.length > capped.length && (
            <button type="button" className="limit-stock-more" onClick={() => setExpanded(false)}>
              收起（前 {capped.length} 只）
            </button>
          )}
        </div>
      )}
    </div>
  );
}

export default memo(LimitStockColumn);
