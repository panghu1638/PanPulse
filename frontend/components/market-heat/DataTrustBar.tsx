"use client";

import { memo, useEffect, useRef, useState, type ReactNode } from "react";
import dayjs from "dayjs";
import { ChevronDown } from "lucide-react";
import type { LowPositionEtfOverview, MarketOverview, TechnologyFlowOverview } from "@/types";
import type { DecisionItem } from "./shared";

/**
 * 2026-12-09 P0-1 拍板：ETF 份额物理上晚间/次日才清算，0/N 是「整档待清算」而非故障，
 * 不计入今日判定——不标黄「存在缺口」、不撑开详情，只在覆盖区以中性灰「待清算」呈现。
 */
const ETF_PENDING_LABEL = "待清算";
const ETF_PENDING_NOTE = "ETF份额晚间清算中，不计入今日判定";

/** 行内告警用的短日期：解析失败时原样回显（仍可区分「日期不一致」与「缺档」） */
function shortDate(value: string | undefined): string {
  if (!value) return "--";
  const parsed = dayjs(value);
  return parsed.isValid() ? parsed.format("MM-DD") : value;
}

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
  schedulerChip,
}: {
  data: MarketOverview;
  items: DecisionItem[];
  deferred?: boolean;
  technologyData: TechnologyFlowOverview | null;
  /** 低位ETF（修复雷达）三件套改为可选（2026-12-10 进化审）：总览已停拉 /low-etfs
   *  （decision-workbench 自带 etf_code/recent_etf_flow_yi），未传时信任条只核对
   *  「盘面基准 + 板块资金」双源；仍传入的旧调用方保持三源对齐行为不变 */
  lowEtfData?: LowPositionEtfOverview | null;
  technologyLoading: boolean;
  lowEtfLoading?: boolean;
  technologyError: string;
  lowEtfError?: string;
  /** 2026-12-09 方案 B：调度链心跳 chip 并入信任条同行，消除顶部双行叠床架屋 */
  schedulerChip?: ReactNode;
}) {
  const [detailsOpen, setDetailsOpen] = useState(false);
  const barRef = useRef<HTMLElement | null>(null);
  // 零渲染期读钟（static-prerender-deploy 规范）：挂载后再落定今日日期，避免构建日烧入预渲染 HTML
  const [today, setToday] = useState("");
  useEffect(() => {
    setToday(dayjs().format("YYYY-MM-DD"));
  }, []);
  // 详情浮层收起（2026-12-09 P0-1）：点击条外 / Escape。pointerdown 先于 click 触发，
  // 点「详情」按钮本身落在条内不触发外部关闭，不会被随后的 toggle 抵消成「点不开」。
  // 2026-12-09 同时撤掉旧的「有缺口即自动置为展开」副作用：硬故障改走行内告警摘要，
  // 详情只在用户主动点击时弹出，绝不再把首屏撑高。
  useEffect(() => {
    if (!detailsOpen || typeof document === "undefined") return undefined;
    const close = () => setDetailsOpen(false);
    const onPointerDown = (event: PointerEvent) => {
      if (!barRef.current?.contains(event.target as Node | null)) close();
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") close();
    };
    document.addEventListener("pointerdown", onPointerDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("pointerdown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [detailsOpen]);
  const isToday = Boolean(today) && data.trade_date === today;
  // 2026-12-09 盲审 P1-1：仅当日或近 3 个自然日（覆盖周末晚间未清算）的 ETF 0/N 视为中性「待清算」；
  // 更早历史日的 0/N 属于真实历史归档缺口，保留「整档缺」警告态，避免洗白历史数据缺失。
  const isRecentUnsettledDate = !today || dayjs(today).diff(dayjs(data.trade_date), "day") <= 3;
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
  const etfHistoricalWholeGap = etfWholeGap && !isRecentUnsettledDate;
  const directStatus = technologyData?.direct_sector_funds?.status;
  const directCoverageBroken = directEligible > 0 && directCoverage === 0;
  const directSourceError = directStatus === "unavailable"
    ? "板块直连不可用"
    : directStatus === "degraded"
      ? "板块直连报价降级"
      : directCoverageBroken
        ? "板块直连有效覆盖为0"
        : "";
  // 2026-12-10 进化审：只有调用方真的传了 lowEtf 相关 prop，才把「修复雷达」计入对齐源——
  // 否则详情表会出现空洞的「修复雷达 --」行、对齐文案也只能落到「交易日不一致」
  const hasLowEtf = lowEtfData !== undefined || lowEtfLoading !== undefined || lowEtfError !== undefined;
  const sources = [
    { label: "板块资金", loading: technologyLoading, error: technologyError, date: technologyData?.trade_date },
    ...(hasLowEtf ? [
      { label: "修复雷达", loading: Boolean(lowEtfLoading), error: lowEtfError ?? "", date: lowEtfData?.trade_date },
    ] : []),
  ];
  // 盘面基准恒为第一源：sources 再加板块资金（+可选修复雷达）
  const alignedLabel = sources.length >= 2 ? "三源已对齐" : "双源已对齐";
  const evidenceDeferred = deferred && !technologyLoading && !lowEtfLoading && !technologyData && !lowEtfData;
  const sourcesPending = !evidenceDeferred && sources.some((source) => source.loading || (!source.error && !source.date));
  const alignedSources = sources.filter((source) => !source.loading && !source.error && source.date === data.trade_date).length;
  // 2026-12-09 P0-1 + 盲审 P1-1：当日/近3日 ETF 0/N 属物理未清算，退出 sourceErrors；
  // 更早历史日的 ETF 0/N 仍作为「ETF历史归档缺」进入告警（仅行内提示，不自动撑开详情）。
  const etfHistoricalError = etfHistoricalWholeGap && !sourcesPending && !evidenceDeferred
    ? "ETF历史归档缺"
    : "";
  const sourceErrors = [technologyError, hasLowEtf ? lowEtfError : undefined, directSourceError, etfHistoricalError]
    .filter((text): text is string => Boolean(text));
  const sourceHasError = sourceErrors.length > 0;
  const sourceState = sourceHasError
    ? "存在缺口"
    : evidenceDeferred
      ? "待进入证据区加载"
    : sourcesPending
      ? "正在对齐"
    : alignedSources === sources.length
        ? alignedLabel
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
  // 行内故障摘要（2026-12-09 P0-1）：硬故障 / 交易日不一致直接在单行条内给出原因，
  // 替代旧的「有缺口即自动撑开详情」——一眼可见故障，首屏高度不变
  const mismatchedSources = sourceDateMismatch
    ? sources.filter((source) => source.date !== data.trade_date)
    : [];
  const inlineAlerts = [
    ...sourceErrors,
    ...mismatchedSources.map((source) => `${source.label} ${shortDate(source.date)}`),
  ];
  const detailErrors = [
    ...sourceErrors,
    ...(mismatchedSources.length > 0
      ? [`交易日不一致：${mismatchedSources.map((source) => `${source.label} ${source.date || "--"}`).join("、")}`]
      : []),
  ];
  // 证据区未加载/加载中时 0/N 只是「还没到」，不标「待清算」；历史日走「整档缺」告警而非「待清算」
  const etfPending = coverageReady && etfWholeGap && !etfHistoricalWholeGap;

  return (
    <section ref={barRef} className={`data-trust-bar state-${sourceTone}`} aria-label="数据时间与完整度">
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
        {inlineAlerts.length > 0 && (
          <div className="data-trust-inline-alerts" role="status">
            {inlineAlerts.map((text, idx) => <span key={`${idx}-${text}`} className="data-trust-inline-alert">{text}</span>)}
          </div>
        )}
        {schedulerChip && <div className="data-trust-scheduler">{schedulerChip}</div>}
        <div className="data-coverage-metrics" aria-label={`专项证据覆盖，总池${totalDirections}`}>
          {coverageReady ? (() => {
            // 异常优先：三源全齐时逐项分数是噪音（没人逐个读 78/78），
            // 收成一行短语；任何一项有缺口才展开逐源分数。
            // ETF 整档待清算不算缺口，但仍逐项展示（直连/大单给分数、ETF 给中性「待清算」）
            const hasItemGap = coverageRows.some((row) => row.missing > 0 && !row.wholeGap);
            if (!hasItemGap && !etfWholeGap) {
              return <span><small>证据覆盖</small><b>三路齐备</b></span>;
            }
            return coverageRows.map((row) => (row.wholeGap ? (
              etfHistoricalWholeGap ? (
                <span key={row.key} className="has-gap" title="该历史交易日缺少ETF份额归档">
                  <small>{row.shortLabel}</small>
                  <b>整档缺</b>
                </span>
              ) : (
                <span key={row.key} className="is-pending" title={ETF_PENDING_NOTE}>
                  <small>{row.shortLabel}</small>
                  <b>{ETF_PENDING_LABEL}</b>
                </span>
              )
            ) : (
              <span key={row.key} className={row.missing ? "has-gap" : ""}>
                <small>{row.shortLabel}</small>
                <b>{`${row.valid}/${row.eligible}`}</b>
                {row.missing > 0 && <em>缺{row.missing}</em>}
              </span>
            )));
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
            <span><small>板块资金</small><strong>{technologyData?.trade_date || (technologyLoading ? "对齐中" : "--")}</strong></span>
            {hasLowEtf && <span><small>修复雷达</small><strong>{lowEtfData?.trade_date || (lowEtfLoading ? "对齐中" : "--")}</strong></span>}
          </div>
          <div className="table-responsive">
            <table className="data-trust-detail-table">
              <caption className="sr-only">专项证据覆盖详情</caption>
              <thead><tr><th>专项证据</th><th>有效</th><th>适用</th><th>缺失</th></tr></thead>
              <tbody>
                {coverageRows.map((row) => (
                  <tr key={row.key}>
                    {/* 不适用数折成副注，不再独占一列（2026-12-09 P0-1 精简表格） */}
                    <th>
                      {row.label}
                      {coverageReady && row.notApplicable > 0 && <small>不适用 {row.notApplicable}</small>}
                    </th>
                    <td>{coverageReady ? row.valid : "--"}</td>
                    <td>{coverageReady ? row.eligible : "--"}</td>
                    <td className={coverageReady && row.wholeGap ? (etfHistoricalWholeGap ? "has-gap" : "is-pending") : coverageReady && row.missing > 0 ? "has-gap" : ""}>
                      {coverageReady ? (row.wholeGap ? (etfHistoricalWholeGap ? "整档缺" : ETF_PENDING_LABEL) : row.missing) : "--"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {detailErrors.length > 0 && (
            <p className="data-trust-error">{detailErrors.join("；")}</p>
          )}
          {etfPending && <small className="data-trust-note is-pending">{ETF_PENDING_NOTE}</small>}
          <small className="data-trust-note">无对应模型或ETF的板块计为不适用，不计入缺失。</small>
        </div>
      )}
    </section>
  );
}

export default memo(DataTrustBar);
