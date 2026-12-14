"use client";

import { memo, useEffect, useState } from "react";
import { Check, Copy, Download, LoaderCircle } from "lucide-react";
import dayjs from "dayjs";

function MarketHeatHeader({
  date,
  loading,
  onDateChange,
  onRefresh,
  onExport,
  onCopy,
  exporting,
  exportMode = "download",
  exportStatus,
  exportHint = "",
  embedded = false,
}: {
  date: string;
  loading: boolean;
  onDateChange: (value: string) => void;
  onRefresh: () => void;
  onExport: () => void;
  onCopy?: () => void;
  exporting: boolean;
  exportMode?: "download" | "copy";
  exportStatus: "idle" | "done" | "copied" | "error";
  exportHint?: string;
  embedded?: boolean;
}) {
  // 渲染期读钟=烧构建时刻：React 不修补属性差异，max 会钉死在构建日
  // （旧 .next 产物 max=2026-09-04 实证）——挂载后落定（P2-2 同族修复）
  const [maxDate, setMaxDate] = useState("");
  useEffect(() => {
    setMaxDate(dayjs().format("YYYY-MM-DD"));
  }, []);
  // 盘中时刻标签随总览全收盘口径退出（2026-11-03）：日期即收盘交易日
  const dateLabel = "交易日";
  const isDownloading = exporting && exportMode === "download";
  const isCopying = exporting && exportMode === "copy";
  const downloadLabel = isDownloading
    ? "生成中"
    : exportStatus === "done"
      ? "已导出"
      : exportStatus === "error" && exportMode === "download"
        ? "导出失败"
        : "导出 PNG";
  const copyLabel = isCopying
    ? "复制中"
    : exportStatus === "copied"
      ? "已复制"
      : exportStatus === "error" && exportMode === "copy"
        ? "复制失败"
        : "复制图片";
  const exportButtons = (
    <>
      <button type="button" className="btn btn-light market-heat-export" onClick={onExport} disabled={loading || exporting}>
        {isDownloading ? (
          <LoaderCircle aria-hidden="true" className="market-heat-export-spinner" />
        ) : exportStatus === "done" ? (
          <Check aria-hidden="true" className="market-heat-export-check" />
        ) : (
          <Download aria-hidden="true" />
        )}
        {downloadLabel}
      </button>
      {onCopy && (
        <button
          type="button"
          className="btn btn-light market-heat-export"
          onClick={onCopy}
          disabled={loading || exporting}
          title="复制盘面总览 PNG 到剪贴板，可直接到微信 ⌘V 粘贴"
        >
          {isCopying ? (
            <LoaderCircle aria-hidden="true" className="market-heat-export-spinner" />
          ) : exportStatus === "copied" ? (
            <Check aria-hidden="true" className="market-heat-export-check" />
          ) : (
            <Copy aria-hidden="true" />
          )}
          {copyLabel}
        </button>
      )}
      {exportHint && (
        <span
          className={`market-heat-export-hint${exportStatus === "error" ? " is-error" : ""}`}
          role={exportStatus === "error" ? "alert" : "status"}
          aria-live="polite"
        >
          {exportHint}
        </span>
      )}
    </>
  );
  if (embedded) {
    return (
      <div className="market-heat-shell market-heat-embedded-toolbar">
        <div className="market-heat-toolbar-intro">
          <div
            className="market-discipline-motto"
            aria-label="祖训：高开看承接，弱则卖，双峰破位卖，要信早信，不吃鱼尾，格局发不了财，横盘滞涨套人，错了就认，不摊成本，看不懂就空仓，只讲纪律。"
          >
            <strong>祖训：</strong>
            <span>高开看承接</span>
            <span>弱则卖</span>
            <span>双峰破位卖</span>
            <span>要信早信</span>
            <span>不吃鱼尾</span>
            <span>格局发不了财</span>
            <span>横盘滞涨套人</span>
            <span>错了就认，不摊成本</span>
            <span>看不懂就空仓</span>
            <span>只讲纪律</span>
          </div>
        </div>
        <div className="market-heat-actions">
          <label className="market-heat-date-label" htmlFor="market-heat-date">{dateLabel}</label>
          <input
            id="market-heat-date"
            className="market-heat-date"
            type="date"
            max={maxDate || undefined}
            value={date}
            onChange={(event) => onDateChange(event.target.value)}
          />
          <button type="button" className="btn btn-light" onClick={onRefresh} disabled={loading}>
            {loading ? "刷新中" : "刷新数据"}
          </button>
          {exportButtons}
        </div>
      </div>
    );
  }
  return (
    <header className="market-heat-header">
      <div className="market-heat-shell market-heat-header-inner">
        <div className="market-heat-brand">
          <span className="market-heat-mark">养</span>
          <div>
            <span className="market-heat-overline">情绪 · 主线 · 周期</span>
            <h1>养家视角</h1>
          </div>
        </div>
        <div className="market-heat-actions">
          <label className="market-heat-date-label" htmlFor="market-heat-date">{dateLabel}</label>
          <input
            id="market-heat-date"
            className="market-heat-date"
            type="date"
            max={maxDate || undefined}
            value={date}
            onChange={(event) => onDateChange(event.target.value)}
          />
          <button type="button" className="btn btn-light" onClick={onRefresh} disabled={loading}>
            {loading ? "刷新中" : "刷新数据"}
          </button>
          {exportButtons}
        </div>
      </div>
    </header>
  );
}

export default memo(MarketHeatHeader);
