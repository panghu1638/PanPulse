"use client";

/**
 * 形态猎人（10-01-shape-hunter）：选股跟踪页内嵌的全市场形态实验室面板。
 *
 * 形态猜想 → 全市场日档（stock_daily_archive，205 交易日 × high/low/close +
 * adj_factor）历史扫描 → T+N 收盘对收盘收益分布。日档无量、无开、无市值——
 * 每个形态的近似口径由目录 description 同源透出（默认展开，诚实边界是卖点
 * 不是脚注）；日档无股票名称，样本表名称列显占位不伪造。
 *
 * 渲染纪律（static-prerender-deploy spec）：本页静态预渲染，渲染期零读钟、
 * 零读 URL——所有日期/耗时均来自接口响应；挂载只拉形态目录（本地轻读），
 * 不自动扫描，扫描由用户显式点击发起。剪贴板走共享 copyText 兜底
 * （iPad 非安全上下文无 clipboard API）。
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import { ChevronRight, Copy } from "lucide-react";
import { getShapePatterns, getShapeScan } from "@/lib/api";
import { copyText } from "@/lib/clipboard";
import { signed, toneClass } from "@/lib/format";
import { useNavigateToReviewStock } from "@/components/useReviewStockNavigation";
import type {
  ShapeHistogramBucket,
  ShapePattern,
  ShapePatternsCatalog,
  ShapeScanDegraded,
  ShapeScanResponse,
  ShapeScanSample,
  ShapeScanStats,
} from "@/types";

/** 目录默认参数 → 数值输入草稿（字符串态，扫描时再解析校验） */
function defaultsOf(pattern: ShapePattern): Record<string, string> {
  return Object.fromEntries(pattern.params.map((sp) => [sp.key, String(sp.default)]));
}

/** 降级原因 → 用户可读文案（archive_empty / insufficient_samples 语义不同） */
export function shapeDegradedText(degraded: ShapeScanDegraded): string {
  if (degraded.reason === "archive_empty") {
    return "日档为空（stock_daily_archive 尚无数据）：等待盘后日档入库后再扫，不出伪空统计";
  }
  if (degraded.reason === "insufficient_samples") {
    return `样本不足：当前参数下仅匹配 ${degraded.sample_count} 个样本（下限 ${degraded.min_samples}），`
      + "分布无统计意义——放宽参数或换形态再试（下方样本列表仍为真实匹配）";
  }
  return `数据降级：${degraded.reason}（样本 ${degraded.sample_count}/${degraded.min_samples}）`;
}

export function ShapeDegradedBanner({ degraded }: { degraded: ShapeScanDegraded }) {
  return (
    <div className="shape-degraded" role="status">
      <b>降级 · 未出统计</b>
      <p>{shapeDegradedText(degraded)}</p>
    </div>
  );
}

/** 选中形态的口径与边界说明（可折叠，默认展开——诚实边界是卖点不是脚注） */
export function ShapePatternDescription({
  pattern,
  open,
  onToggle,
}: {
  pattern: ShapePattern;
  open: boolean;
  onToggle: () => void;
}) {
  return (
    <div className="shape-desc">
      <button type="button" className="shape-desc-toggle" aria-expanded={open} onClick={onToggle}>
        <ChevronRight size={13} className={`shape-desc-chevron ${open ? "is-open" : ""}`} aria-hidden="true" />
        口径与边界（近似说明{open ? "" : " · 已折叠"}）
      </button>
      {open && <p className="shape-desc-text">{pattern.description}</p>}
    </div>
  );
}

/** 统计行：样本/可评价/胜率/均值/中位 + 耗时与缓存命中小字 */
export function ShapeStatsRow({
  stats,
  computeMs,
  cached,
}: {
  stats: ShapeScanStats;
  computeMs: number;
  cached: boolean;
}) {
  return (
    <div className="shape-stats" aria-label="扫描统计">
      <span>样本 <b>{stats.sample_count}</b></span>
      <span>可评价 <b>{stats.evaluable}</b></span>
      <span>
        胜率{" "}
        <b className={stats.win_rate_pct == null ? "text-gray-600" : stats.win_rate_pct >= 50 ? "text-red-600" : "text-gray-700"}>
          {stats.win_rate_pct == null ? "--" : `${stats.win_rate_pct}%`}
        </b>
      </span>
      <span>均值 <b className={toneClass(stats.mean_pct)}>{signed(stats.mean_pct)}</b></span>
      <span>中位 <b className={toneClass(stats.median_pct)}>{signed(stats.median_pct)}</b></span>
      <span className="shape-stats-meta">耗时 {Math.round(computeMs)}ms · {cached ? "缓存命中" : "实算"}</span>
    </div>
  );
}

/**
 * T+N 分布条形（7 桶，(lo, hi] 左开右闭）：A股红涨绿跌，与选股页 T+N
 * day-chip 同语义——正桶（0~1% 起右四桶，值域全正）红 --up、负桶（前
 * 三桶，值域全 ≤0）绿 --down；条宽按计数/最大计数，悬停见计数。
 */
export function ShapeHistogram({ histogram }: { histogram: ShapeHistogramBucket[] }) {
  const max = Math.max(1, ...histogram.map((bucket) => bucket.count));
  return (
    <div className="shape-hist" aria-label="T+N 收益分布">
      {histogram.map((bucket, i) => {
        const negative = i < 3; // 前三桶 ≤-3%/-3~-1%/-1~0%，值域全 ≤0
        return (
          <div key={bucket.label} className="shape-hist-row" title={`${bucket.label}：${bucket.count} 个样本`}>
            <span className="shape-hist-label">{bucket.label}</span>
            <span className="shape-hist-track">
              <span
                className={`shape-hist-bar ${negative ? "is-neg" : "is-pos"}`}
                style={{ width: `${Math.round((bucket.count / max) * 100)}%` }}
              />
            </span>
            <span className="shape-hist-count">{bucket.count}</span>
          </div>
        );
      })}
    </div>
  );
}

/** pending 说明：尾部确认日 T+N 未满，样本保留但按 eval_engine 口径不进胜率分母 */
export function ShapePendingNote({ pending, t }: { pending: number; t: number }) {
  return (
    <p className="stk-footnote shape-pending">
      另有 {pending} 个确认日贴近日档尾部（T+{t} 未满）：样本保留在列表、收益显「待出」，不计入胜率分母
    </p>
  );
}

/** 近期样本表：点击代码走全站统一通道进个股复盘；名称空显占位不伪造 */
export function ShapeSamplesTable({
  samples,
  t,
  onPickStock,
}: {
  samples: ShapeScanSample[];
  t: number;
  onPickStock?: (symbol: string, name: string) => void;
}) {
  return (
    <div className="stk-table-wrap">
      <table className="stk-table" aria-label="近期匹配样本">
        <thead>
          <tr>
            <th>代码</th>
            <th>名称</th>
            <th>确认日</th>
            <th>确认日涨幅</th>
            <th>T+{t} 收益</th>
          </tr>
        </thead>
        <tbody>
          {samples.map((sample) => (
            <tr key={`${sample.code}-${sample.confirm_date}`}>
              <td>
                {onPickStock ? (
                  <button
                    type="button"
                    className="stk-table-link stk-mono"
                    onClick={() => onPickStock(sample.code, sample.name)}
                    title={`${sample.code} · 点击进个股复盘`}
                  >
                    {sample.code} ↗
                  </button>
                ) : (
                  <span className="stk-mono">{sample.code}</span>
                )}
              </td>
              <td className="stk-table-plain">{sample.name || "—"}</td>
              <td className="stk-mono">{sample.confirm_date}</td>
              <td className={`stk-mono ${sample.confirm_chg_pct == null ? "" : toneClass(sample.confirm_chg_pct)}`}>
                {signed(sample.confirm_chg_pct)}
              </td>
              <td className={`stk-mono ${sample.ret_tn == null ? "" : toneClass(sample.ret_tn)}`}>
                {sample.ret_tn == null ? "待出" : signed(sample.ret_tn)}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** 结果区：统计/直方/pending 说明/样本表 + 宇宙与生效参数脚注（degraded 同构渲染） */
export function ShapeResultBlock({
  result,
  onPickStock,
}: {
  result: ShapeScanResponse;
  onPickStock?: (symbol: string, name: string) => void;
}) {
  const effectiveParams = Object.entries(result.params)
    .map(([key, value]) => `${key}=${value}`)
    .join(" · ");
  return (
    <div className="shape-result">
      {result.degraded ? (
        <ShapeDegradedBanner degraded={result.degraded} />
      ) : (
        result.stats && (
          <ShapeStatsRow stats={result.stats} computeMs={result.compute_ms} cached={result.cached} />
        )
      )}
      {!result.degraded && result.histogram.length > 0 && <ShapeHistogram histogram={result.histogram} />}
      {result.stats && result.stats.pending > 0 && (
        <ShapePendingNote pending={result.stats.pending} t={result.t} />
      )}
      {result.samples.length > 0 ? (
        <div>
          <div className="shape-samples-title">近期样本（近 30 个，点击代码进个股复盘）</div>
          <ShapeSamplesTable samples={result.samples} t={result.t} onPickStock={onPickStock} />
        </div>
      ) : (
        !result.degraded && <div className="stk-empty">当前参数下全市场无匹配样本——放宽阈值或换形态</div>
      )}
      <p className="stk-footnote" title={result.coverage.universe_note}>
        {result.pattern.name} · T+{result.t} · 生效参数 {effectiveParams}（越界值已按目录范围钳制）
        <br />
        宇宙 {result.coverage.symbols_scanned}/{result.coverage.symbols_total} 只（剔科创板/北交所 {result.coverage.symbols_excluded}、无效数据跳过 {result.coverage.symbols_skipped_invalid}）
        · 窗口 {result.coverage.bars_window} 根 · 数据截至 {result.trade_date || "—"} · 日档无名称与量能，ST/退市无法剔除
      </p>
    </div>
  );
}

export default function ShapeHunterPanel() {
  const [catalog, setCatalog] = useState<ShapePatternsCatalog | null>(null);
  const [catalogErr, setCatalogErr] = useState("");
  const [selectedId, setSelectedId] = useState("");
  const [paramDraft, setParamDraft] = useState<Record<string, string>>({});
  const [tOption, setTOption] = useState(3);
  const [descOpen, setDescOpen] = useState(true);
  const [result, setResult] = useState<ShapeScanResponse | null>(null);
  const [scanning, setScanning] = useState(false);
  const [scanErr, setScanErr] = useState("");
  const [copyMsg, setCopyMsg] = useState("");

  const navigateToReviewStock = useNavigateToReviewStock();

  // 挂载只拉形态目录（本地轻读，长 TTL 合并缓存）；不自动扫描——扫描是
  // 用户显式动作（设计拍板），全市场扫描不替用户决定何时花这 1~2 秒
  useEffect(() => {
    let cancelled = false;
    getShapePatterns()
      .then((data) => {
        if (cancelled) return;
        setCatalog(data);
        setTOption(data.t_default);
        const first = data.patterns[0];
        if (first) {
          setSelectedId(first.id);
          setParamDraft(defaultsOf(first));
        }
      })
      .catch(() => {
        if (!cancelled) setCatalogErr("形态目录读取失败，请稍后刷新");
      });
    return () => {
      cancelled = true;
    };
  }, []);

  // 成功提示 4.5s 自动消退（错误常驻直到下一次操作，与选股跟踪页同款）
  useEffect(() => {
    if (!copyMsg) return;
    const timer = window.setTimeout(() => setCopyMsg(""), 4500);
    return () => window.clearTimeout(timer);
  }, [copyMsg]);

  const selected = useMemo(
    () => catalog?.patterns.find((entry) => entry.id === selectedId) ?? null,
    [catalog, selectedId],
  );

  // 换形态：参数回目录默认、旧结果属另一口径清掉防误读
  const onPickPattern = useCallback((entry: ShapePattern) => {
    setSelectedId(entry.id);
    setParamDraft(defaultsOf(entry));
    setResult(null);
    setScanErr("");
  }, []);

  // 换 T 档位：旧结果的 T+N 口径不再对应，清掉
  const onTChange = useCallback((value: number) => {
    setTOption(value);
    setResult((cur) => (cur && cur.t !== value ? null : cur));
    setScanErr("");
  }, []);

  const onScan = useCallback(async () => {
    if (!selected) return;
    // 轻量前置校验：空/非有限数不外发；范围越界交给后端钳制（不报错）
    const params: Record<string, number> = {};
    for (const spec of selected.params) {
      const raw = (paramDraft[spec.key] ?? "").trim();
      const value = Number(raw);
      if (raw === "" || !Number.isFinite(value)) {
        setScanErr(`参数「${spec.label}」不是数字：${raw || "（空）"}`);
        return;
      }
      params[spec.key] = value;
    }
    setScanning(true);
    setScanErr("");
    try {
      const data = await getShapeScan(selected.id, tOption, params);
      setResult(data);
    } catch (error) {
      // 422 参数错误 / 404 未知形态：后端 detail 经 jget 原样透出
      setResult(null);
      setScanErr((error as Error).message);
    } finally {
      setScanning(false);
    }
  }, [selected, paramDraft, tOption]);

  const sampleCodes = useMemo(() => {
    const codes = Array.from(new Set((result?.samples ?? []).map((sample) => sample.code)));
    return { codes, text: codes.join("\n") };
  }, [result]);

  const onCopyCodes = useCallback(async () => {
    if (sampleCodes.codes.length === 0) return;
    setScanErr("");
    if (!(await copyText(sampleCodes.text))) {
      setScanErr("复制失败：浏览器未授权剪贴板，请手动选择复制");
      return;
    }
    setCopyMsg(`已复制 ${sampleCodes.codes.length} 只匹配代码（每行一个，近 30 样本去重）`);
  }, [sampleCodes]);

  return (
    <section className="stk-panel stk-panel-shape" aria-label="形态猎人">
      <div className="stk-panel-head">
        <div>
          <h3 className="stk-subtitle">形态猎人</h3>
          <p className="stk-panel-note">
            形态猜想 → 全市场日档历史扫描 → T+N 收盘对收盘分布（日档无量/无开/无市值，口径近似如实标注）
          </p>
        </div>
        <div className="stk-panel-tools">
          {catalog && (
            <div className="stk-seg" role="tablist" aria-label="T+N 档位">
              {catalog.t_options.map((option) => (
                <button
                  key={option}
                  type="button"
                  role="tab"
                  aria-selected={tOption === option}
                  className={`stk-seg-btn ${tOption === option ? "is-active" : ""}`}
                  onClick={() => onTChange(option)}
                >
                  T+{option}
                </button>
              ))}
            </div>
          )}
          <button
            type="button"
            className="stk-btn-primary"
            onClick={() => void onScan()}
            disabled={scanning || !selected}
            title={selected ? `按当前参数全市场扫描，T+${tOption} 收益分布` : "等待形态目录"}
          >
            {scanning ? "扫描中..." : "扫描全市场"}
          </button>
          <button
            type="button"
            className="stk-btn-ghost"
            onClick={() => void onCopyCodes()}
            disabled={sampleCodes.codes.length === 0}
            title={sampleCodes.codes.length === 0
              ? "先完成一次扫描"
              : `复制 ${sampleCodes.codes.length} 只匹配六位代码（每行一个，近 30 样本去重）`}
          >
            <Copy size={13} aria-hidden="true" />
            复制匹配代码
          </button>
        </div>
      </div>
      <div className="stk-panel-body">
        {catalogErr && <div className="stk-alert" role="alert">{catalogErr}</div>}
        {scanErr && <div className="stk-alert" role="alert">{scanErr}</div>}
        {copyMsg && !scanErr && <div className="stk-toast" role="status">{copyMsg}</div>}
        {!catalog && !catalogErr && <div className="stk-empty">正在读取形态目录...</div>}
        {catalog && (
          <>
            <div className="stk-chips" role="tablist" aria-label="形态">
              {catalog.patterns.map((entry) => (
                <button
                  key={entry.id}
                  type="button"
                  role="tab"
                  aria-selected={selectedId === entry.id}
                  className={`stk-chip ${selectedId === entry.id ? "is-active" : ""}`}
                  onClick={() => onPickPattern(entry)}
                  title={entry.name}
                >
                  {entry.name.split("（")[0]}
                </button>
              ))}
            </div>
            {selected && (
              <>
                <ShapePatternDescription
                  pattern={selected}
                  open={descOpen}
                  onToggle={() => setDescOpen((v) => !v)}
                />
                <div className="shape-params" aria-label="形态参数">
                  {selected.params.map((spec) => (
                    <label key={spec.key} className="shape-param" title={`${spec.label}（${spec.min}~${spec.max}，越界自动钳制）`}>
                      <span>{spec.label}</span>
                      <input
                        className="input shape-param-input"
                        type="number"
                        inputMode="decimal"
                        step={spec.type === "int" ? 1 : "any"}
                        value={paramDraft[spec.key] ?? ""}
                        onChange={(event) =>
                          setParamDraft((cur) => ({ ...cur, [spec.key]: event.target.value }))
                        }
                        aria-label={spec.label}
                      />
                    </label>
                  ))}
                </div>
                {result && <ShapeResultBlock result={result} onPickStock={navigateToReviewStock} />}
              </>
            )}
          </>
        )}
      </div>
    </section>
  );
}
