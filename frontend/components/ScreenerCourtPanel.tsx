"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { Lock, ShieldCheck, Camera, AlertTriangle, Activity } from "lucide-react";
import {
  getScreenerCourt,
  getScreenerCourtDetail,
  createScreenerCourtSnapshot,
  listScreenerCourtSnapshots,
  type ScreenerCourtResponse,
  type ScreenerCourtDetailResponse,
  type ScreenerCourtSnapshot,
} from "@/lib/api";
import { signed, toneClass as _toneClass } from "@/lib/format";
import { useRequestVersionGuard } from "./useRequestVersionGuard";

const tone = (v: number | null | undefined) => _toneClass(v) || "text-gray-600";
const pctStr = (v: number | null | undefined, digits = 1) =>
  v == null ? "—" : `${v.toFixed(digits)}%`;
const numStr = (v: number | null | undefined, digits = 2) =>
  v == null ? "—" : v.toFixed(digits);
const ciStr = (lo: number | null | undefined, hi: number | null | undefined) =>
  lo == null || hi == null ? "—" : `[${signed(lo)}, ${signed(hi)}]`;

const VERDICT_CLASS: Record<string, string> = {
  strong_edge: "is-strong",
  prelim_edge: "is-prelim",
  inconclusive: "is-neutral",
  insufficient: "is-locked",
  retire: "is-retire",
};

const POSTURE_NAMES: Record<string, string> = {
  attack: "进攻",
  trial: "试错",
  defend: "防守",
};

export default function ScreenerCourtPanel({
  selectedId,
  onSelectScreener,
  refreshKey,
}: {
  selectedId: number | null;
  onSelectScreener: (id: number) => void;
  refreshKey: number;
}) {
  const [cost, setCost] = useState<number>(0.2);
  const [includeArchived, setIncludeArchived] = useState(false);
  const [court, setCourt] = useState<ScreenerCourtResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [err, setErr] = useState("");
  const [detail, setDetail] = useState<ScreenerCourtDetailResponse | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [snapshots, setSnapshots] = useState<ScreenerCourtSnapshot[]>([]);
  const [snapBusy, setSnapBusy] = useState(false);
  const [snapMsg, setSnapMsg] = useState("");

  const { begin, isLatest } = useRequestVersionGuard();

  const loadCourt = useCallback(async () => {
    if (typeof getScreenerCourt !== "function") {
      setLoading(false);
      return;
    }
    const token = begin("court");
    setLoading(true);
    setErr("");
    try {
      const snapPromise =
        typeof listScreenerCourtSnapshots === "function"
          ? Promise.resolve(listScreenerCourtSnapshots(5)).catch(() => ({ items: [] }))
          : Promise.resolve({ items: [] as ScreenerCourtSnapshot[] });
      const [res, snapRes] = await Promise.all([
        Promise.resolve(getScreenerCourt(cost, includeArchived, -5.0)),
        snapPromise,
      ]);
      if (!isLatest(token)) return;
      if (res && Array.isArray(res.items)) {
        setCourt(res);
      }
      setSnapshots(snapRes?.items || []);
    } catch (e: unknown) {
      if (!isLatest(token)) return;
      setErr(e instanceof Error ? e.message : "单源实证法庭读取失败");
    } finally {
      if (isLatest(token)) setLoading(false);
    }
  }, [cost, includeArchived, begin, isLatest]);

  useEffect(() => {
    void loadCourt();
  }, [loadCourt, refreshKey]);

  useEffect(() => {
    if (!selectedId || typeof getScreenerCourtDetail !== "function") {
      setDetail(null);
      return;
    }
    const token = begin("detail");
    setDetailLoading(true);
    Promise.resolve(getScreenerCourtDetail(selectedId, cost, -5.0))
      .then((res) => {
        if (!isLatest(token)) return;
        setDetail(res ?? null);
      })
      .catch(() => {
        if (!isLatest(token)) return;
        setDetail(null);
      })
      .finally(() => {
        if (isLatest(token)) setDetailLoading(false);
      });
  }, [selectedId, cost, refreshKey, begin, isLatest]);

  const onSnapshot = async () => {
    setSnapBusy(true);
    setSnapMsg("");
    try {
      const snap = await createScreenerCourtSnapshot(cost);
      setSnapMsg(`已固化前向快照 #${snap.id}（SHA-256 ${snap.sha256_digest.slice(0, 10)}…）`);
      const snapRes = await listScreenerCourtSnapshots(5).catch(() => ({ items: [] }));
      setSnapshots(snapRes.items || []);
    } catch (e: unknown) {
      setSnapMsg(e instanceof Error ? e.message : "快照写入失败");
    } finally {
      setSnapBusy(false);
    }
  };

  const selectedCourtItem = useMemo(() => {
    if (detail?.item && detail.item.screener_id === selectedId) return detail.item;
    return court?.items.find((it) => it.screener_id === selectedId) ?? null;
  }, [detail, court, selectedId]);

  return (
    <section className="stk-panel stk-court">
      {/* ── 单源实证法庭头 ── */}
      <div className="stk-panel-head stk-court-head">
        <div>
          <div className="stk-court-title-row">
            <ShieldCheck size={16} className="stk-court-icon" aria-hidden="true" />
            <h3 className="stk-subtitle">策略实证法庭 · 单源裁判</h3>
            {court && (
              <span className="stk-tag stk-court-ver">
                {court.contract_version} · {court.code_hash}
              </span>
            )}
          </div>
          <p className="stk-panel-note">
            与离线 <code>edge_audit.py</code> 共用唯一统计内核：仅计 live 已结算可买样本 · 交易日聚类 Bootstrap + 平稳块状检验 +
            全历史试验空间多重检验校正（n≥{court?.params.min_n ?? 50} 且 交易日≥{court?.params.min_days ?? 20}，未过门槛硬锁结论）
          </p>
        </div>

        <div className="stk-panel-tools">
          <div className="stk-seg" role="tablist" aria-label="双边成本假设">
            {[0.1, 0.2, 0.3].map((c) => (
              <button
                key={c}
                type="button"
                role="tab"
                aria-selected={cost === c}
                className={`stk-seg-btn ${cost === c ? "is-active" : ""}`}
                onClick={() => setCost(c)}
                title={`按往返总摩擦成本 ${c}% 扣减（佣金+印花税+滑点敏感性）`}
              >
                成本 {c}%
              </button>
            ))}
          </div>
          <button
            type="button"
            className="stk-btn-ghost"
            aria-pressed={includeArchived}
            onClick={() => setIncludeArchived((v) => !v)}
            title="已退役选股器始终计入多重检验分母；点此可同屏对照已退役器战绩"
          >
            {includeArchived ? "隐藏已退役" : "对照已退役"}
          </button>
          <button
            type="button"
            className="stk-btn-ghost"
            onClick={() => void onSnapshot()}
            disabled={snapBusy || loading}
            title="将当前法庭裁决与版本哈希写入不可变前向账本（SHA-256 防篡改），供未来样本外验收"
          >
            <Camera size={13} aria-hidden="true" />
            {snapBusy ? "固化中..." : "固化前向快照"}
          </button>
        </div>
      </div>

      {/* ── 试验空间 & 实盘对账元信息条 ── */}
      {court && (
        <div className="stk-court-meta">
          <span>
            试验空间：现役 <b>{court.trial_space.active_count}</b> 器 + 已退役 <b>{court.trial_space.archived_count}</b> 器
            （纳入多重检验分母 <b>N={court.trial_space.total_trials}</b>，含 {court.trial_space.archived_with_live_trials} 个已退役器防幸存者偏差）
          </span>
          <span>
            日档覆盖至 <b>{court.trial_space.archive_max_date || "无"}</b>（停更日后窗口自动剔除不截断）
          </span>
          <span
            className={court.reconciliation.status === "calibrated" ? "text-emerald-700" : "text-amber-700"}
            title="将 reviews 实盘入场成本与理论 T+1 开盘价逐笔对账，容差 ±0.3%"
          >
            实盘对账：<b>{court.reconciliation.status_label}</b>
          </span>
          {snapshots.length > 0 && (
            <span title={`最新不可变快照 SHA-256: ${snapshots[0].sha256_digest}`}>
              最近锁账：{snapshots[0].snapshot_date} (<code>{snapshots[0].sha256_digest.slice(0, 8)}</code>)
            </span>
          )}
        </div>
      )}

      {snapMsg && <div className="stk-court-notice">{snapMsg}</div>}
      {err && <div className="stk-alert" role="alert">{err}</div>}

      {/* ── 全家族裁决总表 ── */}
      <div className="stk-panel-body stk-court-body">
        <div className="stk-table-wrap">
          <table className="stk-table stk-court-table">
            <thead>
              <tr>
                <th>选股器</th>
                <th>单源裁决</th>
                <th>Live 样本/日</th>
                <th>净期望 (扣{cost}%)</th>
                <th>聚类 95% 区间</th>
                <th title="剔除前 5% 最高极端收益后的净期望，防少数妖股拉正均值">去妖股(Trim5%)</th>
                <th title="最差 5% 交易均值（尾部风险）">CVaR5%</th>
                <th title="BH-FDR 校正 q 值 / Deflated Sharpe Ratio（越近 1 越真实）">q值 / DSR</th>
                <th title="同基线 t0_close：选股器收益减全市场主宇宙等权收益，剥离风格 Beta">等权Alpha(t0)</th>
                <th>样本外衰退</th>
              </tr>
            </thead>
            <tbody>
              {loading && !court ? (
                <tr>
                  <td colSpan={10} className="stk-empty">正在运行单源聚类 Bootstrap 与全市场反事实对账...</td>
                </tr>
              ) : (court?.items.length ?? 0) === 0 ? (
                <tr>
                  <td colSpan={10} className="stk-empty">暂无选股器记录</td>
                </tr>
              ) : (
                court!.items.map((it) => {
                  const st = it.stats;
                  const locked = it.verdict.locked;
                  const isCurrent = it.screener_id === selectedId;
                  return (
                    <tr
                      key={it.screener_id}
                      className={`${isCurrent ? "is-current" : ""} ${locked ? "is-locked-row" : ""}`}
                    >
                      <td>
                        <button
                          type="button"
                          className="stk-table-link"
                          onClick={() => onSelectScreener(it.screener_id)}
                        >
                          <span className="stk-table-no">{it.screener_id}</span>
                          {it.name}
                        </button>
                        {it.archived && <span className="stk-tag text-gray-500 ml-1">已退役</span>}
                        {isCurrent && <span className="stk-tag stk-table-current-tag">当前</span>}
                      </td>
                      <td>
                        <span
                          className={`stk-court-badge ${VERDICT_CLASS[it.verdict.code] || "is-neutral"}`}
                          title={it.verdict.reason}
                        >
                          {locked && <Lock size={11} aria-hidden="true" />}
                          {it.verdict.label}
                        </span>
                      </td>
                      <td className="stk-mono">
                        <span>{st.n} / {st.days}d</span>
                        {(it.shadow?.n ?? 0) > 0 && (
                          <span
                            className="stk-court-shadow-tag"
                            title={`冻结段影子轨（不混入 live 裁决）：${it.shadow!.n} 笔 / ${it.shadow!.days} 日，净均值 ${signed(it.shadow!.mean)}`}
                          >
                            影{it.shadow!.n}
                          </span>
                        )}
                      </td>
                      <td className={`stk-mono font-semibold ${locked ? "text-gray-400" : tone(st.mean)}`}>
                        {signed(st.mean)}
                      </td>
                      <td className="stk-mono text-gray-600">{ciStr(st.lo, st.hi)}</td>
                      <td className={`stk-mono ${locked ? "text-gray-400" : tone(st.trimmed_mean)}`}>
                        {signed(st.trimmed_mean)}
                      </td>
                      <td className="stk-mono text-gray-600">{signed(st.cvar5)}</td>
                      <td className="stk-mono text-gray-600">
                        {st.q_value != null ? numStr(st.q_value, 2) : "—"} / {st.dsr != null ? numStr(st.dsr, 2) : "—"}
                      </td>
                      <td
                        className={`stk-mono ${tone(it.counterfactual.alpha_vs_ew_mean)}`}
                        title={`${it.counterfactual.basis_note}（覆盖 ${it.counterfactual.covered_n}/${it.counterfactual.total_n}）`}
                      >
                        {signed(it.counterfactual.alpha_vs_ew_mean)}
                      </td>
                      <td className="stk-mono">
                        <span className={`stk-court-wf is-${it.walk_forward.decay_status}`}>
                          {it.walk_forward.decay_label}
                        </span>
                      </td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>

        {/* ── 当前选中选股器 · 交易可执行性显微镜 ── */}
        {selectedCourtItem && (
          <div className="stk-micro-wrap">
            <div className="stk-micro-head">
              <div className="stk-micro-title">
                <Activity size={14} aria-hidden="true" />
                <span>
                  #{selectedCourtItem.screener_id} {selectedCourtItem.name} · 交易可执行性显微镜
                </span>
                <span className={`stk-court-badge ${VERDICT_CLASS[selectedCourtItem.verdict.code] || "is-neutral"}`}>
                  {selectedCourtItem.verdict.label}
                </span>
              </div>
              <span className="stk-cap-meta">
                {detailLoading ? "刷新三档敏感性..." : selectedCourtItem.verdict.reason}
              </span>
            </div>

            <div className="stk-micro-grid">
              {/* 卡 1：执行损耗瀑布 */}
              <div className="stk-micro-card">
                <div className="stk-micro-card-title">1. 执行损耗瀑布（纸面 → 到手）</div>
                <dl className="stk-micro-dl">
                  <div>
                    <dt>纸面毛期望 (买得进池)</dt>
                    <dd className={tone(selectedCourtItem.microstructure.waterfall.paper_mean)}>
                      {signed(selectedCourtItem.microstructure.waterfall.paper_mean)}
                    </dd>
                  </div>
                  <div>
                    <dt>纯一字买不进率</dt>
                    <dd>
                      {pctStr(selectedCourtItem.microstructure.waterfall.unbuyable_rate_pct)}
                      <small> ({selectedCourtItem.microstructure.waterfall.unbuyable_count}笔)</small>
                    </dd>
                  </div>
                  <div>
                    <dt>高开追高率 (≥5%)</dt>
                    <dd>
                      {pctStr(selectedCourtItem.microstructure.waterfall.high_open_chase_rate_pct)}
                      {selectedCourtItem.microstructure.waterfall.ex_chase_net_mean != null && (
                        <small> · 剔追高净 {signed(selectedCourtItem.microstructure.waterfall.ex_chase_net_mean)}</small>
                      )}
                    </dd>
                  </div>
                  <div>
                    <dt>双边成本拖拽</dt>
                    <dd>{signed(selectedCourtItem.microstructure.waterfall.cost_drag)}</dd>
                  </div>
                  <div>
                    <dt>终日跌停锁死率</dt>
                    <dd>
                      {pctStr(selectedCourtItem.microstructure.waterfall.limit_down_exit_rate_pct)}
                      <small> ({selectedCourtItem.microstructure.waterfall.limit_down_exit_count}笔)</small>
                    </dd>
                  </div>
                  <div>
                    <dt>盘中 -5% 止损模拟净期望</dt>
                    <dd className={tone(selectedCourtItem.microstructure.waterfall.stop_adjusted_net_mean)}>
                      {signed(selectedCourtItem.microstructure.waterfall.stop_adjusted_net_mean)}
                    </dd>
                  </div>
                  <div className="is-strong-line">
                    <dt>扣成本净期望</dt>
                    <dd className={tone(selectedCourtItem.stats.mean)}>
                      {signed(selectedCourtItem.stats.mean)}
                      {selectedCourtItem.stats.top3_share_pct != null && (
                        <small> · Top3占正盈 {selectedCourtItem.stats.top3_share_pct}%</small>
                      )}
                    </dd>
                  </div>
                </dl>
                {detail?.cost_sensitivity && detail.cost_sensitivity.length > 0 && (
                  <div className="stk-micro-foot">
                    成本敏感性：
                    {detail.cost_sensitivity.map((cs) => (
                      <span key={cs.cost} className="stk-micro-pill">
                        {cs.cost}% → <b>{signed(cs.mean)}</b>
                      </span>
                    ))}
                  </div>
                )}
              </div>

              {/* 卡 2：盘中路径风险 MFE / MAE */}
              <div className="stk-micro-card">
                <div className="stk-micro-card-title">2. 盘中路径风险（除权不变 MFE / MAE）</div>
                <dl className="stk-micro-dl">
                  <div>
                    <dt>MFE 盘中最大浮盈 (中位/均)</dt>
                    <dd className="text-red-600">
                      {signed(selectedCourtItem.microstructure.mfe_median)} / {signed(selectedCourtItem.microstructure.mfe_mean)}
                    </dd>
                  </div>
                  <div>
                    <dt>MAE 盘中最大浮亏 (中位/均)</dt>
                    <dd className="text-emerald-700">
                      {signed(selectedCourtItem.microstructure.mae_median)} / {signed(selectedCourtItem.microstructure.mae_mean)}
                    </dd>
                  </div>
                  <div>
                    <dt>止损触及率 (-3% / -5% / -7%)</dt>
                    <dd>
                      {pctStr(selectedCourtItem.microstructure.stop_hit_rates["3"], 0)} /{" "}
                      {pctStr(selectedCourtItem.microstructure.stop_hit_rates["5"], 0)} /{" "}
                      {pctStr(selectedCourtItem.microstructure.stop_hit_rates["7"], 0)}
                    </dd>
                  </div>
                  <div>
                    <dt>平稳块状区间 (防多日自相关)</dt>
                    <dd>{ciStr(selectedCourtItem.stats.block_lo, selectedCourtItem.stats.block_hi)}</dd>
                  </div>
                  <div>
                    <dt>多重检验 Bonf 区间 (N={court?.trial_space.total_trials ?? 1})</dt>
                    <dd>{ciStr(selectedCourtItem.stats.blo, selectedCourtItem.stats.bhi)}</dd>
                  </div>
                </dl>
                <div className="stk-micro-foot">
                  <span>
                    日档覆盖 <b>{selectedCourtItem.microstructure.archive_covered_n}/{selectedCourtItem.microstructure.total_n}</b>
                    （{selectedCourtItem.microstructure.archive_coverage_pct}%，至 {selectedCourtItem.microstructure.archive_max_date || "—"}）
                  </span>
                  <span>
                    分钟线覆盖 <b>{selectedCourtItem.microstructure.minute_covered_n}/{selectedCourtItem.microstructure.total_n}</b>
                    （仅抽样/自选池，不外推）
                  </span>
                </div>
              </div>

              {/* 卡 3：反事实全市场等权 & 跨器增量 */}
              <div className="stk-micro-card">
                <div className="stk-micro-card-title">3. 反事实基准 & 跨器增量</div>
                <dl className="stk-micro-dl">
                  <div>
                    <dt>选股器同期收益 (t0_close)</dt>
                    <dd className={tone(selectedCourtItem.counterfactual.pick_t0_mean)}>
                      {signed(selectedCourtItem.counterfactual.pick_t0_mean)}
                    </dd>
                  </div>
                  <div>
                    <dt>全市场主宇宙等权 (t0_close)</dt>
                    <dd className={tone(selectedCourtItem.counterfactual.market_ew_mean)}>
                      {signed(selectedCourtItem.counterfactual.market_ew_mean)}
                    </dd>
                  </div>
                  <div className="is-strong-line">
                    <dt>剥离风格后等权 Alpha</dt>
                    <dd className={tone(selectedCourtItem.counterfactual.alpha_vs_ew_mean)}>
                      {signed(selectedCourtItem.counterfactual.alpha_vs_ew_mean)}{" "}
                      <small>{ciStr(selectedCourtItem.counterfactual.ci_lo, selectedCourtItem.counterfactual.ci_hi)}</small>
                    </dd>
                  </div>
                  <div>
                    <dt>与其余活跃器同日重叠率</dt>
                    <dd>{pctStr(selectedCourtItem.overlap.overlap_rate_pct)}</dd>
                  </div>
                  <div>
                    <dt>独占票增量净期望</dt>
                    <dd className={tone(selectedCourtItem.overlap.unique_mean_net)}>
                      {signed(selectedCourtItem.overlap.unique_mean_net)}
                      <small> ({selectedCourtItem.overlap.unique_n}笔)</small>
                    </dd>
                  </div>
                </dl>
                <div className="stk-micro-foot">
                  <span>同基线对比（t0_close，绝不与 t1_open 混减），覆盖 {selectedCourtItem.counterfactual.covered_n}/{selectedCourtItem.counterfactual.total_n}</span>
                </div>
              </div>

              {/* 卡 4：滚动样本外衰退 & 姿态分段 */}
              <div className="stk-micro-card">
                <div className="stk-micro-card-title">4. 时间衰退 & 姿态分段</div>
                <dl className="stk-micro-dl">
                  <div>
                    <dt>早半期 vs 近半期净期望</dt>
                    <dd>
                      <span className={tone(selectedCourtItem.walk_forward.early_half_mean)}>
                        {signed(selectedCourtItem.walk_forward.early_half_mean)}
                      </span>
                      {" → "}
                      <span className={tone(selectedCourtItem.walk_forward.recent_half_mean)}>
                        {signed(selectedCourtItem.walk_forward.recent_half_mean)}
                      </span>
                      <small> ({selectedCourtItem.walk_forward.decay_label})</small>
                    </dd>
                  </div>
                  {(["attack", "trial", "defend"] as const).map((pk) => {
                    const b = selectedCourtItem.posture_buckets[pk];
                    return (
                      <div key={pk}>
                        <dt>姿态 · {POSTURE_NAMES[pk]}</dt>
                        <dd>
                          {b && b.n > 0 ? (
                            <>
                              <span className={b.eligible ? tone(b.mean) : "text-gray-400"}>
                                {signed(b.mean)}
                              </span>
                              <small> ({b.n}笔/{b.days}d{b.eligible ? "" : "·不足20日"})</small>
                            </>
                          ) : (
                            <span className="text-gray-400">—</span>
                          )}
                        </dd>
                      </div>
                    );
                  })}
                  <div>
                    <dt>下结论预估需交易日</dt>
                    <dd>{selectedCourtItem.stats.needed_days != null ? `≈ ${selectedCourtItem.stats.needed_days} 日` : "—"}</dd>
                  </div>
                </dl>
                {selectedCourtItem.walk_forward.windows.length > 0 && (
                  <div className="stk-micro-wf-bars" title="每 10 个独立交易日滚动净期望">
                    {selectedCourtItem.walk_forward.windows.map((w) => (
                      <span
                        key={w.start_date}
                        className={`stk-micro-wf-chip ${w.net_mean > 0 ? "is-pos" : "is-neg"}`}
                      >
                        {w.start_date.slice(5)}~{w.end_date.slice(5)} <b>{signed(w.net_mean)}</b>
                      </span>
                    ))}
                  </div>
                )}
              </div>
            </div>

            {selectedCourtItem.verdict.locked && (
              <div className="stk-micro-lock-banner">
                <AlertTriangle size={13} aria-hidden="true" />
                <span>
                  当前策略处于<b>硬锁状态</b>（{selectedCourtItem.verdict.reason}）：严禁以小样本高胜率作为实盘加仓依据。
                </span>
              </div>
            )}
          </div>
        )}
      </div>
    </section>
  );
}
