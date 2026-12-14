"use client";

/**
 * 驾驶舱右栏自选（03 作战一屏阶段 3，2026-10-02）：盘中页右侧常驻的精简
 * 自选视图（名称/现价涨幅/信号灯/复盘入口），一键「展开全表」切换到 13 列
 * WatchTable（与 /watch 盯单台共用的同一份共享组件）。
 *
 * - 数据：useWatchSnapshot 单一数据源（与 /watch 页共享同一条 10s 轮询，
 *   本栏挂载不另起独立轮询——PRD R4「轮询不翻倍」，语义见该 hook 头注释）；
 * - 布局：≥1280px 右侧常驻栏（fixed，内部滚动）；<1280px 折叠为可展开
 *   抽屉（off-canvas transform，不占文档流宽度——iPad 768/820px 无横向
 *   溢出；13 列全表在 .watch-panel 内部横向滚动）；
 * - 复盘入口：useNavigateToReviewStock 全站统一跳转（客户端导航）；
 * - 排序：全表默认口径（信号降序，sortWatchRows 共享纯函数），排序切换
 *   仍在 /watch 页（本栏是看盘窗口不是管理台）；
 * - 写闸：移出按钮与 /watch 同款（后端本地写防护——非 Mac 本机写会被
 *   后端拒绝并在此栏显示错误，iPad 只读盯盘，语义不变）。
 *
 * 零渲染期读钟（static-prerender-deploy 三禁）：本组件不读钟不读 URL，
 * 时钟只活在 useWatchSnapshot store 的订阅 effect 里。
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { Table2, X } from "lucide-react";

import { removeWatchlistStock } from "@/lib/api";
import type { WatchRow } from "@/types";
import { useNavigateToReviewStock } from "../useReviewStockNavigation";
import WatchTable, { WatchGridHead, sortWatchRows } from "./WatchTable";
import { attachRuleSignals } from "./watchAlerts";
import { useWatchSnapshot } from "./useWatchSnapshot";
import { fmtPct, tone } from "./watchFormat";

function WatchRailRow({
  row,
  onGoReview,
}: {
  row: WatchRow;
  onGoReview: (row: WatchRow) => void;
}) {
  // 着色与全表列同源（tone：null 中性灰——2026-10-08 审查 P2-5，此前
  // (pct ?? 0) >= 0 把行情缺失的降级行当 0 染红）
  const priceTone = row.suspended ? "" : tone(row.pct_chg);
  return (
    <div
      className={`mission-rail-row${row.suspended ? " is-suspended" : ""}`}
      role="button"
      tabIndex={0}
      onClick={() => onGoReview(row)}
      onKeyDown={(event) => {
        if (event.key === "Enter") onGoReview(row);
      }}
      title={row.suspended ? `${row.name} 停牌` : `${row.name} · 点击进个股复盘`}
    >
      <div className="mission-rail-row-main">
        <span className="mission-rail-name">{row.name}</span>
        <span className={`mission-rail-price ${priceTone === "wt-up" ? "is-up" : priceTone === "wt-down" ? "is-down" : ""}`}>
          {row.suspended ? "--" : (row.price?.toFixed(2) ?? "--")}
        </span>
        <span className={`mission-rail-pct ${priceTone === "wt-up" ? "is-up" : priceTone === "wt-down" ? "is-down" : ""}`}>
          {row.suspended ? "--" : fmtPct(row.pct_chg)}
        </span>
      </div>
      <div className="mission-rail-row-sub">
        {row.suspended ? (
          <span className="wt-flat">停牌</span>
        ) : row.signals.length === 0 ? (
          <span className="wt-flat">--</span>
        ) : (
          row.signals.map((signal) => (
            <span key={signal.key} className={`watch-sig ${signal.level}`}>{signal.label}</span>
          ))
        )}
        <button
          type="button"
          className="mission-rail-review"
          onClick={(event) => {
            event.stopPropagation();
            onGoReview(row);
          }}
          title={`${row.name} · 进个股复盘工作区`}
        >
          复盘
        </button>
      </div>
    </div>
  );
}

export default function WatchRail() {
  const { snapshot, loading, error, refresh } = useWatchSnapshot();
  const navigateToReviewStock = useNavigateToReviewStock();
  const goReview = useCallback(
    (row: WatchRow) => navigateToReviewStock(row.code, row.name),
    [navigateToReviewStock],
  );
  // 精简 ↔ 13 列全表（全表排序默认口径：信号降序，切换留在 /watch）
  const [fullTable, setFullTable] = useState(false);
  // <1280px 抽屉开合（宽屏常驻栏不受此态影响，CSS 控制形态）
  const [drawerOpen, setDrawerOpen] = useState(false);
  // 宽屏收起（2026-10-08）：常驻栏无「收起」语义被推翻——用户要能关。
  // 收起=整栏卸载+浮动按钮唤回+主内容回填（CSS 按容器类让出右内边距）；
  // 偏好 localStorage 持久化。零渲染期读钟三禁：localStorage 只活在
  // effect 里，首帧按「在场」渲染（防闪烁由 effect 立即校正）
  const [collapsed, setCollapsed] = useState(false);
  useEffect(() => {
    if (typeof window === "undefined") return;
    if (window.localStorage.getItem("watch-rail-collapsed") === "1") {
      setCollapsed(true);
    }
  }, []);
  // body 类同步：CSS 据此让主内容回填右栏宽度（body 级，无需父组件接线）
  useEffect(() => {
    if (typeof document === "undefined") return;
    document.body.classList.toggle("watch-rail-collapsed", collapsed);
    return () => document.body.classList.remove("watch-rail-collapsed");
  }, [collapsed]);
  const toggleCollapsed = useCallback((next: boolean) => {
    setCollapsed(next);
    try {
      if (typeof window !== "undefined") {
        if (next) window.localStorage.setItem("watch-rail-collapsed", "1");
        else window.localStorage.removeItem("watch-rail-collapsed");
      }
    } catch { /* 私隐模式等存储异常：只影响记忆不影响功能 */ }
  }, []);
  const [removingCode, setRemovingCode] = useState<string | null>(null);
  const [actionMsg, setActionMsg] = useState<{ ok: boolean; text: string } | null>(null);

  const stocks = useMemo(() => snapshot?.stocks ?? [], [snapshot]);
  // 规则信号派生（2026-10-08 审查 P2-5）：与 /watch 盯单台同一份纯函数——
  // 规则触发追加信号 chip 并参与「信号」排序。此前右栏直接排原始 stocks，
  // rule_events 被丢弃，「与 /watch 同一份表」承诺下信号灯列少一类。
  const ruleEvents = useMemo(() => snapshot?.rule_events ?? [], [snapshot]);
  // 行内 chip 的「现在」取快照 generated_at（渲染期不读钟，静态预渲染三禁）：
  // 分钟流出灯 15 分钟过期、断供提醒不挂行，与 /watch 页同一口径
  const snapshotTimeMs = useMemo<number | undefined>(() => {
    if (!snapshot?.generated_at) return undefined;
    const parsed = Date.parse(snapshot.generated_at);
    return Number.isFinite(parsed) ? parsed : undefined;
  }, [snapshot]);
  const rowsWithRuleSignals = useMemo(
    () => attachRuleSignals(stocks, ruleEvents, snapshotTimeMs),
    [stocks, ruleEvents, snapshotTimeMs],
  );
  const sorted = sortWatchRows(rowsWithRuleSignals, "signals", "desc");

  const removeStock = useCallback(async (row: WatchRow) => {
    if (removingCode) return;
    setRemovingCode(row.code);
    try {
      await removeWatchlistStock(row.code);
      setActionMsg({ ok: true, text: `已移出 ${row.name}` });
      await refresh();
    } catch (removeError) {
      // 写闸在后端（本地写防护）：非 Mac 本机在此收到拒绝文案
      setActionMsg({ ok: false, text: (removeError as Error).message });
    } finally {
      setRemovingCode(null);
    }
  }, [refresh, removingCode]);

  return (
    <>
      {/* 窄屏（<1280px）浮动开关：抽屉形态入口；宽屏收起态的唤回开关（CSS 控制形态） */}
      <button
        type="button"
        className={`mission-rail-fab${collapsed ? " is-uncollapse" : ""}`}
        onClick={() => (collapsed ? toggleCollapsed(false) : setDrawerOpen(true))}
        aria-expanded={collapsed ? false : drawerOpen}
        title="展开自选盯单栏"
      >
        自选{stocks.length > 0 ? ` ${stocks.length}` : ""}
      </button>
      {collapsed ? null : (
        <>
          {drawerOpen && (
            <div
              className="mission-rail-backdrop"
              onClick={() => setDrawerOpen(false)}
              aria-hidden="true"
            />
          )}
          <aside className={`mission-rail${drawerOpen ? " is-open" : ""}`} aria-label="驾驶舱自选右栏">
        <div className="mission-rail-head">
          <b>自选盯单</b>
          <span className="mission-rail-count">
            {snapshot ? `${stocks.length}只` : loading ? "读取中" : "—"}
          </span>
          <button
            type="button"
            className="mission-rail-toggle"
            onClick={() => setFullTable((value) => !value)}
            aria-pressed={fullTable}
            aria-label={fullTable ? "切回精简视图" : "展开 13 列全表"}
            title={fullTable ? "切回精简视图（名称/现价涨幅/信号灯）" : "展开 13 列全表（与 /watch 盯单台同一份表）"}
          >
            {/* 图标化（2026-10-13 紧凑化）：文字按钮约 76px 改图标约 30px，
                让 X 在窄内容区自然露出；语义走 aria-label/title */}
            <Table2 aria-hidden="true" />
          </button>
          <button
            type="button"
            className="mission-rail-close"
            onClick={() => toggleCollapsed(true)}
            aria-label="收起自选栏"
            title="收起自选栏"
          >
            <X aria-hidden="true" />
          </button>
        </div>
        {error && <div className="mission-rail-msg is-err" role="alert">{error}</div>}
        {actionMsg && (
          <div className={`mission-rail-msg ${actionMsg.ok ? "is-ok" : "is-err"}`} role="status">
            {actionMsg.text}
          </div>
        )}
        <div className="mission-rail-body">
          {loading && !snapshot ? (
            <div className="mission-rail-empty">自选快照加载中…</div>
          ) : stocks.length === 0 ? (
            <div className="mission-rail-empty">
              {snapshot?.reason || "自选为空：到盘中盯单页添加（增删自选仅限 Mac 本机）"}
            </div>
          ) : fullTable ? (
            <WatchTable
              header={<WatchGridHead sortable={false} />}
              rows={sorted}
              loading={false}
              isTradingDay={snapshot?.is_trading_day}
              boardSourceDown={(snapshot?.source_gaps ?? []).includes("board_index")}
              emptyText="自选为空"
              onGoReview={goReview}
              renderActions={(row) => (
                <>
                  <button
                    type="button"
                    onClick={(event) => {
                      event.stopPropagation();
                      goReview(row);
                    }}
                    title="进个股复盘工作区"
                  >复盘</button>
                  <button
                    type="button"
                    onClick={(event) => {
                      event.stopPropagation();
                      void removeStock(row);
                    }}
                    title={`移出自选 ${row.name}`}
                    aria-label={`移出自选 ${row.name}`}
                    disabled={removingCode === row.code}
                  ><X aria-hidden="true" /></button>
                </>
              )}
            />
          ) : (
            sorted.map((row) => (
              <WatchRailRow key={row.code} row={row} onGoReview={goReview} />
            ))
          )}
        </div>
        <Link className="mission-rail-full" href="/watch" title="打开盘中盯单台（/watch 独立页双入口并存）">
          完整盯单台 →
        </Link>
      </aside>
        </>
      )}
    </>
  );
}
