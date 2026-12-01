"use client";

import { memo, useEffect, useState } from "react";
import dayjs from "dayjs";
import { ChevronDown } from "lucide-react";
import type { LowPositionEtfOverview, MarketOverview, TechnologyFlowOverview } from "@/types";
import type { DecisionItem } from "./shared";

function DataTrustBar({
  data,
  items,
  deferred = false,
  technologyData,
  lowEtfData,
  technologyLoading,
  lowEtfLoading,
  technologyError,
  lowEtfError,
}: {
  data: MarketOverview;
  items: DecisionItem[];
  deferred?: boolean;
  technologyData: TechnologyFlowOverview | null;
  lowEtfData: LowPositionEtfOverview | null;
  technologyLoading: boolean;
  lowEtfLoading: boolean;
  technologyError: string;
  lowEtfError: string;
}) {
  const [detailsOpen, setDetailsOpen] = useState(false);
  const now = dayjs();
  const isToday = data.trade_date === now.format("YYYY-MM-DD");
  // 总览全收盘口径（2026-11-03 拍板）：只有收盘复盘/历史复盘两态，盘中观察归盘中两页
  const baselineLabel = isToday ? "收盘复盘基线" : "历史复盘基线";
  const generatedAt = data.generated_at && dayjs(data.generated_at).isValid()
    ? (
        // 历史基线的生成时间常是深夜重启重算的产物（周五档案标「02:57 生成」
        // 读着像故障）——历史日期只显到日，只有当天基线才显示到时分（盘中看新鲜度）
        isToday ? dayjs(data.generated_at).format("HH:mm:ss") : dayjs(data.generated_at).format("MM-DD HH:mm")
      )
    : "--";
  const totalDirections = items.length;
  const directEligible = items.filter((item) => item.directFundItem != null).length;
  const directCoverage = items.filter((item) => item.directFundItem != null && item.directFundItem.state !== "insufficient").length;
  const largeOrderEligible = items.filter((item) => item.rotationItem != null || item.repairItem != null).length;
  const largeOrderCoverage = items.filter((item) => (
    (item.rotationItem != null || item.repairItem != null)
    && item.largeOrderNetYi != null
    && item.largeOrderNetRatio != null
  )).length;
  const etfEligible = items.filter((item) => (
    (item.sector_etf_count || 0) > 0
    || (item.rotationItem?.sector_etf_count || 0) > 0
    || item.repairItem != null
  )).length;
  const etfCoverage = items.filter((item) => (
    (
      (item.sector_etf_count || 0) > 0
      || (item.rotationItem?.sector_etf_count || 0) > 0
      || item.repairItem != null
    )
    && item.recentEtfFlowYi != null
  )).length;
  const coverageRows = [
    { key: "direct", label: "板块直连", shortLabel: "直连", valid: directCoverage, eligible: directEligible },
    { key: "large-order", label: "个股大单", shortLabel: "大单", valid: largeOrderCoverage, eligible: largeOrderEligible },
    { key: "etf", label: "ETF份额", shortLabel: "ETF", valid: etfCoverage, eligible: etfEligible },
  ].map((row) => ({
    ...row,
    missing: Math.max(0, row.eligible - row.valid),
    notApplicable: Math.max(0, totalDirections - row.eligible),
    // ETF 分层（2026-11-04）：行业ETF只是板块辅助证据，0/N 是整档源缺口而非 N 个逐项缺失
    wholeGap: row.key === "etf" && row.eligible > 0 && row.valid === 0,
  }));
  const etfWholeGap = coverageRows.some((row) => row.wholeGap);
  const directStatus = technologyData?.direct_sector_funds?.status;
  const directCoverageBroken = directEligible > 0 && directCoverage === 0;
  const directSourceError = directStatus === "unavailable"
    ? "板块直连不可用"
    : directStatus === "degraded"
      ? "板块直连报价降级"
      : directCoverageBroken
        ? "板块直连有效覆盖为0"
        : "";
  const sources = [
    { loading: technologyLoading, error: technologyError, date: technologyData?.trade_date },
    { loading: lowEtfLoading, error: lowEtfError, date: lowEtfData?.trade_date },
  ];
  const evidenceDeferred = deferred && !technologyLoading && !lowEtfLoading && !technologyData && !lowEtfData;
  const sourcesPending = !evidenceDeferred && sources.some((source) => source.loading || (!source.error && !source.date));
  const alignedSources = sources.filter((source) => !source.loading && !source.error && source.date === data.trade_date).length;
  const etfSourceError = etfWholeGap && !sourcesPending && !evidenceDeferred
    ?"ETF份额整档缺，不计入今日判定"
    : "";
  const sourceErrors = [technologyError, lowEtfError, directSourceError, etfSourceError].filter(Boolean);
  const sourceHasError = sourceErrors.length > 0;
  const sourceState = sourceHasError
    ? "存在缺口"
    : evidenceDeferred
      ? "待进入证据区加载"
      : sourcesPending
      ? "正在对齐"
      : alignedSources === sources.length
        ? "三源已对齐"
        : "交易日不一致";
  const coverageReady = !sourcesPending && !evidenceDeferred;
  const sourceDateMismatch = coverageReady && !sourceHasError && alignedSources !== sources.length;
  const sourceTone = sourceHasError || sourceDateMismatch
    ? "warning"
    : evidenceDeferred
      ? "deferred"
      : coverageReady
        ? "ready"
        : "loading";

  useEffect(() => {
    if (sourceHasError || sourceDateMismatch) setDetailsOpen(true);
  }, [sourceDateMismatch, sourceHasError]);

  return (
    <section className={`data-trust-bar state-${sourceTone}`} aria-label="数据时间与完整度">
      <div className="data-trust-line">
        <div className="data-trust-baseline">
          <strong>{baselineLabel}</strong>
          <b>{data.trade_date}</b>
          <small>生成 {generatedAt}{data.is_stale ? " · 缓存" : ""}</small>
        </div>
        <div className="data-trust-source">
          <i aria-hidden="true" />
          <strong>{sourceState}</strong>
        </div>
        <div className="data-coverage-metrics" aria-label={`专项证据覆盖，总池${totalDirections}`}>
          {coverageReady ? (() => {
            // 异常优先：三源全齐时逐项分数是噪音（没人逐个读 78/78），
            // 收成一行短语；任何一项有缺口才展开逐源分数
            const hasAnyGap = coverageRows.some((row) => row.missing > 0);
            if (!hasAnyGap) {
              return <span><small>证据覆盖</small><b>三路齐备</b></span>;
            }
            return coverageRows.map((row) => (
              <span key={row.key} className={row.wholeGap ? "is-deferred" : row.missing ? "has-gap" : ""}>
                <small>{row.shortLabel}</small>
                <b>{row.wholeGap ? "整档缺" : `${row.valid}/${row.eligible}`}</b>
                {row.missing > 0 && !row.wholeGap && <em>缺{row.missing}</em>}
              </span>
            ));
          })() : <span className={evidenceDeferred ? "is-deferred" : "is-loading"}><small>证据覆盖</small><b>{evidenceDeferred ? "待加载" : "计算中"}</b></span>}
        </div>
        <button
          type="button"
          className="data-trust-toggle"
          aria-expanded={detailsOpen}
          aria-controls="data-trust-details"
          onClick={() => setDetailsOpen((current) => !current)}
        >
          <span>详情</span>
          <ChevronDown size={15} aria-hidden="true" />
        </button>
      </div>
      {detailsOpen && (
        <div id="data-trust-details" className="data-trust-details">
          <div className="data-trust-source-dates" aria-label="数据源日期">
            <span><small>盘面基准</small><strong>{data.trade_date}</strong></span>
            <span><small>板块资金 / 跷跷板</small><strong>{technologyData?.trade_date || (technologyLoading ? "对齐中" : "--")}</strong></span>
            <span><small>修复雷达</small><strong>{lowEtfData?.trade_date || (lowEtfLoading ? "对齐中" : "--")}</strong></span>
          </div>
          <div className="table-responsive">
            <table className="data-trust-detail-table">
              <caption className="sr-only">专项证据覆盖详情</caption>
              <thead><tr><th>专项证据</th><th>有效</th><th>适用</th><th>缺失</th><th>不适用</th></tr></thead>
              <tbody>
                {coverageRows.map((row) => (
                  <tr key={row.key}>
                    <th>{row.label}</th>
                    <td>{coverageReady ? row.valid : "--"}</td>
                    <td>{coverageReady ? row.eligible : "--"}</td>
                    <td className={row.missing && !row.wholeGap ? "has-gap" : ""}>{coverageReady ? (row.wholeGap ? "整档缺" : row.missing) : "--"}</td>
                    <td>{coverageReady ? row.notApplicable : "--"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {sourceErrors.length > 0 && (
            <p className="data-trust-error">{sourceErrors.join("；")}</p>
          )}
          <small className="data-trust-note">无对应模型或ETF的板块计为不适用，不计入缺失。</small>
        </div>
      )}
    </section>
  );
}

export default memo(DataTrustBar);
