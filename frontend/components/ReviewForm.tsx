"use client";

import { forwardRef, useEffect, useImperativeHandle, useRef, useState } from "react";
import { listReviewVersions } from "@/lib/api";
import type { Review, ReviewVersion } from "@/types";
import { calculateResultR } from "@/lib/discipline";
import { SCENE_LABELS, parsePlan, serializePlan } from "@/lib/planText";

// 外部写入方（DisciplineCard 采用建议等）的统一入口：合并进本地草稿并
// 立即上抛。绝不直改父级 review state——那会触发下方「父级外部更新」
// effect，在 300ms 防抖窗口内清掉定时器并用旧父值覆盖 draftRef，把用户
// 刚输入尚未上抛的内容确定性丢掉（2026-10-14 联审 M2）
export type ReviewFormHandle = {
  applyPatch: (patch: Partial<Review>) => void;
};

interface Props {
  review: Review;
  onChange: (r: Review) => void;
  onSave: (versionReason?: string, draft?: Review) => void;
  saving: boolean;
  // 工作区加载中禁保存：换股/换日窗口内旧草稿还挂在本地 draft 里，
  // 此刻保存会把旧标的判断写进新记录（8/22 审计 P1#1）
  loading?: boolean;
  // 保存成功后由父级递增，驱动重拉版本列表（draft.id 不变）
  versionRevision?: number;
  msg: string;
  hasNext?: boolean;
  blockedActions?: Review["next_action"][];
  /** 2026-12-09 Wave 1：持仓止损条件单就地确认（无需回池里点） */
  stopOrderConfirmed?: boolean;
  onToggleStopOrderConfirm?: () => void;
}

const DRAFT_DEBOUNCE_MS = 300;

const STATUS = [
  { value: "watch", label: "观察" },
  { value: "holding", label: "持仓" },
  { value: "exited", label: "已结束" },
] as const;
const LOGIC_STATUS = [
  { value: "valid", label: "成立" },
  { value: "weakened", label: "变弱" },
  { value: "invalid", label: "失效" },
] as const;
const SETUP_TYPES = ["回踩确认", "超跌反转", "平台突破", "趋势跟随", "事件驱动"];
const EXIT_REASONS = [
  { value: "price_stop", label: "价格止损" },
  { value: "time_stop", label: "时间止损" },
  { value: "logic_invalid", label: "逻辑失效" },
  { value: "take_profit", label: "止盈" },
  { value: "manual", label: "主动退出" },
] as const;
const MISTAKES = ["追高", "补仓过早", "无计划", "仓位过重", "止损拖延", "情绪交易"];
const QUICK_VERSION_REASONS = ["上移防守价", "盘面转弱降仓", "按计划更新", "触发退出"] as const;
// 明日动作此前只能由状态切换/智能草稿间接决定，buy/add 无法表达——
// 补手动选择器（被纪律阻断的置灰），buy/add 顺带展开触发条件字段
const NEXT_ACTIONS = [
  { value: "observe", label: "观察" },
  { value: "buy", label: "买入" },
  { value: "add", label: "加仓" },
  { value: "hold", label: "持有" },
  { value: "reduce", label: "减仓" },
  { value: "sell", label: "清仓" },
] as const;

function NumberField({ label, value, suffix, step = "0.01", min, max, onChange }: {
  label: string;
  value: number | null | undefined;
  suffix?: string;
  step?: string;
  min?: number;
  max?: number;
  onChange: (value: number | null) => void;
}) {

  return (
    <label className="field">
      <span>{label}</span>
      <div className="relative">
        <input
          className="input w-full font-mono"
          type="number"
          step={step}
          min={min}
          max={max}
          value={value ?? ""}
          onChange={(event) => onChange(event.target.value === "" ? null : Number(event.target.value))}
        />
        {suffix && <b className="input-suffix">{suffix}</b>}
      </div>
    </label>
  );
}

function AutoGrowTextarea({ value, onChange, placeholder, minRows = 2, className = "" }: {
  value: string;
  onChange: (value: string) => void;
  placeholder?: string;
  minRows?: number;
  className?: string;
}) {
  const ref = useRef<HTMLTextAreaElement>(null);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${el.scrollHeight}px`;
  }, [value]);
  return (
    <textarea
      ref={ref}
      rows={minRows}
      className={`ta ${className}`}
      style={{ resize: "none", overflow: "hidden" }}
      value={value}
      placeholder={placeholder}
      onChange={(event) => onChange(event.target.value)}
    />
  );
}

function ReviewFormImpl(
  {
    review, onChange, onSave, saving, loading = false, versionRevision = 0, msg, hasNext = false, blockedActions = [],
    stopOrderConfirmed, onToggleStopOrderConfirm,
  }: Props,
  ref: React.ForwardedRef<ReviewFormHandle>,
) {
  const [versionReason, setVersionReason] = useState("");
  const [versions, setVersions] = useState<ReviewVersion[]>([]);
  // 本地草稿：输入先落本地，再防抖上抛，避免每敲一个字整页重渲
  const [draft, setDraft] = useState<Review>(review);
  const draftRef = useRef<Review>(review);
  const emittedRef = useRef<Review | null>(null);
  const debounceRef = useRef<number | null>(null);
  // 快捷结论标签自动拼出的那句复盘，用于判断当前文案是否仍可被自动重拼
  const summaryAutoRef = useRef<string>("");
  const hasNotesContent = Boolean(
    (review.quick_summary || "").trim()
    || (review.mistake_tags || "").trim()
    || (review.execution_plan || "").trim(),
  );
  const [notesOpen, setNotesOpen] = useState(hasNotesContent);
  useEffect(() => {
    setVersionReason("");
    summaryAutoRef.current = "";
    setNotesOpen(Boolean(
      (review.quick_summary || "").trim()
      || (review.mistake_tags || "").trim()
      || (review.execution_plan || "").trim(),
    ));
  }, [draft.id, draft.symbol, draft.review_date, review.quick_summary, review.mistake_tags, review.execution_plan]);
  useEffect(() => {
    if (!draft.id) {
      setVersions([]);
      return;
    }
    void listReviewVersions(draft.id).then(setVersions).catch(() => setVersions([]));
    // versionRevision：同一条记录保存出新版本时 id 不变，靠它重拉列表
  }, [draft.id, versionRevision]);
  useEffect(() => {
    // 父级外部更新（换股/载入草稿/保存返回）时重置本地草稿；自己防抖上抛的对象则跳过
    if (review === emittedRef.current) return;
    if (debounceRef.current != null) {
      window.clearTimeout(debounceRef.current);
      debounceRef.current = null;
    }
    draftRef.current = review;
    setDraft(review);
  }, [review]);
  useEffect(() => () => {
    if (debounceRef.current != null) window.clearTimeout(debounceRef.current);
  }, []);

  const emitChange = (next: Review) => {
    draftRef.current = next;
    setDraft(next);
    if (debounceRef.current != null) window.clearTimeout(debounceRef.current);
    debounceRef.current = window.setTimeout(() => {
      debounceRef.current = null;
      emittedRef.current = draftRef.current;
      onChange(draftRef.current);
    }, DRAFT_DEBOUNCE_MS);
  };

  const flushDraft = () => {
    if (debounceRef.current != null) {
      window.clearTimeout(debounceRef.current);
      debounceRef.current = null;
    }
    emittedRef.current = draftRef.current;
    onChange(draftRef.current);
    return draftRef.current;
  };

  const update = (patch: Partial<Review>, autoCalculateR = true) => {
    const next = { ...draftRef.current, ...patch };
    if (autoCalculateR && next.position_status === "exited") {
      const resultR = calculateResultR(next);
      if (resultR != null) next.result_r = resultR;
    }
    emitChange(next);
  };
  const set = <K extends keyof Review>(key: K, value: Review[K]) => update({ [key]: value } as Partial<Review>);
  // 外部写入统一入口（联审 M2）：合并进本地草稿后立即 flush 上抛，
  // 不经过父 state 回灌——防抖窗口内用户刚输入的内容不会丢
  useImperativeHandle(ref, () => ({
    applyPatch: (patch: Partial<Review>) => {
      update(patch);
      flushDraft();
    },
  }));
  const setStatus = (status: Review["position_status"]) => {
    // 读 draftRef 而非渲染闭包的 draft：300ms 防抖窗口内切状态时，
    // 闭包值是旧的，会覆盖用户刚输入的字段（如退出日期）
    const now = draftRef.current;
    update({
      position_status: status,
      ...(status === "exited" ? {
        exit_date: now.exit_date || now.review_date,
        next_action: "sell" as const,
      } : status === "watch" ? { next_action: "observe" as const } : {}),
    });
  };
  const selectedMistakes = (draft.mistake_tags || "")
    .split(",")
    .map((item) => item.trim())
    .filter(Boolean);
  const isHolding = draft.position_status === "holding";

  const handleSummaryChange = (value: string) => {
    // 用户手动改写后，快捷标签不再自动覆盖这句话
    if (value !== summaryAutoRef.current) summaryAutoRef.current = "";
    set("quick_summary", value);
  };

  const toggleMistake = (mistake: string) => {
    const next = selectedMistakes.includes(mistake)
      ? selectedMistakes.filter((item) => item !== mistake)
      : [...selectedMistakes, mistake];
    set("mistake_tags", next.join(","));
    // 一句话复盘为空或仍是我们上次自动拼出的内容时，随标签自动重拼
    const current = draftRef.current.quick_summary || "";
    if (!current || current === summaryAutoRef.current) {
      const auto = next.length ? `今天最大错误：${next.join("、")}` : "";
      summaryAutoRef.current = auto;
      set("quick_summary", auto);
    }
  };

  const canSubmit = !(saving || loading || !draft.symbol || Boolean(draft.id && !versionReason.trim()) || blockedActions.includes(draft.next_action || "observe"));
  const handleFormKeyDown = (event: React.KeyboardEvent<HTMLElement>) => {
    if ((event.metaKey || event.ctrlKey) && event.key === "Enter" && canSubmit) {
      event.preventDefault();
      const latest = flushDraft();
      onSave(versionReason.trim(), latest);
    }
  };

  return (
    <section className="tool-panel p-0 overflow-hidden" onKeyDown={handleFormKeyDown}>
      <header className="panel-header">
        <div>

          <h2 className="section-title mt-1">今日判断</h2>
        </div>
        <div className="segmented" aria-label="持仓状态">
          {STATUS.map((item) => (
            <button
              key={item.value}
              type="button"
              className={draft.position_status === item.value ? "active" : ""}
              onClick={() => setStatus(item.value)}
            >
              {item.label}
            </button>
          ))}
        </div>
      </header>

      {isHolding && (
        <div className="panel-section holding-section">
          <div className="flex items-center justify-between gap-2 mb-2.5">
            <div className="subhead m-0">持仓硬风控四件套</div>
            {onToggleStopOrderConfirm && (draft.stop_price || draft.initial_stop_price) ? (
              <button
                type="button"
                className={`stop-order-state ${stopOrderConfirmed ? "confirmed" : "pending"}`}
                onClick={onToggleStopOrderConfirm}
              >
                {stopOrderConfirmed ? "✓ 条件单已确认" : "确认券商条件单"}
              </button>
            ) : null}
          </div>
          {/* 2026-12-09 Wave 0+1：修复原 1+3 错位网格，外提服务端强校验字段「入场日期」组成整齐 2×2 */}
          <div className="grid grid-cols-2 gap-3">
            <NumberField label="当前防守价" value={draft.stop_price} min={0} onChange={(value) => set("stop_price", value)} />
            <NumberField label="平均成本" value={draft.holding_cost} min={0} onChange={(value) => set("holding_cost", value)} />
            <NumberField label="当前单票仓位" value={draft.current_position} suffix="%" step="1" min={0} max={100} onChange={(value) => set("current_position", value)} />
            <label className="field">
              <span>入场日期（时间止损必填）</span>
              <input
                className="input w-full font-mono"
                type="date"
                max={draft.review_date}
                value={draft.entry_date || ""}
                onChange={(event) => set("entry_date", event.target.value)}
              />
            </label>
          </div>
          <div className="field mt-3">
            <span>买入理由还成立吗</span>
            <div className="segmented w-full" aria-label="买入理由状态">
              {LOGIC_STATUS.map((item) => (
                <button
                  type="button"
                  key={item.value}
                  className={(draft.logic_status || "valid") === item.value ? `active ${item.value === "invalid" ? "danger" : ""}` : ""}
                  onClick={() => set("logic_status", item.value)}
                >
                  {item.label}
                </button>
              ))}
            </div>
          </div>
          <details className="compact-details mt-3">
            <summary><span>持仓高级参数（初始止损 / 持有上限 / 风险预算）</span><strong>展开</strong></summary>
            <div className="grid grid-cols-2 lg:grid-cols-3 gap-3 pt-3">
              <NumberField label="初始止损" value={draft.initial_stop_price} min={0} onChange={(value) => set("initial_stop_price", value)} />
              <NumberField label="持有上限" value={draft.max_holding_days ?? 2} suffix="日" step="1" min={1} max={20} onChange={(value) => set("max_holding_days", value ?? 2)} />
              <NumberField label="单笔风险预算" value={draft.risk_budget_pct ?? 0.5} suffix="%" step="0.1" min={0.1} max={5} onChange={(value) => set("risk_budget_pct", value ?? 0.5)} />
              <NumberField label="单票满仓金额" value={draft.position_unit_amount ?? 100000} suffix="元" step="10000" min={10000} onChange={(value) => set("position_unit_amount", value)} />
              <NumberField label="持股数量" value={draft.holding_shares} suffix="股" step="1" min={0} onChange={(value) => set("holding_shares", value)} />
              <label className="field">
                <span>交易模式</span>
                <select className="input w-full" value={draft.setup_type || ""} onChange={(event) => set("setup_type", event.target.value)}>
                  <option value="">请选择</option>
                  {SETUP_TYPES.map((item) => <option key={item}>{item}</option>)}
                </select>
              </label>
            </div>
            <p className="field-help mt-3">按单票满仓金额计算：默认10万元=100%，50%=投入5万元，与账户总资产占比无关。</p>
          </details>
        </div>
      )}

      {draft.position_status === "exited" && (
        <div className="panel-section exit-section">
          <div className="subhead">退出结算</div>
          <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
            <NumberField label="平均成本" value={draft.holding_cost} min={0} onChange={(value) => set("holding_cost", value)} />
            <NumberField label="初始止损" value={draft.initial_stop_price} min={0} onChange={(value) => set("initial_stop_price", value)} />
            <label className="field">
              <span>卖出日期</span>
              <input className="input w-full" type="date" value={draft.exit_date || ""} onChange={(event) => set("exit_date", event.target.value)} />
            </label>
            <NumberField label="卖出均价" value={draft.exit_price} min={0} onChange={(value) => set("exit_price", value)} />
            <label className="field">
              <span>退出原因</span>
              <select className="input w-full" value={draft.exit_reason || ""} onChange={(event) => set("exit_reason", event.target.value as Review["exit_reason"])}>
                <option value="">请选择</option>
                {EXIT_REASONS.map((item) => <option key={item.value} value={item.value}>{item.label}</option>)}
              </select>
            </label>
            <NumberField label="结果 R（单笔结算）" value={draft.result_r} suffix="R" step="0.1" onChange={(value) => update({ result_r: value }, false)} />
          </div>
          <p className="field-help mt-3">填写平均成本、初始止损和卖出均价后自动计算；保存后保留在复盘库记录中。</p>
        </div>
      )}

      <div className="panel-section">
        <div className="subhead">明日动作与买入条件</div>
        <div className="grid grid-cols-1 gap-3">
          <div className="field">
            <span>明日动作（被风控锁定的不可选）</span>
            <div className="segmented w-full flex-wrap" aria-label="明日动作">
              {NEXT_ACTIONS.map((item) => {
                const blocked = blockedActions?.includes(item.value);
                return (
                  <button
                    key={item.value}
                    type="button"
                    className={`${(draft.next_action || "observe") === item.value ? "active" : ""}${blocked ? " is-blocked" : ""}`}
                    disabled={blocked}
                    title={blocked ? "当前风控参数下该动作被禁止" : undefined}
                    onClick={() => set("next_action", item.value)}
                  >
                    {item.label}
                  </button>
                );
              })}
            </div>
          </div>
          {!isHolding && (
            <div className="field">
              <span>买入理由还成立吗（观察/已了结票）</span>
              <div className="segmented w-full" aria-label="买入理由状态">
                {LOGIC_STATUS.map((item) => (
                  <button
                    type="button"
                    key={item.value}
                    className={(draft.logic_status || "valid") === item.value ? `active ${item.value === "invalid" ? "danger" : ""}` : ""}
                    onClick={() => set("logic_status", item.value)}
                  >
                    {item.label}
                  </button>
                ))}
              </div>
            </div>
          )}
        </div>
        {(draft.next_action === "buy" || draft.next_action === "add") && (
          <div className="grid grid-cols-2 lg:grid-cols-4 gap-3 mt-3">
            <NumberField label="触发价" value={draft.trigger_price} min={0} onChange={(value) => set("trigger_price", value)} />
            <NumberField label="防守价（止损）" value={draft.stop_price} min={0} onChange={(value) => set("stop_price", value)} />
            <NumberField label="计划仓位" value={draft.planned_position} suffix="%" step="5" min={0} max={100} onChange={(value) => set("planned_position", value)} />
            <NumberField label="目标价" value={draft.target_price} min={0} onChange={(value) => set("target_price", value)} />
            <label className="field col-span-2 lg:col-span-4">
              <span>触发条件（买什么信号才动手）</span>
              <input
                className="input w-full"
                value={draft.trigger_condition || ""}
                onChange={(event) => set("trigger_condition", event.target.value)}
                placeholder="例如：放量突破平台且板块资金进前3"
              />
            </label>
          </div>
        )}
      </div>

      {/* 2026-12-09 Wave 1 分层极速表单：复盘笔记与明日预案默认收折（有内容自动展开），10 秒极速过堂 */}
      <div className="panel-section trade-card-section">
        <details
          className="compact-details rv-notes-details"
          open={notesOpen}
          onToggle={(event) => setNotesOpen((event.currentTarget as HTMLDetailsElement).open)}
        >
          <summary>
            <span>复盘笔记与明日预案（一句话 / 错题标签 / 场景预案）</span>
            <strong>{notesOpen ? "收起" : hasNotesContent ? "已有内容 · 展开" : "可选展开"}</strong>
          </summary>

          <div className="pt-3 space-y-4">
            <label className="field">
              <span>一句话复盘</span>
              <AutoGrowTextarea
                value={draft.quick_summary || ""}
                onChange={handleSummaryChange}
                placeholder="例如：追高后又盲目补仓，买入理由已经失效"
              />
            </label>

            <div>
              <span className="block text-xs text-gray-500 mb-1.5">错在哪（可多选，选中自动拼入一句话）</span>
              <div className="flex flex-wrap gap-2">
                {MISTAKES.map((mistake) => (
                  <button
                    type="button"
                    key={mistake}
                    className={`tag-choice ${selectedMistakes.includes(mistake) ? "active" : ""}`}
                    onClick={() => toggleMistake(mistake)}
                  >
                    {mistake}
                  </button>
                ))}
              </div>
            </div>

            <div className="plan-journal">
              <div className="plan-journal-heading">
                <div>
                  <h3>明日预案与当前想法</h3>
                </div>
                <span>{draft.review_date}</span>
              </div>
              {(() => {
                const fields = parsePlan(draft.execution_plan || "");
                const updateScene = (idx: number, value: string) => {
                  const next = { ...fields, [idx]: value };
                  set("execution_plan", serializePlan(next));
                };
                // 空场景行自动隐藏；始终保留第一个未填行作为可填写入口
                const sceneRows: { kind: "filled" | "ghost"; label: string; idx: number }[] = [];
                let ghostShown = false;
                SCENE_LABELS.forEach((label, i) => {
                  const idx = i + 1;
                  if ((fields[idx] || "").trim()) {
                    sceneRows.push({ kind: "filled", label, idx });
                  } else if (!ghostShown) {
                    sceneRows.push({ kind: "ghost", label, idx });
                    ghostShown = true;
                  }
                });
                return (
                  <>
                    <div className="mt-3">
                      <span className="block text-xs text-gray-500 mb-1.5">当前想法</span>
                      <AutoGrowTextarea
                        value={fields[0] || ""}
                        onChange={(value) => updateScene(0, value)}
                        placeholder="对这只票现在的整体判断，不限字数"
                      />
                    </div>
                    <div className="mt-3 space-y-2">
                      {sceneRows.map((row) => (
                        <div key={row.idx} className={`plan-scene-row ${row.kind === "ghost" ? "opacity-60" : ""}`}>
                          <span className="plan-scene-label">{row.label}</span>
                          <input
                            className="input flex-1"
                            value={fields[row.idx] || ""}
                            placeholder={row.kind === "ghost" ? "填写后显示此行" : ""}
                            onChange={(e) => updateScene(row.idx, e.target.value)}
                          />
                        </div>
                      ))}
                    </div>
                  </>
                );
              })()}
            </div>
          </div>
        </details>
      </div>

      {draft.id && (
        <div className="version-reason-bar">
          <div>
            <b>保存为新决策版本</b>
            <span>点选快捷理由或手动补充，旧版本不会被覆盖。</span>
            <div className="rv-quick-reasons" aria-label="快捷版本理由">
              {QUICK_VERSION_REASONS.map((reason) => (
                <button
                  key={reason}
                  type="button"
                  className={`rv-quick-reason-chip${versionReason === reason ? " is-active" : ""}`}
                  onClick={() => setVersionReason(reason)}
                >
                  {reason}
                </button>
              ))}
            </div>
          </div>
          <input
            className="input"
            value={versionReason}
            maxLength={200}
            onChange={(event) => setVersionReason(event.target.value)}
            placeholder="例如：板块资金转弱，下调目标仓位"
          />
        </div>
      )}

      {draft.id && versions.length > 0 && (
        <details className="version-history">
          <summary><span>决策版本</span><strong>v{versions[0].version_no} · 共 {versions.length} 个</strong></summary>
          <div className="version-history-list">
            {versions.map((version) => (
              <div
                className="version-history-row"
                key={version.id}
                title={version.changed_fields.length
                  ? version.changed_fields.map((field) => {
                      const value = (version.snapshot as unknown as Record<string, unknown>)[field];
                      return `${field}: ${value == null ? "（空）" : String(value)}`;
                    }).join("\n")
                  : "历史基线（首次存档时的完整快照）"}
              >
                <b>v{version.version_no}</b>
                <span>{version.reason || "更新复盘"}</span>
                <small>
                  {version.created_at}
                  {version.changed_fields.length > 0 ? ` · ${version.changed_fields.length} 项变化（${version.changed_fields.slice(0, 4).join("、")}${version.changed_fields.length > 4 ? "…" : ""}，悬浮看值）` : " · 历史基线"}
                </small>
              </div>
            ))}
          </div>
        </details>
      )}

      <footer className="panel-footer">
        <span className={`text-xs ${blockedActions.includes(draft.next_action || "observe") ? "text-red-700 font-semibold" : "text-gray-500"}`}>
          {blockedActions.includes(draft.next_action || "observe") ? "当前动作已被风控锁定，请修正参数或选择减仓/清仓" : "保存只记录合规动作（⌘/Ctrl+Enter 快捷保存）"}
        </span>
        <div className="flex items-center gap-3">
          {msg && <span className="text-sm text-emerald-700">{msg}</span>}
          <button
            className="btn"
            onClick={() => {
              const latest = flushDraft();
              onSave(versionReason.trim(), latest);
            }}
            disabled={saving || loading || !draft.symbol || Boolean(draft.id && !versionReason.trim()) || blockedActions.includes(draft.next_action || "observe")}
            title={loading ? "正在加载该标的的复盘数据，完成后才能保存" : "快捷键 ⌘/Ctrl + Enter"}
          >
            {saving ? "保存中..." : loading ? "数据加载中..." : draft.id ? "保存新版本" : hasNext ? "保存并下一只" : "保存复盘"}
          </button>
        </div>
      </footer>
    </section>
  );
}

const ReviewForm = forwardRef<ReviewFormHandle, Props>(ReviewFormImpl);

export default ReviewForm;
