"use client";

// 盘中节奏页的「炸板预警」合并面板（2026-08-30 整合）：断板高危（规则预警：
// 连板≥2 且换手/开板超阈值，与后端 sentiment_cycle 同源）与封单衰减（仍在池
// 票封单较全天峰值缩水排行）——同一决策「这只票会不会炸」的两路信号并一屏。
// 池侧信号吃页面级 useLiveLimitPools（零额外请求），封单流水 /market/seal-decay
// 自带分钟轮询（useIntradayMinutePolling 统一闸门，桶快照封单流水逐分钟更新）。
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { getMarketSealDecay } from "@/lib/api";
import type { MarketLimitStock, SealDecayResponse } from "@/types";
import { buildLiveHighRisk } from "@/lib/openingDashboard";
import { useIntradayMinutePolling } from "../useIntradayMinutePolling";
import HighRiskList from "../market-heat/HighRiskList";
import PickableStockName from "../market-heat/PickableStockName";

export default function BreakWarningPanel({
  date,
  todayIsTradingDay = null,
  poolTradeDate,
  upStocks,
  poolsLoading,
  onPickStock,
  refreshTick,
  onDecay,
}: {
  date: string;
  /** 今天是否交易日（后端交易日历口径）：法定节假日为 false 时停封单轮询 */
  todayIsTradingDay?: boolean | null;
  /** 三池真实归属日（2026-09-23 审查 P2）：回退档（节假日/盘前）时规则榜
   * 高危名单实为上一交易日终态池推的，头部标注归属日不冒充本日 */
  poolTradeDate?: string;
  upStocks: MarketLimitStock[];
  poolsLoading: boolean;
  /** 行内 ↗ 直达个股复盘（盘中页跨页通道，未传不渲染） */
  onPickStock?: (symbol: string, name: string) => void;
  /** 手动刷新信号（页面刷新按钮驱动，2026-09-08 升级第 1 步：刷新统一覆盖封单） */
  refreshTick?: number;
  /** 衰减数据上抛（本轮重点变化复用，零额外请求） */
  onDecay?: (decay: SealDecayResponse | null) => void;
}) {
  const [decay, setDecay] = useState<SealDecayResponse | null>(null);
  const [decayLoading, setDecayLoading] = useState(true);
  const [decayError, setDecayError] = useState("");

  const generationRef = useRef(0);

  const loadDecay = useCallback(async (tradeDate: string) => {
    const generation = ++generationRef.current;
    setDecayLoading(true);
    setDecayError("");
    try {
      const result = await getMarketSealDecay(tradeDate);
      if (generation !== generationRef.current) return;
      // 回退档不冒充本日（2026-09-23 审查 P2）：节假日/盘前请求今天，后端按
      // 交易日解析回上一档流水——置空档带口径说明，判词事件（onDecay）照常
      // 只上抛空 items，不得拿昨日衰减冒充本轮风险
      if (result.trade_date && result.trade_date !== tradeDate) {
        const fallback: SealDecayResponse = {
          ...result,
          items: [],
          sealed_count: 0,
          latest_bucket: null,
          note: `封单流水属 ${result.trade_date}（回退档），本日不解读`,
        };
        setDecay(fallback);
        onDecayRef.current?.(fallback);
        return;
      }
      setDecay(result);
      onDecayRef.current?.(result);
    } catch (loadError) {
      if (generation !== generationRef.current) return;
      setDecayError((loadError as Error).message || "封单衰减榜暂时不可用");
    } finally {
      if (generation === generationRef.current) setDecayLoading(false);
    }
  }, []);

  // onDecay 存 ref：加载回调不进 loadDecay 依赖，避免重建循环
  // （初始值不接 prop——eslint react-hooks 禁改「以 hook 参数传入的值」）
  const onDecayRef = useRef<
    ((decay: SealDecayResponse | null) => void) | null | undefined
  >(null);
  useEffect(() => {
    // 回调 ref 同步是标准模式（useIntradayMinutePolling 同款）；immutability
    // 规则对组件内该写法误报，局部豁免
    // eslint-disable-next-line react-hooks/immutability
    onDecayRef.current = onDecay;
  }, [onDecay]);

  useEffect(() => {
    // date 为空=页面挂载未落定（hydration 对齐）：不发请求，落定后本效应重跑
    if (!date) return;
    // 换日清残影：旧日榜单加载期间不再渲染
    setDecay(null);
    onDecayRef.current?.(null);
    void loadDecay(date);
  }, [date, loadDecay]);

  // 手动刷新（首跳过：挂载时 date 效应已拉过）
  const tickRef = useRef(refreshTick);
  useEffect(() => {
    if (refreshTick === tickRef.current) return;
    tickRef.current = refreshTick;
    void loadDecay(date);
  }, [refreshTick, date, loadDecay]);

  useIntradayMinutePolling(() => void loadDecay(date), { date, todayIsTradingDay });

  const highRisk = useMemo(() => buildLiveHighRisk(upStocks), [upStocks]);
  const latestAt = decay?.latest_bucket?.slice(11, 16) || "--:--";

  return (
    <section id="break-warning" className="market-heat-panel break-warning-panel" aria-label="炸板预警">
      <div className="market-heat-panel-head compact">
        <div>
          <h2>炸板预警 · 规则与封单</h2>
          <p>同一决策两路信号：规则预警（连板≥2 换手/开板超标）＋ 封单衰减（仍在池票封单较峰值缩水）——都是准炸板候选。</p>
        </div>
        <div className="intraday-head-actions">
          <div className={`intraday-state-status ${decay && !decay.note ? "ready" : "waiting"}`}>
            <strong>{decay && !decay.note ? `${decay.sealed_count ?? 0} 只封板中` : "等待封单流水"}</strong>
            <small>
              {poolTradeDate && poolTradeDate !== date ? `池归 ${poolTradeDate.slice(5)} 档 · ` : ""}规则榜 {highRisk.length} · 衰减榜 {decay?.items.length ?? 0} · 更新 {latestAt}
            </small>
          </div>
        </div>
      </div>
      <div className="break-warning-grid">
        <div className="break-warning-col">
          <div className="break-warning-col-head">
            <strong>断板高危 · 规则预警</strong>
            <small>换手&gt;阈值（&lt;60亿盘20%、60亿+盘15%）或 开板≥5 · 分钟级</small>
          </div>
          <HighRiskList
            stocks={highRisk}
            loading={poolsLoading}
            emptyText="当前连板梯队暂无断板高危票"
            onPickStock={onPickStock}
          />
        </div>
        <div className="break-warning-col">
          <div className="break-warning-col-head">
            <strong>封单衰减</strong>
            <small>峰值≥{decay?.peak_min_yi ?? 0.5}亿 · 缩水最猛在前</small>
          </div>
          {decayError ? (
            <div className="seal-decay-empty text-destructive" role="alert">{decayError}</div>
          ) : !decay ? (
            <div className="seal-decay-empty">{decayLoading ? "正在读取封单流水..." : "封单衰减榜暂不可用"}</div>
          ) : decay.note ? (
            <div className="seal-decay-empty">{decay.note}</div>
          ) : decay.items.length === 0 ? (
            <div className="seal-decay-empty">当前没有显著封单衰减——仍在池的票封单未较峰值明显缩水。</div>
          ) : (
            <div aria-label="封单衰减排行">
              {decay.items.map((row) => (
                <div
                  key={row.ts_code}
                  className="seal-decay-grid seal-decay-row"
                  title={`${row.name} ${row.ts_code}：峰值 ${row.peak_yi}亿（${row.peak_bucket}）→ 最新 ${row.latest_yi}亿（${row.latest_bucket}），缩水 ${row.shrink_pct.toFixed(1)}%${row.streak ? ` · ${row.streak}板` : ""}`}
                >
                  <span className="seal-decay-name">
                    <b>
                      <PickableStockName name={row.name} tsCode={row.ts_code} onPickStock={onPickStock} />
                    </b>
                    <small>
                      {row.streak ? `${row.streak}板 · ` : ""}{row.ts_code}
                    </small>
                  </span>
                  <span>
                    <b>{row.latest_yi}亿</b>
                    {/* 2026-09-26 审查 P2-1：后端 latest_bucket 已是 HH:MM（5 字符），
                        此前再 slice(11,16) 双重截断越界返回空串——行内时间自上线恒空 */}
                    <small>{row.latest_bucket}</small>
                  </span>
                  <span className={`seal-decay-shrink ${row.shrink_pct >= 50 ? "is-severe" : ""}`}>-{row.shrink_pct.toFixed(1)}%</span>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>
      <div className="seal-decay-footnote">
        规则榜=断板信号经验阈值（与后端情绪引擎同源）；衰减榜只收仍在涨停池的票，已炸板的退出（回封/炸板事件看核心梯队的封板节奏）。
        封单流水随 5 分钟桶快照落库，流水上线前的旧日期无数据。
      </div>
    </section>
  );
}
