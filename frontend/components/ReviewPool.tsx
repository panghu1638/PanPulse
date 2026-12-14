"use client";

import { useState } from "react";
import type { ReviewPoolItem } from "@/types";
import { sortActionItems } from "./DailyDecisionBriefing";

interface Props {
  items: ReviewPoolItem[];
  date: string;
  currentSymbol: string;
  adding: boolean;
  // 历史判词已冻结（后端只为最新已发布交易日生成智能复盘）：批量按钮
  // 提前禁用，而不是让用户点了才收 409（8/22 审计 P2#5）
  frozen?: boolean;
  /** default=经典宽表形态；sidebar=2026-12-09 三段流水线左侧常驻待审队列 */
  variant?: "default" | "sidebar";
  mainlineSectors?: string[];
  onAddCodes: (codes: string[]) => Promise<void>;
  onAutoReviewAll: () => Promise<void>;
  onApplyAutoDraft: (item: ReviewPoolItem) => Promise<void>;
  onPick: (item: ReviewPoolItem) => void;
  onPriorityChange: (item: ReviewPoolItem, priority: ReviewPoolItem["priority"]) => void;
  onStopOrderConfirm: (item: ReviewPoolItem, confirmed: boolean) => void;
  onRemove: (item: ReviewPoolItem) => void;
}

const STATUS_LABEL = {
  pending: "未复盘",
  in_progress: "进行中",
  done: "已完成",
};

const PRIORITY_LABEL = {
  holding: "持仓",
  focus: "重点",
  normal: "普通",
};

export default function ReviewPool({
  items, date, currentSymbol, adding, frozen = false, variant = "default", mainlineSectors = [], onAddCodes, onAutoReviewAll, onApplyAutoDraft, onPick, onPriorityChange, onStopOrderConfirm, onRemove,
}: Props) {
  const [rawCodes, setRawCodes] = useState("");
  const [inputError, setInputError] = useState("");
  const completed = items.filter((item) => item.status === "done").length;
  const orderedItems = sortActionItems(items);
  const holdingItems = orderedItems.filter((item) => item.latest_position_status === "holding");
  const watchItems = orderedItems.filter((item) => item.latest_position_status !== "holding");

  const submitCodes = async () => {
    const codes = [...new Set(rawCodes.match(/\d{6}/g) || [])];
    if (codes.length === 0) {
      setInputError("请输入六位股票代码");
      return;
    }
    setInputError("");
    await onAddCodes(codes);
    setRawCodes("");
  };

  if (variant === "sidebar") {
    const renderQueueRow = (item: ReviewPoolItem) => {
      const isHolding = item.latest_position_status === "holding";
      const isActive = item.symbol === currentSymbol;
      const isMainline = mainlineSectors.includes(item.auto_sector || "");
      const needsStop = isHolding && item.active_stop_price <= 0;
      const needsOrderConfirm = isHolding && item.active_stop_price > 0 && !item.stop_order_confirmed;
      return (
        <div
          key={item.id}
          className={`rv-queue-row${isActive ? " is-active" : ""}${item.status === "done" ? " is-done" : ""}${item.auto_stop_triggered ? " is-triggered" : ""}`}
        >
          <button
            type="button"
            className="rv-queue-pick"
            onClick={() => onPick(item)}
            title={`${item.name || item.symbol} (${item.symbol}) · ${item.suggested_action_reason || ""}`}
          >
            <span className="rv-queue-line1">
              <strong className="truncate">{item.name || item.symbol}</strong>
              {isMainline && (
                <em className="rv-queue-mainline" title={`所属 ${item.auto_sector} 为今日确认主线`}>主线</em>
              )}
              <b className={`pool-suggestion ${item.suggested_action}`}>
                {item.auto_stop_triggered ? "破防守" : item.suggested_action_label}
              </b>
            </span>
            <span className="rv-queue-line2">
              <span className="font-mono">{item.symbol}</span>
              {item.risk_score > 0 && (
                <span className={item.risk_score >= 60 ? "text-red-600" : item.risk_score >= 30 ? "text-amber-700" : "text-gray-500"}>
                  险{item.risk_score}
                </span>
              )}
              <span className={`rv-queue-status ${item.status}`}>{STATUS_LABEL[item.status]}</span>
            </span>
          </button>

          <div className="rv-queue-controls">
            {isHolding && (
              needsStop ? (
                <button type="button" className="rv-queue-stop missing" onClick={() => onPick(item)} title="进入复盘补防守价">
                  缺防守
                </button>
              ) : (
                <button
                  type="button"
                  className={`rv-queue-stop ${needsOrderConfirm ? "pending" : "confirmed"}`}
                  onClick={() => onStopOrderConfirm(item, !item.stop_order_confirmed)}
                  title={item.stop_order_confirmed ? `防守价 ${item.active_stop_price} 条件单已确认` : `防守价 ${item.active_stop_price}，点击确认券商条件单`}
                >
                  {item.stop_order_confirmed ? "已挂单" : "待挂单"}
                </button>
              )
            )}
            <button
              type="button"
              className="rv-queue-remove"
              onClick={() => onRemove(item)}
              disabled={isHolding}
              aria-label={`移除${item.name || item.symbol}`}
              title={isHolding ? "持仓由系统自动加入，不能移除" : "移出复盘池"}
            >
              ×
            </button>
          </div>
        </div>
      );
    };

    return (
      <aside className="rv-queue-sidebar" id="review-pool" aria-label="今日待审队列">
        <header className="rv-queue-head">
          <div className="rv-queue-title-row">
            <h2>待审队列</h2>
            <span className="rv-queue-count font-mono">{completed}/{items.length}</span>
          </div>
          <button
            type="button"
            className="rv-queue-auto-btn"
            onClick={() => void onAutoReviewAll()}
            disabled={adding || items.length === 0 || frozen}
            title={frozen ? "历史判词已冻结：只有最新已发布交易日能生成智能复盘" : undefined}
          >
            {adding ? "复盘中..." : frozen ? "历史判词已冻结" : "全部智能复盘"}
          </button>
        </header>

        <div className="rv-queue-add">
          <input
            className="input rv-queue-input"
            value={rawCodes}
            onChange={(event) => setRawCodes(event.target.value)}
            onKeyDown={(event) => event.key === "Enter" && void submitCodes()}
            placeholder="输入6位代码空格分隔，回车入池"
            aria-label="批量添加股票代码"
          />
          <button type="button" className="rv-queue-add-btn" onClick={() => void submitCodes()} disabled={adding}>
            {adding ? "…" : "+入池"}
          </button>
        </div>
        {inputError && <div className="px-3 pb-2 text-[11px] text-red-600">{inputError}</div>}

        <div className="rv-queue-list">
          {items.length === 0 ? (
            <div className="rv-queue-empty">复盘池为空，输入代码或在总览/选股页点入池</div>
          ) : (
            <>
              {holdingItems.length > 0 && (
                <div className="rv-queue-group">
                  <div className="rv-queue-group-head is-holding">
                    <span>持仓 · 必须日清</span>
                    <b className="font-mono">{holdingItems.length}</b>
                  </div>
                  {holdingItems.map(renderQueueRow)}
                </div>
              )}
              {watchItems.length > 0 && (
                <div className="rv-queue-group">
                  <div className="rv-queue-group-head">
                    <span>观察候选</span>
                    <b className="font-mono">{watchItems.length}</b>
                  </div>
                  {watchItems.map(renderQueueRow)}
                </div>
              )}
            </>
          )}
        </div>
        <div className="rv-queue-foot">
          <span>快捷键 <code>[</code> 上一只 · <code>]</code> 下一只</span>
          <span className="font-mono">{date}</span>
        </div>
      </aside>
    );
  }

  return (
    <section className="tool-panel p-0 overflow-hidden mt-5" id="review-pool">
      <header className="panel-header">
        <div>

          <div className="flex items-center gap-2 mt-1">
            <h2 className="section-title">今日复盘池</h2>
            <span className="phase-tag">{completed} / {items.length} 已完成</span>
          </div>
        </div>
        <div className="flex items-center gap-3">
          <button
            type="button"
            className="pool-auto-button"
            onClick={() => void onAutoReviewAll()}
            disabled={adding || items.length === 0 || frozen}
            title={frozen ? "历史判词已冻结：只有最新已发布交易日能生成智能复盘" : undefined}
          >
            {adding ? "智能复盘中..." : frozen ? "历史判词已冻结" : "全部智能复盘"}
          </button>
          <span className="text-xs text-gray-600 font-mono">{date}</span>
        </div>
      </header>

      <div className="px-4 md:px-5 py-3 border-b border-gray-200 bg-gray-50">
        <div className="flex flex-col sm:flex-row gap-2">
          <input
            className="input flex-1 min-w-0"
            value={rawCodes}
            onChange={(event) => setRawCodes(event.target.value)}
            onKeyDown={(event) => event.key === "Enter" && void submitCodes()}
            placeholder="输入多个股票代码，用空格分隔"
            aria-label="批量添加股票代码"
          />
          <button type="button" className="btn shrink-0" onClick={() => void submitCodes()} disabled={adding}>
            {adding ? "处理中..." : "加入并智能复盘"}
          </button>
        </div>
        {inputError && <div className="text-xs text-red-600 mt-1.5">{inputError}</div>}
      </div>

      {items.length === 0 ? (
        <div className="px-4 md:px-5 py-7 text-sm text-gray-600">复盘池为空</div>
      ) : (
        <div className="divide-y divide-gray-100">
          {orderedItems.map((item) => {
            const isHolding = item.latest_position_status === "holding";
            const isExpanded = item.symbol === currentSymbol;
            const isMainline = mainlineSectors.includes(item.auto_sector || "");
            return (
              <div key={item.id} className="pool-item">
              <div className={`pool-row ${item.symbol === currentSymbol ? "active" : ""}`}>
              <button type="button" className="min-w-0 text-left" onClick={() => onPick(item)}>
                <span className="flex items-center gap-1.5 text-sm font-semibold">
                  <span className="truncate">{item.name || item.symbol}</span>
                  {isMainline && (
                    <em className="shrink-0 not-italic text-[10px] font-bold px-1 py-0.5 rounded bg-red-100 text-red-700" title={`所属 ${item.auto_sector} 为今日确认主线`}>
                      主线
                    </em>
                  )}
                </span>
                <span className="flex items-center gap-2 text-[10px] text-gray-600 font-mono mt-0.5">
                  <span>{item.symbol}</span>
                  {item.risk_score > 0 && (
                    <span className={item.risk_score >= 60 ? "text-red-600" : item.risk_score >= 30 ? "text-amber-700" : "text-gray-500"}>
                      风险 {item.risk_score}
                    </span>
                  )}
                  <b
                    className={`pool-suggestion ${item.suggested_action}`}
                    title={item.suggested_action_reason}
                  >
                    {item.suggested_action_label}
                  </b>
                </span>
              </button>
              <select
                className="input pool-priority"
                value={item.priority}
                aria-label={`${item.name || item.symbol}优先级`}
                onChange={(event) => onPriorityChange(item, event.target.value as ReviewPoolItem["priority"])}
              >
                {Object.entries(PRIORITY_LABEL).map(([value, label]) => (
                  <option key={value} value={value}>{label}</option>
                ))}
              </select>
              {isHolding ? (
                item.active_stop_price <= 0 ? (
                  <button type="button" className="stop-order-state missing" onClick={() => onPick(item)} title="先进入复盘填写防守价">缺防守价</button>
                ) : (
                  <button
                    type="button"
                    className={`stop-order-state ${item.stop_order_confirmed ? "confirmed" : "pending"}`}
                    onClick={() => onStopOrderConfirm(item, !item.stop_order_confirmed)}
                    title={item.stop_order_confirmed ? `防守价 ${item.active_stop_price}，点击重新检查` : `防守价 ${item.active_stop_price}，确认券商条件单已经设置`}
                  >
                    {item.stop_order_confirmed ? "条件单已确认" : "确认条件单"}
                  </button>
                )
              ) : <span className="stop-order-state empty">--</span>}
              <span className={`pool-status ${item.status}`}>{STATUS_LABEL[item.status]}</span>
              <button type="button" className="pool-open" onClick={() => onPick(item)}>
                {item.status === "done" ? "查看" : "复盘"}
              </button>
              <button type="button" className="pool-remove" onClick={() => onRemove(item)} disabled={isHolding} aria-label={`移除${item.name || item.symbol}`} title={isHolding ? "持仓由系统自动加入，不能移除" : "移出复盘池"}>
                ×
              </button>
              </div>
              {isExpanded && item.auto_review_status === "analyzing" && (
                <div className="auto-draft-strip analyzing">正在读取行情、板块和风险数据...</div>
              )}
              {isExpanded && item.auto_review_status === "error" && (
                <div className="auto-draft-strip error">智能复盘失败：{item.auto_error || "数据暂不可用"}</div>
              )}
              {isExpanded && item.auto_review_status === "ready" && (
                <div className={`auto-draft-strip ${item.auto_action}`}>
                  <div className="auto-draft-main">
                    <div className="auto-draft-heading">
                      <b>智能草稿 · {item.auto_action_label}</b>
                      <span className={`auto-draft-sector ${item.auto_sector_group}`}>{item.auto_sector || "未映射板块"} · {item.auto_sector_label}</span>
                    </div>
                    <p>{item.auto_summary}</p>
                  </div>
                  <div className="auto-draft-metrics">
                    {item.auto_action === "sell" ? (
                      <>
                        <span><small>防守状态</small><b className="risk-danger-text">{item.auto_stop_triggered ? "已经触发" : "退出优先"}</b></span>
                        <span><small>退出方式</small><b>按可成交价退出</b></span>
                        <span><small>剩余风险</small><b>{item.auto_remaining_risk_yuan == null ? "--" : `${item.auto_remaining_risk_yuan.toFixed(0)}元`}</b></span>
                        <span><small>禁止动作</small><b>不补仓 · 不等回本</b></span>
                      </>
                    ) : (
                      <>
                        <span><small>防守价</small><b>{item.auto_stop_price == null ? "--" : item.auto_stop_price}</b></span>
                        <span><small>1R / 2R</small><b>{item.auto_target_1r == null ? "--" : `${item.auto_target_1r} / ${item.auto_target_2r ?? "--"}`}</b></span>
                        {isHolding ? (
                          <span><small>剩余风险 / 超额</small><b>{item.auto_remaining_risk_yuan == null ? "--" : `${item.auto_remaining_risk_yuan.toFixed(0)}元 / ${item.auto_excess_shares ?? 0}股`}</b></span>
                        ) : (
                          <span><small>风险预算最大股数</small><b>{item.auto_max_shares == null ? "--" : `${item.auto_max_shares}股`}</b></span>
                        )}
                        <span><small>压力位</small><b>{item.auto_resistance_price ?? "--"}</b></span>
                      </>
                    )}
                  </div>
                  <button type="button" className="auto-draft-apply" onClick={() => void onApplyAutoDraft(item)} title={item.auto_execution_plan}>采用草稿</button>
                </div>
              )}
              </div>
            );
          })}
        </div>
      )}
    </section>
  );
}
