"use client";

import { memo, useCallback, useEffect, useMemo, useState } from "react";
import { ShieldAlert, NotebookPen, CheckSquare } from "lucide-react";
import type { EntryGateResponse } from "@/lib/api";
import type { PortfolioRiskSummary } from "@/lib/portfolioRisk";
import {
  mindsetChecksStorageKey,
  parseStoredMindsetChecks,
} from "@/components/DailyDecisionBriefing";
import { buildReviewHudModel } from "./reviewHudModel";
import type {
  DailyMemo,
  HoldingSectorAlert,
  MarketOverview,
  MarketVerdictResponse,
  ReviewPoolItem,
  RiskSettings,
} from "@/types";

interface ReviewDisciplineHudProps {
  date: string;
  market: MarketOverview | null;
  marketVerdict: MarketVerdictResponse | null;
  entryGate: EntryGateResponse | null;
  entryGateLoading: boolean;
  entryGateError: string;
  portfolioRisk: PortfolioRiskSummary;
  holdingSectorAlerts: HoldingSectorAlert[];
  pool: ReviewPoolItem[];
  poolAdding: boolean;
  frozen: boolean;
  riskSettings?: RiskSettings | null;
  dailyMemo: DailyMemo;
  onDailyMemoChange: (memo: DailyMemo) => void;
  onDailyMemoSave: () => Promise<void>;
  dailyMemoSaving: boolean;
  dailyMemoMsg: string;
  onAutoReviewAll: () => Promise<void>;
}

const TOTAL_MINDSET_ITEMS = 10;

function ReviewDisciplineHud({
  date,
  market,
  marketVerdict,
  entryGate,
  entryGateLoading,
  entryGateError,
  portfolioRisk,
  holdingSectorAlerts,
  pool,
  poolAdding,
  frozen,
  riskSettings,
  dailyMemo,
  onDailyMemoChange,
  onDailyMemoSave,
  dailyMemoSaving,
  dailyMemoMsg,
  onAutoReviewAll,
}: ReviewDisciplineHudProps) {
  const [openDrawer, setOpenDrawer] = useState<"none" | "memo" | "mindset">("none");
  const [checks, setChecks] = useState<boolean[]>(() => Array(TOTAL_MINDSET_ITEMS).fill(false));

  // 按日恢复盘前自检勾选（挂载门，严守静态预渲染契约：渲染期不读 localStorage/时钟）
  useEffect(() => {
    if (!date) return;
    let raw: string | null = null;
    try {
      raw = window.localStorage.getItem(mindsetChecksStorageKey(date));
    } catch {
      raw = null;
    }
    setChecks(parseStoredMindsetChecks(raw));
  }, [date]);

  const toggleCheck = useCallback((index: number, checked: boolean) => {
    setChecks((prev) => {
      const next = prev.map((value, i) => (i === index ? checked : value));
      if (date) {
        try {
          window.localStorage.setItem(mindsetChecksStorageKey(date), JSON.stringify(next));
        } catch {
          // 隐私模式或存储受限时退化为会话态
        }
      }
      return next;
    });
  }, [date]);

  const vm = useMemo(
    () => buildReviewHudModel({
      market,
      marketVerdict,
      entryGate,
      entryGateLoading,
      entryGateError,
      portfolioRisk,
      holdingSectorAlerts,
      pool,
      riskSettings,
    }),
    [
      market,
      marketVerdict,
      entryGate,
      entryGateLoading,
      entryGateError,
      portfolioRisk,
      holdingSectorAlerts,
      pool,
      riskSettings,
    ],
  );

  const gate = vm.entryGateVm;
  const checkedCount = checks.filter(Boolean).length;
  const allChecked = checkedCount === TOTAL_MINDSET_ITEMS;
  const groupStarts = useMemo(
    () => vm.mindsetGroups.map((_, gi) =>
      vm.mindsetGroups.slice(0, gi).reduce((sum, g) => sum + g.items.length, 0),
    ),
    [vm.mindsetGroups],
  );
  const hasMemoText = Boolean(dailyMemo.content.trim());

  return (
    <section
      id="review-discipline-hud"
      className={`rv-hud level-${vm.redLineLevel}`}
      aria-label="个股复盘纪律 HUD"
    >
      {/* Fail-Closed 红线自动撑开条：开仓闸不可用/禁开、持仓破位/缺防守/未确认条件单时自动撑开 */}
      {vm.redLineAlerts.length > 0 && (
        <div
          className={`rv-hud-redline is-${vm.redLineLevel}`}
          role="alert"
          data-testid="review-hud-redline"
        >
          <span className="rv-hud-redline-tag">
            <ShieldAlert className="w-3.5 h-3.5 shrink-0" />
            {vm.redLineLevel === "unavailable"
              ? "闸不可用 · FAIL-CLOSED"
              : vm.redLineLevel === "blocked"
                ? "触发纪律红线"
                : "风控待确认"}
          </span>
          <div className="rv-hud-redline-list">
            {vm.redLineAlerts.map((alert) => (
              <span key={alert}>{alert}</span>
            ))}
          </div>
        </div>
      )}

      {/* 主战术单行条：姿态 + 服务端开仓闸 + 主线 + 持仓灯 + 队列进度 + 备忘/自检抽屉 */}
      <div className="rv-hud-bar">
        <div className="rv-hud-left">
          <span className="rv-hud-phase" title={vm.postureLabel || undefined}>
            {vm.phaseLabel}
          </span>
          <span
            className={`entry-gate-badge ${gate.unavailable ? "is-off" : gate.blocked ? "is-blocked" : "is-open"}`}
            data-testid="review-hud-gate-badge"
            title={gate.unavailable
              ? gate.noteText
              : [gate.baseCapText, gate.factorAppliedText, ...gate.reasons].filter(Boolean).join(" · ")}
          >
            闸·{gate.badgeText}
          </span>
          {vm.mainlines.length > 0 && (
            <div className="rv-hud-mainlines" aria-label="今日确认主线">
              <span className="rv-hud-label">主线</span>
              {vm.mainlines.map((m) => (
                <span
                  key={m.name}
                  className="rv-hud-mainline-chip"
                  title={m.members.length > 0 ? `家族成员：${m.members.join("、")}` : undefined}
                >
                  {m.name}
                  {m.fiveDayNetYi != null && (
                    <em className={m.fiveDayNetYi >= 0 ? "text-up" : "text-down"}>
                      {m.fiveDayNetYi > 0 ? "+" : ""}{m.fiveDayNetYi.toFixed(0)}亿
                    </em>
                  )}
                </span>
              ))}
            </div>
          )}
        </div>

        <div className="rv-hud-right">
          <span className="rv-hud-stat">
            持仓 <b>{vm.holdingCount}</b>
          </span>
          {vm.missingStopCount > 0 ? (
            <span className="rv-hud-pill is-danger">
              {vm.missingStopCount} 只未设防守价
            </span>
          ) : vm.unconfirmedOrderCount > 0 ? (
            <span className="rv-hud-pill is-warn">
              {vm.unconfirmedOrderCount} 只待确认条件单
            </span>
          ) : (
            <span className="rv-hud-pill is-ok">
              防守位已全确认
            </span>
          )}

          <span className="rv-hud-stat" title="今日复盘队列进度">
            进度 <b>{vm.poolDone}/{vm.poolTotal}</b>
          </span>

          <button
            type="button"
            className="rv-hud-action-btn"
            onClick={() => void onAutoReviewAll()}
            disabled={poolAdding || vm.poolTotal === 0 || frozen}
            title={frozen ? "历史判词已冻结：只有最新已发布交易日能生成智能复盘" : "为队列中所有标的生成最新智能复盘草稿"}
          >
            {poolAdding ? "复盘中..." : frozen ? "历史已冻结" : "全部智能复盘"}
          </button>

          <button
            type="button"
            className={`rv-hud-drawer-btn${openDrawer === "memo" ? " is-active" : ""}`}
            aria-expanded={openDrawer === "memo"}
            onClick={() => setOpenDrawer((cur) => (cur === "memo" ? "none" : "memo"))}
          >
            <NotebookPen className="w-3.5 h-3.5" />
            <span>备忘</span>
            {hasMemoText && <i className="rv-hud-dot" aria-hidden="true" />}
          </button>

          <button
            type="button"
            className={`rv-hud-drawer-btn${openDrawer === "mindset" ? " is-active" : ""}${allChecked ? " is-passed" : ""}`}
            aria-expanded={openDrawer === "mindset"}
            onClick={() => setOpenDrawer((cur) => (cur === "mindset" ? "none" : "mindset"))}
          >
            <CheckSquare className="w-3.5 h-3.5" />
            <span>{allChecked ? "已自检" : `自检 ${checkedCount}/${TOTAL_MINDSET_ITEMS}`}</span>
          </button>
        </div>
      </div>

      {/* 右上角轻抽屉 A：今日备忘录 */}
      {openDrawer === "memo" && (
        <div className="rv-hud-drawer" aria-label="今日备忘录抽屉">
          <div className="rv-hud-drawer-head">
            <strong>今日备忘录 · {dailyMemo.review_date || date}</strong>
            <span>
              {dailyMemoMsg || (dailyMemo.is_carried && dailyMemo.source_date
                ? `沿用 ${dailyMemo.source_date} 的备忘录`
                : dailyMemo.updated_at ? `更新于 ${dailyMemo.updated_at.replace("T", " ").slice(0, 16)}` : "")}
            </span>
          </div>
          <textarea
            className="market-memo-input"
            aria-label="今日备忘录"
            rows={4}
            value={dailyMemo.content}
            onChange={(event) => onDailyMemoChange({ ...dailyMemo, content: event.target.value })}
            placeholder="记录明日全局预案、仓位纪律提醒或盘中注意事项..."
          />
          <div className="rv-hud-drawer-foot">
            <button type="button" className="btn btn-light" onClick={() => setOpenDrawer("none")}>
              收起
            </button>
            <button type="button" className="btn" onClick={() => void onDailyMemoSave()} disabled={dailyMemoSaving}>
              {dailyMemoSaving ? "保存中..." : "保存备忘录"}
            </button>
          </div>
        </div>
      )}

      {/* 右上角轻抽屉 B：盘前心态自检（动态同源阈值） */}
      {openDrawer === "mindset" && (
        <div className="rv-hud-drawer" aria-label="盘前心态自检抽屉">
          <div className="rv-hud-drawer-head">
            <strong>盘前心态自检{allChecked ? " — 已通过" : ""}</strong>
            <span>按交易日自动记录 · 仓位与红线阈值与服务端纪律闸同步</span>
          </div>
          <div className="briefing-mindset-checks">
            {vm.mindsetGroups.map((group, gi) => {
              const start = groupStarts[gi] ?? 0;
              return (
                <div key={group.title} className="briefing-check-group">
                  <div className="briefing-check-group-head">
                    <b>{group.title}</b>
                    <small>{group.hint}</small>
                  </div>
                  {group.items.map((label, ii) => {
                    const index = start + ii;
                    return (
                      <label key={index} className={`briefing-check${checks[index] ? " checked" : ""}`}>
                        <input
                          type="checkbox"
                          checked={Boolean(checks[index])}
                          onChange={(e) => toggleCheck(index, e.target.checked)}
                        />
                        <span>{label}</span>
                      </label>
                    );
                  })}
                </div>
              );
            })}
          </div>
        </div>
      )}
    </section>
  );
}

export default memo(ReviewDisciplineHud);
