import { readFileSync } from "node:fs";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import MarketGpsPanel, {
  analogCoolingSummary,
  analogLimitDownSummary,
  todayPhaseNote,
} from "@/components/market-heat/MarketGpsPanel";
import type {
  MarketGpsAnalog,
  MarketGpsPhaseCell,
  MarketGpsResponse,
  MarketGpsToday,
} from "@/types";

/* 市场GPS（01 市场GPS，2026-10-01 立项）：组件渲染 + 降级态 + 纯函数口径 +
 * 接线锁。渲染走 renderToStaticMarkup（项目测试惯例，node 环境），
 * 相位带每格必带文字、缺失显性「缺失/缺档/低置信」，不补零不伪造。 */

function cell(date: string, phase: MarketGpsPhaseCell["phase"], label: string | null,
              status: MarketGpsPhaseCell["status"], extra: Partial<MarketGpsPhaseCell> = {}): MarketGpsPhaseCell {
  return { date, phase, phase_label: label, status, ...extra };
}

const band: MarketGpsPhaseCell[] = [
  cell("2026-09-16", "divergence", "分歧", "confirmed"),
  cell("2026-09-17", "divergence", "分歧", "confirmed"),
  cell("2026-09-18", "repair", "修复", "confirmed"),
  cell("2026-09-21", "repair", "修复", "confirmed"),
  cell("2026-09-22", null, null, "unknown"),
  cell("2026-09-23", "ice", "冰点", "confirmed"),
  cell("2026-09-24", "ice", "冰点", "confirmed"),
  cell("2026-09-25", "ferment", "发酵", "confirmed"),
  cell("2026-09-28", "ferment", "发酵", "confirmed"),
  cell("2026-09-29", "ferment", "发酵", "candidate",
    { candidate: "climax", candidate_label: "高潮", candidate_streak: 1 }),
  cell("2026-09-30", "retreat", "退潮", "confirmed"),
  cell("2026-10-01", "repair", "修复", "candidate",
    { candidate: "ferment", candidate_label: "发酵", candidate_streak: 2 }),
];

const today: MarketGpsToday = {
  date: "2026-10-01",
  phase: "repair",
  phase_label: "修复",
  status: "candidate",
  candidate: "ferment",
  candidate_label: "发酵",
  candidate_streak: 2,
  debounce_days: 2,
};

const analogs: MarketGpsAnalog[] = [
  {
    date: "2026-09-12", rank: 1, similarity: 0.92, distance: 0.31, common_dims: 12,
    confidence: "confirmed", phase: "repair", phase_label: "修复",
    limit_down: 15, main_net_ratio: -1.51,
    t1_limit_change: -13, t3_limit_change: -21, t1_limit_down: 22, t1_index_chg: -0.8,
    t1_index_missing: false, verdict: "hit",
  },
  {
    date: "2026-08-27", rank: 2, similarity: 0.89, distance: 0.36, common_dims: 8,
    confidence: "partial", phase: "repair", phase_label: "修复",
    limit_down: 3, main_net_ratio: 0.42,
    t1_limit_change: 3, t3_limit_change: 5, t1_limit_down: 4, t1_index_chg: 0.4,
    t1_index_missing: false, verdict: "miss",
  },
  {
    date: "2026-07-15", rank: 3, similarity: 0.86, distance: 0.41, common_dims: 12,
    confidence: "confirmed", phase: "divergence", phase_label: "分歧",
    limit_down: null, main_net_ratio: null,
    t1_limit_change: null, t3_limit_change: null, t1_limit_down: null, t1_index_chg: null,
    t1_index_missing: true, verdict: null,
  },
];

const fullResponse: MarketGpsResponse = {
  date: "2026-10-01",
  requested_date: "2026-10-01",
  phase_band: band,
  today,
  analogs,
  verdict_stats: { hit: 1, miss: 1, neutral: 0, pending: 0, evaluable: 2 },
  coverage: {
    sample_days: 138,
    candidates_evaluated: 126,
    dims_used: 12,
    dims_total: 13,
    dims: [],
    d_ref: 0.62,
    source: ["market_pulse_history", "daily_regime_features", "index_daily"],
    source_note: "特征=本地持久化表（零上游采集）",
  },
  degraded: null,
  generated_at: "2026-10-01T18:00:00+08:00",
};

const degradedResponse: MarketGpsResponse = {
  ...fullResponse,
  today: { date: "2026-10-01", phase: "repair", phase_label: "修复", status: "confirmed", debounce_days: 2 },
  analogs: [],
  verdict_stats: { hit: 0, miss: 0, neutral: 0, pending: 0, evaluable: 0 },
  // 忠实镜像后端 _degraded_payload 的 coverage（含必填 source；无 d_ref）
  coverage: {
    sample_days: 29,
    candidates_evaluated: 27,
    dims_used: 12,
    dims_total: 13,
    dims: [],
    source: ["market_pulse_history", "daily_regime_features", "index_daily"],
    source_note: "特征=本地持久化表（零上游采集）",
  },
  degraded: {
    reason: "insufficient_samples",
    reasons: ["insufficient_samples"],
    sample_days: 29,
    query_dims_available: 12,
    min_sample_days: 60,
    min_query_dims: 6,
  },
};

function render(response: MarketGpsResponse | null, loading = false, error = "") {
  return renderToStaticMarkup(createElement(MarketGpsPanel, {
    data: response, loading, error,
  }));
}

describe("市场GPS面板 · 正常渲染", () => {
  const html = render(fullResponse);

  it("相位带 12 格、每格带 2 字相位词与日期（不靠颜色单独编码）", () => {
    expect((html.match(/class="gps-cell /g) || []).length).toBe(12);
    for (const word of ["分歧", "修复", "冰点", "发酵", "退潮"]) {
      expect(html).toContain(`>${word}</b>`);
    }
    expect(html).toContain("09/16");
    expect(html).toContain("10/01");
  });

  it("缺档日显性标注，不伪造相位", () => {
    expect(html).toContain(">缺档</b>");
    expect(html).toContain('gps-phase-unknown');
  });

  it("今日格描边高亮 + 候选态小标", () => {
    expect(html).toContain("gps-cell gps-phase-repair is-today");
    // 相位带上 2 个候选格（09/29 与今日）+ 今日判定句
    expect((html.match(/<em>候选<\/em>/g) || []).length).toBe(2);
    expect(html).toContain("候选中：发酵 连续第 2 日，需连续 2 日确认，生效口径仍按修复");
  });

  it("相似日表：日期/相似度条/相位/T+1 涨停/T+1 上证，红涨绿跌带符号", () => {
    expect(html).toContain("09/12");
    expect(html).toContain('style="width:92%"');
    expect(html).toContain(">92%</b>");
    expect(html).toContain("-13");
    expect(html).toContain("+3");
    expect(html).toContain("-0.8%");
    expect(html).toContain("+0.4%");
  });

  it("T+1 上证缺失显「缺失」，T+1 涨停缺档显「—」，不显示 0", () => {
    expect(html).toContain(">缺失</td>");
    expect(html).toContain(">—</td>");
    expect(html).not.toContain(">0%</td>");
  });

  it("低置信相似日（partial）加低置信小标", () => {
    expect(html).toContain("低置信");
    expect(html).toContain("共同可用维度 8/13");
  });

  it("证据条：接力降温 + 跌停扩散 + 判词命中聚合 + 档位参考只陈述证据不给指令", () => {
    expect(html).toContain("相似日 T+1 接力降温 <b>1/2</b>");
    expect(html).toContain("相似日 T+1 跌停扩散(≥15) <b>1/2</b>");
    expect(html).toContain("22家");
    expect(html).toContain("4家");
    expect(html).toContain("当日主力净占比 -1.51%");
    expect(html).toContain("相似日判词命中 <b>1/2</b>");
    expect(html).toContain("以今日相位（修复）现有档位为基");
    expect(html).toContain("不构成操作指令");
  });

  it("coverage 摘要小字透出（样本/维度/候选/数据源）", () => {
    expect(html).toContain("样本 138 天 · 维度 12/13 · 候选评估 126 天");
    expect(html).toContain("market_pulse_history / daily_regime_features / index_daily");
  });
});

describe("市场GPS面板 · 降级与异常态", () => {
  it("degraded：显示原因+样本数，不渲染相似日表与证据推论，相位罗盘保留", () => {
    const html = render(degradedResponse);
    expect(html).toContain("历史样本不足");
    expect(html).toContain("可用样本日 29 天");
    expect(html).toContain("推演下限 60 天");
    expect(html).not.toContain("<table");
    expect(html).not.toContain("接力降温");
    expect(html).not.toContain("明日预案档位参考");
    // 罗盘独立可用：色带与今日判定不受推演降级影响
    expect((html.match(/class="gps-cell /g) || []).length).toBe(12);
    expect(html).toContain("今日相位：修复（已确认）");
    // 降级态 coverage 小字仍完整渲染（PRD R4：coverage 说明不随降级消失；
    // 曾因后端降级 payload 缺 source 导致此处 TypeError，两侧测试锁契约）
    expect(html).toContain("样本 29 天 · 维度 12/13 · 候选评估 27 天");
    expect(html).toContain("数据源：market_pulse_history / daily_regime_features / index_daily");
  });

  it("加载中无数据 / 请求失败：占位与错误提示，不伪造空成功", () => {
    expect(render(null, true)).toContain("正在读取市场GPS");
    expect(render(null, false, "接口超时")).toContain("接口超时");
  });
});

describe("市场GPS · 纯函数口径", () => {
  it("analogCoolingSummary：缺档不计分母，负变化计降温", async () => {
    expect(analogCoolingSummary([])).toEqual({ cooled: 0, measured: 0 });
    expect(analogCoolingSummary(analogs)).toEqual({ cooled: 1, measured: 2 });
    expect(analogCoolingSummary([{ ...analogs[0], t1_limit_change: null }]))
      .toEqual({ cooled: 0, measured: 0 });
  });

  it("analogLimitDownSummary：缺档不计分母，≥15家计跌停扩散", () => {
    expect(analogLimitDownSummary([])).toEqual({ spread: 0, measured: 0 });
    expect(analogLimitDownSummary(analogs)).toEqual({ spread: 1, measured: 2 });
    expect(analogLimitDownSummary([{ ...analogs[0], t1_limit_down: null }]))
      .toEqual({ spread: 0, measured: 0 });
  });

  it("todayPhaseNote：confirmed/candidate/unknown 三态文案", () => {
    expect(todayPhaseNote(null)).toBe("");
    expect(todayPhaseNote({ ...today, status: "unknown", phase: null, phase_label: null }))
      .toContain("判词缺档");
    expect(todayPhaseNote(today)).toContain("候选中：发酵");
    expect(todayPhaseNote({ ...today, status: "confirmed" })).toBe("今日相位：修复（已确认）");
  });
});

describe("市场GPS · 接线与渲染纪律", () => {
  const panel = readFileSync(new URL("../components/market-heat/MarketGpsPanel.tsx", import.meta.url), "utf8");
  const dashboard = readFileSync(new URL("../components/MarketHeatDashboard.tsx", import.meta.url), "utf8");
  const api = readFileSync(new URL("../lib/api.ts", import.meta.url), "utf8");

  it("零渲染期读钟：组件不读 dayjs/Date，日期一律来自响应数据", () => {
    expect(panel).not.toContain("dayjs");
    expect(panel).not.toContain("new Date");
  });

  it("总览 02 终端驾驶舱挂载市场GPS Tab（取代旧 SentimentCyclePanel 重影），随总览刷新机制加载", () => {
    const cockpit = readFileSync(new URL("../components/market-heat/cockpit/OverviewCockpitWorkspace.tsx", import.meta.url), "utf8");
    expect(cockpit).toContain("<MarketGpsPanel");
    expect(cockpit).toContain("data={gpsData}");
    expect(dashboard).toContain("gpsData={gps.data}");
    expect(dashboard).toContain("gps.load(result.trade_date, parentGuard)");
  });

  it("API 路径与缓存失效接线", () => {
    expect(api).toContain("/api/stocks/market/gps");
    expect(api).toContain("`market-gps:${date}`");
  });
});
