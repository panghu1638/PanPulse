"use client";
/**
 * 开盘预警带（10-17 下杀蒸馏 #2/#3/#4 打包；2026-12-09 瘦身主包）。
 *
 * 三信号（规则 v1 固化于 design-opening-band.md）：
 * ①盟主低开——昨日涨停前3席（lbc+封单额）竞价/开盘表现，空空龙四次
 *   开盘定性退潮的同源信号；
 * ②辨识度补跌潮——今跌停池∩昨涨停池，10:00 前首次跌停计数（9-28 案例）；
 * ③强趋红开——近10日涨幅 top50 红开占比（橘子洲 10-16 口径）。
 *
 * 形态（2026-12-09 瘦身主包）：默认收起为一条紧凑主行（总判词胶囊 + 三信号
 * 摘要 + 四枚风控状态灯 + 展开钮，原 668.5px 压到约 60px）；点「展开案例与
 * 明细」才渲染资金动能 / 资金反馈 / 板块生命周期 / 接力失败四个深钻块的完整
 * 案例。onSectorLifecycle / onData 上抛与开合态无关——收起态照常触发，语音
 * 播报与 AlertRail 提醒不断流。
 *
 * 红绿语义（2026-12-09 全页统一）：状态灯红=防守/高危、琥珀=警戒/分歧、
 * 青绿=允许进攻/安全，与上方总令条交通灯同向；行情数字（开盘/现价涨跌幅）
 * 仍 A 股红涨绿跌。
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

/** 风控状态灯三色口径（2026-12-09 全页统一）：红=防守/高危、琥珀=警戒/分歧、青绿=允许进攻/安全 */
type LightTone = "ok" | "warn" | "danger" | "neutral" | "off";

interface LightSpec {
  text: string;
  tone: LightTone;
}

/** 四枚状态灯短标题：主语由灯名承担、只取阶段名；用词与各明细块 STAGE_HEADLINE
 *  同词（tests/intradaySlimPack 逐阶段锁同步，两处不得漂移） */
const MOMENTUM_LIGHT: Record<string, LightSpec> = {
  none: { text: "正常", tone: "ok" },
  watch: { text: "观察", tone: "warn" },
  decay: { text: "衰减", tone: "warn" },
  outflow: { text: "流入转流出", tone: "danger" },
  unavailable: { text: "不可用", tone: "off" },
};
const FEEDBACK_LIGHT: Record<string, LightSpec> = {
  none: { text: "未见正反馈", tone: "neutral" },
  inflow_watch: { text: "流入观察", tone: "warn" },
  inflow_confirm: { text: "正反馈确认", tone: "ok" },
  overheat: { text: "高位钝化", tone: "warn" },
  unavailable: { text: "不可用", tone: "off" },
};
const REVERSAL_LIGHT: Record<string, LightSpec> = {
  none: { text: "未触发", tone: "neutral" },
  watch: { text: "偏弱观察", tone: "warn" },
  warn: { text: "冲高回落预警", tone: "warn" },
  confirm: { text: "失败确认", tone: "danger" },
  unavailable: { text: "不可用", tone: "off" },
};

/** 生命周期诊断短名（后端 diagnosis_label 太长，灯上只留定性词） */
const DIAG_SHORT: Record<string, string> = {
  retreat: "退潮",
  diverge: "分化",
  rotate: "高低切",
  washout: "洗盘",
  unknown: "判不了",
};
/** 异动计数展示序：危险度降序 */
const DIAG_ORDER = ["retreat", "diverge", "rotate", "washout", "unknown"];

type StageWarning = {
  stage?: string | null;
  is_today_live?: boolean;
  reason?: string;
  gaps?: string[];
};

/** 阶段类状态灯（资金动能 / 资金反馈 / 接力失败）：缺块=暂未接入，历史日只在 title 标注不占灯面 */
function stageLight(
  table: Record<string, LightSpec>,
  warning: StageWarning | null | undefined,
  label: string,
): LightSpec & { title: string } {
  if (!warning) return { text: "暂未接入", tone: "off", title: `${label}：暂未接入` };
  const hit = table[warning.stage || "unavailable"] ?? { text: "不可用", tone: "off" };
  const history = warning.is_today_live === false;
  return {
    ...hit,
    title: [
      history ? `${hit.text}（历史日）` : hit.text,
      history ? "仅当日盘中有分时" : warning.reason || warning.gaps?.[0] || "",
    ].filter(Boolean).join(" · "),
  };
}

/** 板块生命周期状态灯：`生命周期 N板` + 退潮/分化等异动数；无发动显示 `D1无发动` */
function lifecycleLight(data: SectorFundLifecycle | undefined): LightSpec & { title: string } {
  if (!data || data.status !== "ok") {
    return { text: "不可用", tone: "off", title: data?.reason || data?.gaps?.[0] || "暂未接入" };
  }
  const boards = data.boards ?? [];
  if (boards.length === 0) return { text: "D1无发动", tone: "neutral", title: `D1 ${data.d1_date ?? ""} 无发动板块`.trim() };
  const counts = new Map<string, number>();
  for (const board of boards) {
    if (board.diagnosis) counts.set(board.diagnosis, (counts.get(board.diagnosis) ?? 0) + 1);
  }
  const parts = DIAG_ORDER
    .filter((code) => (counts.get(code) ?? 0) > 0)
    .map((code) => `${DIAG_SHORT[code]}${counts.get(code)}`);
  const danger = (counts.get("retreat") ?? 0) > 0;
  const warn = (counts.get("diverge") ?? 0) + (counts.get("rotate") ?? 0) > 0;
  return {
    text: `生命周期 ${boards.length}板${parts.length > 0 ? ` · ${parts.join(" ")}` : ""}`,
    tone: danger ? "danger" : warn ? "warn" : "neutral",
    title: boards
      .map((board) => `${board.board_name}·${board.diagnosis_label || board.d2.state_label}`)
      .join(" · "),
  };
}

function StatusLight({ kind, label, spec }: { kind: string; label: string; spec: LightSpec & { title: string } }) {
  return (
    <span
      data-light={kind}
      className={`oab-light${spec.tone === "neutral" ? "" : ` is-${spec.tone}`}`}
      title={spec.title}
    >
      <strong>{label}</strong>
      <b>{spec.text}</b>
    </span>
  );
}

function OpeningAlertBandInner({
  date,
  todayIsTradingDay,
  refreshTick = 0,
  defaultExpanded = false,
  onSectorLifecycle,
  onData,
}: {
  date: string;
  todayIsTradingDay?: boolean | null;
  /** 顶栏手动刷新联动 tick */
  refreshTick?: number;
  /** 明细抽屉初始开合（2026-12-09 瘦身主包）：默认收起只留一条紧凑主行 */
  defaultExpanded?: boolean;
  /** 板块生命周期块上抛（页面据此生成 AlertRail 提醒；零新增请求） */
  onSectorLifecycle?: (payload: SectorFundLifecycle | null) => void;
  /** 2026-12-08 Wave B/C：上抛完整开盘信号供统一作战环境与语音播报复用（零重复轮询） */
  onData?: (payload: OpeningSignalsResponse | null) => void;
}) {
  const [data, setData] = useState<OpeningSignalsResponse | null>(null);
  const [error, setError] = useState("");
  const [detailsOpen, setDetailsOpen] = useState(defaultExpanded);
  const { begin, isLatest } = useRequestVersionGuard();

  // 上抛与 detailsOpen 无关：收起态照常触发（语音播报 / AlertRail 提醒不断流）
  useEffect(() => {
    onSectorLifecycle?.(data?.sector_fund_lifecycle ?? null);
    onData?.(data);
  }, [data, onData, onSectorLifecycle]);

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
  }, [date, load, refreshTick]);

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
  const waveHitsText = wave.hits.slice(0, 5).map((h) => `${h.name}(${h.first_limit_down_time})`).join(" · ");
  // signed() 自带 %：严禁再拼后缀（2026-12-09 修 %% 双百分号）
  const trendEnvLabel = trend.attack_env
    ? "全线红开=进攻环境"
    : trend.defend_env
      ? "全线绿开=防守环境"
      : "红绿参半";

  return (
    <section
      id="intraday-sec-alerts"
      className={`opening-alert-band scroll-mt-40 ${VERDICT_CLASS[data.verdict] || ""}`}
      aria-label="开盘预警带"
    >
      {/* 紧凑主行（默认态）：总判词 → 三信号摘要 → 四枚风控状态灯 → 展开钮 */}
      <div className="oab-compact-row">
        <div className="oab-verdict">
          <b>{data.verdict_label}</b>
          <small>
            规则 v{data.rule_version}
            {data.is_today_live ? "" : " · 历史日仅盟主档"}
            {error ? ` · ${error}` : ""}
          </small>
        </div>

        <div className="oab-group" aria-label="盟主开盘">
          <strong>盟主开盘</strong>
          {leaders.seats.length === 0 ? (
            <small className="whitespace-nowrap">{leaders.reason === "prev_pool_empty" ? "昨日涨停池为空" : "昨日池暂不可用"}</small>
          ) : (
            leaders.seats.map((s) => (
              <span
                key={s.symbol}
                className={`oab-seat whitespace-nowrap shrink-0${s.deep_low_open ? " is-deep" : s.low_open ? " is-low" : s.intra_weak ? " is-weak" : ""}`}
                title={`昨 ${s.yesterday_streak} 板 · 今开 ${s.open_pct == null ? "--" : signed(s.open_pct)}${s.now_pct != null ? ` · 现 ${signed(s.now_pct)}` : ""}${s.intra_weak ? " · 盘中走弱（较开盘跳水>1%）" : ""}`}
              >
                <b>{s.name}</b>
                <em>{s.yesterday_streak}板</em>
                {s.open_pct == null ? <i>--</i> : <i>{signed(s.open_pct)}</i>}
                {s.now_pct != null && <i className="oab-now">{signed(s.now_pct)}</i>}
              </span>
            ))
          )}
        </div>

        <div className="oab-group" aria-label="辨识度补跌潮">
          <strong>补跌潮</strong>
          {wave.status !== "ok" ? (
            <small className="whitespace-nowrap" title={wave.reason ? `暂不可用（${wave.reason}）` : "暂不可用"}>暂不可用</small>
          ) : (
            <span
              className={`oab-summary${wave.severe ? " is-severe" : wave.mild ? " is-mild" : ""}`}
              title={`${wave.time_gate}前首次跌停口径${waveHitsText ? `：${waveHitsText}` : ""}`}
            >
              <b>{wave.wave_count}</b>只 / 昨池<i>{wave.total_prev_limit_up}</i>
              {wave.wave_lianban > 0 && <i className="oab-summary-extra">连板{wave.wave_lianban}</i>}
            </span>
          )}
        </div>

        <div className="oab-group" aria-label="强趋红开">
          <strong>强趋红开</strong>
          {trend.red_ratio == null ? (
            <small className="whitespace-nowrap" title={trend.reason}>
              {trend.status === "unavailable" && trend.reason === "history_day" ? "仅交易日盘中有效" : "暂不可用"}
            </small>
          ) : (
            <span
              className={`oab-summary${trend.attack_env ? " is-attack" : trend.defend_env ? " is-defend" : ""}`}
              title={trendEnvLabel}
            >
              <b>{Math.round(trend.red_ratio * 100)}%</b>
              <i>({trend.red_count}/{trend.sampled})</i>
            </span>
          )}
        </div>

        <StatusLight kind="momentum" label="资金动能" spec={stageLight(MOMENTUM_LIGHT, data.fund_momentum, "资金动能")} />
        <StatusLight kind="feedback" label="资金反馈" spec={stageLight(FEEDBACK_LIGHT, data.fund_feedback, "资金反馈")} />
        <StatusLight kind="reversal" label="接力失败" spec={stageLight(REVERSAL_LIGHT, data.reversal_warning, "接力失败")} />
        <StatusLight kind="lifecycle" label="板块生命周期" spec={lifecycleLight(data.sector_fund_lifecycle)} />

        <button
          type="button"
          className="oab-details-toggle"
          onClick={() => setDetailsOpen((open) => !open)}
          aria-expanded={detailsOpen}
          title={detailsOpen ? "收起案例与明细（紧凑主行不受影响）" : "展开资金动能 / 资金反馈 / 板块生命周期 / 接力失败的完整案例"}
        >
          {detailsOpen ? "收起明细 ▴" : "展开案例与明细 ▾"}
        </button>
      </div>

      {/* 展开区：四块仍是 .opening-alert-band 的直接子项（.oab-lifecycle 的 order:99 /
          flex-basis:100% 独占末行样式照常生效）；收起即卸载，不渲染不占高 */}
      {detailsOpen && (
        <>
          <div className="oab-block oab-signal-notes" aria-label="三信号明细">
            {wave.status === "ok" ? (
              <>
                {wave.hits.length > 0 && <small className="oab-wave-hits">补跌：{waveHitsText}</small>}
                <small className="oab-wave-gate">{wave.time_gate}前首次跌停口径</small>
              </>
            ) : (
              <small className="oab-wave-gate">补跌潮暂不可用{wave.reason ? `（${wave.reason}）` : ""}</small>
            )}
            {trend.red_ratio == null ? (
              <small className="oab-wave-gate">强趋红开暂不可用{trend.reason ? `（${trend.reason}）` : ""}</small>
            ) : (
              <small className="oab-trend-env">{trendEnvLabel}</small>
            )}
          </div>
          <FundMomentumBlock warning={data.fund_momentum} />
          <FundFeedbackBlock warning={data.fund_feedback} />
          <SectorLifecycleBlock data={data.sector_fund_lifecycle} />
          <ReversalWarningBlock warning={data.reversal_warning} />
        </>
      )}
    </section>
  );
}

const OpeningAlertBand = memo(OpeningAlertBandInner);
export default OpeningAlertBand;
