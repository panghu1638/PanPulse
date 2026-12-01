"use client";

/**
 * 竞价窗自选预演（2026-09-17 第二批拍板）：9:15-9:30 死窗变决策窗——
 * 这正是「今天盯谁/留谁」的决定时刻。数据通道=既有 /snapshot 轮询
 * （useIntradayMinutePolling 的窗口闸 9:15 即开，东财 ulist 竞价阶段返回
 * 撮合价，9:25 后为定型竞价涨幅），零新增请求、零钩子改动。
 *
 * 纪律口诀联动（与盘中纪律卡同文案）：高开→「高开看承接」，低开→「低开看
 * 修复」，环境按自选内高开/低开家数判定（自选组合口径，非全市场）。
 */
import { useMemo } from "react";
import { Timer } from "lucide-react";
import type { WatchRow } from "@/types";
import { fmtPct } from "./watchFormat";

export interface AuctionPreviewModel {
  /** 竞价涨幅降序的行（null 涨幅的停牌票沉底） */
  rows: Array<{ code: string; name: string; industry: string; pct: number | null; gap: "up" | "down" | "flat" | null }>;
  upCount: number;
  downCount: number;
  flatCount: number;
  /** 环境判定：高开家数多→up，低开多→down，打平/无数据→null（不点亮口诀） */
  gapEnv: "up" | "down" | null;
  /** 点亮的纪律句（gapEnv 驱动；总则恒显） */
  creed: string;
  litRule: string | null;
}

/** 高开/低开分类：竞价涨幅 >0 高开 / <0 低开 / =0 平开（null=停牌，不计环境） */
export function auctionGapOf(pct: number | null): "up" | "down" | "flat" | null {
  if (pct == null) return null;
  if (pct > 0) return "up";
  if (pct < 0) return "down";
  return "flat";
}

const GAP_LABEL: Record<string, string> = { up: "高开", down: "低开", flat: "平开" };

/** 纯构造器：自选快照行 → 预演模型（导出供单测） */
export function buildAuctionPreview(stocks: WatchRow[]): AuctionPreviewModel {
  const rows = stocks
    .map((s) => ({
      code: s.code,
      name: s.name,
      industry: s.industry || "",
      pct: s.pct_chg ?? null,
      gap: auctionGapOf(s.pct_chg ?? null),
    }))
    .sort((a, b) => (b.pct ?? -Infinity) - (a.pct ?? -Infinity));
  const upCount = rows.filter((r) => r.gap === "up").length;
  const downCount = rows.filter((r) => r.gap === "down").length;
  const gapEnv = upCount > downCount ? "up" : downCount > upCount ? "down" : null;
  return {
    rows,
    upCount,
    downCount,
    flatCount: rows.filter((r) => r.gap === "flat").length,
    gapEnv,
    creed: "弱则卖，不犹豫，不留念",
    litRule:
      gapEnv === "up"
        ? "高开看承接：高开高走拿着，高开不冲就走"
        : gapEnv === "down"
          ? "低开看修复：快速补缺口可留，不补就走"
          : null,
  };
}

export default function AuctionPreviewStrip({
  stocks,
  minutesToOpen,
  onGoReview,
}: {
  stocks: WatchRow[];
  minutesToOpen: number;
  onGoReview: (row: WatchRow) => void;
}) {
  const model = useMemo(() => buildAuctionPreview(stocks), [stocks]);
  if (model.rows.length === 0) return null;

  return (
    <section className="watch-auction" aria-label="竞价窗自选预演">
      <div className="watch-auction-head">
        <Timer className="w-3.5 h-3.5 text-amber-500" />
        <strong>竞价预演</strong>
        <span className="watch-auction-meta">
          距开盘 {minutesToOpen > 0 ? `${minutesToOpen} 分` : "即将开盘"} · 9:30 自动收起 · 9:25 后为定型竞价
        </span>
        <span className="watch-auction-env">
          高开<b className="wt-up">{model.upCount}</b> · 低开<b className="wt-down">{model.downCount}</b> · 平开{model.flatCount}
          {model.gapEnv && (
            <i className={model.gapEnv === "up" ? "wt-up" : "wt-down"}>
              {model.gapEnv === "up" ? " → 高开环境" : " → 低开环境"}
            </i>
          )}
        </span>
      </div>
      {model.litRule && <div className="watch-auction-rule">{model.litRule} · 总则：{model.creed}</div>}
      <div className="watch-auction-chips">
        {model.rows.map((r) => (
          <button
            key={r.code}
            type="button"
            className={`watch-auction-chip is-${r.gap ?? "flat"}`}
            onClick={() => {
              const full = stocks.find((s) => s.code === r.code);
              if (full) onGoReview(full);
            }}
            title={`${r.name} ${r.code}${r.industry ? ` · ${r.industry}` : ""} · 竞价 ${r.pct == null ? "--" : fmtPct(r.pct)}%（点击进个股复盘）`}
          >
            <b>{r.name}</b>
            <i>{r.pct == null ? "--" : `${fmtPct(r.pct)}%`}</i>
            <em>{r.gap ? GAP_LABEL[r.gap] : "停牌"}</em>
          </button>
        ))}
      </div>
    </section>
  );
}
