"use client";
/**
 * 开盘预警带（10-17 下杀蒸馏 #2/#3/#4 打包）。
 *
 * 三信号（规则 v1 固化于 design-opening-band.md）：
 * ①盟主低开——昨日涨停前3席（lbc+封单额）竞价/开盘表现，空空龙四次
 *   开盘定性退潮的同源信号；
 * ②辨识度补跌潮——今跌停池∩昨涨停池，10:00 前首次跌停计数（9-28 案例）；
 * ③强趋红开——近10日涨幅 top50 红开占比（橘子洲 10-16 口径）。
 *
 * 盘中 60s 自轮询（交易日窗口+页面可见），失败静默降级。
 */
import { memo, useCallback, useEffect, useState } from "react";
import { signed } from "@/lib/format";
import { getOpeningSignals } from "@/lib/api";
import type { OpeningSignalsResponse, SectorFundLifecycle } from "@/types";
import { useIntradayMinutePolling } from "../useIntradayMinutePolling";
import { useRequestVersionGuard } from "../useRequestVersionGuard";
import FundFeedbackBlock from "./FundFeedbackBlock";
import FundMomentumBlock from "./FundMomentumBlock";
import ReversalWarningBlock from "./ReversalWarningBlock";
import SectorLifecycleBlock from "./SectorLifecycleBlock";

const VERDICT_CLASS: Record<string, string> = {
  defend: "is-defend",
  attack: "is-attack",
  neutral: "is-neutral",
};

function OpeningAlertBandInner({
  date,
  todayIsTradingDay,
  onSectorLifecycle,
}: {
  date: string;
  todayIsTradingDay?: boolean | null;
  /** 板块生命周期块上抛（页面据此生成 AlertRail 提醒；零新增请求） */
  onSectorLifecycle?: (payload: SectorFundLifecycle | null) => void;
}) {
  const [data, setData] = useState<OpeningSignalsResponse | null>(null);
  const [error, setError] = useState("");
  const { begin, isLatest } = useRequestVersionGuard();

  useEffect(() => {
    onSectorLifecycle?.(data?.sector_fund_lifecycle ?? null);
  }, [data, onSectorLifecycle]);

  const load = useCallback(async (target: string) => {
    const token = begin("opening-alert-band");
    try {
      const result = await getOpeningSignals(target);
      if (!isLatest(token)) return;
      setData(result);
      setError("");
    } catch (loadError) {
      if (!isLatest(token)) return;
      setError((loadError as Error).message || "开盘预警带暂时不可用");
    }
  }, [begin, isLatest]);

  useEffect(() => {
    if (!date) return;
    void load(date);
  }, [date, load]);

  useIntradayMinutePolling(
    () => {
      if (date && document.visibilityState === "visible") void load(date);
    },
    { date, todayIsTradingDay },
  );

  if (!data) {
    return (
      <section id="intraday-sec-alerts" className="opening-alert-band loading scroll-mt-40" aria-label="开盘预警带">
        <span>{error || "正在读取开盘三信号……"}</span>
      </section>
    );
  }

  const wave = data.selloff_wave;
  const trend = data.strong_trend_open;
  const leaders = data.leaders;

  return (
    <section
      id="intraday-sec-alerts"
      className={`opening-alert-band scroll-mt-40 ${VERDICT_CLASS[data.verdict] || ""}`}
      aria-label="开盘预警带"
    >
      <div className="oab-verdict">
        <b>{data.verdict_label}</b>
        <small>
          开盘三信号+接力 · 规则 v{data.rule_version}
          {data.is_today_live ? "" : " · 历史日仅盟主档"}
          {error ? ` · ${error}` : ""}
        </small>
      </div>

      <div className="oab-block oab-leaders" aria-label="盟主开盘">
        <strong>盟主开盘</strong>
        {leaders.seats.length === 0 ? (
          <small>{leaders.reason === "prev_pool_empty" ? "昨日涨停池为空" : "昨日池暂不可用"}</small>
        ) : (
          leaders.seats.map((s) => (
            <span
              key={s.symbol}
              className={`oab-seat${s.deep_low_open ? " is-deep" : s.low_open ? " is-low" : s.intra_weak ? " is-weak" : ""}`}
              title={`昨 ${s.yesterday_streak} 板 · 今开 ${s.open_pct == null ? "--" : `${signed(s.open_pct)}%`}${s.intra_weak ? " · 盘中走弱（较开盘跳水>1%）" : ""}`}
            >
              <b>{s.name}</b>
              <em>{s.yesterday_streak}板</em>
              {s.open_pct == null ? <i>--</i> : <i>{signed(s.open_pct)}%</i>}
              {s.now_pct != null && <i className="oab-now">{signed(s.now_pct)}%</i>}
            </span>
          ))
        )}
      </div>

      <div className="oab-block oab-wave" aria-label="辨识度补跌潮">
        <strong>补跌潮</strong>
        {wave.status !== "ok" ? (
          <small>暂不可用{wave.reason ? `（${wave.reason}）` : ""}</small>
        ) : (
          <>
            <span className={wave.severe ? "is-severe" : wave.mild ? "is-mild" : ""}>
              <b>{wave.wave_count}</b><i>只 / 昨池{wave.total_prev_limit_up}</i>
              {wave.wave_lianban > 0 && <i>连板{wave.wave_lianban}</i>}
            </span>
            {wave.hits.length > 0 && (
              <small className="oab-wave-hits">
                {wave.hits.slice(0, 5).map((h) => `${h.name}(${h.first_limit_down_time})`).join(" · ")}
              </small>
            )}
            <small className="oab-wave-gate">{wave.time_gate}前首次跌停口径</small>
          </>
        )}
      </div>

      <div className="oab-block oab-trend" aria-label="强趋红开">
        <strong>强趋红开</strong>
        {trend.red_ratio == null ? (
          <small>{trend.status === "unavailable" && trend.reason === "history_day" ? "仅交易日盘中有效" : "暂不可用"}</small>
        ) : (
          <>
            <span className={trend.attack_env ? "is-attack" : trend.defend_env ? "is-defend" : ""}>
              <b>{Math.round(trend.red_ratio * 100)}%</b>
              <i>{trend.red_count}/{trend.sampled}红开</i>
            </span>
            <small>{trend.attack_env ? "全线红开=进攻环境" : trend.defend_env ? "全线绿开=防守环境" : "红绿参半"}</small>
          </>
        )}
      </div>

      <FundMomentumBlock warning={data.fund_momentum} />
      <FundFeedbackBlock warning={data.fund_feedback} />
      <SectorLifecycleBlock data={data.sector_fund_lifecycle} />
      <ReversalWarningBlock warning={data.reversal_warning} />
    </section>
  );
}

const OpeningAlertBand = memo(OpeningAlertBandInner);
export default OpeningAlertBand;
