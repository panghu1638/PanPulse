"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { X } from "lucide-react";

import {
  createWatchlistRule,
  deleteWatchlistRule,
  getWatchlistRules,
  updateWatchlistRule,
} from "@/lib/api";
import type {
  WatchRule,
  WatchRuleDirection,
  WatchRuleInput,
  WatchRuleKind,
  WatchRuleMetric,
  WatchRuleNoiseMode,
  WatchRuleOperator,
  WatchRuleSeverity,
  WatchRow,
} from "@/types";

const METRIC_LABELS: Array<{ value: WatchRuleMetric; label: string }> = [
  { value: "price", label: "现价" },
  { value: "pct_chg", label: "涨幅%" },
  { value: "volume_ratio", label: "量比" },
  { value: "speed_5m", label: "5分钟涨速%" },
  { value: "commit_ratio", label: "委比%" },
  { value: "excess", label: "板块超额pp" },
  { value: "main_delta_1m", label: "主力1分钟增量(元)" },
  { value: "main_delta_5m", label: "主力5分钟增量(元)" },
  { value: "main_net_pct", label: "主力净占比%" },
  { value: "seal_shrink_pct", label: "封单缩水%" },
];

const PATTERN_LABELS: Record<string, string> = {
  seal_up: "封板",
  zha_ban: "炸板回落",
  seal_down: "跌停",
  seal_decay: "封单衰减",
  surge: "急拉",
  dive: "跳水",
};

const SESSION_LABELS: Array<[string, string]> = [
  ["morning", "上午连续竞价"],
  ["afternoon", "下午连续竞价"],
  ["auction", "集合竞价"],
  ["transition", "竞价定型"],
  ["closing", "尾盘集合"],
];

const REGIMES = ["大跌", "弱势", "震荡", "普涨"];
const SEVERITY_LABELS: Record<WatchRuleSeverity, string> = {
  info: "信息",
  important: "重要",
  urgent: "紧急",
};
const DIRECTION_LABELS: Record<WatchRuleDirection, string> = {
  up: "向上",
  down: "向下",
  warn: "警示",
};
const NOISE_LABELS: Record<WatchRuleNoiseMode, string> = {
  first: "当日首响",
  rearm: "出带后再响",
  repeat: "冷却重复",
};

type RuleForm = {
  name: string;
  kind: WatchRuleKind;
  metric: WatchRuleMetric;
  op: WatchRuleOperator;
  value: string;
  pattern: string;
  severity: WatchRuleSeverity;
  direction: WatchRuleDirection;
  noise_mode: WatchRuleNoiseMode;
  cooldown_s: string;
  sensitivity: string;
  sessions: string[];
  allRegimes: boolean;
  regimes: string[];
};

const emptyForm: RuleForm = {
  name: "",
  kind: "threshold",
  metric: "pct_chg",
  op: ">=",
  value: "",
  pattern: "surge",
  severity: "important",
  direction: "up",
  noise_mode: "first",
  cooldown_s: "300",
  sensitivity: "0",
  sessions: ["morning", "afternoon"],
  allRegimes: true,
  regimes: [],
};

function formOf(rule: WatchRule): RuleForm {
  return {
    name: rule.name,
    kind: rule.kind,
    metric: rule.metric ?? "pct_chg",
    op: rule.op ?? ">=",
    value: rule.value == null ? "" : String(rule.value),
    pattern: rule.pattern ?? "surge",
    severity: rule.severity,
    direction: rule.direction,
    noise_mode: rule.noise_mode,
    cooldown_s: String(rule.cooldown_s),
    sensitivity: String(rule.sensitivity),
    sessions: rule.sessions ?? ["morning", "afternoon"],
    allRegimes: rule.regimes == null,
    regimes: rule.regimes ?? [],
  };
}

function conditionOf(rule: WatchRule): string {
  if (rule.kind === "pattern") return `形态：${PATTERN_LABELS[rule.pattern ?? ""] ?? rule.pattern ?? "--"}`;
  const metric = METRIC_LABELS.find((item) => item.value === rule.metric)?.label ?? rule.metric ?? "--";
  return `${metric} ${rule.op ?? "--"} ${rule.value ?? "--"}`;
}

export default function WatchRulesPanel({
  stock,
  onClose,
  onSaved,
}: {
  stock: WatchRow;
  onClose: () => void;
  onSaved: () => void | Promise<void>;
}) {
  const [rules, setRules] = useState<WatchRule[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [form, setForm] = useState<RuleForm>(emptyForm);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [formError, setFormError] = useState("");

  const loadRules = useCallback(async () => {
    setLoading(true);
    try {
      setRules(await getWatchlistRules(stock.code));
      setError("");
    } catch (loadError) {
      setError((loadError as Error).message || "规则列表暂不可用");
    } finally {
      setLoading(false);
    }
  }, [stock.code]);

  useEffect(() => {
    let alive = true;
    setLoading(true);
    getWatchlistRules(stock.code)
      .then((result) => {
        if (!alive) return;
        setRules(result);
        setError("");
      })
      .catch((loadError: Error) => {
        if (!alive) return;
        setError(loadError?.message || "规则列表暂不可用");
      })
      .finally(() => {
        if (alive) setLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [stock.code]);

  useEffect(() => {
    const onKeydown = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    document.addEventListener("keydown", onKeydown);
    return () => document.removeEventListener("keydown", onKeydown);
  }, [onClose]);

  const patchForm = useCallback((patch: Partial<RuleForm>) => {
    setForm((current) => ({ ...current, ...patch }));
    setFormError("");
  }, []);

  const startCreate = useCallback(() => {
    setEditingId(null);
    setForm({
      ...emptyForm,
      name: "",
      metric: typeof stock.pct_chg === "number" ? "pct_chg" : "price",
    });
    setFormError("");
  }, [stock.pct_chg]);

  const startEdit = useCallback((rule: WatchRule) => {
    setEditingId(rule.id);
    setForm(formOf(rule));
    setFormError("");
  }, []);

  const submit = useCallback(async () => {
    if (busy) return;
    const value = Number(form.value);
    const cooldown = Number(form.cooldown_s);
    const sensitivity = Number(form.sensitivity);
    if (!form.name.trim()) {
      setFormError("规则名不能为空");
      return;
    }
    if (form.kind !== "pattern" && (!Number.isFinite(value) || form.value === "")) {
      setFormError("阈值必须是有限数字");
      return;
    }
    if (!Number.isInteger(cooldown) || cooldown <= 0) {
      setFormError("冷却秒必须是正整数");
      return;
    }
    if (!Number.isFinite(sensitivity) || sensitivity < 0) {
      setFormError("灵敏度滞回带不能为负数");
      return;
    }
    if (!form.allRegimes && form.regimes.length === 0) {
      setFormError("行情档白名单不能为空；如需全档请选择“全行情档”");
      return;
    }
    if (form.sessions.length === 0) {
      setFormError("至少选择一个生效时段");
      return;
    }

    const enabled = rules.find((rule) => rule.id === editingId)?.enabled ?? 1;
    const input: WatchRuleInput = {
      code: stock.code,
      kind: form.kind,
      name: form.name.trim(),
      severity: form.severity,
      direction: form.direction,
      metric: form.kind === "pattern" ? null : form.kind === "price_line" ? "price" : form.metric,
      op: form.kind === "pattern" ? null : form.op,
      value: form.kind === "pattern" ? null : value,
      pattern: form.kind === "pattern" ? form.pattern : null,
      regimes: form.allRegimes ? null : form.regimes,
      sessions: form.sessions,
      noise_mode: form.noise_mode,
      cooldown_s: cooldown,
      sensitivity: form.kind === "pattern" ? 0 : sensitivity,
      enabled,
    };

    setBusy(true);
    try {
      if (editingId) await updateWatchlistRule(editingId, input);
      else await createWatchlistRule(input);
      await loadRules();
      await onSaved();
      setEditingId(null);
      setForm(emptyForm);
      setFormError("");
    } catch (saveError) {
      setFormError((saveError as Error).message || "规则保存失败");
    } finally {
      setBusy(false);
    }
  }, [busy, editingId, form, loadRules, onSaved, rules, stock.code]);

  const toggleEnabled = useCallback(async (rule: WatchRule) => {
    if (busy) return;
    setBusy(true);
    try {
      await updateWatchlistRule(rule.id, { enabled: rule.enabled === 1 ? 0 : 1 });
      await loadRules();
      await onSaved();
    } catch (saveError) {
      setError((saveError as Error).message || "规则启停失败");
    } finally {
      setBusy(false);
    }
  }, [busy, loadRules, onSaved]);

  const removeRule = useCallback(async (rule: WatchRule) => {
    if (busy) return;
    setBusy(true);
    try {
      await deleteWatchlistRule(rule.id);
      if (editingId === rule.id) {
        setEditingId(null);
        setForm(emptyForm);
      }
      await loadRules();
      await onSaved();
    } catch (saveError) {
      setError((saveError as Error).message || "规则删除失败");
    } finally {
      setBusy(false);
    }
  }, [busy, editingId, loadRules, onSaved]);

  const kindLabel = useMemo(
    () => ({ price_line: "价格线", threshold: "阈值", pattern: "形态" })[form.kind],
    [form.kind],
  );

  return (
    <div className="drill-mask watch-rules-mask" onClick={onClose} role="presentation">
      <aside
        className="drill-drawer watch-rules-drawer"
        onClick={(event) => event.stopPropagation()}
        role="dialog"
        aria-modal={true}
        aria-label={`${stock.name}盯单规则`}
      >
        <div className="drill-head">
          <div>
            <h2>{stock.name} · 盯单规则</h2>
            <small>{stock.code} · 列表只在打开/保存后读取，不新增轮询</small>
          </div>
          <button type="button" className="drill-close" onClick={onClose} aria-label="关闭规则面板">
            <X aria-hidden="true" />
          </button>
        </div>

        <div className="watch-rules-body">
          <section className="watch-rules-list" aria-label="规则列表">
            <header>
              <b>已有规则</b>
              <button type="button" onClick={startCreate} disabled={busy}>新增规则</button>
            </header>
            {loading ? (
              <p className="watch-rules-empty">规则读取中…</p>
            ) : error ? (
              <p className="watch-rules-empty is-error">{error}</p>
            ) : rules.length === 0 ? (
              <p className="watch-rules-empty">暂无规则。可从下方新增价格线、阈值或形态引用。</p>
            ) : (
              rules.map((rule) => (
                <article key={rule.id} className={`watch-rule-item${rule.enabled ? " is-on" : ""}`}>
                  <div>
                    <strong>{rule.name}</strong>
                    <span>{conditionOf(rule)}</span>
                    <small>
                      {SEVERITY_LABELS[rule.severity]} · {DIRECTION_LABELS[rule.direction]} · {NOISE_LABELS[rule.noise_mode]} · 冷却{rule.cooldown_s}s
                      {rule.origin === "review_sync" ? " · 复盘同步" : ""}
                      {rule.enabled ? "" : " · 已停用"}
                    </small>
                  </div>
                  <div>
                    <button type="button" onClick={() => void toggleEnabled(rule)} disabled={busy}>
                      {rule.enabled ? "停用" : "启用"}
                    </button>
                    <button type="button" onClick={() => startEdit(rule)} disabled={busy}>编辑</button>
                    <button type="button" onClick={() => void removeRule(rule)} disabled={busy}>删除</button>
                  </div>
                </article>
              ))
            )}
          </section>

          <section className="watch-rule-form" aria-label={editingId ? "编辑规则" : "新增规则"}>
            <header>
              <b>{editingId ? "编辑规则" : "新增规则"}</b>
              <span>{kindLabel}</span>
            </header>
            <div className="watch-rule-fields">
              <label>
                规则名
                <input value={form.name} onChange={(event) => patchForm({ name: event.target.value })} placeholder="破止损 / 量比≥3" />
              </label>
              <label>
                类型
                <select
                  value={form.kind}
                  onChange={(event) => {
                    const kind = event.target.value as WatchRuleKind;
                    patchForm({
                      kind,
                      metric: kind === "price_line" ? "price" : form.metric,
                      op: kind === "price_line" ? "<=" : form.op,
                    });
                  }}
                >
                  <option value="price_line">价格线</option>
                  <option value="threshold">指标阈值</option>
                  <option value="pattern">既有形态</option>
                </select>
              </label>

              {form.kind === "pattern" ? (
                <label>
                  形态
                  <select value={form.pattern} onChange={(event) => patchForm({ pattern: event.target.value })}>
                    {Object.entries(PATTERN_LABELS).map(([value, label]) => (
                      <option key={value} value={value}>{label}</option>
                    ))}
                  </select>
                </label>
              ) : (
                <>
                  {form.kind === "threshold" && (
                    <label>
                      指标
                      <select value={form.metric} onChange={(event) => patchForm({ metric: event.target.value as WatchRuleMetric })}>
                        {METRIC_LABELS.filter((item) => item.value !== "price").map((item) => (
                          <option key={item.value} value={item.value}>{item.label}</option>
                        ))}
                      </select>
                    </label>
                  )}
                  <label>
                    算子
                    <select value={form.op} onChange={(event) => patchForm({ op: event.target.value as WatchRuleOperator })}>
                      <option value={">="}>≥</option>
                      <option value={"<="}>≤</option>
                    </select>
                  </label>
                  <label>
                    阈值
                    <input value={form.value} onChange={(event) => patchForm({ value: event.target.value })} inputMode="decimal" />
                  </label>
                  <label>
                    灵敏度滞回带
                    <input value={form.sensitivity} onChange={(event) => patchForm({ sensitivity: event.target.value })} inputMode="decimal" />
                  </label>
                </>
              )}

              <label>
                级别
                <select value={form.severity} onChange={(event) => patchForm({ severity: event.target.value as WatchRuleSeverity })}>
                  <option value="info">信息（不出声）</option>
                  <option value="important">重要（轻音）</option>
                  <option value="urgent">紧急（攻/防音）</option>
                </select>
              </label>
              <label>
                方向
                <select value={form.direction} onChange={(event) => patchForm({ direction: event.target.value as WatchRuleDirection })}>
                  <option value="up">向上</option>
                  <option value="down">向下</option>
                  <option value="warn">警示</option>
                </select>
              </label>
              <label>
                防噪音
                <select value={form.noise_mode} onChange={(event) => patchForm({ noise_mode: event.target.value as WatchRuleNoiseMode })}>
                  <option value="first">当日首响</option>
                  <option value="rearm">出带后再响</option>
                  <option value="repeat">冷却重复</option>
                </select>
              </label>
              <label>
                冷却秒
                <input value={form.cooldown_s} onChange={(event) => patchForm({ cooldown_s: event.target.value })} inputMode="numeric" />
              </label>
            </div>

            <fieldset>
              <legend>生效时段</legend>
              {SESSION_LABELS.map(([value, label]) => (
                <label key={value} className="watch-check">
                  <input
                    type="checkbox"
                    checked={form.sessions.includes(value)}
                    onChange={(event) => {
                      const next = event.target.checked
                        ? [...form.sessions, value]
                        : form.sessions.filter((item) => item !== value);
                      patchForm({ sessions: next });
                    }}
                  />
                  {label}
                </label>
              ))}
            </fieldset>

            <fieldset>
              <legend>行情档</legend>
              <label className="watch-check">
                <input
                  type="checkbox"
                  checked={form.allRegimes}
                  onChange={(event) => patchForm({ allRegimes: event.target.checked, regimes: event.target.checked ? [] : form.regimes })}
                />
                全行情档
              </label>
              {REGIMES.map((regime) => (
                <label key={regime} className="watch-check">
                  <input
                    type="checkbox"
                    disabled={form.allRegimes}
                    checked={!form.allRegimes && form.regimes.includes(regime)}
                    onChange={(event) => {
                      const next = event.target.checked
                        ? [...form.regimes, regime]
                        : form.regimes.filter((item) => item !== regime);
                      patchForm({ regimes: next });
                    }}
                  />
                  {regime}
                </label>
              ))}
            </fieldset>

            {formError && <p className="watch-rules-error" role="alert">{formError}</p>}
            <footer>
              <button type="button" className="btn btn-light" onClick={() => void submit()} disabled={busy}>
                {busy ? "保存中" : editingId ? "保存修改" : "新增规则"}
              </button>
              {editingId && (
                <button type="button" className="btn btn-light" onClick={startCreate} disabled={busy}>
                  取消编辑
                </button>
              )}
            </footer>
          </section>
        </div>
      </aside>
    </div>
  );
}
