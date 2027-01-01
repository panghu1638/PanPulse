"use client";

import { memo, useMemo } from "react";
import dynamic from "next/dynamic";
import type { IntradayMarketAmount, IntradayReversalUnlock, IntradayStateMonitor, IntradayStatePoint } from "@/types";

const ReactECharts = dynamic(
  () => import("echarts-for-react").then((mod) => mod.default),
  { ssr: false, loading: () => null },
);
import echartsCore, { CHART_THEME } from "@/lib/echartsCore";

type SeriesKey = "main_force" | "retail_force" | "super_large_net_yi" | "mid_net_yi" | "small_net_yi" | "force_gap";

// 主力=超大+大单由前端合成；散户镜像=中+小单合成；差值带=(主力)-(散户)。
// 超大单≈机构级动向、中单≈中户、小单≈散户为单笔金额分档对账户身份口径
// 的通行近似，足注明示不冒充。差值带直接回答「谁在进谁在出」：正值=主力
// 主导（大钱流入），负值=散户主导（小钱接盘）。
//
// 2026-10-16 红买绿卖改版（用户拍板「资金红买进绿卖出」，与 claude-partner
// 联审定稿）：主力/散户两条主线颜色不再表达身份、改表达方向——净额>0
// 红（净流入/买）、<0 绿（净流出/卖），与项目 --up/--down 同值；身份改靠
// 线宽（主力 3px 实线+圆点 vs 散户 1.8px 虚线[6,3]）+右缘 endLabel 双保险
// （联审：同为净流入时两线皆红，仅靠宽度快扫会丢）。零轴±0.05亿（五千万）
// 设死区显灰，防资金在零轴振荡时红绿频闪（联审要求，勿删）。四档原始曲线
// 保持身份色不动——深钻用，颜色改方向则身份崩。差值带 tint 负值蓝改绿
// 统一红绿语言，但差值语义是「主导方」非直接买卖，脚注明示防误读。
// 色盲可及性（联审）：tooltip 数字除红绿着色外附「净流入/净流出」文字。
const UP_HEX = "#d84a4a"; // 项目 --up 同值：红=净流入（买）
const DOWN_HEX = "#168c7c"; // 项目 --down 同值：绿=净流出（卖）
const NEUTRAL_HEX = "#64748b"; // 零轴死区：±0.05亿内视为平衡，不红绿频闪
const DEAD_ZONE_YI = 0.05;

/** 主线红买绿卖的段色（visualMap pieces）：>死区红、<死区绿、死区内灰。
 * 导出供测试锁行为（联审：零轴切换逻辑必须可回归验证，勿凭记忆改阈值） */
export function directionPieces(): Array<{ gt?: number; lt?: number; gte?: number; lte?: number; color: string }> {
  return [
    { gt: DEAD_ZONE_YI, color: UP_HEX },
    { lt: -DEAD_ZONE_YI, color: DOWN_HEX },
    { gte: -DEAD_ZONE_YI, lte: DEAD_ZONE_YI, color: NEUTRAL_HEX },
  ];
}
/** 替补口径源集（双替补链 2026-10-20）：bkzj 行业分区 + thsdk 全市场四档。
 * 导出供测试锁行为——tooltip「替补口径」标注与脚注计数都以此为准，
 * 新增替补源时必须同步登记，否则点位静默丢标注 */
const INDUSTRY_PARTITION_SOURCE = "industry_partition_v1";
const THS_MARKET_SOURCE = "ths_market_v1";
const SINA_MONEYFLOW_SOURCE = "sina_moneyflow_v1";
const FALLBACK_TIER_SOURCES = new Set([INDUSTRY_PARTITION_SOURCE, THS_MARKET_SOURCE, SINA_MONEYFLOW_SOURCE]);
export function isFallbackTierSource(tierSource: string | null | undefined): boolean {
  return tierSource != null && FALLBACK_TIER_SOURCES.has(tierSource);
}

/** 2026-12-18 独立容灾轨元数据（与 THS 分口径独立成线，绝不跨源连线）。 */
const FALLBACK_TRACK_META: Record<
  string,
  { label: string; short: string; hint: string; mainColor: string; retailColor: string }
> = {
  [INDUSTRY_PARTITION_SOURCE]: {
    label: "东财 bkzj 容灾轨",
    short: "东财bkzj",
    hint: "申万二级128板成交额分档·近零和",
    mainColor: "#d97706",
    retailColor: "#0284c7",
  },
  [SINA_MONEYFLOW_SOURCE]: {
    label: "新浪 MoneyFlow 容灾轨",
    short: "新浪",
    hint: "全市场主买−主卖·主力=r0/散户=非主力",
    mainColor: "#7c3aed",
    retailColor: "#0f766e",
  },
};

const SERIES: Array<{ key: SeriesKey; label: string; hint: string; color: string }> = [
  { key: "main_force", label: "主力", hint: "超大+大单", color: "#c9403a" },
  { key: "retail_force", label: "散户", hint: "中+小单", color: "#3579b8" },
  { key: "force_gap", label: "主力-散户差值", hint: "正值=主力主导", color: "#8b5cf6" },
  { key: "super_large_net_yi", label: "超大单", hint: "≈机构", color: "#d97e2f" },
  { key: "mid_net_yi", label: "中单", hint: "≈中户", color: "#6e7f8a" },
  { key: "small_net_yi", label: "小单", hint: "≈散户", color: "#94a3b8" },
];

/** x 轴抽稀标签：只显整半点/关键时点（25 档 V2 网格下防拥挤） */
const X_AXIS_LABELED_TIMES = new Set([
  "09:30", "10:00", "10:30", "11:00", "11:30",
  "13:00", "13:30", "14:00", "14:30", "15:00",
]);

function tierValue(point: IntradayStatePoint, key: SeriesKey): number | null {
  const tiers = point.tier_totals;
  if (!tiers) return null;
  if (key === "main_force") {
    const sl = tiers.super_large_net_yi;
    const lg = tiers.large_net_yi;
    return sl == null || lg == null ? null : sl + lg;
  }
  if (key === "retail_force") {
    const mid = tiers.mid_net_yi;
    const small = tiers.small_net_yi;
    return mid == null || small == null ? null : mid + small;
  }
  if (key === "force_gap") {
    const mf = tierValue(point, "main_force");
    const rf = tierValue(point, "retail_force");
    return mf == null || rf == null ? null : mf - rf;
  }
  const value = tiers[key];
  return value == null ? null : value;
}

function signedYi(value: number, digits = 0): string {
  return `${value >= 0 ? "+" : ""}${value.toFixed(digits)}亿`;
}

const REVERSAL_MIN_VALID_PEAK_YI = 50;

/** 2026-12-16 拍板：反转五闸峰值回撤胶囊三态格式化。
 * - 有效正峰（≥50亿）仍在正值回撤：显示 0–100% 百分比；
 * - 有效正峰翻负：改为「峰+X亿→转负-Y亿」（避免 >100% 畸变）；
 * - 微弱正脉冲（如开盘 +19.3亿→-150亿）或全天负值（含旧缓存 >100% 残值）：隐藏。 */
export function formatReversalGivebackBadge(
  metrics?: {
    giveback_pct?: number | null;
    peak_net_yi?: number | null;
    main_net_yi?: number | null;
  } | null,
): string | null {
  if (!metrics) return null;
  const pct = metrics.giveback_pct;
  const peak = metrics.peak_net_yi;
  const cur = metrics.main_net_yi;
  if (
    pct != null
    && Number.isFinite(pct)
    && pct >= 0
    && pct <= 100
    && (peak == null || peak >= REVERSAL_MIN_VALID_PEAK_YI)
  ) {
    return `峰值回撤 ${pct.toFixed(1)}%`;
  }
  if (
    peak != null
    && Number.isFinite(peak)
    && peak >= REVERSAL_MIN_VALID_PEAK_YI
    && cur != null
    && Number.isFinite(cur)
    && cur < 0
  ) {
    const curText = Math.abs(cur) < 10 ? cur.toFixed(1) : cur.toFixed(0);
    return `峰+${peak.toFixed(0)}亿→转负${curText}亿`;
  }
  return null;
}

/** 基准日显示名：紧跟的上一留档日未必是「昨日」（节假日/留档断日），如实标日期。 */
function prevDayLabel(previousDate: string | null | undefined): string {
  if (!previousDate) return "昨日";
  return `${previousDate.slice(5).replace("-", "/")}`;
}

/** 四档→主力/散户/差值合成 → ECharts option。缺口点保持 null：connectNulls=false
 * 在缺口断线（旧 SVG 版 segmentsOf 同语义——过滤缺口会把缺失时段画成等距连线）。 */
function buildTierChartOption(
  points: IntradayStatePoint[],
  valuesByKey: Map<SeriesKey, Array<number | null>>,
  activeFallbackSources: string[],
  curveMarkers?: IntradayReversalUnlock["curve_markers"] | null,
) {
  const times = points.map((point) => point.snapshot_at.slice(11, 16));
  const fallbackAt = points.map((point) => isFallbackTierSource(point.tier_source));
  const mainValues = valuesByKey.get("main_force") ?? [];

  // 2026-12-08 拍板：在主力曲线上标出穿零反包 / 回踩确认 / 5闸试错买点 / 证伪收回
  const markPointData: Array<{
    name: string;
    value: string;
    coord: [string, number];
    itemStyle: { color: string };
  }> = [];
  const pushMarker = (bucket: string | null | undefined, label: string, color: string) => {
    if (!bucket) return;
    const idx = times.indexOf(bucket);
    if (idx < 0) return;
    const y = mainValues[idx];
    if (y == null) return;
    markPointData.push({
      name: label,
      value: label,
      coord: [bucket, y],
      itemStyle: { color },
    });
  };
  if (curveMarkers) {
    pushMarker(curveMarkers.cross_zero_bucket, "穿零", "#f59e0b");
    pushMarker(curveMarkers.pullback_ok_bucket, "回踩稳", "#0ea5e9");
    pushMarker(curveMarkers.unlock_bucket, "5闸试错", "#10b981");
    pushMarker(curveMarkers.revoked_bucket, "证伪收回", "#e11d48");
  }
  return {
    grid: { left: 58, right: 52, top: 14, bottom: 26 },
    // 主线红买绿卖（2026-10-16）：visualMap 分段接管主力/散户两线颜色，
    // dimension=1（y 值）；seriesIndex=[0,1] 对应 SERIES 顺序，勿重排
    visualMap: {
      show: false,
      type: "piecewise" as const,
      dimension: 1,
      seriesIndex: [0, 1],
      pieces: directionPieces(),
    },
    tooltip: {
      trigger: "axis" as const,
      axisPointer: { type: "line" as const, lineStyle: { color: "#b7c1c8" } },
      backgroundColor: "#fff",
      borderColor: "#dfe4e7",
      textStyle: { fontSize: 12, color: "#2d3943" },
      formatter: (params: Array<{ marker: string; seriesName: string; value: number | null; axisValueLabel?: string; dataIndex: number }>) => {
        const first = params[0];
        const idx = first?.dataIndex ?? 0;
        const pt = points[idx];
        const fbSrc = pt?.fallback_tier_source ?? null;
        const fbMeta = fbSrc ? FALLBACK_TRACK_META[fbSrc] : null;
        const hasFallbackOnly = Boolean(fbSrc && pt?.tier_totals == null);
        const headSuffix = fallbackAt[idx]
          ? "（替补口径）"
          : hasFallbackOnly && fbMeta
            ? `（${fbMeta.label}·非THS口径）`
            : "";
        const head = `<b>${first?.axisValueLabel ?? ""}</b> 累计净额${headSuffix}`;
        // 数字红绿着色+净流入/净流出文字双编码（联审：红绿色盲可及性）
        const visible = params.filter((p) => {
          const isFbSeries = p.seriesName.includes("容灾");
          if (isFbSeries && p.value == null) return false;
          if (hasFallbackOnly && !isFbSeries && p.value == null) return false;
          return true;
        });
        const lines = (visible.length > 0 ? visible : params).map((p) => {
          const v = p.value;
          const tone = v == null ? "#525c66" : v > DEAD_ZONE_YI ? UP_HEX : v < -DEAD_ZONE_YI ? DOWN_HEX : NEUTRAL_HEX;
          const flow = v == null ? "" : v > DEAD_ZONE_YI ? " 净流入" : v < -DEAD_ZONE_YI ? " 净流出" : " 平衡";
          return `${p.marker} ${p.seriesName}  <b style="color:${tone}">${v == null ? "断线（口径缺失）" : signedYi(v, 1) + flow}</b>`;
        });
        return [head, ...lines].join("<br/>");
      },
    },
    xAxis: {
      type: "category" as const,
      data: times,
      boundaryGap: false,
      axisTick: { show: false },
      axisLine: { lineStyle: { color: "#dfe4e7" } },
      // 抽稀（2026-10-13）：V2 25 档拥挤，只显整半点标签，其余空串
      axisLabel: {
        fontSize: 10,
        color: "#525c66",
        interval: 0,
        formatter: (value: string) => (X_AXIS_LABELED_TIMES.has(value) ? value : ""),
      },
    },
    yAxis: {
      type: "value" as const,
      axisLabel: { fontSize: 10, color: "#525c66", formatter: "{value}亿" },
      splitLine: { lineStyle: { color: "#eef1f3" } },
    },
    series: [
      ...SERIES.map((def, index) => {
      const isMain = def.key === "main_force";
      const isRetail = def.key === "retail_force";
      const isGap = def.key === "force_gap";
      // 主线（主力/散户）颜色交 visualMap 按净额方向分段红绿，不设固定色；
      // 身份靠线宽+虚实+右缘 endLabel 三重区分（联审：同为净流入时两线皆红，
      // 仅靠宽度快扫会丢）——散户虚线[6,3]与差值[4,4]是不同 dash pattern
      const directionColored = isMain || isRetail;
      return {
        name: def.label,
        type: "line" as const,
        data: valuesByKey.get(def.key) ?? [],
        symbol: "circle" as const,
        symbolSize: isMain ? 6 : isGap ? 0 : 4,
        showSymbol: !isGap,
        connectNulls: false,
        lineStyle: {
          width: isMain ? 3 : isRetail ? 1.8 : isGap ? 1.8 : 1.2,
          ...(directionColored ? {} : { color: def.color }),
          type: isRetail ? ([6, 3] as const) : isGap ? ([4, 4] as const) : ("solid" as const),
        },
        ...(directionColored
          ? {
              // 右缘常驻身份标签：不管线被 visualMap 涂成什么色都能读出是谁
              endLabel: { show: true, formatter: def.label, color: "#525c66", fontSize: 10, distance: 4 },
            }
          : { itemStyle: { color: def.color } }),
        emphasis: { focus: "series" as const },
        ...(isGap
          ? {
              // 差值带：正负填充区——正值（主力主导）红/负值（散户主导）绿，
              // 与主线红买绿卖同语言；差值=主导方非直接买卖，脚注明示
              areaStyle: {
                color: (params: { dataIndex: number }) => {
                  const value = (valuesByKey.get("force_gap") ?? [])[params.dataIndex];
                  return value != null && value >= 0
                    ? "rgba(216, 74, 74, .12)"
                    : "rgba(22, 140, 124, .12)";
                },
              },
              markLine: {
                silent: true,
                symbol: "none",
                lineStyle: { type: "dashed" as const, color: "#94a3ad", width: 1 },
                label: { formatter: "0", fontSize: 10, color: "#94a3ad" },
                data: [{ yAxis: 0 }],
              },
            }
          : {}),
        ...(isMain
          ? {
              // 主力面积 tint 跟随净额方向（死区内灰）：红=净流入区、绿=净流出区
              areaStyle: {
                color: (params: { dataIndex: number }) => {
                  const value = (valuesByKey.get("main_force") ?? [])[params.dataIndex];
                  if (value == null) return "rgba(148, 163, 184, .06)";
                  if (value > DEAD_ZONE_YI) return "rgba(216, 74, 74, .10)";
                  if (value < -DEAD_ZONE_YI) return "rgba(22, 140, 124, .10)";
                  return "rgba(100, 116, 139, .08)";
                },
              },
              markLine: {
                silent: true,
                symbol: "none",
                lineStyle: { type: "dashed" as const, color: "#94a3ad", width: 1 },
                label: { formatter: "0", fontSize: 10, color: "#94a3ad" },
                data: [{ yAxis: 0 }],
              },
              ...(markPointData.length > 0
                ? {
                    markPoint: {
                      symbol: "pin",
                      symbolSize: 42,
                      label: { fontSize: 9, fontWeight: "bold" as const, color: "#fff" },
                      data: markPointData,
                    },
                  }
                : {}),
            }
          : {}),
        z: SERIES.length - index + (isMain ? 10 : 0),
      };
    }),
      // 容灾轨追加在 SERIES（index 0..5）之后，绝不被 visualMap seriesIndex:[0,1] 误染色
      ...activeFallbackSources.flatMap((src) => {
        const meta = FALLBACK_TRACK_META[src];
        if (!meta) return [];
        const mainData = points.map((p) =>
          p.fallback_tier_source === src && p.fallback_tier_totals?.main_net_yi != null
            ? p.fallback_tier_totals.main_net_yi
            : null,
        );
        const retailData = points.map((p) =>
          p.fallback_tier_source === src && p.fallback_tier_totals?.retail_net_yi != null
            ? p.fallback_tier_totals.retail_net_yi
            : null,
        );
        return [
          {
            name: `主力·${meta.short}容灾`,
            type: "line" as const,
            data: mainData,
            symbol: "diamond" as const,
            symbolSize: 7,
            showSymbol: true,
            connectNulls: false,
            lineStyle: { width: 2.4, color: meta.mainColor, type: [6, 3] as const },
            itemStyle: { color: meta.mainColor },
            emphasis: { focus: "series" as const },
            z: 9,
          },
          {
            name: `散户·${meta.short}容灾`,
            type: "line" as const,
            data: retailData,
            symbol: "circle" as const,
            symbolSize: 5,
            showSymbol: true,
            connectNulls: false,
            lineStyle: { width: 1.6, color: meta.retailColor, type: [2, 3] as const },
            itemStyle: { color: meta.retailColor },
            emphasis: { focus: "series" as const },
            z: 8,
          },
        ];
      }),
    ],
  };
}

function IntradayTierCurve({
  data,
  amount,
  reversalUnlock,
  loading,
}: {
  data: IntradayStateMonitor | null;
  amount?: IntradayMarketAmount | null;
  reversalUnlock?: IntradayReversalUnlock | null;
  loading: boolean;
}) {
  // 保留全部时点（含缺失/无口径点）：缺口点值为 null，ECharts 在此断线——
  // 过滤掉缺口点会把缺失时段画成等距连线，与午休跳桶视觉上无法区分
  const points = useMemo(() => data?.timeline ?? [], [data]);
  // 双替补链计数（2026-10-20）：bkzj 与 thsdk 分开计，脚注明示当日混口径风险
  const fallbackCounts = useMemo(() => {
    let industry = 0;
    let ths = 0;
    for (const point of points) {
      if (point.tier_source === INDUSTRY_PARTITION_SOURCE) industry += 1;
      else if (point.tier_source === THS_MARKET_SOURCE) ths += 1;
    }
    return { industry, ths, total: industry + ths };
  }, [points]);

  const tradeDate = data?.trade_date;
  const isPostCutover = Boolean(tradeDate && tradeDate >= "2026-10-22");
  const thsdkRoute = data?.source_routing?.find((item) => item.key === "thsdk");
  const thsdkUnavailable = isPostCutover && thsdkRoute?.status === "unavailable";
  const missingTierRecorded = useMemo(
    () => points.filter((point) => !point.missing && point.tier_totals == null).length,
    [points],
  );
  const fallbackTrackInfo = useMemo(() => {
    const counts: Record<string, number> = {};
    let latest: {
      hhmm: string;
      source: string;
      main: number | null;
      retail: number | null;
      gap: number | null;
    } | null = null;
    for (const point of points) {
      const src = point.fallback_tier_source;
      const tot = point.fallback_tier_totals;
      if (!src || !tot || !FALLBACK_TRACK_META[src]) continue;
      if (tot.main_net_yi == null && tot.retail_net_yi == null) continue;
      counts[src] = (counts[src] ?? 0) + 1;
      latest = {
        hhmm: point.snapshot_at.slice(11, 16),
        source: src,
        main: tot.main_net_yi ?? null,
        retail: tot.retail_net_yi ?? null,
        gap: tot.force_gap_yi ?? null,
      };
    }
    const sources = Object.keys(counts);
    return { counts, sources, latest, total: Object.values(counts).reduce((a, b) => a + b, 0) };
  }, [points]);
  const showOutageBanner =
    thsdkUnavailable || (isPostCutover && (missingTierRecorded >= 2 || fallbackTrackInfo.total > 0));
  const chart = useMemo(() => {
    if (points.length < 1) return null;
    const valuesByKey = new Map<SeriesKey, Array<number | null>>();
    let hasNumeric = false;
    for (const def of SERIES) {
      const values = points.map((point) => tierValue(point, def.key));
      if (values.some((value) => value != null)) hasNumeric = true;
      valuesByKey.set(def.key, values);
    }
    if (!hasNumeric && fallbackTrackInfo.sources.length === 0) return null;
    const markers =
      reversalUnlock && (!tradeDate || reversalUnlock.trade_date === tradeDate)
        ? reversalUnlock.curve_markers
        : null;
    return buildTierChartOption(points, valuesByKey, fallbackTrackInfo.sources, markers);
  }, [points, reversalUnlock, tradeDate, fallbackTrackInfo.sources]);

  const latestValues = useMemo(() => {
    const map = new Map<SeriesKey, number | null>();
    for (const def of SERIES) {
      const series = points.map((point) => tierValue(point, def.key));
      map.set(def.key, [...series].reverse().find((value) => value != null) ?? null);
    }
    return map;
  }, [points]);

  const panelHead = (
    <div className="market-heat-panel-head compact">
      <div>

        <h2>全天资金分层曲线</h2>
        <p>主力（超大+大）与散户（中+小）谁在进、谁在出——主线红=净流入、绿=净流出，差值带直接回答主导方；下方四档原始曲线供深钻。</p>
      </div>
    </div>
  );

  if (loading && !data) {
    return (
      <section className="market-heat-panel intraday-tier-curve" aria-label="全天资金分层曲线">
        {panelHead}
        <div className="intraday-tier-empty">正在读取分层资金序列...</div>
      </section>
    );
  }

  // 盘中节奏升级第 1 步（2026-09-08）：量能日期校验——后端跨日缓存修复(#3)后的
  // 前端防线，amount 属前一日时按冻结档案标注，绝不当今日量能展示
  const amountStale = Boolean(
    amount && amount.status === "ready" && data?.trade_date && amount.trade_date !== data.trade_date,
  );

  return (
    <section className="market-heat-panel intraday-tier-curve" id="intraday-tier-flow" aria-label="全天资金分层曲线">
      {panelHead}
      {amount && amount.status === "ready" ? (
        <div className="intraday-tier-amount">
          <span className="intraday-tier-amount-label">量能</span>
          {amountStale && (
            <small className="intraday-tier-amount-note" title="量能数据属前一日档案">
              [{amount.trade_date}档案]
            </small>
          )}
          <b>{amount.cumulative_yi.toLocaleString("zh-CN", { maximumFractionDigits: 0 })}亿</b>
          <small>{amount.is_full_day ? "全天" : `截至${amount.as_of_minute}`}</small>
          {amount.change_pct != null ? (
            <small>
              较{prevDayLabel(amount.previous_date)}同期（{amount.previous_minute}）
              <b className={amount.change_pct >= 0 ? "text-up" : "text-down"}>
                {amount.change_pct >= 0 ? "+" : ""}{amount.change_pct}%
              </b>
              {amount.trend ? `（${amount.trend}）` : null}
            </small>
          ) : amount.previous_incomplete ? (
            <small className="intraday-tier-amount-note">
              {prevDayLabel(amount.previous_date)}留档只录到 {amount.previous_minute}，与本期{amount.is_full_day ? "全天" : `截至${amount.as_of_minute}`}不可比 · 对比停用
            </small>
          ) : amount.previous_date == null ? (
            <small className="intraday-tier-amount-note">昨日同期留档积累中，次一交易日起启用对比</small>
          ) : null}
        </div>
      ) : null}
      {showOutageBanner ? (
        <div
          role="status"
          className="intraday-tier-outage flex flex-wrap items-center gap-x-2 gap-y-1 mb-2 px-3 py-2 rounded border border-amber-300 bg-amber-50/90 text-xs text-amber-900 dark:border-amber-700/60 dark:bg-amber-950/40 dark:text-amber-200"
        >
          {fallbackTrackInfo.latest ? (() => {
            const meta = FALLBACK_TRACK_META[fallbackTrackInfo.latest.source];
            const bkzjN = fallbackTrackInfo.counts[INDUSTRY_PARTITION_SOURCE] ?? 0;
            const sinaN = fallbackTrackInfo.counts[SINA_MONEYFLOW_SOURCE] ?? 0;
            const parts: string[] = [];
            if (bkzjN > 0) parts.push(`东财bkzj ${bkzjN}档`);
            if (sinaN > 0) parts.push(`新浪 ${sinaN}档`);
            return (
              <>
                <span className="font-semibold">
                  同花顺主源断供 · 已自动切入【{meta.label}】
                </span>
                <span className="font-mono">
                  {fallbackTrackInfo.latest.hhmm} 主力{" "}
                  <b>{fallbackTrackInfo.latest.main == null ? "--" : signedYi(fallbackTrackInfo.latest.main, 1)}</b>
                  {" · "}散户{" "}
                  <b>{fallbackTrackInfo.latest.retail == null ? "--" : signedYi(fallbackTrackInfo.latest.retail, 1)}</b>
                  {fallbackTrackInfo.latest.gap != null ? (
                    <>{" · "}差值 <b>{signedYi(fallbackTrackInfo.latest.gap, 1)}</b></>
                  ) : null}
                </span>
                <span className="opacity-85">
                  （{parts.join(" / ")}；{meta.hint}；独立虚线不与 THS 连线，不触发主力撤逃与五闸硬判定
                  {thsdkRoute?.status === "unavailable" ? `；THS ${thsdkRoute.status_label}` : ""}）
                </span>
              </>
            );
          })() : (
            <>
              <span className="font-semibold">
                {missingTierRecorded > 0
                  ? `同花顺主源断供：已有 ${missingTierRecorded} 个已落库时点缺少分层资金`
                  : "同花顺主源暂不可用"}
              </span>
              <span>
                （容灾源东财 bkzj / 新浪当前暂无有效点，断线留白
                {thsdkRoute?.status === "unavailable" ? `；${thsdkRoute.status_label}` : ""}
                ；可在 backend/.env 配置自有 THS_USERNAME / THS_PASSWORD 脱离公共游客池，或等待恢复）
              </span>
            </>
          )}
        </div>
      ) : null}
      {chart ? (
        <>
          {reversalUnlock && reversalUnlock.metrics && (!data?.trade_date || reversalUnlock.trade_date === data.trade_date) && (
            <div className="flex flex-wrap items-center gap-2 mb-2 text-xs text-slate-600 dark:text-slate-300">
              {reversalUnlock.curve_markers?.cross_zero_bucket && (
                <span className="px-2 py-0.5 rounded bg-amber-100/80 dark:bg-amber-950/50 text-amber-800 dark:text-amber-300 font-semibold">
                  穿零反包 {reversalUnlock.curve_markers.cross_zero_bucket}
                </span>
              )}
              {reversalUnlock.curve_markers?.pullback_ok_bucket && (
                <span className="px-2 py-0.5 rounded bg-sky-100/80 dark:bg-sky-950/50 text-sky-800 dark:text-sky-300 font-semibold">
                  回踩不破零 {reversalUnlock.curve_markers.pullback_ok_bucket}
                </span>
              )}
              {reversalUnlock.curve_markers?.unlock_bucket && (
                <span className="px-2 py-0.5 rounded bg-emerald-100/80 dark:bg-emerald-950/50 text-emerald-800 dark:text-emerald-300 font-bold">
                  5闸试错买点 {reversalUnlock.curve_markers.unlock_bucket}
                </span>
              )}
              {reversalUnlock.curve_markers?.revoked_bucket && (
                <span className="px-2 py-0.5 rounded bg-rose-100/80 dark:bg-rose-950/50 text-rose-800 dark:text-rose-300 font-bold">
                  证伪收回 {reversalUnlock.curve_markers.revoked_bucket}
                </span>
              )}
              {(() => {
                const badge = formatReversalGivebackBadge(reversalUnlock.metrics);
                return badge ? (
                  <span className="font-mono opacity-80">{badge}</span>
                ) : null;
              })()}
            </div>
          )}
          <div className="intraday-tier-legend">
        {SERIES.map((line) => {
          const latest = latestValues.get(line.key) ?? null;
          return (
            <span
              key={line.key}
              className="intraday-tier-legend-item"
              title={`${line.label}（${line.hint}）最新累计净额${line.key === "main_force" || line.key === "retail_force" ? "· 红买绿卖" : ""}`}
            >
              {/* 主线双 chip：红/绿各一，提示「颜色=方向」而非固定身份色 */}
              {line.key === "main_force" || line.key === "retail_force" ? (
                <>
                  <i className="intraday-tier-chip" style={{ background: UP_HEX }} />
                  <i className="intraday-tier-chip" style={{ background: DOWN_HEX }} />
                </>
              ) : (
                <i className="intraday-tier-chip" style={{ background: line.color }} />
              )}
              {line.label}
              <small>{line.hint}</small>
              <b className={latest != null && latest >= 0 ? "text-up" : "text-down"}>
                {latest == null ? "--" : signedYi(latest)}
              </b>
            </span>
          );
        })}
      </div>
      <div className="intraday-tier-chart">
        <ReactECharts echarts={echartsCore} theme={CHART_THEME} option={chart} style={{ height: 300 }} notMerge lazyUpdate />
      </div>
          <div className="intraday-tier-footnote">
            口径：东财按单笔成交金额分档（非账户身份）；全视野=活跃板块成分跨阵营全局去重并集（个股级，同一只股在多阵营只计一次，仅沪深A股、剔除北交所）；覆盖率不足或旧时点无全局口径时该点断线；主力=超大单+大单；散户=中单+小单；差值=主力−散户（正值=主力主导）。2026-10-22 起新档主源已切为同花顺 wencai 全市场逐股四档（断供时宁缺勿混东财）。配色：主力/散户主线按净额方向红买绿卖（±0.05亿内零轴噪声区显灰防频闪），身份靠线宽+虚实（主力实线带点、散户虚线）+右缘标签；差值带正红/负绿=主导方而非直接买卖方向；四档原始曲线保持固定身份色。
          </div>
          {fallbackCounts.total > 0 && (
            <div className="intraday-tier-footnote">
              替补口径：{fallbackCounts.industry} 个时点个股级源断供，改用申万二级行业分区合计（东财 bkzj 数据域、采集时持久化）——全市场域、含微量北交所/未分类成分，与主源并集口径有小幅口径差；{fallbackCounts.ths} 个时点走同花顺全市场逐股四档（wencai、仅沪深A股、分档阈值与东财不同）。当日可能混用两种替补口径——跨源台阶属口径差非资金异动，悬停逐点标注「替补口径」。
            </div>
          )}
        </>
      ) : (
        <div className="intraday-tier-empty">当前没有可画的分层资金点：当日固定时点全缺或个股级口径不符时逐点断线，量能块照常展示。</div>
      )}
    </section>
  );
}

export default memo(IntradayTierCurve);
