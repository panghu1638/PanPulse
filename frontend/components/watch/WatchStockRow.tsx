"use client";

/**
 * 自选表与推送区块共用的一票一行渲染：12 列口径一致（行情/盘口/资金流/
 * 板块对照/信号灯），两个场景只差名称角标、板块行尾缀与操作列——由 props
 * 注入，排序/增删逻辑留在宿主页面。
 *
 * 名称行两个独立点击区（2026-09-17 拍板）：点名字直达个股复盘，点代码复制
 * ID（iPad 局域网 http 非安全上下文无 clipboard API，execCommand 兜底）；
 * 整行点击仍进复盘，代码点击 stopPropagation 只复制。
 */
import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";

import { Sparkline } from "../market-heat/Sparkline";
import { copyText } from "@/lib/clipboard";
import type { WatchRow } from "@/types";
import { fmtHand, fmtPct, fmtYi, mainNetTitle, mainlineTagText, tone } from "./watchFormat";
import { advanceAlertTracker, alertKeyOf, emptyAlertTracker, type AlertTracker } from "./watchAlerts";

/** 主力增量（万元级）格式：小值用万，过亿用亿 */
export function fmtDelta(value?: number | null) {
  if (value == null) return "--";
  const abs = Math.abs(value);
  if (abs >= 1e8) return `${value > 0 ? "+" : ""}${(value / 1e8).toFixed(2)}亿`;
  return `${value > 0 ? "+" : ""}${Math.round(value / 1e4)}万`;
}

export default function WatchStockRow({
  row,
  nameTag,
  boardSuffix,
  since,
  isTradingDay,
  boardSourceDown,
  onGoReview,
  actions,
}: {
  row: WatchRow;
  nameTag?: ReactNode;
  boardSuffix?: ReactNode;
  /** 入榜时刻（仅推送行传，2026-09-17 二次拍板）：当日首次上榜，不随离榜回榜重记 */
  since?: string | null;
  /** 快照级交易日旗（2026-10-02 休市实报）：显式 false 时板块对照缺失显示
   *  「休市」而非「无板块对照」——休市无对照是预期态，不是数据源故障；
   *  缺省/null（旧调用方、降级载荷）按交易日处理，文案零变化 */
  isTradingDay?: boolean | null;
  /** 板块源断供旗（2026-10-03 复查）：source_gaps 含 board_index 时传入——
   *  EM 板块池断供与休市无关（交易日同样发生），此时显示「板块缺源」
   *  （行情不受影响），与行业失配的「无板块对照」正常缺省区分 */
  boardSourceDown?: boolean;
  onGoReview: (row: WatchRow) => void;
  actions: ReactNode;
}) {
  // 代码复制反馈（行内自持 1.2s，无全局状态）
  const [copyState, setCopyState] = useState<"idle" | "copied" | "failed">("idle");
  const copyTimerRef = useRef<number | null>(null);
  const copyCode = useCallback(async (event: React.MouseEvent) => {
    event.stopPropagation();
    // 写剪贴板走共享 copyText（lib/clipboard：iPad 非安全上下文 execCommand 兜底）
    const copied = await copyText(row.code);
    setCopyState(copied ? "copied" : "failed");
    if (copyTimerRef.current) window.clearTimeout(copyTimerRef.current);
    copyTimerRef.current = window.setTimeout(() => setCopyState("idle"), 1200);
  }, [row.code]);

  useEffect(() => () => {
    if (copyTimerRef.current) window.clearTimeout(copyTimerRef.current);
  }, []);

  // ===== 变化闪动（方案A 闪动盯防，2026-10-22）：10s 轮询数字静默替换 →
  // 变化处红/绿闪 0.65s 渐隐。上轮值存 ref（新快照是新对象，只比数值）；
  // null↔有值不闪（断供恢复不算行情变化）；无任何变化不动已闪状态。
  // 组件内生效无 props——自选行/推送行同数据同闪（数据驱动的视觉反馈）。
  type FlashDir = "up" | "down";
  const [flash, setFlash] = useState<{ price?: FlashDir; mainNet?: FlashDir; speed?: FlashDir }>({});
  const prevNumsRef = useRef<{ price?: number | null; main_net?: number | null; speed_5m?: number | null }>({});
  useEffect(() => {
    const flashDirOf = (
      before: number | null | undefined,
      after: number | null | undefined,
    ): FlashDir | undefined =>
      after == null || before == null || after === before
        ? undefined
        : after > before ? "up" : "down";
    const prev = prevNumsRef.current;
    const priceDir = flashDirOf(prev.price, row.price);
    const netDir = flashDirOf(prev.main_net, row.main_net);
    const speedDir = flashDirOf(prev.speed_5m, row.speed_5m);
    prevNumsRef.current = { price: row.price, main_net: row.main_net, speed_5m: row.speed_5m };
    if (!priceDir && !netDir && !speedDir) return;
    setFlash({ price: priceDir, mainNet: netDir, speed: speedDir });
    const timer = window.setTimeout(() => setFlash({}), 650);
    return () => window.clearTimeout(timer);
  }, [row.price, row.main_net, row.speed_5m]);

  // ===== 新信号行脉冲（方案A）：本行出现新信号或判词翻转 → 整行按新信号
  // 级别脉冲一次 + 左缘色条（up=红攻/down=绿防/warn=琥珀）。首帧建基线不闪；
  // 重臂窗内重新亮起不闪（判新口径与提醒音共用 advanceAlertTracker）。
  const [sigPulse, setSigPulse] = useState<"" | "up" | "down" | "warn">("");
  const seenSignalsRef = useRef<AlertTracker | null>(null);
  useEffect(() => {
    const seen = seenSignalsRef.current;
    const step = advanceAlertTracker(seen ?? emptyAlertTracker(), row, Date.now());
    seenSignalsRef.current = step.tracker;
    if (seen == null) return; // 首帧只建基线（挂载首渲染不补闪）
    const fresh = new Set(step.fresh);
    const freshSignal = row.signals.find((signal) => fresh.has(alertKeyOf(signal, row)));
    if (freshSignal == null) return;
    setSigPulse(freshSignal.level as "up" | "down" | "warn");
    const timer = window.setTimeout(() => setSigPulse(""), 900);
    return () => window.clearTimeout(timer);
  }, [row]);

  return (
    <div
      className={`watch-grid watch-grid-row${row.suspended ? " is-suspended" : ""}${sigPulse ? ` is-sig-new-${sigPulse}` : ""}`}
      role="button"
      tabIndex={0}
      onClick={() => onGoReview(row)}
      onKeyDown={(event) => {
        if (event.key === "Enter") onGoReview(row);
      }}
      title={row.suspended ? `${row.name} 停牌` : `${row.name} · 点击进个股复盘`}
    >
      <div className="watch-cell-name">
        {/* 名称/代码水平分段（9/17 二次拍板「分列」）：名字左、代码右对齐
            吃掉格子右侧空白，两个点击区天然拉开；归属与入榜时刻落第二行 */}
        <div className="watch-name-line">
          <button
            type="button"
            className="watch-name-btn"
            onClick={(event) => { event.stopPropagation(); onGoReview(row); }}
            title={`${row.name} · 点击进个股复盘`}
          >
            {nameTag}
            {row.name}
          </button>
          {row.mainline && (
            <em
              className={`watch-mainline-tag${row.mainline.resonance ? " is-resonance" : ""}`}
              title={`今日成线板块：${row.mainline.name}${row.mainline.resonance ? "（1板+板块同频档）" : `（≥${row.mainline.limit_count ?? 2}板强度档）`}——这票骑在今天这条主线上`}
            >
              {mainlineTagText(row.mainline)}
            </em>
          )}
          <button
            type="button"
            className={`watch-code-btn${copyState === "copied" ? " is-copied" : ""}`}
            onClick={copyCode}
            title={copyState === "copied" ? "已复制" : copyState === "failed" ? "复制失败，请手动复制" : `${row.code} · 点击复制代码`}
          >
            {copyState === "copied" ? "已复制" : copyState === "failed" ? "复制失败" : row.code}
          </button>
        </div>
        <span>
          {row.industry || ""}
          {row.suspended ? " · 停牌" : ""}
          {since && (
            <i className="watch-since" title={`当日首次上榜 ${since}（不随离榜回榜重记）——早盘首批进榜=第一梯队；在榜越久没涨停毕业，越说明不具备涨停条件，反而要谨慎`}>
              {(row.industry || row.suspended) ? " · " : ""}{since}入榜
            </i>
          )}
        </span>
      </div>
      <div className="watch-cell-price">
        <strong className={`${tone(row.pct_chg)}${flash.price ? ` wt-flash-${flash.price}` : ""}`}>{row.suspended ? "--" : (row.price?.toFixed(2) ?? "--")}</strong>
        <span className={`${tone(row.pct_chg)}${flash.price ? ` wt-flash-${flash.price}` : ""}`}>{row.suspended ? "--" : `${fmtPct(row.pct_chg)}%`}</span>
      </div>
      <span className={`${tone(row.speed_5m)}${flash.speed ? ` wt-flash-${flash.speed}` : ""}`}>{row.suspended ? "--" : `${fmtPct(row.speed_5m)}%`}</span>
      <span className={tone(row.avg_dev_pct)} title="现价相对分时均价偏离">{row.suspended ? "--" : `${fmtPct(row.avg_dev_pct)}%`}</span>
      <span>{row.suspended ? "--" : (row.volume_ratio?.toFixed(2) ?? "--")}</span>
      <span className={tone(row.commit_ratio)}>{row.suspended ? "--" : `${fmtPct(row.commit_ratio, 0)}%`}</span>
      <div className="watch-cell-io">
        <span>外 {fmtHand(row.outer)}</span>
        <span>内 {fmtHand(row.inner)}</span>
      </div>
      <div className="watch-cell-mainnet">
        <span className={`${tone(row.main_net)}${flash.mainNet ? ` wt-flash-${flash.mainNet}` : ""}`} title={mainNetTitle(row)}>{row.suspended ? "--" : fmtYi(row.main_net)}</span>
        {(row.main_delta_5m != null || row.main_delta_1m != null) && (
          <span
            className={`watch-delta ${tone(row.main_delta_5m ?? row.main_delta_1m)}`}
            title={`分钟级主力增量（东财分钟资金流，按交易分钟回溯）：近1分 ${fmtDelta(row.main_delta_1m)} · 近5分 ${fmtDelta(row.main_delta_5m)} · 近10分 ${fmtDelta(row.main_delta_10m)}`}
          >5分{fmtDelta(row.main_delta_5m)}</span>
        )}
      </div>
      <div
        className="watch-cell-strength"
        title="净入强度：占额=主力净额÷当日成交额（今天成交里主力站买方多少）；占盘=主力净额÷流通市值（大小票唯一可比口径：茅台进3亿=0.02%，50亿小票进3000万=0.6%）"
      >
        {(row.main_net_pct == null && row.net_to_float_pct == null) ? (
          <span className="wt-flat">--</span>
        ) : (
          <>
            <span className={tone(row.main_net_pct)}>占额{fmtPct(row.main_net_pct, 1)}%</span>
            <span className={tone(row.net_to_float_pct)}>占盘{fmtPct(row.net_to_float_pct, 2)}%</span>
          </>
        )}
      </div>
      <div className="watch-cell-flow">
        <span className={tone(row.flow_5d_total)}>{fmtYi(row.flow_5d_total)}</span>
        {row.flow_days && row.flow_days.length >= 2 && (
          <Sparkline
            values={row.flow_days.map((item) => item.main_net)}
            labels={row.flow_days.map((item) => item.date.slice(5))}
          />
        )}
      </div>
      {/* 板块列瘦身（2026-09-17 拍板）：板块名已上移名称行，这里只留纯数字
          （板块涨幅 · 超额 · 板块级后缀），列宽让给名称列 */}
      <div className="watch-cell-board">
      {row.board_pct == null ? (
        isTradingDay === false ? (
          <span
            className="wt-flat"
            title="今日休市：无实时板块对照（预期态，非数据源故障）——开盘后自动恢复；休市日行情为上一交易日收盘定格"
          >
            休市·无对照
          </span>
        ) : boardSourceDown ? (
          <span
            className="wt-flat"
            title="板块数据源断供降级（东财板块池不可用，同花顺部分兜底）——行情数据不受影响，恢复后自动回填；与个股行业失配的正常缺省不同，这是源级故障"
          >
            板块缺源
          </span>
        ) : (
          <span className="wt-flat">无板块对照</span>
        )
      ) : (
        <span>
          <span className={tone(row.board_pct)}>{fmtPct(row.board_pct, 1)}%</span>
          {row.excess != null && (
            <span className={tone(row.excess)}> · 超{fmtPct(row.excess, 1)}pp</span>
          )}
          {boardSuffix}
        </span>
      )}
      {row.board_flow_window_yi != null && (
        <span
          className={`watch-board-flow ${tone(row.board_flow_window_yi)}`}
          title="板块资金窗：盘中节奏相邻检查点净额差分（亿）——这票的板块资金是还在进还是开始撤（首检查点前/名字失配不显示）"
        >
          {`窗${row.board_flow_window_yi > 0 ? "+" : ""}${row.board_flow_window_yi.toFixed(1)}亿`}
        </span>
      )}
    </div>
      <div className="watch-cell-signals">
        {row.signals.length === 0 && !row.suspended && <span className="wt-flat">--</span>}
        {row.suspended && <span className="wt-flat">停牌</span>}
        {row.signals.map((signal) => (
          <span
            key={signal.key}
            className={`watch-sig ${signal.level}${signal.source === "rule" ? " is-rule" : ""}`}
            title={signal.source === "rule" ? "自选盯单规则触发" : undefined}
          >
            {signal.source === "rule" && <b>规则</b>}
            {signal.label}
            {signal.detail && <i>{signal.detail}</i>}
          </span>
        ))}
      </div>
      <div className="watch-cell-ops">{actions}</div>
    </div>
  );
}
