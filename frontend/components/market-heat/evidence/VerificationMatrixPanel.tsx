"use client";

/**
 * 03 核验矩阵 + 异动发现（2026-11-04，03 证据区重做子任务 5 · D1）。
 *
 * 只渲染后端 `/market/verification-matrix` 的预注册判定结果（规则见
 * backend/verification_matrix.py，前端不重算阈值）。每格只放状态 chip，依据进 title；
 * 03 的数据健康只在本面板区头披露一次。描述性核验，不构成买点。
 */
import { memo, useState } from "react";
import type {
  VerificationLayer,
  VerificationLayerStatus,
  VerificationMatrixResponse,
  VerificationVerdict,
} from "@/types";

export const LAYER_LABELS: Record<VerificationLayerStatus, string> = {
  support: "支持",
  neutral: "中性",
  oppose: "反对",
  missing: "缺数据",
};

export const VERDICT_CLASS: Record<VerificationVerdict, string> = {
  反证: "vm-verdict-refute",
  存疑: "vm-verdict-doubt",
  成立: "vm-verdict-hold",
};

const LAYER_COLUMNS = [
  ["style", "风格"],
  ["board", "板块"],
  ["stock", "个股"],
  ["data", "数据"],
] as const;
type LayerColumn = (typeof LAYER_COLUMNS)[number];

const SOURCE_LABELS: Record<string, string> = {
  workbench: "判词",
  radar: "雷达",
  camp: "阵营",
  stock_archive: "逐股档",
};

function layerText(key: string, status: VerificationLayerStatus) {
  if (status !== "missing") return LAYER_LABELS[status];
  return key === "stock" ? "未核验" : "缺档";
}

export function matrixEmptyText({
  loading,
  error,
  data,
}: {
  loading: boolean;
  error: string;
  data: VerificationMatrixResponse | null;
}): string | null {
  if (loading && !data) return "正在核验 02 参与向...";
  if (error) return `核验矩阵暂时不可用：${error}`;
  if (!data) return null;
  if (!data.available) return data.warnings[0]?.message || "核验矩阵暂时不可用";
  if (data.rows.length === 0) return "今日 02 无参与向方向（可攻/试错）";
  return null;
}

function layerColumn(layerKey: string) {
  return LAYER_COLUMNS.find(([key]) => key === layerKey);
}

function LayerCell({ layerKey, layer }: { layerKey: string; layer: VerificationLayer }) {
  const column = layerColumn(layerKey);
  return (
    <td className="vm-layer-cell">
      <span className={`vm-chip vm-${layer.status}`} title={`${column?.[1]}：${layer.basis}`}>
        {layerText(layerKey, layer.status)}
      </span>
    </td>
  );
}

function verdictText(verdict: VerificationVerdict, stockAvailable: boolean) {
  if (stockAvailable || verdict === "反证") return verdict;
  return `三层${verdict}`;
}

function VerificationRow({
  row,
  onSelectSector,
  columns,
  stockAvailable,
}: {
  row: VerificationMatrixResponse["rows"][number];
  onSelectSector?: (sector: string) => void;
  columns: readonly LayerColumn[];
  stockAvailable: boolean;
}) {
  const basis = columns
    .map(([key]) => `${layerColumn(key)?.[1]}：${row.layers[key].basis}`)
    .join("\n");
  return (
    <tr>
      <td>
        <button type="button" className="market-heat-sector-button" onClick={() => onSelectSector?.(row.sector)}>
          {row.sector}
        </button>
        <small>
          {row.decision_label || row.decision_state} · {row.exec_tier >= 2 ? "可攻" : "试错"}
          {row.score_pctile != null ? ` · 分位 ${row.score_pctile}` : ""}
        </small>
      </td>
      {columns.map(([key]) => (
        <LayerCell key={key} layerKey={key} layer={row.layers[key]} />
      ))}
      <td className="vm-verdict-cell">
        <span className={`vm-verdict ${VERDICT_CLASS[row.verdict]}`} title={`${basis}\n${row.note}`}>
          {verdictText(row.verdict, stockAvailable)}
        </span>
      </td>
    </tr>
  );
}

function VerificationRows({
  rows,
  onSelectSector,
}: {
  rows: VerificationMatrixResponse["rows"];
  onSelectSector?: (sector: string) => void;
}) {
  // 2026-12-09 方案 B：异常优先——默认仅展开「反证 + 成立」行，大批量同质「存疑」行默认折叠
  const [showDoubtRows, setShowDoubtRows] = useState(false);
  const verdictCounts = rows.reduce<Record<VerificationVerdict, number>>(
    (counts, row) => ({ ...counts, [row.verdict]: counts[row.verdict] + 1 }),
    { 成立: 0, 存疑: 0, 反证: 0 },
  );
  const stockMissingCount = rows.filter((row) => row.layers.stock.status === "missing").length;
  const stockAvailable = stockMissingCount < rows.length;
  const columns = stockAvailable ? LAYER_COLUMNS : LAYER_COLUMNS.filter(([key]) => key !== "stock");
  const priorityRows = rows.filter((row) => row.verdict !== "存疑");
  const doubtRows = rows.filter((row) => row.verdict === "存疑");
  const visibleRows = showDoubtRows ? rows : priorityRows;
  const doubtLabel = stockAvailable ? "存疑" : "三层存疑";
  return (
    <div className="vm-results">
      <div className="vm-summary" aria-label="核验结果汇总">
        <span className="vm-verdict-hold">{stockAvailable ? "成立" : "三层成立"} {verdictCounts.成立}</span>
        <span className="vm-verdict-doubt">{doubtLabel} {verdictCounts.存疑}</span>
        <span className="vm-verdict-refute">反证 {verdictCounts.反证}</span>
        {!stockAvailable && <span className="vm-unverified">个股层整日未归档</span>}
      </div>
      {stockMissingCount > 0 && (
        <p className="vm-missing-note">
          个股层无归档时不再逐行刷「缺数据」：本表按风格、板块、数据三层核验，结论写明「三层」；个股资金确认不冒充已完成。
        </p>
      )}
      {visibleRows.length > 0 ? (
        <div className="table-responsive vm-table-wrap">
          <table className="table table-sm vm-table">
            <thead>
              <tr>
                <th>方向 · 02 判词</th>
                {columns.map(([key, label]) => <th key={key} className="vm-layer-cell">{label}</th>)}
                <th className="vm-verdict-cell">结论</th>
              </tr>
            </thead>
            <tbody>
              {visibleRows.map((row) => (
                <VerificationRow
                  key={row.board_code}
                  row={row}
                  onSelectSector={onSelectSector}
                  columns={columns}
                  stockAvailable={stockAvailable}
                />
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <div className="vm-doubt-only-note">
          <span>今日 02 参与向暂无「反证」或「{stockAvailable ? "成立" : "三层成立"}」项，其余 {doubtRows.length} 项均为{doubtLabel}（已按异常优先默认收起）。</span>
        </div>
      )}
      {doubtRows.length > 0 && (
        <div className="vm-doubt-toggle-bar">
          <button
            type="button"
            className="vm-doubt-toggle"
            aria-expanded={showDoubtRows}
            onClick={() => setShowDoubtRows((open) => !open)}
          >
            {showDoubtRows ? `收起 ${doubtRows.length} 项${doubtLabel} ▴` : `展开全部 ${doubtRows.length} 项${doubtLabel} ▾`}
          </button>
        </div>
      )}
    </div>
  );
}

function VerificationMatrixPanel({
  data,
  loading,
  error,
  onSelectSector,
}: {
  data: VerificationMatrixResponse | null;
  loading: boolean;
  error: string;
  onSelectSector?: (sector: string) => void;
}) {
  const emptyText = matrixEmptyText({ loading, error, data });
  const tradeDate = data?.trade_date;
  return (
    <section id="verification-matrix" className="market-heat-panel vm-panel" aria-label="核验矩阵">
      <div className="market-heat-panel-head compact">
        <div>
          <h2>02 参与向核验</h2>
          <p>可用层给判定；个股无档标「未核验」，不伪装成支持或反对。</p>
        </div>
      </div>
      {data && (
        <div className="vm-health" aria-label="03 数据健康">
          <span>交易日 {tradeDate || "--"}</span>
          {Object.entries(data.source_dates || {}).map(([key, value]) => (
            <span key={key} className={value && value !== tradeDate ? "vm-health-bad" : value ? "" : "vm-health-missing"}>
              {SOURCE_LABELS[key] || key} {value || (key === "stock_archive" ? "未归档" : "缺")}
            </span>
          ))}
          {(data.warnings || []).map((warning) => (
            <span key={`${warning.code}-${warning.message}`} className="vm-health-bad" title={warning.code}>
              {warning.message}
            </span>
          ))}
          <span className="vm-health-rule">规则 {data.rule_version}</span>
        </div>
      )}
      {emptyText ? (
        <div className="market-core-loading">{emptyText}</div>
      ) : data ? (
        <>
          <VerificationRows rows={data.rows} onSelectSector={onSelectSector} />
          <small className="vm-disclaimer">描述性核验，不构成买点；个股层未核验不阻断「成立」，风格/板块/数据任一缺档最多「存疑」。</small>
        </>
      ) : null}
      {data && data.available && (
        <div className="vm-anomalies" aria-label="异动发现">
          <strong>异动发现 · 02 未覆盖</strong>
          {data.anomalies.length === 0 ? (
            <small>今日无满足条件的方向（分位≥85、当日净流入、连续≥2日或5日为正）</small>
          ) : (
            data.anomalies.map((item) => (
              <button key={item.board_code} type="button" className="vm-anomaly" title={item.reason} onClick={() => onSelectSector?.(item.sector)}>
                <b>{item.sector}</b><small>分位 {item.score_pctile}</small>
              </button>
            ))
          )}
        </div>
      )}
    </section>
  );
}

export default memo(VerificationMatrixPanel);
