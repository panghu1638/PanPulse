"use client";

import { useCallback, useEffect, useState, type ReactNode } from "react";
import { RefreshCw, X } from "lucide-react";

import { getPositionVerdictStats, getReview, getWatchHealth, saveReview } from "@/lib/api";
import type {
  PositionConclusion,
  PositionVerdictStats,
  WatchHealth,
  WatchHealthHolding,
  WatchHealthLayer,
  WatchRow,
} from "@/types";

import {
  buildExitReview,
  buildHoldingReview,
  holdingFormDefaults,
  isTimeStopHit,
  validateHoldingForm,
  type HoldingForm,
} from "./holdingEntry";

import { fmtPct, fmtYi, tone } from "./watchFormat";
import {
  LOGIC_STATUS_LABELS,
  conclusionVotesText,
  flowDayRows,
  holdingDaysText,
  layerMissingText,
  positionStatsText,
  sentimentText,
  verdictText,
} from "./watchHealth";

/** 体检面板（2026-11-10 P1）：五层证据只摆事实，不下结论；打开时读一次，手动刷新，不轮询。 */
export default function WatchHealthPanel({ stock, onClose }: { stock: WatchRow; onClose: () => void }) {
  const [health, setHealth] = useState<WatchHealth | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [stats, setStats] = useState<PositionVerdictStats | null>(null);

  useEffect(() => {
    let alive = true;
    getPositionVerdictStats()
      .then((result) => { if (alive) setStats(result); })
      .catch(() => { if (alive) setStats(null); });
    return () => { alive = false; };
  }, []);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      setHealth(await getWatchHealth(stock.code));
      setError("");
    } catch (loadError) {
      setError((loadError as Error).message || "体检面板暂不可用");
    } finally {
      setLoading(false);
    }
  }, [stock.code]);

  useEffect(() => {
    void load();
  }, [load]);

  useEffect(() => {
    const onKeydown = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    document.addEventListener("keydown", onKeydown);
    return () => document.removeEventListener("keydown", onKeydown);
  }, [onClose]);

  return (
    <div className="drill-mask" onClick={onClose} role="presentation">
      <aside
        className="drill-drawer watch-health-drawer"
        onClick={(event) => event.stopPropagation()}
        role="dialog"
        aria-modal={true}
        aria-label={`${stock.name}体检`}
      >
        <div className="drill-head">
          <div>
            <h2>{stock.name} · 体检</h2>
            <small>{stock.code} · 只摆证据不下结论{health ? ` · ${health.generated_at.slice(11, 16)} 读取` : ""}</small>
          </div>
          <div className="watch-health-actions">
            <button type="button" className="drill-close" onClick={() => void load()} disabled={loading} aria-label="刷新体检">
              <RefreshCw aria-hidden="true" />
            </button>
            <button type="button" className="drill-close" onClick={onClose} aria-label="关闭体检面板">
              <X aria-hidden="true" />
            </button>
          </div>
        </div>

        <div className="watch-health-body">
          {loading && !health ? (
            <p className="watch-health-empty">体检读取中…</p>
          ) : error && !health ? (
            <p className="watch-health-empty is-error">{error}</p>
          ) : health ? (
            <>
              {health.conclusion && <ConclusionBanner conclusion={health.conclusion} stats={stats} />}
              <Section title="持仓与纪律" layer={health.holding}>
                {(h) => (
                  <>
                    {h.held ? (
                      <>
                        <Item k="成本 / 现价">{h.cost ?? "--"} / {h.price ?? "--"}</Item>
                        <Item k="浮动盈亏"><span className={tone(h.pnl_pct)}>{fmtPct(h.pnl_pct)}%</span></Item>
                        <Item k="防守价">
                          {h.stop ?? "未设"}
                          {h.stop_gap_pct != null && <i> · 距现价 {fmtPct(h.stop_gap_pct)}%</i>}
                        </Item>
                        <Item k="持有">{holdingDaysText(h.holding_days, h.max_holding_days)}</Item>
                        <Item k="逻辑">{LOGIC_STATUS_LABELS[h.logic_status] ?? (h.logic_status || "--")}</Item>
                      </>
                    ) : (
                      <p className="watch-health-note">未持仓（复盘记录里该票最新状态不是「持有」）</p>
                    )}
                    <HoldingEditor stock={stock} today={health.today} holding={h} onSaved={load} />
                  </>
                )}
              </Section>

              <Section title="个股资金（主力净额 · 占流通盘）" layer={health.flow}>
                {(f) => flowDayRows(f.days).map((d) => (
                  <Item key={d.key} k={d.label}>
                    <span className={tone(d.value)}>{d.amount}</span><i> · {d.pct}</i>
                  </Item>
                ))}
              </Section>

              <Section title="分时" layer={health.intraday}>
                {(i) => (
                  <>
                    <Item k="判词">{verdictText(i.verdict)}</Item>
                    <Item k="5分钟涨速"><span className={tone(i.speed_5m)}>{fmtPct(i.speed_5m)}%</span></Item>
                    <Item k="量比">{i.volume_ratio?.toFixed(1) ?? "--"}</Item>
                    <Item k="委比"><span className={tone(i.commit_ratio)}>{fmtPct(i.commit_ratio, 0)}%</span></Item>
                  </>
                )}
              </Section>

              <Section title="板块" layer={health.sector}>
                {(s) => (
                  <>
                    <Item k="所属板块">{s.board || "--"}<i> · 今日 <span className={tone(s.board_pct)}>{fmtPct(s.board_pct)}%</span></i></Item>
                    <Item k="个股超额"><span className={tone(s.excess)}>{fmtPct(s.excess, 1)}pp</span></Item>
                    <Item k="板块资金"><span className={tone(s.board_flow_window_yi)}>{fmtYi(s.board_flow_window_yi == null ? null : s.board_flow_window_yi * 1e8)}</span></Item>
                    <Item k="板块判词">
                      {s.decision ? (
                        <>{s.decision.label}<i> · {s.decision.sector} {s.decision.date.slice(5)}{s.decision.evidence ? ` · ${s.decision.evidence}` : ""}</i></>
                      ) : "缺档 · 未匹配到板块判词"}
                    </Item>
                  </>
                )}
              </Section>

              <Section title="大盘" layer={health.market}>
                {(m) => (
                  <>
                    <Item k="大盘姿态">{m.posture || "--"}{m.phase_label && <i> · {m.phase_label}</i>}</Item>
                    <Item k="情绪周期">{sentimentText(m.sentiment)}</Item>
                  </>
                )}
              </Section>
              {error && <p className="watch-health-empty is-error">刷新失败：{error}</p>}
            </>
          ) : null}
        </div>
      </aside>
    </div>
  );
}

const CONCLUSION_TONE: Record<PositionConclusion["verdict"], string> = {
  clear: "is-down", reduce: "is-down", hold: "is-up", hold_watch: "is-warn", unknown: "is-flat",
};

/** 持仓结论（2026-11-11 P3）：观察信号，按纪律执行；下附减/清组 vs 持有组战绩。 */
function ConclusionBanner({ conclusion, stats }: { conclusion: PositionConclusion; stats: PositionVerdictStats | null }) {
  return (
    <section className={`watch-health-conclusion ${CONCLUSION_TONE[conclusion.verdict]}`}>
      <div>
        <b>{conclusion.label}</b>
        {conclusion.reason && <span> · {conclusion.reason}</span>}
      </div>
      <small>{conclusionVotesText(conclusion.votes)}</small>
      <small>{positionStatsText(stats)}</small>
    </section>
  );
}

/** 记持仓 / 修改 / 已清仓：一律走 POST /api/reviews 同一闸链；当天已有复盘先读出合并，不冲掉文字字段。 */
function HoldingEditor({
  stock,
  today,
  holding,
  onSaved,
}: {
  stock: WatchRow;
  today: string;
  holding: WatchHealthHolding;
  onSaved: () => Promise<void>;
}) {
  const held = holding.held ? holding : null;
  const [form, setForm] = useState<HoldingForm | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const timeStopHit = isTimeStopHit(held);

  const submit = async (kind: "hold" | "exit") => {
    if (kind === "hold" && form) {
      const invalid = validateHoldingForm(
        form, held ? { stop: held.stop, maxDays: held.max_holding_days, timeStopHit } : null,
      );
      if (invalid) {
        setError(invalid);
        return;
      }
    }
    if (kind === "exit" && !window.confirm(`确认 ${stock.name} 已清仓？按现价 ${stock.price ?? "--"} 记录`)) return;
    setBusy(true);
    setError("");
    try {
      const base = await getReview(stock.code, today);
      const review = kind === "exit"
        ? buildExitReview({ code: stock.code, name: stock.name, today, base, price: stock.price ?? null })
        : buildHoldingReview({ code: stock.code, name: stock.name, today, base, form: form! });
      await saveReview(review, kind === "exit" ? "盯单页清仓" : "盯单页录入持仓");
      setForm(null);
      await onSaved();
    } catch (saveError) {
      setError((saveError as Error).message || "保存失败");
    } finally {
      setBusy(false);
    }
  };

  const field = (key: keyof HoldingForm, label: string, type = "number") => (
    <label>
      <span>{label}</span>
      <input
        type={type}
        step="any"
        value={form?.[key] ?? ""}
        onChange={(event) => setForm((current) => current && { ...current, [key]: event.target.value })}
        disabled={busy}
      />
    </label>
  );

  return (
    <div className="watch-holding-editor">
      {form ? (
        <>
          <div className="watch-holding-fields">
            {field("cost", "成本价")}
            {field("stop", "防守价")}
            {field("entryDate", "买入日", "date")}
            {field("maxDays", "持有上限(日)")}
          </div>
          <div className="watch-holding-buttons">
            <button type="button" onClick={() => void submit("hold")} disabled={busy}>保存</button>
            <button type="button" onClick={() => { setForm(null); setError(""); }} disabled={busy}>取消</button>
          </div>
        </>
      ) : (
        <div className="watch-holding-buttons">
          <button type="button" onClick={() => setForm(holdingFormDefaults(held, today))} disabled={busy}>
            {held ? "修改" : "记持仓"}
          </button>
          {held && <button type="button" onClick={() => void submit("exit")} disabled={busy}>已清仓</button>}
        </div>
      )}
      {error && <p className="watch-health-note is-error">{error}</p>}
    </div>
  );
}

function Section<T>({
  title,
  layer,
  children,
}: {
  title: string;
  layer: WatchHealthLayer<T>;
  children: (data: T) => ReactNode;
}) {
  return (
    <section className="watch-health-section">
      <h3>{title}</h3>
      {layer.status === "missing" ? (
        <p className="watch-health-note is-missing">{layerMissingText(layer)}</p>
      ) : (
        <dl>{children(layer as T)}</dl>
      )}
    </section>
  );
}

function Item({ k, children }: { k: string; children: ReactNode }) {
  return (
    <>
      <dt>{k}</dt>
      <dd>{children}</dd>
    </>
  );
}
