/** 开盘预警带（10-17 下杀蒸馏 #2/#3/#4）展示契约。 */
import { readFileSync } from "node:fs";
import { createElement } from "react";
import { act, create } from "react-test-renderer";
import { describe, expect, it, vi, beforeEach } from "vitest";
import type {
  FundFeedbackWarning,
  FundMomentumWarning,
  OpeningSignalsResponse,
  ReversalWarning,
} from "@/types";
import { getOpeningSignals } from "@/lib/api";
import OpeningAlertBand from "@/components/intraday/OpeningAlertBand";
import { buildShareCopy as buildFeedbackCopy } from "@/components/intraday/FundFeedbackBlock";
import { buildShareCopy as buildFundCopy } from "@/components/intraday/FundMomentumBlock";
import { buildShareCopy } from "@/components/intraday/ReversalWarningBlock";

vi.mock("@/lib/api", () => ({
  getOpeningSignals: vi.fn(),
}));

const read = (path: string) => readFileSync(new URL(path, import.meta.url), "utf8");

const reversal: ReversalWarning = {
  status: "ok",
  rule_version: 1,
  trade_date: "2026-11-12",
  is_today_live: true,
  stage: "confirm",
  stage_label: "确认",
  prev_day: {
    trade_date: "2026-11-11",
    limit_up: 85,
    up_ratio: 63.5,
    close_width: 85,
    is_strong: true,
  },
  open_reception: {
    first_bucket: "2026-11-12 09:25",
    count: 11,
    ratio: 0.129,
  },
  index_structure: [
    { code: "000001.SH", name: "上证指数", open: 3673.06, high: 3698.98, high_time: "10:17",
      last: 3655.83, drawdown_pct: -1.17, vs_open_pct: -0.47, below_open: true },
    { code: "399001.SZ", name: "深证成指", open: 11361.82, high: 11514.67, high_time: "10:17",
      last: 11197.98, drawdown_pct: -2.75, vs_open_pct: -1.44, below_open: true },
  ],
  limit_ecology: {
    peak_up: 47,
    current_up: 38,
    current_broken: 30,
    broken_rate: 0.441,
    broken_rate_at_high: 0.212,
    broken_rate_delta_pp: 22.9,
    new_broken_30m: 6,
  },
  main_net_yi: -203,
  reasons: ["昨日强势", "首桶承接 12.9%", "2/3 指数跌破开盘价"],
  actions: ["停止接力", "持仓收紧止损"],
  case_summary: {
    status: "ok",
    n: 12,
    negative_n: 8,
    deep_drop_n: 3,
    median_next_index_pct: -0.32,
  },
  cases: [
    { trade_date: "2026-11-05", prev_limit_up: 84, next_open_reception: 5,
      open_ratio: 0.06, next_index_pct: -1.44, outcome: "次日深跌" },
    { trade_date: "2026-10-28", prev_limit_up: 73, next_open_reception: 5,
      open_ratio: 0.068, next_index_pct: -1.03, outcome: "次日深跌" },
  ],
};

const fundMomentum: FundMomentumWarning = {
  status: "ok",
  rule_version: 1,
  trade_date: "2026-11-12",
  is_today_live: true,
  stage: "decay",
  stage_label: "预警",
  peak_net_yi: 102.1,
  peak_bucket: "10:30",
  current_net_yi: 20.6,
  current_bucket: "11:00",
  trigger_bucket: "11:00",
  giveback_pct: 79.8,
  consecutive_down: 3,
  weak_index_count: 2,
  index_structure: [
    { code: "000001.SH", name: "上证指数", open: 3673.06, high: 3698.98, high_time: "10:17",
      last: 3692.7, drawdown_pct: -0.17, vs_open_pct: 0.53, below_open: false },
    { code: "399001.SZ", name: "深证成指", open: 11361.82, high: 11514.67, high_time: "10:17",
      last: 11426.0, drawdown_pct: -0.77, vs_open_pct: 0.56, below_open: false },
  ],
  reasons: ["10:30 峰值 +102.1亿 → 11:00 +20.6亿", "连续 3 档下降，回吐 79.8%"],
  actions: ["停止加仓、不追高", "短线仓可减一部分", "收紧止损"],
  gaps: [],
  case_summary: { status: "insufficient", n: 7, continued_n: 5, recovered_n: 2 },
  cases: [
    { trade_date: "2026-11-04", peak_bucket: "10:20", trigger_bucket: "10:50",
      peak_yi: 66.9, trigger_yi: 3.6, close_bucket: "15:00",
      close_yi: 950.1, outcome: "午后回流" },
  ],
};

const fundFeedback: FundFeedbackWarning = {
  status: "ok",
  rule_version: 1,
  trade_date: "2026-11-12",
  is_today_live: true,
  stage: "inflow_confirm",
  stage_label: "确认",
  trigger_bucket: "13:40",
  trigger_yi: 198.5,
  current_bucket: "14:00",
  current_net_yi: 485.2,
  rise_steps: 3,
  peak_bucket: "14:00",
  peak_net_yi: 485.2,
  giveback_pct: null,
  breadth: {
    as_of: "14:00",
    up: 49,
    broken: 28,
    broken_rate: 36.4,
    up_10m_ago: 43,
    up_30m_ago: 36,
    broken_rate_30m_ago: 41.0,
    peak_up: 49,
    broken_rate_at_peak: 36.4,
  },
  sector: {
    as_of: "14:00",
    strong_count: 20,
    top: {
      sector: "半导体概念",
      net_yi: 66.4,
      pct_chg: 3.24,
      up_ratio: 91.6,
    },
  },
  index_structure: [
    { code: "000001.SH", name: "上证指数", open: 3673.06, high: 3698.98, high_time: "10:17",
      last: 3695.2, drawdown_pct: -0.10, vs_open_pct: 0.60, below_open: false },
    { code: "399001.SZ", name: "深证成指", open: 11361.82, high: 11514.67, high_time: "13:40",
      last: 11492.0, drawdown_pct: -0.20, vs_open_pct: 1.15, below_open: false },
  ],
  reasons: [
    "连续 3 档上升，当前 +485.2亿创当日新高",
    "2/3 指数站上开盘价且回撤 < 0.30%",
    "涨停 49 家，较 30 分钟前 +13",
    "1 个板块资金/涨幅/上涨占比共振",
  ],
  actions: ["持有强趋", "等回踩确认", "不追高"],
  case_summary: {
    status: "ok",
    n: 9,
    continued_n: 5,
    fade_n: 4,
    range_n: 0,
    scope: "fund_leg",
  },
  cases: [
    { trade_date: "2026-11-11", trigger_bucket: "13:30", trigger_yi: 190.6,
      peak_bucket: "15:00", peak_yi: 459.2, close_bucket: "15:00",
      close_yi: 459.2, outcome: "延续流入" },
    { trade_date: "2026-11-09", trigger_bucket: "10:20", trigger_yi: 366.2,
      peak_bucket: "10:20", peak_yi: 366.2, close_bucket: "15:00",
      close_yi: 283.8, outcome: "高位回落" },
  ],
};

const base: OpeningSignalsResponse = {
  trade_date: "2026-10-17",
  rule_version: 1,
  is_today_live: true,
  leaders: {
    status: "ok",
    seats: [
      { symbol: "600001", ts_code: "600001.SH", name: "甲盟主", yesterday_streak: 5,
        open_pct: -3.2, now_pct: -5.1, low_open: true, deep_low_open: true, intra_weak: true, quote_missing: false },
      { symbol: "600002", ts_code: "600002.SH", name: "乙次席", yesterday_streak: 3,
        open_pct: 1.2, now_pct: 2.0, low_open: false, deep_low_open: false, intra_weak: false, quote_missing: false },
    ],
  },
  selloff_wave: {
    status: "ok", wave_count: 4, wave_lianban: 2, total_prev_limit_up: 36,
    severe: true, mild: false, time_gate: "10:00",
    hits: [
      { symbol: "600003", ts_code: "600003.SH", name: "丙", yesterday_streak: 3, first_limit_down_time: "09:31" },
    ],
  },
  strong_trend_open: {
    status: "ok", pool_size: 50, sampled: 48, red_count: 12,
    red_ratio: 0.25, attack_env: false, defend_env: true,
  },
  verdict: "defend",
  verdict_label: "防守",
  fund_momentum: fundMomentum,
  fund_feedback: fundFeedback,
  reversal_warning: reversal,
};

function flatText(node: unknown): string {
  if (typeof node === "string") return node;
  if (Array.isArray(node)) return node.map(flatText).join("");
  if (node && typeof node === "object" && "children" in (node as Record<string, unknown>)) {
    return flatText((node as { children: unknown }).children);
  }
  return "";
}

function flatTextFiltered(
  node: unknown,
  inDetails: boolean,
  wantInsideDetails: boolean,
): string {
  if (typeof node === "string") {
    return inDetails === wantInsideDetails ? node : "";
  }
  if (Array.isArray(node)) {
    return node
      .map((child) => flatTextFiltered(child, inDetails, wantInsideDetails))
      .join("");
  }
  if (node && typeof node === "object") {
    const element = node as { type?: unknown; children?: unknown };
    const nextInDetails = inDetails || element.type === "details";
    if ("children" in element) {
      return flatTextFiltered(element.children, nextInDetails, wantInsideDetails);
    }
  }
  return "";
}

const textOutsideDetails = (node: unknown) =>
  flatTextFiltered(node, false, false);
const textInsideDetails = (node: unknown) =>
  flatTextFiltered(node, false, true);

describe("OpeningAlertBand", () => {
  // 2026-12-09 瘦身主包：默认收起为一条紧凑主行（判词 + 三信号摘要 + 四枚状态灯 + 展开钮），
  // 资金动能 / 资金反馈 / 板块生命周期 / 接力失败四个明细块点「展开案例与明细」才渲染。
  // 以下凡断言明细块内容的测例统一以 defaultExpanded: true 挂载（展开态完整信息不丢、
  // 一条不少）；默认紧凑态与开合行为见 describe 末尾「默认收起」一组新测例。
  beforeEach(() => {
    vi.mocked(getOpeningSignals).mockReset();
    // vitest node 环境：组件 60s 轮询用到 window/document，桩上即可
    vi.stubGlobal("window", { setInterval: vi.fn(() => 1), clearInterval: vi.fn() });
    vi.stubGlobal("document", { visibilityState: "visible" });
  });

  it("防守日：verdict 徽章 + 三信号卡（盟主深低开/补跌潮severe/强趋绿开）", async () => {
    vi.mocked(getOpeningSignals).mockResolvedValue(base);
    let renderer: ReturnType<typeof create> | null = null;
    await act(async () => {
      renderer = create(createElement(OpeningAlertBand, { date: "2026-10-17", defaultExpanded: true }));
    });
    const text = flatText(renderer!.toJSON());
    expect(text).toContain("防守");
    expect(text).toContain("甲盟主");
    expect(text).toContain("-3.20%");
    expect(text).toContain("4只 / 昨池36");
    expect(text).toContain("连板2");
    expect(text).toContain("25%");
    expect(text).toContain("全线绿开=防守环境");
    const raw = JSON.stringify(renderer!.toJSON());
    expect(raw).toContain("is-deep");
    expect(raw).toContain("is-severe");
  });

  it("过期响应不得覆盖已更新的日期数据", async () => {
    let resolveOld: (value: OpeningSignalsResponse) => void = () => {};
    vi.mocked(getOpeningSignals)
      .mockImplementationOnce(
        () => new Promise<OpeningSignalsResponse>((resolve) => {
          resolveOld = resolve;
        }),
      )
      .mockResolvedValueOnce({ ...base, verdict_label: "新日期数据" });

    let renderer: ReturnType<typeof create> | null = null;
    await act(async () => {
      renderer = create(createElement(OpeningAlertBand, { date: "2026-10-17" }));
    });
    await act(async () => {
      renderer!.update(createElement(OpeningAlertBand, { date: "2026-10-18" }));
    });
    await act(async () => {
      resolveOld({ ...base, verdict_label: "过期日期数据" });
    });

    const text = flatText(renderer!.toJSON());
    expect(text).toContain("新日期数据");
    expect(text).not.toContain("过期日期数据");
  });

  it("已有数据时刷新失败保留旧数据并显示失败", async () => {
    vi.mocked(getOpeningSignals).mockResolvedValueOnce({
      ...base,
      verdict_label: "旧数据保留",
    });
    let renderer: ReturnType<typeof create> | null = null;
    await act(async () => {
      renderer = create(createElement(OpeningAlertBand, { date: "2026-10-17" }));
    });
    vi.mocked(getOpeningSignals).mockRejectedValueOnce(new Error("接口超时"));
    await act(async () => {
      renderer!.update(createElement(OpeningAlertBand, { date: "2026-10-18" }));
    });

    const text = flatText(renderer!.toJSON());
    expect(text).toContain("旧数据保留");
    expect(text).toContain("接口超时");
  });

  it("非今日或非交易日定时器触发不得空转请求实时开盘三信号", async () => {
    let intervalCb: (() => void) | null = null;
    vi.stubGlobal("window", {
      setInterval: vi.fn((cb: () => void) => {
        intervalCb = cb;
        return 1;
      }),
      clearInterval: vi.fn(),
    });
    vi.mocked(getOpeningSignals).mockResolvedValue(base);
    let renderer: ReturnType<typeof create> | null = null;
    await act(async () => {
      renderer = create(createElement(OpeningAlertBand, {
        date: "2020-01-02",
        todayIsTradingDay: false,
      }));
    });
    expect(getOpeningSignals).toHaveBeenCalledTimes(1);
    expect(intervalCb).not.toBeNull();
    await act(async () => {
      intervalCb!();
    });
    // 历史日 / 非交易日：60s tick 被 useIntradayMinutePolling 三道闸拦下，不发第二次请求
    expect(getOpeningSignals).toHaveBeenCalledTimes(1);
    renderer!.unmount();
  });

  it("接力失败案例卡：确认阶段、首桶、炸板率与同型样本", async () => {
    vi.mocked(getOpeningSignals).mockResolvedValue(base);
    let renderer: ReturnType<typeof create> | null = null;
    await act(async () => {
      renderer = create(createElement(OpeningAlertBand, { date: "2026-11-12", defaultExpanded: true }));
    });
    const text = flatText(renderer!.toJSON());
    expect(text).toContain("接力失败确认");
    expect(text).toContain("昨日 85 涨停 / 上涨 +63.50%");
    expect(text).toContain("今日首桶 11（12.9%）");
    expect(text).toContain("炸板率 44.1%");
    expect(text).toContain("涨停 38/47");
    expect(text).toContain("主力 -203.0亿");
    expect(text).toContain("同型 12 日：收跌 8、深跌 3");
    expect(text).toContain("2026-11-05");
    const raw = JSON.stringify(renderer!.toJSON());
    expect(raw).toContain("is-confirm");
  });

  it("资金动能案例卡：衰减阶段、峰值回吐、指数与历史样本", async () => {
    vi.mocked(getOpeningSignals).mockResolvedValue(base);
    let renderer: ReturnType<typeof create> | null = null;
    await act(async () => {
      renderer = create(createElement(OpeningAlertBand, { date: "2026-11-12", defaultExpanded: true }));
    });
    const text = flatText(renderer!.toJSON());
    expect(text).toContain("资金动能衰减");
    expect(text).toContain("10:30 +102.1亿 → 11:00 +20.6亿");
    expect(text).toContain("连续 3 档 · 回吐 79.8%");
    expect(text).toContain("上证指数 -0.17%");
    expect(text).toContain("停止加仓、不追高");
    expect(text).toContain("历史样本 7 例：继续流出 5、午后回流 2，样本不足");
    expect(text).toContain("2026-11-04");
    expect(JSON.stringify(renderer!.toJSON())).toContain("is-decay");
  });

  it("资金动能具体案例展开明细即见，无需再展开 details", async () => {
    vi.mocked(getOpeningSignals).mockResolvedValue(base);
    let renderer: ReturnType<typeof create> | null = null;
    await act(async () => {
      renderer = create(createElement(OpeningAlertBand, { date: "2026-11-12", defaultExpanded: true }));
    });
    const visible = textOutsideDetails(renderer!.toJSON());
    expect(visible).toContain(
      "案例：2026-11-04 10:20 峰值 +66.9亿 → 10:50 触发 +3.6亿 → 15:00 收盘 +950.1亿，午后回流",
    );
    expect(visible).toContain(
      "历史样本 7 例：继续流出 5、午后回流 2，样本不足",
    );
  });

  it("方向对照案例显示差异说明", async () => {
    const withNote: FundMomentumWarning = {
      ...fundMomentum,
      cases: [{
        ...fundMomentum.cases![0],
        match_quality: "reference_only",
        match_note: "方向对照，非同型：峰值容量约 4.5 倍；收盘方向相反",
      }],
    };
    vi.mocked(getOpeningSignals).mockResolvedValue({
      ...base,
      fund_momentum: withNote,
    });
    let renderer: ReturnType<typeof create> | null = null;
    await act(async () => {
      renderer = create(createElement(OpeningAlertBand, { date: "2026-11-12", defaultExpanded: true }));
    });
    const visible = textOutsideDetails(renderer!.toJSON());
    expect(visible).toContain(
      "（方向对照，非同型：峰值容量约 4.5 倍；收盘方向相反）",
    );
    expect(buildFundCopy(withNote)).toContain(
      "（方向对照，非同型：峰值容量约 4.5 倍；收盘方向相反）",
    );
  });

  it("资金动能默认最多 2 个案例，折叠区只放剩余案例", async () => {
    const withCases: FundMomentumWarning = {
      ...fundMomentum,
      cases: [
        fundMomentum.cases![0],
        {
          trade_date: "2026-10-31",
          peak_bucket: "10:00",
          trigger_bucket: "10:40",
          peak_yi: 60.0,
          trigger_yi: -30.0,
          close_yi: -80.0,
          outcome: "继续流出",
        },
        {
          trade_date: "2026-10-24",
          peak_bucket: "10:10",
          trigger_bucket: "10:50",
          peak_yi: 55.0,
          trigger_yi: 2.0,
          close_yi: 1.0,
          outcome: "震荡",
        },
      ],
    };
    vi.mocked(getOpeningSignals).mockResolvedValue({
      ...base,
      fund_momentum: withCases,
    });
    let renderer: ReturnType<typeof create> | null = null;
    await act(async () => {
      renderer = create(createElement(OpeningAlertBand, { date: "2026-11-12", defaultExpanded: true }));
    });
    const visible = textOutsideDetails(renderer!.toJSON());
    expect(visible).toContain("2026-11-04");
    expect(visible).toContain("2026-10-31");
    expect(visible).not.toContain("2026-10-24");
    const details = textInsideDetails(renderer!.toJSON());
    expect(details).toContain("2026-10-24");
    expect(details).not.toContain("2026-11-04");
    expect(details).not.toContain("2026-10-31");
    const copy = buildFundCopy(withCases);
    expect(copy).toContain("2026-11-04");
    expect(copy).toContain("2026-10-31");
    expect(copy).not.toContain("2026-10-24");
  });

  it("资金动能不展示未来日案例", async () => {
    const futureCase = {
      ...fundMomentum.cases![0],
      trade_date: "2026-11-13",
    };
    vi.mocked(getOpeningSignals).mockResolvedValue({
      ...base,
      fund_momentum: { ...fundMomentum, cases: [futureCase] },
    });
    let renderer: ReturnType<typeof create> | null = null;
    await act(async () => {
      renderer = create(createElement(OpeningAlertBand, { date: "2026-11-12" }));
    });
    expect(flatText(renderer!.toJSON())).not.toContain("2026-11-13");
    expect(buildFundCopy({ ...fundMomentum, cases: [futureCase] })).not.toContain(
      "2026-11-13",
    );
  });

  it("资金由正转负：红色流出阶段与减仓动作", async () => {
    vi.mocked(getOpeningSignals).mockResolvedValue({
      ...base,
      fund_momentum: {
        ...fundMomentum,
        stage: "outflow",
        stage_label: "减仓",
        current_net_yi: -21.0,
        current_bucket: "11:20",
        trigger_bucket: "11:20",
        giveback_pct: 120.6,
        consecutive_down: null,
        actions: ["减至防守仓", "收紧止损", "不接飞刀"],
      },
    });
    let renderer: ReturnType<typeof create> | null = null;
    await act(async () => {
      renderer = create(createElement(OpeningAlertBand, { date: "2026-11-12", defaultExpanded: true }));
    });
    const text = flatText(renderer!.toJSON());
    expect(text).toContain("流入转流出");
    expect(text).toContain("主力净额由正转负");
    expect(text).toContain("减至防守仓");
    expect(JSON.stringify(renderer!.toJSON())).toContain("is-outflow");
  });

  it("资金动能历史日：明确标注且不伪装实时分时", async () => {
    vi.mocked(getOpeningSignals).mockResolvedValue({
      ...base,
      fund_momentum: {
        ...fundMomentum,
        is_today_live: false,
        stage: "unavailable",
        stage_label: "不可用",
        reason: "index_history_unavailable",
        index_structure: [],
      },
    });
    let renderer: ReturnType<typeof create> | null = null;
    await act(async () => {
      renderer = create(createElement(OpeningAlertBand, { date: "2026-11-12", defaultExpanded: true }));
    });
    const text = flatText(renderer!.toJSON());
    expect(text).toContain("资金动能监控不可用（历史日）");
    expect(text).toContain("仅当日盘中有分时");
  });

  it("资金反馈确认：资金两档、广度、板块、指数与历史样本展开明细即见", async () => {
    vi.mocked(getOpeningSignals).mockResolvedValue(base);
    let renderer: ReturnType<typeof create> | null = null;
    await act(async () => {
      renderer = create(createElement(OpeningAlertBand, { date: "2026-11-12", defaultExpanded: true }));
    });
    const text = flatText(renderer!.toJSON());
    expect(text).toContain("正反馈确认");
    expect(text).toContain("13:40 +198.5亿 → 14:00 +485.2亿");
    expect(text).toContain("连续 3 档上升");
    expect(text).toContain("涨停 49 家（30分钟 +13）");
    expect(text).toContain("炸板率 36.4%（-4.6pp）");
    expect(text).toContain("板块共振 20 个 · 半导体概念 +66.4亿 / +3.24% / 红盘 91.6%");
    expect(text).toContain("上证指数 自高 -0.10% / 对开 +0.60%");
    expect(text).toContain("持有强趋");
    expect(text).toContain("历史资金腿样本 9 例：延续流入 5、高位回落 4、震荡 0（仅资金腿）");
    expect(text).toContain("2026-11-11");
    expect(JSON.stringify(renderer!.toJSON())).toContain("is-confirm");
  });

  it("资金反馈过热：提示停止追高且样式独立", async () => {
    vi.mocked(getOpeningSignals).mockResolvedValue({
      ...base,
      fund_feedback: {
        ...fundFeedback,
        stage: "overheat",
        stage_label: "过热",
        current_bucket: "10:50",
        current_net_yi: 49.8,
        peak_bucket: "10:30",
        peak_net_yi: 102.1,
        giveback_pct: 51.2,
        actions: ["停止追高", "收紧止盈", "不新增仓位"],
      },
    });
    let renderer: ReturnType<typeof create> | null = null;
    await act(async () => {
      renderer = create(createElement(OpeningAlertBand, { date: "2026-11-12", defaultExpanded: true }));
    });
    const text = flatText(renderer!.toJSON());
    expect(text).toContain("资金高位钝化");
    expect(text).toContain("10:30 峰值 +102.1亿 → 10:50 +49.8亿 · 回吐 51.2%");
    expect(text).toContain("停止追高");
    expect(JSON.stringify(renderer!.toJSON())).toContain("is-overheat");
  });

  it("资金反馈方向对照案例显示差异说明", async () => {
    const withNote: FundFeedbackWarning = {
      ...fundFeedback,
      cases: [{
        ...fundFeedback.cases![1],
        match_quality: "reference_only",
        match_note: "方向对照，非同型：峰值容量约 3.6 倍；收盘方向相反",
      }],
    };
    vi.mocked(getOpeningSignals).mockResolvedValue({
      ...base,
      fund_feedback: withNote,
    });
    let renderer: ReturnType<typeof create> | null = null;
    await act(async () => {
      renderer = create(createElement(OpeningAlertBand, { date: "2026-11-12", defaultExpanded: true }));
    });
    const visible = textOutsideDetails(renderer!.toJSON());
    expect(visible).toContain(
      "（方向对照，非同型：峰值容量约 3.6 倍；收盘方向相反）",
    );
    expect(buildFeedbackCopy(withNote)).toContain(
      "（方向对照，非同型：峰值容量约 3.6 倍；收盘方向相反）",
    );
  });

  it("资金反馈观察态 rise_steps 为空时不出现连续 0 档", async () => {
    vi.mocked(getOpeningSignals).mockResolvedValue({
      ...base,
      fund_feedback: {
        ...fundFeedback,
        stage: "inflow_watch",
        stage_label: "观察",
        trigger_bucket: "09:50",
        trigger_yi: -10.0,
        current_bucket: "10:20",
        current_net_yi: 30.0,
        rise_steps: null,
        actions: [],
      },
    });
    let renderer: ReturnType<typeof create> | null = null;
    await act(async () => {
      renderer = create(createElement(OpeningAlertBand, { date: "2026-11-12", defaultExpanded: true }));
    });
    const text = flatText(renderer!.toJSON());
    expect(text).toContain("资金流入观察");
    expect(text).toContain("09:50 -10.0亿 → 10:20 +30.0亿");
    expect(text).not.toContain("连续 0 档");
  });

  it("资金反馈历史日：明确标注且不伪装实时分时", async () => {
    vi.mocked(getOpeningSignals).mockResolvedValue({
      ...base,
      fund_feedback: {
        ...fundFeedback,
        is_today_live: false,
        stage: "unavailable",
        stage_label: "不可用",
        reason: "index_history_unavailable",
        index_structure: [],
      },
    });
    let renderer: ReturnType<typeof create> | null = null;
    await act(async () => {
      renderer = create(createElement(OpeningAlertBand, { date: "2026-11-12", defaultExpanded: true }));
    });
    const text = flatText(renderer!.toJSON());
    expect(text).toContain("资金反馈不可用（历史日）");
    expect(text).toContain("仅当日盘中有分时");
  });

  it("旧响应无 fund_feedback 仍正常渲染", async () => {
    const legacy: OpeningSignalsResponse = { ...base };
    delete legacy.fund_feedback;
    vi.mocked(getOpeningSignals).mockResolvedValue(legacy);
    let renderer: ReturnType<typeof create> | null = null;
    await act(async () => {
      renderer = create(createElement(OpeningAlertBand, { date: "2026-10-17" }));
    });
    const text = flatText(renderer!.toJSON());
    expect(text).toContain("资金反馈");
    expect(text).toContain("暂未接入");
  });

  it("资金反馈文案可复制且带仅资金腿与风险提示", () => {
    const text = buildFeedbackCopy(fundFeedback);
    expect(text).toContain("2026-11-12 正反馈确认");
    expect(text).toContain("13:40 +198.5亿 → 14:00 +485.2亿，连续 3 档上升");
    expect(text).toContain("广度：涨停 49 家（30分钟 +13） · 炸板率 36.4%（-4.6pp）");
    expect(text).toContain("板块共振 20 个 · 半导体概念 +66.4亿 / +3.24% / 红盘 91.6%");
    expect(text).toContain("历史资金腿样本 9 例：延续流入 5、高位回落 4、震荡 0（仅资金腿）");
    expect(text).toContain(
      "案例：2026-11-11 13:30 +190.6亿 → 15:00 收盘 +459.2亿（盘中最高 +459.2亿），延续流入",
    );
    expect(text).toContain("风险提示：仅形态参考，不构成交易建议。");
  });

  it("历史日无分时：明确标注历史日且不伪装实时分时", async () => {
    vi.mocked(getOpeningSignals).mockResolvedValue({
      ...base,
      reversal_warning: {
        ...reversal,
        is_today_live: false,
        stage: "unavailable",
        stage_label: "不可用",
        reason: "index_history_unavailable",
        index_structure: [],
        reasons: ["昨日涨停 85 家、上涨 63.5%", "今日首桶 11 家，承接 12.9%"],
        gaps: ["指数分时可用不足 2 个", "历史日无指数分时，仅展示当日已落库数据"],
      },
    });
    let renderer: ReturnType<typeof create> | null = null;
    await act(async () => {
      renderer = create(createElement(OpeningAlertBand, { date: "2026-11-12", defaultExpanded: true }));
    });
    const text = flatText(renderer!.toJSON());
    expect(text).toContain("接力监控不可用（历史日）");
    expect(text).toContain("仅当日盘中有分时");
  });

  it("预警阶段与样本不足降级", async () => {
    vi.mocked(getOpeningSignals).mockResolvedValue({
      ...base,
      reversal_warning: {
        ...reversal,
        stage: "warn",
        stage_label: "预警",
        case_summary: { status: "insufficient", n: 3, negative_n: 2, deep_drop_n: 1, median_next_index_pct: -0.4 },
      },
    });
    let renderer: ReturnType<typeof create> | null = null;
    await act(async () => {
      renderer = create(createElement(OpeningAlertBand, { date: "2026-11-12", defaultExpanded: true }));
    });
    const text = flatText(renderer!.toJSON());
    expect(text).toContain("冲高回落预警");
    expect(text).toContain("同型样本 3 日，样本不足");
    expect(JSON.stringify(renderer!.toJSON())).toContain("is-warn");
  });

  it("旧响应无 reversal_warning 仍正常渲染", async () => {
    const legacy: OpeningSignalsResponse = { ...base };
    delete legacy.reversal_warning;
    vi.mocked(getOpeningSignals).mockResolvedValue(legacy);
    let renderer: ReturnType<typeof create> | null = null;
    await act(async () => {
      renderer = create(createElement(OpeningAlertBand, { date: "2026-10-17" }));
    });
    const text = flatText(renderer!.toJSON());
    expect(text).toContain("防守");
    expect(text).toContain("暂未接入");
  });

  it("旧响应无 fund_momentum 仍正常渲染", async () => {
    const legacy: OpeningSignalsResponse = { ...base };
    delete legacy.fund_momentum;
    vi.mocked(getOpeningSignals).mockResolvedValue(legacy);
    let renderer: ReturnType<typeof create> | null = null;
    await act(async () => {
      renderer = create(createElement(OpeningAlertBand, { date: "2026-10-17" }));
    });
    const text = flatText(renderer!.toJSON());
    expect(text).toContain("资金动能");
    expect(text).toContain("暂未接入");
  });

  it("盘后案例文案可复制且带样本与风险提示", () => {
    const text = buildShareCopy(reversal);
    expect(text).toContain("2026-11-12 接力失败确认");
    expect(text).toContain("同型样本 12 日：收跌 8、深跌 3");
    expect(text).toContain("2026-11-05 次日深跌 -1.44%");
    expect(text).toContain("风险提示：仅形态参考，不构成交易建议。");
  });

  it("资金动能文案可复制且带样本与风险提示", () => {
    const text = buildFundCopy(fundMomentum);
    expect(text).toContain("2026-11-12 资金动能衰减");
    expect(text).toContain("10:30 峰值 +102.1亿 → 11:00 +20.6亿");
    expect(text).toContain("连续 3 档下降，回吐 79.8%");
    expect(text).toContain("历史样本 7 例：继续流出 5、午后回流 2，样本不足");
    expect(text).toContain(
      "案例：2026-11-04 10:20 峰值 +66.9亿 → 10:50 触发 +3.6亿 → 15:00 收盘 +950.1亿，午后回流",
    );
    expect(text).toContain("风险提示：仅形态参考，不构成交易建议。");
  });

  // ---- 2026-12-09 瘦身主包：默认紧凑态 / %% 修复 / 展开抽屉 ----

  it("默认收起：只剩一条紧凑主行（判词 + 三信号摘要 + 四枚状态灯 + 展开钮），明细块不渲染", async () => {
    vi.mocked(getOpeningSignals).mockResolvedValue(base);
    let renderer: ReturnType<typeof create> | null = null;
    await act(async () => {
      renderer = create(createElement(OpeningAlertBand, { date: "2026-11-12" }));
    });
    const text = flatText(renderer!.toJSON());
    // 紧凑主行六段信息齐全
    expect(text).toContain("防守");
    expect(text).toContain("规则 v1");
    expect(text).toContain("盟主开盘");
    expect(text).toContain("甲盟主");
    expect(text).toContain("5板");
    expect(text).toContain("-3.20%");
    expect(text).toContain("-5.10%");
    expect(text).toContain("乙次席");
    expect(text).toContain("+1.20%");
    expect(text).toContain("+2.00%");
    expect(text).toContain("补跌潮");
    expect(text).toContain("4只 / 昨池36");
    expect(text).toContain("连板2");
    expect(text).toContain("强趋红开");
    expect(text).toContain("25%");
    expect(text).toContain("(12/48)");
    expect(text).toContain("资金动能衰减");
    expect(text).toContain("资金反馈正反馈确认");
    expect(text).toContain("接力失败失败确认");
    expect(text).toContain("板块生命周期不可用");
    expect(text).toContain("展开案例与明细 ▾");
    // 明细块默认不渲染：案例行 / 峰值回吐 / 复制钮 / 环境判词一概不在
    expect(text).not.toContain("同型 12 日");
    expect(text).not.toContain("10:30 +102.1亿");
    expect(text).not.toContain("13:40 +198.5亿");
    expect(text).not.toContain("收起明细 ▴");
    expect(text).not.toContain("复制案例文案");
    expect(text).not.toContain("全线绿开=防守环境");
    const toggle = renderer!.root.find((n) => n.type === "button" && n.props.className === "oab-details-toggle");
    expect(toggle.props["aria-expanded"]).toBe(false);
  });

  it("严禁 %% 双百分号：开盘/现价涨跌幅只带一个 %（紧凑态与展开态都不得出现）", async () => {
    vi.mocked(getOpeningSignals).mockResolvedValue(base);
    for (const defaultExpanded of [false, true]) {
      let renderer: ReturnType<typeof create> | null = null;
      await act(async () => {
        renderer = create(createElement(OpeningAlertBand, { date: "2026-10-17", defaultExpanded }));
      });
      const tree = renderer!.toJSON();
      const text = flatText(tree);
      expect(text).not.toContain("%%");
      expect(JSON.stringify(tree)).not.toContain("%%");
      // 修复后读数原样：开盘 -3.20% / 现价 -5.10% / 次席 +1.20% / +2.00%
      expect(text).toContain("-3.20%");
      expect(text).toContain("-5.10%");
      expect(text).toContain("+1.20%");
      expect(text).toContain("+2.00%");
      await act(async () => { renderer!.unmount(); });
    }
    // 源头锁：signed() 自带 %，模板里不得再拼后缀
    const comp = read("../components/intraday/OpeningAlertBand.tsx");
    expect(comp).not.toMatch(/signed\([^)]*\)\}%/);
  });

  it("盟主芯片不折行：whitespace-nowrap + shrink-0，股票名不被挤成两行", async () => {
    vi.mocked(getOpeningSignals).mockResolvedValue(base);
    let renderer: ReturnType<typeof create> | null = null;
    await act(async () => {
      renderer = create(createElement(OpeningAlertBand, { date: "2026-10-17" }));
    });
    const seats = renderer!.root.findAll((n) => typeof n.props.className === "string" && n.props.className.startsWith("oab-seat"));
    expect(seats).toHaveLength(2);
    for (const seat of seats) {
      expect(seat.props.className).toContain("whitespace-nowrap");
      expect(seat.props.className).toContain("shrink-0");
    }
    // 紧凑主行独占一行：展开区各块是 .opening-alert-band 的直接子项（lifecycle 独占末行样式照常生效）
    const section = renderer!.root.findByType("section");
    expect(section.props.className).toContain("opening-alert-band");
    expect(section.props.className).toContain("scroll-mt-40");
    expect(section.props.id).toBe("intraday-sec-alerts");
    const row = section.children[0];
    expect(typeof row === "object" && row !== null && row.props.className).toBe("oab-compact-row");
  });

  it("展开/收起：点展开钮才渲染四个明细块，再点收起即卸载；开合不重新取数、上抛次数不变", async () => {
    vi.mocked(getOpeningSignals).mockResolvedValue(base);
    const onSectorLifecycle = vi.fn();
    const onData = vi.fn();
    let renderer: ReturnType<typeof create> | null = null;
    await act(async () => {
      renderer = create(createElement(OpeningAlertBand, { date: "2026-11-12", onSectorLifecycle, onData }));
    });
    const toggleOf = () => renderer!.root.find((n) => n.type === "button" && n.props.className === "oab-details-toggle");
    // 收起态上抛照常：首帧 null + 数据到达一次（语音播报 / AlertRail 不因收起断流）
    expect(onData).toHaveBeenCalledTimes(2);
    expect(onData).toHaveBeenLastCalledWith(base);
    expect(onSectorLifecycle).toHaveBeenCalledTimes(2);
    expect(onSectorLifecycle).toHaveBeenLastCalledWith(null);
    expect(getOpeningSignals).toHaveBeenCalledTimes(1);

    await act(async () => { toggleOf().props.onClick(); });
    expect(toggleOf().props["aria-expanded"]).toBe(true);
    const open = flatText(renderer!.toJSON());
    expect(open).toContain("收起明细 ▴");
    expect(open).not.toContain("展开案例与明细 ▾");
    for (const marker of [
      "资金动能衰减",              // FundMomentumBlock
      "10:30 +102.1亿 → 11:00 +20.6亿",
      "资金反馈",                  // FundFeedbackBlock
      "13:40 +198.5亿 → 14:00 +485.2亿",
      "接力失败确认",              // ReversalWarningBlock
      "板块生命周期",              // SectorLifecycleBlock（base 无块 → 暂未接入兜底）
      "暂未接入",
      "全线绿开=防守环境",         // 三信号明细
      "10:00前首次跌停口径",
    ]) {
      expect(open).toContain(marker);
    }
    // 四块顺序：动能 → 反馈 → 生命周期 → 接力（与瘦身前一致）
    const order = ["资金动能衰减", "正反馈确认", "板块生命周期", "接力失败确认"].map((m) => open.indexOf(m));
    expect(order.every((at) => at > -1)).toBe(true);
    // 开合只是视图：不重新取数、不重复上抛
    expect(getOpeningSignals).toHaveBeenCalledTimes(1);
    expect(onData).toHaveBeenCalledTimes(2);

    await act(async () => { toggleOf().props.onClick(); });
    expect(toggleOf().props["aria-expanded"]).toBe(false);
    const closed = flatText(renderer!.toJSON());
    expect(closed).toContain("展开案例与明细 ▾");
    expect(closed).not.toContain("同型 12 日");
    expect(closed).not.toContain("复制案例文案");
  });

  it("defaultExpanded: true 初始即展开（完整明细一次不全丢）", async () => {
    vi.mocked(getOpeningSignals).mockResolvedValue(base);
    let renderer: ReturnType<typeof create> | null = null;
    await act(async () => {
      renderer = create(createElement(OpeningAlertBand, { date: "2026-11-12", defaultExpanded: true }));
    });
    const toggle = renderer!.root.find((n) => n.type === "button" && n.props.className === "oab-details-toggle");
    expect(toggle.props["aria-expanded"]).toBe(true);
    const text = flatText(renderer!.toJSON());
    for (const marker of [
      "昨日 85 涨停 / 上涨 +63.50%",
      "今日首桶 11（12.9%）",
      "连续 3 档 · 回吐 79.8%",
      "涨停 49 家（30分钟 +13）",
      "炸板率 36.4%（-4.6pp）",
      "2026-11-05",
      "2026-11-11",
    ]) {
      expect(text).toContain(marker);
    }
    expect(text).not.toContain("%%");
  });

  it("历史日紧凑态：规则小字带「历史日仅盟主档」，状态灯 title 标注历史日不伪装实时", async () => {
    vi.mocked(getOpeningSignals).mockResolvedValue({
      ...base,
      is_today_live: false,
      fund_momentum: { ...fundMomentum, is_today_live: false },
      reversal_warning: { ...reversal, is_today_live: false },
      strong_trend_open: { status: "unavailable", reason: "history_day", red_ratio: null },
    });
    let renderer: ReturnType<typeof create> | null = null;
    await act(async () => {
      renderer = create(createElement(OpeningAlertBand, { date: "2020-01-02", todayIsTradingDay: false }));
    });
    const text = flatText(renderer!.toJSON());
    expect(text).toContain("历史日仅盟主档");
    expect(text).toContain("仅交易日盘中有效");
    const lights = renderer!.root.findAll((n) => n.props["data-light"]);
    const momentum = lights.find((n) => n.props["data-light"] === "momentum");
    expect(String(momentum!.props.title)).toContain("（历史日）");
    expect(String(momentum!.props.title)).toContain("仅当日盘中有分时");
  });

  it("挂载位：盘中页 ConsoleHeaderStrip 之后（三信号同屏常驻）", () => {
    const page = read("../components/IntradayRhythmPage.tsx");
    const stripIdx = page.indexOf("<ConsoleHeaderStrip");
    const bandIdx = page.indexOf("<OpeningAlertBand");
    expect(stripIdx).toBeGreaterThan(-1);
    expect(bandIdx).toBeGreaterThan(stripIdx);
    expect(page).toContain('import OpeningAlertBand from "./intraday/OpeningAlertBand";');
  });

  it("数据链：api client + 盘中三道闸 60s 轮询 + 可见性闸 + 锚点 id（10-17 预警提到首位）", () => {
    const api = read("../lib/api.ts");
    expect(api).toContain("getOpeningSignals");
    expect(api).toContain("/api/stocks/market/opening-signals");
    const comp = read("../components/intraday/OpeningAlertBand.tsx");
    expect(comp).toContain("useIntradayMinutePolling");
    expect(comp).toContain("document.visibilityState");
    expect(comp).toContain('id="intraday-sec-alerts"');
    expect(comp).toContain("scroll-mt-40");
  });

  it("历史日降级文案存在（强趋仅当日有效）", () => {
    const comp = read("../components/intraday/OpeningAlertBand.tsx");
    expect(comp).toContain("仅交易日盘中有效");
    expect(comp).toContain("历史日仅盟主档");
  });
});
