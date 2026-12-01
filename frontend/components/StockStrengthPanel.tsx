"use client";
import { memo } from "react";
import type { SectorRankResponse, StockStrength, StockStrengthMoneyflowDay } from "@/types";

import { flow as _flow, signed, toneClass } from "@/lib/format";

// ---------- 格式化（红涨绿跌，统一走 lib/format；本面板资金流固定 2 位小数）----------
const flow = (v: number | null) => _flow(v, 2);
const tone = toneClass;
function daysText(days: number | null, window: number) {
  if (days == null) return "--";
  return `${days}/${window}日`;
}

function Tile({ label, value, color, sub }: { label: string; value: string; color?: string; sub?: string }) {
  return (
    <div className="quote-tile">
      <div className="stat-label">{label}</div>
      <div className="text-base font-semibold mt-1 font-mono" style={color ? { color } : undefined}>
        {value}
      </div>
      {sub && <div className="stat-label mt-0.5">{sub}</div>}
    </div>
  );
}

function coloredTile(label: string, v: number | null, fmt: (x: number | null) => string, sub?: string) {
  const c = v == null ? undefined : v >= 0 ? "#ef5350" : "#26a69a";
  return <Tile label={label} value={fmt(v)} color={c} sub={sub} />;
}

function Chip({ text, kind }: { text: string; kind: "up" | "down" | "neutral" }) {
  const color = kind === "up" ? "#ef5350" : kind === "down" ? "#26a69a" : "#6b7280";
  return (
    <span
      className="phase-tag"
      style={{ color, borderColor: color, background: "transparent", fontSize: 12 }}
    >
      {text}
    </span>
  );
}

/** 近7日主力净额条形图（取自原 MoneyFlowPanel 的画法，叠加大单色块）。 */
function FlowBars({ daily }: { daily: StockStrengthMoneyflowDay[] }) {
  if (!daily || daily.length === 0) return null;
  const max = Math.max(...daily.map((d) => Math.abs(d.net_yi || 0)), 0.01);
  return (
    <div className="space-y-1 mt-3">
      {daily.map((d) => {
        const v = d.net_yi || 0;
        const up = v >= 0;
        const w = Math.min(100, (Math.abs(v) / max) * 100);
        const lg = d.large_net_yi || 0;
        const lgShare = v !== 0 ? Math.max(0, Math.min(100, (Math.abs(lg) / Math.abs(v)) * 100)) : 0;
        return (
          <div key={d.date} className="flex items-center gap-2 text-xs">
            <span className="w-12 text-gray-500 shrink-0">{d.date.slice(5)}</span>
            <div className="flex-1 h-4 bg-gray-50 rounded relative overflow-hidden">
              <div className="h-full" style={{ width: `${w}%`, background: up ? "#ef5350" : "#26a69a" }}>
                <div className="h-full" style={{ width: `${lgShare}%`, background: up ? "#c62828" : "#00695c", opacity: 0.55 }} />
              </div>
            </div>
            <span className="w-20 text-right font-mono shrink-0" style={{ color: up ? "#ef5350" : "#26a69a" }}>
              {flow(v)}
            </span>
          </div>
        );
      })}
    </div>
  );
}

function MaBadge({ label, ma, above }: { label: string; ma: number | null; above: boolean | null }) {
  if (ma == null) return null;
  const ok = above !== false;
  return (
    <span
      className="phase-tag"
      style={{
color: above == null ? "#6b7280" : ok ? "#ef5350" : "#26a69a",
borderColor: above == null ? "#d1d5db" : ok ? "#ef5350" : "#26a69a",
        background: "transparent",
        fontSize: 12,
      }}
      title={`${label}=${ma.toFixed(2)}`}
    >
      {label} {above == null ? "—" : ok ? "↑" : "↓"} {above == null ? "" : above ? "站上" : "跌破"}
    </span>
  );
}

/** 同行业当日排名：涨幅/成交额/主力净额三维度位次 + 前五名单，目标个股高亮。 */
function SectorRankStrip({ rank }: { rank: SectorRankResponse }) {
  if (!rank.available) {
    return <div className="stat-label mt-2">同板块排名：{rank.reason || "暂不可用"}</div>;
  }
  const positionLabel =
    rank.pct_rank != null && rank.pct_rank <= 3 ? "领涨梯队"
    : rank.pct_rank != null && rank.pct_rank <= Math.ceil(rank.total / 3) ? "中游"
    : "跟风/落后";
  const rankText = (value: number | null) => (value == null ? "--" : `第${value}/${rank.total}`);

  return (
    <div className="mt-3 pt-3 border-t border-gray-200">
      <div className="flex flex-wrap items-center gap-1.5 mb-2">
        <span className="stat-label">同板块当日排名</span>
        {rank.shell_industry ? (
          <span
            className="phase-tag concept-board-tag"
            style={{ fontSize: 12 }}
            title={`行业壳：${rank.shell_industry} 解释不了走势，实际跟涨 ${rank.board_display || rank.industry}，按概念成分池排名`}
          >
            {rank.board_display || rank.industry} · {positionLabel}
          </span>
        ) : (
          <span className="phase-tag" style={{ fontSize: 12, color: "#546e7a", borderColor: "#b0bec5" }}>
            {rank.industry} · {positionLabel}
          </span>
        )}
        <span className="phase-tag" style={{ fontSize: 12, color: "#ef5350", borderColor: "#ef5350" }}>涨幅 {rankText(rank.pct_rank)}</span>
        <span className="phase-tag" style={{ fontSize: 12, color: "#546e7a", borderColor: "#b0bec5" }}>成交额 {rankText(rank.amount_rank)}</span>
        <span
          className="phase-tag"
          style={{
            fontSize: 12,
            borderColor: rank.mf_rank != null && rank.mf_rank <= 5 ? "#ef5350" : "#b0bec5",
            color: rank.mf_rank != null && rank.mf_rank <= 5 ? "#ef5350" : "#546e7a",
          }}
        >
          主力净额 {rankText(rank.mf_rank)}
        </span>
      </div>
      <div className="flex flex-wrap gap-x-4 gap-y-1 text-xs">
        {rank.top.map((item, index) => {
          const isTarget = item.symbol === rank.symbol;
          return (
            <span key={item.symbol} className={isTarget ? "font-semibold" : "text-gray-600"}>
              <span className="text-gray-400">{index + 1}.</span>
              {item.name}
              <span className={tone(item.pct_chg)} style={{ marginLeft: 4 }}>{signed(item.pct_chg)}</span>
              {isTarget && <span className="text-gray-400" style={{ marginLeft: 2 }}>（本股）</span>}
            </span>
          );
        })}
      </div>
    </div>
  );
}

function StockStrengthPanel({ strength, loading, sectorRank }: {
  strength: StockStrength | null;
  loading: boolean;
  sectorRank?: SectorRankResponse | null;
}) {
  if (loading && !strength) {
    return (
      <section className="tool-panel">

        <h3 className="section-title mt-1">个股强度</h3>
        <div className="text-gray-600 text-sm mt-2">正在加载个股强度...</div>
      </section>
    );
  }
  if (!strength) return null;

  const { stock, moneyflow: mf, sector, family, relative, verdict, notes, as_of_latest } = strength;
  const concepts = strength.concepts ?? [];
  const mfReady = mf.state !== "insufficient";

  return (
    <section className="tool-panel">
      <div className="flex flex-wrap items-end justify-between gap-2 mb-3">
        <div>

          <h3 className="section-title mt-1">个股强度 · 板块 / 资金 / 相对强弱</h3>
        </div>
        <div className="text-right">
          <div className="stat-label">基准 {as_of_latest ? "最新交易日" : "历史复盘"}</div>
          <div className="text-xs text-gray-600 font-mono">{strength.trade_date}</div>
        </div>
      </div>

      {/* 综合判词 */}
      <div className="mb-4 p-3 rounded bg-gray-50 border border-gray-200">
        <strong className="block mb-2">{verdict.headline}</strong>
        <div className="flex flex-wrap gap-1.5">
          {verdict.tags.map((t) => <Chip key={t} text={t} kind="up" />)}
          {verdict.risk_tags.map((t) => <Chip key={`r-${t}`} text={`⚠ ${t}`} kind="down" />)}
          {verdict.tags.length === 0 && verdict.risk_tags.length === 0 && (
            <Chip text="无显著信号" kind="neutral" />
          )}
        </div>
      </div>

      {/* ① 板块 */}
      <div className="mb-4">
        <div className="flex items-baseline gap-2 mb-2">
          <h4 className="section-title text-sm m-0">所属板块</h4>
          <span className="text-sm font-semibold">{sector?.board_name || sector?.industry || "--"}</span>
          {sector?.lifecycle_label && <span className="phase-tag" style={{ fontSize: 12 }}>{sector.lifecycle_label}</span>}
          {sector?.matched && sector?.state_label && <span className="phase-tag" style={{ fontSize: 12 }}>{sector.state_label}</span>}
          {!sector?.matched && sector && <span className="stat-label">（资金明细仅最新交易日）</span>}
        </div>
        {!sector ? (
          <div className="text-gray-600 text-sm">所属板块强度暂不可用。</div>
        ) : (
          <div className="grid grid-cols-2 sm:grid-cols-3 xl:grid-cols-6 gap-px bg-gray-200">
            {coloredTile("板块涨幅", sector.pct_chg_today, signed)}
            <Tile label="上涨家数比" value={sector.up_ratio == null ? "--" : `${sector.up_ratio.toFixed(0)}%`} />
            <Tile label="涨幅分位" value={sector.rank_percentile == null ? "--" : `${sector.rank_percentile.toFixed(0)}%`} sub={sector.rank_total ? `共 ${sector.rank_total} 板块` : undefined} />
            {coloredTile("主力净额", sector.today_net_yi, flow)}
            {coloredTile("5日净额", sector.five_day_net_yi, flow)}
            {coloredTile("10日净额", sector.ten_day_net_yi, flow)}
          </div>
        )}
        {sector?.conclusion && <div className="stat-label mt-2">{sector.conclusion}</div>}
        {family && (
          <div
            className="mt-2 px-2 py-1.5 rounded border flex flex-wrap items-center gap-x-2 gap-y-1"
            style={{ background: family.direction === "bullish" ? "#f0f9f1" : "#fdf3f2", borderColor: family.direction === "bullish" ? "#b9d4c4" : "#e3c4c1" }}
            title={`仓位计数以主题家族为单位：${family.family} 共 ${family.member_count} 板${family.members?.length ? `（${family.members.slice(0, 6).join("、")}${family.member_count > 6 ? " 等" : ""}）` : ""}；个股强而家族弱=逆家族走强，仓位期望应打折`}
          >
            <span className="stat-label">所属主题家族</span>
            <strong className="text-sm">{family.family}</strong>
            <span className={`decision-state ${family.state}`} style={{ fontSize: 11 }}>{family.state_label}</span>
            {family.diverted && family.shell_family && (
              <span
                className="phase-tag"
                style={{ fontSize: 11, background: "#fff7e6", borderColor: "#e8d5b5" }}
                title={`行业壳=${family.shell_family} 解释不了个股走势，按 F10 精确概念改挂实际跟随的家族（依据 ${family.matched_from || ""}）`}
              >
                壳行业：{family.shell_family}
              </span>
            )}
            <small className="text-xs text-gray-600 font-mono">
              {family.member_count}板
              {family.five_day_net_yi != null && ` · 共振5日 ${family.five_day_net_yi > 0 ? "+" : ""}${family.five_day_net_yi.toFixed(0)}亿`}
              {family.pct_chg != null && ` · 代表板 ${family.pct_chg > 0 ? "+" : ""}${family.pct_chg.toFixed(2)}%`}
            </small>
          </div>
        )}
        {concepts.length > 0 && (
          <div className="mt-1.5 flex flex-wrap items-center gap-1.5">
            <span className="stat-label">概念板块</span>
            {concepts.map((c) => (
              <span
                key={c.name}
                className="phase-tag"
                style={{
                  fontSize: 11,
                  background: c.state === "mainline" ? "#f0f9f1" : c.state === "retreat" || c.state === "distribution" ? "#fdf3f2" : undefined,
                  borderColor: c.state === "mainline" ? "#b9d4c4" : c.state === "retreat" || c.state === "distribution" ? "#e3c4c1" : undefined,
                }}
                title={`${c.name} → ${c.family}${c.state_label ? ` · ${c.state_label}` : ""}`}
              >
                {c.name}
                {c.state_label ? `·${c.state_label}` : ""}
              </span>
            ))}
          </div>
        )}
        {sectorRank && <SectorRankStrip rank={sectorRank} />}
      </div>

      {/* ② 主力资金 */}
      <div className="mb-4">
        <div className="flex items-baseline gap-2 mb-2">
          <h4 className="section-title text-sm m-0">主力资金</h4>
          {mfReady ? (
            <>
              <span className="phase-tag" style={{ fontSize: 12 }}>{mf.state_label}</span>
              {mf.structure && <span className="phase-tag" style={{ fontSize: 12 }}>{mf.structure}</span>}
            </>
          ) : (
            <span className="stat-label">{mf.state_label}</span>
          )}
        </div>
        {!mfReady ? (
          <div className="text-gray-600 text-sm">{strength.asset_type === "etf" ? "ETF 无逐单资金流数据。" : "资金流数据不足。"}</div>
        ) : (
          <>
            <div className="grid grid-cols-2 sm:grid-cols-3 xl:grid-cols-6 gap-px bg-gray-200">
              {coloredTile("今日净额", mf.today_net_yi, flow, `主动 ${flow(mf.active_net_yi_today)}`)}
              {coloredTile("近3日", mf.net_3d_yi, flow)}
              {coloredTile("近5日", mf.net_5d_yi, flow)}
              {coloredTile("近7日", mf.net_7d_yi, flow)}
              <Tile label="流入天数(近5)" value={daysText(mf.inflow_days_5d, 5)} sub={`近7日 ${daysText(mf.inflow_days_7d, 7)}`} />
              {coloredTile("超大单", mf.large_net_yi_today, flow, `散户 ${flow(mf.retail_net_yi_today)}`)}
            </div>
            <FlowBars daily={mf.daily} />
          </>
        )}
      </div>

      {/* ③ 个股 · 量能 · 均线 · 相对强弱 */}
      <div className="mb-1">
        <div className="flex items-baseline gap-2 mb-2">
          <h4 className="section-title text-sm m-0">价格 · 量能 · 相对强弱</h4>
          <div className="flex flex-wrap gap-1.5">
            <MaBadge label="MA5" ma={stock.ma5} above={stock.above_ma5} />
            <MaBadge label="MA10" ma={stock.ma10} above={stock.above_ma10} />
            <MaBadge label="MA20" ma={stock.ma20} above={stock.above_ma20} />
          </div>
        </div>
        <div className="grid grid-cols-2 sm:grid-cols-3 xl:grid-cols-6 gap-px bg-gray-200">
          {coloredTile("近3日", stock.pct_chg_3d, signed)}
          {coloredTile("近5日", stock.pct_chg_5d, signed)}
          {coloredTile("近7日", stock.pct_chg_7d, signed)}
          <Tile
            label="量能(vs20均)"
            value={stock.amount_vs_20d_pct == null ? "--" : signed(stock.amount_vs_20d_pct, 0)}
            sub={stock.amount_vs_20d_pct == null ? undefined : stock.amount_vs_20d_pct >= 30 ? "放量" : stock.amount_vs_20d_pct <= -30 ? "缩量" : "平量"}
          />
          {coloredTile("vs大盘(今)", stock.vs_market_today, signed)}
          {coloredTile("vs大盘(5日)", stock.vs_market_5d, signed)}
        </div>
        {relative.stock_vs_sector_today != null && (
          <div className="stat-label mt-2">
            个股今日 {signed(stock.pct_chg_today)} · 板块 {signed(sector?.pct_chg_today ?? null)} · 个股相对板块 <span className={tone(relative.stock_vs_sector_today)}>{signed(relative.stock_vs_sector_today)}</span>
          </div>
        )}
      </div>

      {notes.length > 0 && (
        <div className="mt-3 space-y-1">
          {notes.map((n, i) => <div key={i} className="stat-label">· {n}</div>)}
        </div>
      )}
    </section>
  );
}

export default memo(StockStrengthPanel);
