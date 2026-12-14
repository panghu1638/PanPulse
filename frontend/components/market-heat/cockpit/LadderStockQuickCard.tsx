"use client";

import { memo } from "react";
import { Check, ExternalLink, Plus, X } from "lucide-react";
import type { MarketLimitStock } from "@/types";
import { buildLiveHighRisk, highRiskReasonText } from "@/lib/openingDashboard";
import { signed } from "../shared";
import { usePoolAdder } from "../usePoolAdder";
import { stockSectorKey, type LadderPoolKind } from "../ladder/ladderMapModel";

const POOL_LABELS: Record<LadderPoolKind, string> = {
  up: "涨停池",
  broken: "炸板池",
  down: "跌停池",
};

function LadderStockQuickCard({
  stock,
  pool,
  reviewDate,
  onClose,
  onSelectSector,
  onPickStock,
}: {
  stock: MarketLimitStock;
  pool: LadderPoolKind;
  reviewDate?: string;
  onClose: () => void;
  onSelectSector?: (sector: string) => void;
  onPickStock?: (symbol: string, name: string) => void;
}) {
  const { poolAdded, poolBusy, addToPool } = usePoolAdder(reviewDate);
  const sector = stockSectorKey(stock);
  const state = poolAdded[stock.ts_code];
  const highRisk = pool === "up" ? buildLiveHighRisk([stock])[0] ?? null : null;
  const sealToAmount = stock.sealed_amount_yi != null && stock.amount_yi && stock.amount_yi > 0
    ? (stock.sealed_amount_yi / stock.amount_yi) * 100
    : null;

  return (
    <div className={`ladder-quick-card pool-${pool}`} aria-label="所选梯队个股快查卡">
      <div className="ladder-quick-head">
        <div className="ladder-quick-title">
          <span className={`ladder-quick-badge pool-${pool}`}>
            {pool === "up" ? `${stock.streak}板` : POOL_LABELS[pool]}
          </span>
          <strong>{stock.name}</strong>
          <code>{stock.symbol}</code>
          {stock.board_type && <em>{stock.board_type}</em>}
        </div>
        <button type="button" className="ladder-quick-close" onClick={onClose} aria-label="关闭个股快查卡" title="关闭个股快查卡">
          <X size={14} aria-hidden="true" />
        </button>
      </div>

      {highRisk && (
        <div className="ladder-quick-warning" role="status">
          ⚠ 断板高危：{highRiskReasonText(highRisk.reasons)}
        </div>
      )}

      <dl className="ladder-quick-grid">
        <div>
          <dt>现价 / 涨跌</dt>
          <dd className={(stock.pct_chg || 0) >= 0 ? "text-up" : "text-down"}>
            {stock.price == null ? "--" : stock.price.toFixed(2)} ({signed(stock.pct_chg)})
          </dd>
        </div>
        <div>
          <dt>成交额</dt>
          <dd>{stock.amount_yi == null ? "--" : `${stock.amount_yi.toFixed(2)}亿`}</dd>
        </div>
        <div>
          <dt>封单 / 封成比</dt>
          <dd>
            {stock.sealed_amount_yi == null ? "--" : `${stock.sealed_amount_yi.toFixed(2)}亿`}
            {sealToAmount != null ? ` (${sealToAmount.toFixed(0)}%)` : ""}
          </dd>
        </div>
        <div>
          <dt>首封 / 末封</dt>
          <dd>{stock.first_limit_time?.slice(0, 5) || "--"} / {stock.last_limit_time?.slice(0, 5) || "--"}</dd>
        </div>
        <div>
          <dt>开板 / 换手</dt>
          <dd>{stock.open_count}次 / {stock.turnover_pct == null ? "--" : `${stock.turnover_pct.toFixed(1)}%`}</dd>
        </div>
        <div>
          <dt>流通市值</dt>
          <dd>{stock.float_mv_yi == null ? "--" : `${stock.float_mv_yi.toFixed(0)}亿`}</dd>
        </div>
      </dl>

      <div className="ladder-quick-actions">
        <button
          type="button"
          className="btn btn-light btn-xs"
          onClick={() => onSelectSector?.(sector)}
          title={`联动查看板块「${sector}」判词与成分股`}
        >
          板块：{sector}
        </button>
        <div className="ladder-quick-btns">
          <button
            type="button"
            className="btn btn-light btn-xs"
            disabled={!reviewDate || poolBusy === stock.ts_code || state === "ok"}
            onClick={() => void addToPool(stock.ts_code, stock.symbol, stock.name)}
          >
            {state === "ok" ? <><Check size={12} aria-hidden="true" /> 已入池</> : <><Plus size={12} aria-hidden="true" /> 入池</>}
          </button>
          {onPickStock && (
            <button
              type="button"
              className="btn btn-light btn-xs"
              onClick={() => onPickStock(stock.symbol, stock.name)}
            >
              <ExternalLink size={12} aria-hidden="true" /> 个股复盘
            </button>
          )}
        </div>
      </div>
    </div>
  );
}

export default memo(LadderStockQuickCard);
