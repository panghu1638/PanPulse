"use client";

import { useEffect, useState } from "react";
import { CheckCircle2, ChevronDown, ChevronUp, Circle, Radio, RotateCcw, ShieldAlert, ShieldCheck, ShieldQuestion, Volume2, VolumeX, XCircle } from "lucide-react";
import {
  computeUnifiedEnvironment,
  listZhFemaleVoices,
  type BroadcastMode,
  type ZhVoiceOption,
} from "@/lib/broadcastEngine";
import {
  clearBroadcastUnread,
  cycleBroadcastRate,
  markAudioUnlocked,
  replayBroadcastEvent,
  setBroadcastMode,
  setBroadcastVoice,
  toggleBroadcastMute,
  triggerTestBroadcast,
  useBroadcastStore,
} from "@/lib/broadcastStore";
import { BroadcastFeedReport } from "@/components/IntradayBroadcastDock";
import type { IntradayFundShift, IntradayMarketBreadth, OpeningSignalsResponse } from "@/types";

const ENV_STYLES = {
  defend: "bg-rose-600 text-white border-rose-700",
  caution: "bg-amber-500 text-white border-amber-600",
  attack: "bg-emerald-600 text-white border-emerald-700",
  neutral: "bg-slate-700 text-white border-slate-800",
} as const;

const MODE_OPTIONS: ReadonlyArray<{ value: BroadcastMode; label: string }> = [
  { value: "off", label: "静音" },
  { value: "core", label: "仅核心突发" },
  { value: "all", label: "全市场播报" },
];

/** 双机副屏首屏「统一作战环境 + 大字实时播报带」：
 *  3 米外余光 1 秒扫清大局（消灭 4 套判词打架），并直观滚动展示最新 3 条全市场增量事件。
 *
 *  2026-12-09 瘦身主包：本条是 /intraday 唯一的播报控制中心（全局左下角悬浮条在该路由
 *  不再渲染）——语音开关 + 战报抽屉（重播/清空/点击跳个股复盘）+ 语速切换全部在此；
 *  炸板率胶囊去重（顶栏 .intraday-header-strip 已有「炸板率 XX.X% (N炸)」，不再重复第二遍）；
 *  竞价偏弱时亮 1 枚琥珀警示（精简模式隐藏口诀卡也不丢早盘偏弱提示）。 */
export default function IntradayLiveTickerBar({
  openingSignals,
  gateOpen,
  brokenRatePct,
  downTotal,
  marketStateLabel,
  marketBreadth,
  fundShift = null,
  auctionWeak = false,
  onPickStock,
}: {
  openingSignals?: OpeningSignalsResponse | null;
  gateOpen: boolean | null;
  brokenRatePct: number | null;
  downTotal: number;
  marketStateLabel?: string | null;
  marketBreadth?: IntradayMarketBreadth | null;
  /** 2026-12-10 盘中资金动向单源摘要（近 20m 阵营搬家 + 主力峰后回吐） */
  fundShift?: IntradayFundShift | null;
  /** 09:25 竞价情绪=弱（与纪律卡「今日竞价偏弱」同口径 disciplineTone().weak） */
  auctionWeak?: boolean;
  onPickStock: (symbol: string, name: string) => void;
}) {
  const { mode, rate, audioUnlocked, sessionActive, sessionMuteLabel, feed, unreadP0, voiceKey } = useBroadcastStore();
  const [reportOpen, setReportOpen] = useState(false);
  // 2026-12-10 拍板：中文女声候选。首帧恒为 []（SSR 零水合错配）——speechSynthesis 只在 effect 里读：
  // 挂载拉取一次 + 监听 voiceschanged（Chrome 首次 getVoices 常为空，靠事件补齐）
  const [voiceOptions, setVoiceOptions] = useState<ZhVoiceOption[]>([]);
  useEffect(() => {
    if (typeof window === "undefined" || !window.speechSynthesis) return;
    const synth = window.speechSynthesis;
    const load = () => {
      let voices: SpeechSynthesisVoice[] = [];
      try {
        voices = synth.getVoices?.() ?? [];
      } catch {
        voices = [];
      }
      setVoiceOptions(listZhFemaleVoices(voices));
    };
    load();
    if (typeof synth.addEventListener === "function") {
      synth.addEventListener("voiceschanged", load);
      return () => synth.removeEventListener("voiceschanged", load);
    }
    // 旧 Safari 的 SpeechSynthesis 无 addEventListener：退回 onvoiceschanged 赋值
    synth.onvoiceschanged = load;
    return () => {
      synth.onvoiceschanged = null;
    };
  }, []);
  const effectivelyMuted = mode === "off" || !sessionActive;
  const env = computeUnifiedEnvironment({
    opening: openingSignals,
    gateOpen,
    brokenRatePct,
    downTotal,
    marketStateLabel,
  });

  const recent = feed.slice(0, 3);
  const unlock = openingSignals?.intraday_reversal_unlock;
  const showUnlockStrip = Boolean(
    unlock
      && unlock.gates
      && unlock.gates.length > 0
      && (unlock.in_retreat_context || unlock.stage === "unlocked" || unlock.stage === "revoked"),
  );

  return (
    <section
      aria-label="副屏作战总令与实时事件播报带"
      className="ird-card !py-2.5 flex flex-col gap-2"
    >
      {/* 第一行：唯一统一作战环境 + 语音播报一键开关（余光 1 秒扫清） */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <span
            className={`inline-flex items-center gap-1.5 px-3 py-1 rounded-lg border text-sm font-black tracking-tight shadow-xs ${ENV_STYLES[env.level]}`}
          >
            {env.level === "defend" ? (
              <ShieldAlert className="w-4 h-4" />
            ) : env.level === "attack" ? (
              <ShieldCheck className="w-4 h-4" />
            ) : (
              <ShieldQuestion className="w-4 h-4" />
            )}
            <span>{env.label}</span>
          </span>
          <span className="text-xs font-medium text-slate-600 dark:text-slate-300">
            {env.reason}
          </span>
          {auctionWeak && (
            <span
              className="px-2 py-0.5 rounded text-xs font-bold whitespace-nowrap bg-amber-100 text-amber-800 dark:bg-amber-950/60 dark:text-amber-300 border border-amber-300/70 dark:border-amber-700"
              title="09:25 竞价情绪=弱（与纪律卡「今日竞价偏弱」同口径）：跟风票只看不追，弱则卖"
            >
              ⚠ 今日竞价偏弱
            </span>
          )}
          {openingSignals?.prev_limit_premium?.status === "ok" && openingSignals.prev_limit_premium.avg_pct != null && (() => {
            const p = openingSignals.prev_limit_premium;
            const avg = p.avg_pct!;
            const toneCls =
              p.tone === "strong"
                ? "bg-rose-100 text-rose-700 dark:bg-rose-950/70 dark:text-rose-300"
                : p.tone === "warm"
                  ? "bg-amber-100 text-amber-800 dark:bg-amber-950/60 dark:text-amber-300"
                  : "bg-emerald-100 text-emerald-700 dark:bg-emerald-950/70 dark:text-emerald-300";
            const tipParts = [
              `昨涨停(${p.sampled ?? "--"}/${p.prev_count ?? "--"}只) 今均涨 ${avg >= 0 ? "+" : ""}${avg.toFixed(2)}%`,
              p.median_pct != null ? `中位 ${p.median_pct >= 0 ? "+" : ""}${p.median_pct.toFixed(2)}%` : null,
              p.red_ratio_pct != null ? `红盘率 ${p.red_ratio_pct.toFixed(0)}%` : null,
              p.lianban_avg_pct != null ? `昨连板溢价 ${p.lianban_avg_pct >= 0 ? "+" : ""}${p.lianban_avg_pct.toFixed(2)}%` : null,
              p.big_loss_count != null ? `跌超-5% ${p.big_loss_count}只` : null,
            ].filter(Boolean).join(" · ");
            return (
              <span className={`px-2 py-0.5 rounded text-xs font-mono font-bold ${toneCls}`} title={tipParts}>
                昨板 {avg >= 0 ? "+" : ""}{avg.toFixed(1)}%
                {p.lianban_avg_pct != null ? ` · 连板${p.lianban_avg_pct >= 0 ? "+" : ""}${p.lianban_avg_pct.toFixed(1)}%` : ""}
              </span>
            );
          })()}
          {marketBreadth && marketBreadth.total_count > 0 && (
            <span
              className="px-2 py-0.5 rounded text-xs font-mono font-semibold bg-slate-100 text-slate-700 dark:bg-slate-800 dark:text-slate-200"
              title={`全市场真实广度(${marketBreadth.source === "ths_full_market" ? "同花顺全市场实时" : "日档归档"})：上涨 ${marketBreadth.up_count} / 平 ${marketBreadth.flat_count} / 下跌 ${marketBreadth.down_count}（上涨比 ${marketBreadth.up_ratio_pct.toFixed(1)}%）${marketBreadth.median_pct_chg != null ? ` · 全市场涨幅中位数 ${marketBreadth.median_pct_chg >= 0 ? "+" : ""}${marketBreadth.median_pct_chg.toFixed(2)}%` : ""}`}
            >
              <span className="text-rose-600 dark:text-rose-400">涨{marketBreadth.up_count}</span>
              <span className="opacity-50">/</span>
              <span className="text-emerald-600 dark:text-emerald-400">跌{marketBreadth.down_count}</span>
              {marketBreadth.median_pct_chg != null && (
                <span className="ml-1 opacity-85">
                  中位{marketBreadth.median_pct_chg >= 0 ? "+" : ""}{marketBreadth.median_pct_chg.toFixed(1)}%
                </span>
              )}
            </span>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-1.5 text-xs" data-export-ignore="true">
          <button
            type="button"
            onClick={toggleBroadcastMute}
            title={mode === "off" ? "点击恢复语音播报" : "点击立即静音"}
            className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-md font-bold transition ${
              mode === "off"
                ? "bg-slate-200/80 dark:bg-slate-800 text-slate-500 hover:text-slate-800 dark:hover:text-slate-200"
                : !sessionActive
                  ? "bg-slate-100 dark:bg-slate-800 text-slate-500"
                  : "bg-rose-50 dark:bg-rose-950/50 text-rose-700 dark:text-rose-300 hover:bg-rose-100 dark:hover:bg-rose-900/50"
            }`}
          >
            {effectivelyMuted ? (
              <VolumeX className="w-3.5 h-3.5 text-slate-400" />
            ) : (
              <Volume2 className="w-3.5 h-3.5 text-rose-500 animate-pulse" />
            )}
            <span>
              {mode === "off"
                ? "点击开启"
                : sessionMuteLabel
                  ? sessionMuteLabel
                  : "点击静音"}
            </span>
          </button>
          <div className="inline-flex rounded-lg bg-slate-100 dark:bg-slate-800 p-0.5">
            {MODE_OPTIONS.map((opt) => (
              <button
                key={opt.value}
                type="button"
                aria-pressed={mode === opt.value}
                onClick={() => setBroadcastMode(opt.value)}
                className={`px-2.5 py-0.5 rounded-md text-xs font-semibold transition ${
                  mode === opt.value
                    ? opt.value === "off"
                      ? "bg-slate-700 text-white"
                      : "bg-rose-600 text-white"
                    : "text-slate-600 dark:text-slate-300 hover:text-slate-900 dark:hover:text-white"
                }`}
              >
                {opt.label}
              </button>
            ))}
          </div>
          {mode !== "off" && sessionActive && !audioUnlocked && (
            <button
              type="button"
              onClick={markAudioUnlocked}
              className="px-2.5 py-0.5 rounded-md bg-amber-500 text-white text-xs font-bold animate-pulse hover:bg-amber-600"
            >
              点此解锁语音
            </button>
          )}
          <button
            type="button"
            onClick={triggerTestBroadcast}
            className="px-2 py-0.5 rounded-md bg-slate-200/80 dark:bg-slate-700 text-slate-700 dark:text-slate-200 hover:bg-slate-300 dark:hover:bg-slate-600 font-medium transition"
          >
            试播
          </button>
          {/* 战报抽屉开关（未读 P0 红角标）+ 语速切换：/intraday 唯一播报控制中心，悬浮条不再出现 */}
          <button
            type="button"
            onClick={() => {
              setReportOpen((open) => !open);
              clearBroadcastUnread();
            }}
            aria-expanded={reportOpen}
            aria-label={`盘中事件战报（${feed.length} 条${unreadP0 > 0 ? `，未读 P0 ${unreadP0} 条` : ""}）`}
            title="展开 / 收起盘中事件战报（重播 · 清空 · 点击跳个股复盘）"
            className={`relative inline-flex items-center gap-1 px-2 py-0.5 rounded-md font-semibold transition ${
              reportOpen
                ? "bg-slate-800 text-white dark:bg-slate-200 dark:text-slate-900"
                : "bg-slate-100 dark:bg-slate-800 text-slate-700 dark:text-slate-200 hover:bg-slate-200 dark:hover:bg-slate-700"
            }`}
          >
            <span>战报{feed.length > 0 ? `(${feed.length})` : ""}</span>
            {unreadP0 > 0 && (
              <span
                aria-hidden
                title={`${unreadP0} 条未读 P0 急报`}
                className="min-w-[16px] px-1 rounded-full bg-rose-600 text-white text-[10px] font-mono leading-4 text-center"
              >
                {unreadP0}
              </span>
            )}
            {reportOpen ? <ChevronUp className="w-3 h-3" /> : <ChevronDown className="w-3 h-3" />}
          </button>
          {/* 2026-12-10 拍板：中文女声音色切换（选后立即试听并记忆；首项 = 自动优选最高分女声） */}
          {mode !== "off" && (
            <select
              aria-label="切换播报女声"
              title="切换播报女声（选后立即试听）"
              value={voiceOptions.some((o) => o.key === voiceKey) ? voiceKey : ""}
              onChange={(e) => setBroadcastVoice(e.target.value)}
              className="h-6 max-w-[132px] px-1.5 rounded-md border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 text-[11px] font-medium text-slate-700 dark:text-slate-200"
            >
              <option value="">
                女声·自动{voiceOptions[0] ? `(${voiceOptions[0].label})` : ""}
              </option>
              {voiceOptions.map((opt) => (
                <option key={opt.key} value={opt.key}>
                  {opt.label}
                </option>
              ))}
            </select>
          )}
          {mode !== "off" && (
            <button
              type="button"
              onClick={cycleBroadcastRate}
              title="切换播报语速"
              aria-label={`播报语速 ${rate.toFixed(1)} 倍，点击切换`}
              className="px-1.5 py-0.5 rounded-md font-mono text-[11px] text-slate-600 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-800"
            >
              {rate.toFixed(1)}x
            </button>
          )}
        </div>
      </div>

      {/* 退潮日盘中 5 闸试错解禁实时进度带（2026-12-08 拍板：上证50+资金曲线+生态+主线+时段稳定） */}
      {showUnlockStrip && unlock && (
        <div
          aria-label="退潮日盘中反转五闸进度"
          className={`flex flex-wrap items-center justify-between gap-2 px-2.5 py-1.5 rounded-lg border text-xs ${
            unlock.stage === "unlocked"
              ? "border-emerald-300 bg-emerald-50/80 dark:border-emerald-700 dark:bg-emerald-950/35"
              : unlock.stage === "revoked"
                ? "border-rose-300 bg-rose-50/85 dark:border-rose-700 dark:bg-rose-950/40"
                : unlock.stage === "approaching"
                  ? "border-amber-300 bg-amber-50/75 dark:border-amber-700 dark:bg-amber-950/30"
                  : "border-slate-200 bg-slate-50/80 dark:border-slate-800 dark:bg-slate-900/50"
          }`}
        >
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="font-bold text-slate-700 dark:text-slate-200">
              退潮反转 5 闸 ({unlock.passed_count}/{unlock.total_gates})
            </span>
            {unlock.gates.map((gate) => (
              <span
                key={gate.key}
                title={`${gate.title}：${gate.detail}`}
                className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-md font-semibold border ${
                  gate.passed
                    ? "border-emerald-300 bg-emerald-100/80 text-emerald-800 dark:border-emerald-700 dark:bg-emerald-900/50 dark:text-emerald-200"
                    : unlock.stage === "revoked" && gate.key === "window_stable"
                      ? "border-rose-300 bg-rose-100 text-rose-800 dark:border-rose-700 dark:bg-rose-900/50 dark:text-rose-200"
                      : "border-slate-200 bg-white/80 text-slate-500 dark:border-slate-700 dark:bg-slate-800/70 dark:text-slate-400"
                }`}
              >
                {gate.passed ? (
                  <CheckCircle2 className="w-3 h-3 text-emerald-600 dark:text-emerald-400" />
                ) : unlock.stage === "revoked" && gate.key === "window_stable" ? (
                  <XCircle className="w-3 h-3 text-rose-600 dark:text-rose-400" />
                ) : (
                  <Circle className="w-3 h-3 opacity-50" />
                )}
                <span>{gate.label}</span>
              </span>
            ))}
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <span
              className={`font-bold ${
                unlock.stage === "unlocked"
                  ? "text-emerald-700 dark:text-emerald-300"
                  : unlock.stage === "revoked"
                    ? "text-rose-700 dark:text-rose-300"
                    : "text-slate-700 dark:text-slate-300"
              }`}
            >
              {unlock.headline}
            </span>
            {unlock.empirical_note?.label && (
              <span
                className="px-1.5 py-0.5 rounded bg-slate-200/80 dark:bg-slate-800 text-[11px] font-mono text-slate-600 dark:text-slate-400"
                title="按实证法庭口径：前日退潮后真修复历史样本 20 天（强反转 6 天），尚未满 50 交易日门槛，仅作 1/6 轻仓试错并自动记账验证"
              >
                {unlock.empirical_note.label}
              </span>
            )}
          </div>
        </div>
      )}

      {/* 2026-12-10 盘中资金动向 1 行紧凑微条（复用 intraday-state 单源，零新增请求） */}
      {fundShift && fundShift.status === "ready" && fundShift.headline && (
        <div
          aria-label="盘中资金动向微条"
          className={`flex flex-wrap items-center justify-between gap-2 px-2.5 py-1 rounded-lg border text-xs ${
            fundShift.regime === "shift_to_defense" || fundShift.regime === "market_giveback"
              ? "border-rose-300 bg-rose-50/80 text-rose-900 dark:border-rose-700 dark:bg-rose-950/35 dark:text-rose-200"
              : fundShift.regime === "shift_risk_on"
                ? "border-emerald-300 bg-emerald-50/80 text-emerald-900 dark:border-emerald-700 dark:bg-emerald-950/35 dark:text-emerald-200"
                : fundShift.regime === "shift_internal_split"
                  ? "border-indigo-300 bg-indigo-50/75 text-indigo-900 dark:border-indigo-700 dark:bg-indigo-950/35 dark:text-indigo-200"
                  : "border-slate-200 bg-slate-50/80 text-slate-700 dark:border-slate-800 dark:bg-slate-900/50 dark:text-slate-300"
          }`}
        >
          <div className="flex flex-wrap items-center gap-2 min-w-0">
            <span className="font-bold shrink-0">
              资金动向{fundShift.as_of ? `(${fundShift.as_of})` : ""}
            </span>
            <span className="font-medium truncate">{fundShift.headline}</span>
          </div>
          {fundShift.speech && (
            <span className="font-bold shrink-0">{fundShift.speech}</span>
          )}
        </div>
      )}

      {/* 第二行：大字实时事件播报流（最新 3 条增量拐点，远距离一眼看清） */}
      <div className="flex flex-wrap items-center gap-2 pt-1.5 border-t border-slate-200/70 dark:border-slate-800">
        <span className="inline-flex items-center gap-1 text-xs font-bold text-slate-500 shrink-0">
          <Radio className={`w-3.5 h-3.5 ${mode === "off" ? "text-slate-400" : "text-rose-500"}`} />
          刚发生
        </span>
        {recent.length === 0 ? (
          <span className="text-xs text-slate-400">
            实时监听中：板块接力起爆 · 核心回封 · 高标炸板/炸板潮 · 主力资金转流出 · 自选预警（仅播增量变化）
          </span>
        ) : (
          <div className="flex flex-wrap items-center gap-2 flex-1 min-w-0">
            {recent.map((ev) => (
              <div
                key={ev.id}
                className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg border text-[13px] ${
                  ev.priority === "p0"
                    ? "border-rose-300 bg-rose-50/90 text-rose-900 dark:bg-rose-950/50 dark:border-rose-700 dark:text-rose-200 font-bold"
                    : "border-indigo-200 bg-indigo-50/70 text-slate-800 dark:bg-indigo-950/30 dark:border-indigo-800 dark:text-slate-100 font-semibold"
                }`}
              >
                <span className="font-mono text-[11px] opacity-75">{ev.timeLabel.slice(0, 5)}</span>
                {ev.symbol ? (
                  <button
                    type="button"
                    onClick={() => onPickStock(ev.symbol!, ev.name || ev.symbol!)}
                    className="hover:underline text-left"
                  >
                    {ev.title}
                  </button>
                ) : (
                  <span>{ev.title}</span>
                )}
                <button
                  type="button"
                  data-export-ignore="true"
                  onClick={() => replayBroadcastEvent(ev)}
                  title="重播此条语音"
                  aria-label={`重播 ${ev.title}`}
                  className="opacity-60 hover:opacity-100"
                >
                  <RotateCcw className="w-3 h-3" />
                </button>
              </div>
            ))}
          </div>
        )}
      </div>

      {/* 战报抽屉：点「战报(N)」在总令条下方展开完整 feed（重播 / 清空 / 点击跳个股复盘） */}
      {reportOpen && (
        <div
          data-export-ignore="true"
          className="pt-1.5 border-t border-slate-200/70 dark:border-slate-800"
          aria-label="盘中事件战报抽屉"
        >
          <BroadcastFeedReport feed={feed} className="w-full" onPickStock={onPickStock} />
        </div>
      )}
    </section>
  );
}
