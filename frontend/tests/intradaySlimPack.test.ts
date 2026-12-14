/**
 * /intraday 盘中节奏页「瘦身主包」不可退化锁（2026-12-09 拍板：直击首屏 + 减脂 + 修缝）。
 *
 * 八项改造的核心不变量，源码锁与真实渲染行为锁并用：
 * ① OpeningAlertBand 默认收成一条紧凑主行（约 60px），无 %% 双百分号，四枚风控状态灯；
 * ② 总令条去重炸板率 + 竞价偏弱琥珀胶囊 + 内置战报抽屉（重播/清空/跳复盘）+ 语速切换；
 *    全局悬浮条在 /intraday 不渲染，但 BroadcastActiveRunner 与路由无关、绝不断播；
 * ③ LinkagePlanCheckBar 默认折叠一行，局部「刷新」钮退场；
 * ④ RoundChangeDigest 挂载下线（文件保留供单测与回退）；
 * ⑤ 情绪面板右栏「题材聚集 · 接力对照」下线，单栏铺满；
 * ⑥ IntradayStateBand 竞价三榜与阵营成员默认收起；
 * ⑦ 精简模式仅 SkyeyeFeedPanel 保活，其余 3 个深钻区 + 纪律卡条件卸载；
 *    多空制衡盘中特别版（2026-12-10 用户拍板）紧跟资金分层常驻——精简/全览均可见；
 *    2026-12-11 方案 A：节奏带（IntradayStateBand）从页面挂载下线，深钻区为 天梯/天眼/热力/情绪；
 * ⑧ 数字键 5-8 在精简模式自动展开后滚到位（数字键 4=制衡常驻直滚不展开）；监听只绑一次；
 *    IO 依赖 [compactCockpit]；
 *    以及全页红绿语义统一（红=防守/高危、琥珀=警戒、青绿=允许进攻/安全/开闸）。
 */
import { readFileSync } from "node:fs";
import { createElement } from "react";
import { act, create, type ReactTestInstance, type ReactTestRenderer } from "react-test-renderer";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const read = (path: string) => readFileSync(new URL(path, import.meta.url), "utf8");

// ---- 模块桩（vi.mock 提升到 import 之前；可变状态走 vi.hoisted） ----
const nav = vi.hoisted(() => ({ pathname: "/", push: vi.fn() }));
vi.mock("next/navigation", () => ({
  usePathname: () => nav.pathname,
  useRouter: () => ({ push: nav.push }),
}));

const subs = vi.hoisted(() => ({ count: 0, active: 0 }));
vi.mock("@/lib/broadcastEngine", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/broadcastEngine")>();
  return {
    ...actual,
    // 订阅计数 = BroadcastActiveRunner 的挂载次数（emitBatch 引用稳定，effect 只在挂载时订阅）
    subscribeBroadcastEvents: vi.fn(() => {
      subs.count += 1;
      subs.active += 1;
      return () => {
        subs.active -= 1;
      };
    }),
  };
});

vi.mock("@/components/watch/useWatchSnapshot", () => ({
  useWatchSnapshot: vi.fn(() => ({ snapshot: null, loading: true, error: "" })),
}));

vi.mock("@/lib/api", () => ({
  getOpeningSignals: vi.fn(),
  getLinkagePlanCheck: vi.fn(),
  getOpeningDashboard: vi.fn(),
}));

import { getLinkagePlanCheck, getOpeningSignals } from "@/lib/api";
import {
  appendBroadcastFeed,
  clearBroadcastFeed,
  setBroadcastMode,
} from "@/lib/broadcastStore";
import type { BroadcastEvent } from "@/lib/broadcastEngine";
import OpeningAlertBand from "@/components/intraday/OpeningAlertBand";
import IntradayLiveTickerBar from "@/components/intraday/IntradayLiveTickerBar";
import IntradayBroadcastDock, { isIntradayRoute } from "@/components/IntradayBroadcastDock";
import LinkagePlanCheckBar from "@/components/intraday/LinkagePlanCheckBar";
import IntradaySentimentPanel from "@/components/intraday/IntradaySentimentPanel";
import IntradayStateBand from "@/components/intraday/IntradayStateBand";
import type { LiveLimitPools } from "@/components/intraday/LiveCoreLadder";
import { SECTION_ID_OF, STAGE_TABS, type StageModule } from "@/components/intraday/stageMode";
import { useAnchorNumberKeys } from "@/components/useAnchorNumberKeys";
import type {
  IntradayStateMonitor,
  LinkagePlanCheckItem,
  LinkagePlanCheckView,
  MarketLimitStock,
  OpeningSignalsResponse,
  SectorFundLifecycle,
  SectorLifecycleBoard,
  SectorLifecycleDiagnosis,
} from "@/types";

// ---- 通用工具 ----
type Renderer = ReactTestRenderer;
type JsonObj = { props?: Record<string, unknown>; children?: unknown };
type Json = JsonObj | string | null | undefined;

function flatText(node: unknown): string {
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(flatText).join("");
  if (node && typeof node === "object" && "children" in (node as JsonObj)) {
    return flatText((node as JsonObj).children);
  }
  return "";
}

function findJson(node: unknown, pred: (el: JsonObj) => boolean): JsonObj | null {
  if (!node || typeof node !== "object") return null;
  if (Array.isArray(node)) {
    for (const child of node) {
      const hit = findJson(child, pred);
      if (hit) return hit;
    }
    return null;
  }
  const el = node as JsonObj;
  if (el.props && pred(el)) return el;
  return findJson(el.children, pred);
}

const page = read("../components/IntradayRhythmPage.tsx");
const css = read("../app/globals.css");
const tickerSrc = read("../components/intraday/IntradayLiveTickerBar.tsx");
const dockSrc = read("../components/IntradayBroadcastDock.tsx");
const bandSrc = read("../components/intraday/OpeningAlertBand.tsx");
const planBarSrc = read("../components/intraday/LinkagePlanCheckBar.tsx");
const sentimentSrc = read("../components/intraday/IntradaySentimentPanel.tsx");
const stateBandSrc = read("../components/intraday/IntradayStateBand.tsx");
const hookSrc = read("../components/useAnchorNumberKeys.ts");

// 挂载追踪：卸载统一在 act 内执行——passive effect 的清理若在 act 之外卸载会被 React 延后到
// 下一次 act 才冲刷，订阅计数会串扰下一个用例（空 fragment 的 toJSON() 为 null，不能当已卸载判据）
const live = new Set<Renderer>();
async function mount(tree: ReturnType<typeof createElement>): Promise<Renderer> {
  let renderer!: Renderer;
  await act(async () => {
    renderer = create(tree);
  });
  live.add(renderer);
  return renderer;
}
async function unmount(renderer: Renderer): Promise<void> {
  if (!live.has(renderer)) return;
  live.delete(renderer);
  await act(async () => {
    renderer.unmount();
  });
}

beforeEach(() => {
  vi.clearAllMocks();
  subs.count = 0;
  subs.active = 0;
  nav.pathname = "/";
  clearBroadcastFeed();
  // 组件轮询/播报条挂载 effect 需要 window/document：桩上最小面（jsdom 之外零依赖）
  vi.stubGlobal("window", {
    setInterval: vi.fn(() => 1),
    clearInterval: vi.fn(),
    setTimeout,
    clearTimeout,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    localStorage: { getItem: () => null, setItem: () => {}, removeItem: () => {} },
  });
  vi.stubGlobal("document", {
    visibilityState: "visible",
    activeElement: null,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  });
});

afterEach(async () => {
  for (const renderer of [...live]) {
    await unmount(renderer);
  }
  live.clear();
  vi.unstubAllGlobals();
  clearBroadcastFeed();
});

// =====================================================================
// ① OpeningAlertBand：默认紧凑主行 / 无 %% / 四枚状态灯 / 展开才出明细
// =====================================================================

const seat = (symbol: string, name: string, streak: number, openPct: number, nowPct: number) => ({
  symbol, ts_code: `${symbol}.SZ`, name, yesterday_streak: streak,
  open_pct: openPct, now_pct: nowPct,
  low_open: openPct < 0, deep_low_open: openPct <= -3, intra_weak: false, quote_missing: false,
});

const lifecycleBoard = (
  code: string,
  name: string,
  diagnosis: SectorLifecycleDiagnosis | null,
  d2State: "pullback" | "continue" | "weak" | "unknown" = "pullback",
): SectorLifecycleBoard => ({
  board_code: code,
  board_name: name,
  aliases: [],
  limit_up_count: 4,
  d0_tag: "有潜伏",
  leader: { symbol: "000001", ts_code: "000001.SZ", name: "龙头", streak: 3 },
  followers: [],
  d2: { state: d2State, state_label: d2State === "pullback" ? "冲高回落" : "延续", high_pct: 5, cur_pct: 1, net_yi: 10, bucket: "10:30", reason: "" },
  diagnosis,
  diagnosis_label: diagnosis === "retreat" ? "退潮 / 一日游" : diagnosis === "diverge" ? "分化：板块 β 结束，龙头独撑" : diagnosis === "rotate" ? "高低切" : diagnosis === "washout" ? "分歧换手 / 洗盘" : diagnosis === "unknown" ? "判不了" : "",
  action: "",
  invalidation: "",
  tags: [],
  leader_net_yi: null,
  follower_residual_yi: null,
  reason: "",
});

const lifecycle = (boards: SectorLifecycleBoard[]): SectorFundLifecycle => ({
  status: "ok",
  rule_version: 1,
  trade_date: "2026-12-09",
  is_today_live: true,
  d1_date: "2026-12-08",
  tier: "hot",
  tier_label: "高潮",
  threshold: 3,
  as_of_bucket: "10:30",
  boards,
  gaps: [],
  disclaimer: "观察提醒，不是交易指令",
});

const warning = (stage: string, extra: Record<string, unknown> = {}) => ({
  status: "ok", rule_version: 1, trade_date: "2026-12-09", is_today_live: true, stage, stage_label: "测试", gaps: [], ...extra,
});

const bandBase = {
  trade_date: "2026-12-09",
  rule_version: 1,
  is_today_live: true,
  leaders: { status: "ok", seats: [seat("000001", "电科网安", 5, -3.2, -5.1), seat("000002", "乙次席", 3, 1.2, 2)] },
  selloff_wave: {
    status: "ok", wave_count: 4, wave_lianban: 2, total_prev_limit_up: 36,
    severe: true, mild: false, time_gate: "10:00",
    hits: [{ symbol: "600003", ts_code: "600003.SH", name: "丙", yesterday_streak: 3, first_limit_down_time: "09:31" }],
  },
  strong_trend_open: { status: "ok", pool_size: 50, sampled: 48, red_count: 12, red_ratio: 0.25, attack_env: false, defend_env: true },
  verdict: "defend",
  verdict_label: "防守",
  fund_momentum: warning("decay"),
  fund_feedback: warning("inflow_confirm"),
  reversal_warning: warning("warn"),
  sector_fund_lifecycle: lifecycle([
    lifecycleBoard("BK1", "机器人", "retreat"),
    lifecycleBoard("BK2", "半导体", "diverge"),
    lifecycleBoard("BK3", "算力", null, "continue"),
  ]),
} as unknown as OpeningSignalsResponse;

async function mountBand(payload: OpeningSignalsResponse, props: Record<string, unknown> = {}): Promise<Renderer> {
  vi.mocked(getOpeningSignals).mockResolvedValue(payload);
  return mount(createElement(OpeningAlertBand, { date: "2026-12-09", ...props }));
}

const lightJson = (renderer: Renderer, kind: string) =>
  findJson(renderer.toJSON(), (el) => el.props?.["data-light"] === kind);

describe("瘦身主包 · OpeningAlertBand 默认紧凑主行", () => {
  it("默认收起约一行：判词 + 三信号摘要 + 四枚状态灯 + 展开钮，四个深钻明细块不渲染", async () => {
    const renderer = await mountBand(bandBase);
    const tree = renderer.toJSON();
    const text = flatText(tree);
    expect(text).toContain("防守");
    expect(text).toContain("规则 v1");
    expect(text).toContain("盟主开盘");
    expect(text).toContain("电科网安");
    expect(text).toContain("5板");
    expect(text).toContain("补跌潮");
    expect(text).toContain("4只 / 昨池36");
    expect(text).toContain("连板2");
    expect(text).toContain("强趋红开");
    expect(text).toContain("25%(12/48)");
    expect(text).toContain("资金动能衰减");
    expect(text).toContain("资金反馈正反馈确认");
    expect(text).toContain("接力失败冲高回落预警");
    expect(text).toContain("板块生命周期生命周期 3板 · 退潮1 分化1");
    expect(text).toContain("展开案例与明细 ▾");
    // 明细块（案例 / 峰值回吐 / 复制钮 / 判词全文 / 补跌名单）默认一概不渲染
    for (const marker of ["复制案例文案", "峰值", "同型", "全线绿开=防守环境", "10:00前首次跌停口径", "丙(09:31)", "收起明细 ▴"]) {
      expect(text).not.toContain(marker);
    }
    const section = tree as { props: Record<string, unknown>; children: Json[] };
    expect(section.props.id).toBe("intraday-sec-alerts");
    expect(String(section.props.className)).toContain("opening-alert-band");
    expect(String(section.props.className)).toContain("is-defend");
    // 首子项即紧凑主行（独占一行）；主行之外无其他子项 = 收起态不占高
    expect((section.children as Json[]).every((child) => child && typeof child === "object" && child.props?.className === "oab-compact-row")).toBe(true);
  });

  it("严禁 %% 双百分号：开盘/现价涨跌幅各带且只带一个 %（紧凑态 + 展开态）", async () => {
    for (const defaultExpanded of [false, true]) {
      const renderer = await mountBand(bandBase, { defaultExpanded });
      const tree = renderer.toJSON();
      expect(flatText(tree)).not.toContain("%%");
      expect(JSON.stringify(tree)).not.toContain("%%");
      expect(flatText(tree)).toContain("-3.20%");
      expect(flatText(tree)).toContain("-5.10%");
      expect(flatText(tree)).toContain("+1.20%");
      expect(flatText(tree)).toContain("+2.00%");
    }
    // 源头锁：signed() 自带 %，模板里不得再拼后缀
    expect(bandSrc).not.toMatch(/signed\([^)]*\)\}%/);
    expect(bandSrc).toContain("严禁再拼后缀");
  });

  it("盟主芯片不折行：whitespace-nowrap + shrink-0（四字名「电科网安」不被挤成两行）", async () => {
    const renderer = await mountBand(bandBase);
    const seats = renderer.root.findAll((n: ReactTestInstance) => typeof n.props.className === "string" && n.props.className.startsWith("oab-seat"));
    expect(seats).toHaveLength(2);
    for (const seatChip of seats) {
      expect(seatChip.props.className).toContain("whitespace-nowrap");
      expect(seatChip.props.className).toContain("shrink-0");
      expect(seatChip.props.className).not.toContain("%%");
    }
    // 样式双保险：.oab-seat 自身 nowrap + 不收缩
    expect(css).toMatch(/\.oab-seat \{[^}]*white-space: nowrap;[^}]*flex-shrink: 0;/);
  });

  it("收起态照常上抛：onSectorLifecycle / onData 不因折叠断流（语音播报与 AlertRail 不受影响）", async () => {
    const onSectorLifecycle = vi.fn();
    const onData = vi.fn();
    await mountBand(bandBase, { onSectorLifecycle, onData });
    expect(onData).toHaveBeenLastCalledWith(bandBase);
    expect(onSectorLifecycle).toHaveBeenLastCalledWith(bandBase.sector_fund_lifecycle);
    // 上抛 effect 不依赖 detailsOpen
    expect(bandSrc).toContain("onSectorLifecycle?.(data?.sector_fund_lifecycle ?? null);");
    expect(bandSrc).toContain("onData?.(data);");
    expect(bandSrc).toContain("}, [data, onData, onSectorLifecycle]);");
  });

  it("展开抽屉：点「展开案例与明细」才渲染四个深钻块 + 三信号明细，再点收起即卸载", async () => {
    const renderer = await mountBand(bandBase);
    const toggle = () => renderer.root.find((n: ReactTestInstance) => n.type === "button" && n.props.className === "oab-details-toggle");
    expect(toggle().props["aria-expanded"]).toBe(false);
    await act(async () => { toggle().props.onClick(); });
    expect(toggle().props["aria-expanded"]).toBe(true);
    const open = flatText(renderer.toJSON());
    expect(open).toContain("收起明细 ▴");
    const openJson = renderer.toJSON();
    for (const marker of [
      "10:00前首次跌停口径", "丙(09:31)", "全线绿开=防守环境", // 三信号明细（收起时只在 title 里）
      "观察提醒，不是交易指令",                                     // SectorLifecycleBlock 免责声明
      "机器人", "退潮 / 一日游", "D1 2026-12-08 高潮",            // 生命周期明细行与块头
    ]) {
      expect(open).toContain(marker);
    }
    // 四个深钻块的 aria-label 都已挂载（FundMomentum / FundFeedback / SectorLifecycle / ReversalWarning）
    for (const label of ["资金动能预警", "资金反馈", "板块资金生命周期", "接力失败预警"]) {
      expect(findJson(openJson, (el) => el.props?.["aria-label"] === label), label).not.toBeNull();
    }
    // 生命周期块仍是预警带的直接子项（order:99 / flex-basis:100% 独占末行样式照常生效）
    expect(bandSrc).toContain("<SectorLifecycleBlock data={data.sector_fund_lifecycle} />");
    expect(bandSrc).toContain("<FundMomentumBlock warning={data.fund_momentum} />");
    expect(bandSrc).toContain("<FundFeedbackBlock warning={data.fund_feedback} />");
    expect(bandSrc).toContain("<ReversalWarningBlock warning={data.reversal_warning} />");
    await act(async () => { toggle().props.onClick(); });
    expect(toggle().props["aria-expanded"]).toBe(false);
    expect(flatText(renderer.toJSON())).not.toContain("观察提醒，不是交易指令");
  });

  it("defaultExpanded: true 初始即展开（完整明细不丢）", async () => {
    const renderer = await mountBand(bandBase, { defaultExpanded: true });
    const toggle = renderer.root.find((n: ReactTestInstance) => n.type === "button" && n.props.className === "oab-details-toggle");
    expect(toggle.props["aria-expanded"]).toBe(true);
    expect(flatText(renderer.toJSON())).toContain("收起明细 ▴");
    expect(flatText(renderer.toJSON())).toContain("观察提醒，不是交易指令");
  });

  it("历史日紧凑态：规则小字「历史日仅盟主档」+ 强趋「仅交易日盘中有效」，状态灯 title 标注历史日", async () => {
    const renderer = await mountBand({
      ...bandBase,
      is_today_live: false,
      strong_trend_open: { status: "unavailable", reason: "history_day", red_ratio: null },
      fund_momentum: warning("unavailable", { is_today_live: false, reason: "index_history_unavailable" }),
    } as unknown as OpeningSignalsResponse, { todayIsTradingDay: false });
    const text = flatText(renderer.toJSON());
    expect(text).toContain("历史日仅盟主档");
    expect(text).toContain("仅交易日盘中有效");
    expect(text).not.toContain("25%");
    const momentum = lightJson(renderer, "momentum");
    expect(String(momentum?.props?.title)).toContain("（历史日）");
    expect(String(momentum?.props?.title)).toContain("仅当日盘中有分时");
  });
});

describe("瘦身主包 · 四枚风控状态灯（短标题 + 红绿语义）", () => {
  const LIGHT_LABEL: Record<string, string> = { momentum: "资金动能", feedback: "资金反馈", reversal: "接力失败", lifecycle: "板块生命周期" };
  const PAYLOAD_KEY: Record<string, string> = { momentum: "fund_momentum", feedback: "fund_feedback", reversal: "reversal_warning" };
  const cases: Array<[string, string, string, string]> = [
    // [灯, 阶段, 灯面全文, 色类（空=中性无底色）]
    ["momentum", "none", "资金动能正常", "is-ok"],
    ["momentum", "watch", "资金动能观察", "is-warn"],
    ["momentum", "decay", "资金动能衰减", "is-warn"],
    ["momentum", "outflow", "资金动能流入转流出", "is-danger"],
    ["momentum", "unavailable", "资金动能不可用", "is-off"],
    ["feedback", "none", "资金反馈未见正反馈", ""],
    ["feedback", "inflow_watch", "资金反馈流入观察", "is-warn"],
    ["feedback", "inflow_confirm", "资金反馈正反馈确认", "is-ok"],
    ["feedback", "overheat", "资金反馈高位钝化", "is-warn"],
    ["feedback", "unavailable", "资金反馈不可用", "is-off"],
    ["reversal", "none", "接力失败未触发", ""],
    ["reversal", "watch", "接力失败偏弱观察", "is-warn"],
    ["reversal", "warn", "接力失败冲高回落预警", "is-warn"],
    ["reversal", "confirm", "接力失败失败确认", "is-danger"],
    ["reversal", "unavailable", "接力失败不可用", "is-off"],
  ];

  it.each(cases)("%s/%s → 「%s」 色类 [%s]", async (kind, stage, expected, tone) => {
    const renderer = await mountBand({ ...bandBase, [PAYLOAD_KEY[kind]]: warning(stage) } as unknown as OpeningSignalsResponse);
    const light = lightJson(renderer, kind);
    expect(light).not.toBeNull();
    expect(flatText(light)).toBe(expected);
    expect(String(light?.props?.className)).toBe(`oab-light${tone ? ` ${tone}` : ""}`);
    expect(flatText(light)).toContain(LIGHT_LABEL[kind]);
  });

  it("状态灯短标题与各明细块 STAGE_HEADLINE 同词（两处不得漂移）", async () => {
    const files: Array<[string, string]> = [
      ["FundMomentumBlock.tsx", "momentum"],
      ["FundFeedbackBlock.tsx", "feedback"],
      ["ReversalWarningBlock.tsx", "reversal"],
    ];
    for (const [file, kind] of files) {
      const source = read(`../components/intraday/${file}`);
      const table = source.match(/const STAGE_HEADLINE: Record<string, string> = \{([\s\S]*?)\};/);
      expect(table, file).not.toBeNull();
      const entries = [...table![1].matchAll(/(\w+):\s*"([^"]+)"/g)];
      expect(entries.length).toBe(5);
      for (const [, stage, headline] of entries) {
        const renderer = await mountBand({ ...bandBase, [PAYLOAD_KEY[kind]]: warning(stage) } as unknown as OpeningSignalsResponse);
        const text = flatText(lightJson(renderer, kind));
        const status = text.slice(LIGHT_LABEL[kind].length);
        expect(text.startsWith(LIGHT_LABEL[kind])).toBe(true);
        expect(headline, `${file} ${stage}`).toContain(status);
      }
    }
  });

  it("板块生命周期灯：N板 + 退潮/分化等异动数；无发动「D1无发动」；不可用灰灯带原因", async () => {
    const withLifecycle = (sector: unknown) => ({ ...bandBase, sector_fund_lifecycle: sector }) as unknown as OpeningSignalsResponse;

    const none = await mountBand(withLifecycle(lifecycle([])));
    expect(flatText(lightJson(none, "lifecycle"))).toBe("板块生命周期D1无发动");
    expect(String(lightJson(none, "lifecycle")?.props?.className)).toBe("oab-light");

    const danger = await mountBand(withLifecycle(lifecycle([lifecycleBoard("BK1", "机器人", "retreat"), lifecycleBoard("BK2", "半导体", "retreat")])));
    expect(flatText(lightJson(danger, "lifecycle"))).toBe("板块生命周期生命周期 2板 · 退潮2");
    expect(String(lightJson(danger, "lifecycle")?.props?.className)).toContain("is-danger");

    const warn = await mountBand(withLifecycle(lifecycle([lifecycleBoard("BK1", "半导体", "diverge"), lifecycleBoard("BK2", "消费", "rotate")])));
    expect(flatText(lightJson(warn, "lifecycle"))).toBe("板块生命周期生命周期 2板 · 分化1 高低切1");
    expect(String(lightJson(warn, "lifecycle")?.props?.className)).toContain("is-warn");

    const neutral = await mountBand(withLifecycle(lifecycle([lifecycleBoard("BK1", "算力", "washout"), lifecycleBoard("BK2", "电力", null, "continue")])));
    expect(flatText(lightJson(neutral, "lifecycle"))).toBe("板块生命周期生命周期 2板 · 洗盘1");
    expect(String(lightJson(neutral, "lifecycle")?.props?.className)).toBe("oab-light");

    const unknownOnly = await mountBand(withLifecycle(lifecycle([lifecycleBoard("BK1", "旧题材", "unknown", "unknown")])));
    expect(flatText(lightJson(unknownOnly, "lifecycle"))).toBe("板块生命周期生命周期 1板 · 判不了1");

    const off = await mountBand(withLifecycle({ status: "unavailable", reason: "D1（2026-11-20）情绪相位缺失", boards: [], is_today_live: true }));
    expect(flatText(lightJson(off, "lifecycle"))).toBe("板块生命周期不可用");
    expect(String(lightJson(off, "lifecycle")?.props?.className)).toContain("is-off");
    expect(String(lightJson(off, "lifecycle")?.props?.title)).toContain("情绪相位缺失");
  });

  it("旧响应缺块：对应灯显示「暂未接入」灰灯，不报错", async () => {
    const legacy = { ...bandBase } as Record<string, unknown>;
    delete legacy.fund_feedback;
    delete legacy.reversal_warning;
    delete legacy.sector_fund_lifecycle;
    const renderer = await mountBand(legacy as unknown as OpeningSignalsResponse);
    expect(flatText(lightJson(renderer, "feedback"))).toBe("资金反馈暂未接入");
    expect(flatText(lightJson(renderer, "reversal"))).toBe("接力失败暂未接入");
    expect(flatText(lightJson(renderer, "lifecycle"))).toBe("板块生命周期不可用");
  });

  it("状态灯 CSS：红=防守/高危、琥珀=警戒/分歧、青绿=允许进攻/安全、灰=不可用", () => {
    expect(css).toMatch(/\.oab-light\.is-ok \{[^}]*border-left-color: #059669;[^}]*background: #ecfdf5;/);
    expect(css).toMatch(/\.oab-light\.is-ok > b \{ color: #047857; \}/);
    expect(css).toMatch(/\.oab-light\.is-warn \{[^}]*border-left-color: #d97706;[^}]*background: #fffbeb;/);
    expect(css).toMatch(/\.oab-light\.is-danger \{[^}]*border-left-color: #e11d48;[^}]*background: #fff1f2;/);
    expect(css).toMatch(/\.oab-light\.is-danger > b \{ color: #be123c; \}/);
    expect(css).toMatch(/\.oab-light\.is-off \{[^}]*border-left-color: #cbd5e1;/);
  });
});

// =====================================================================
// 红绿语义统一 + 紧凑样式（globals.css）
// =====================================================================

describe("瘦身主包 · 全页红绿语义统一（消灭首屏撞色）", () => {
  it("开盘预警带：防守=玫瑰红警示边/浅红底，进攻=青绿允许边/浅青底，判词字色同向", () => {
    expect(css).toContain(".opening-alert-band.is-defend { border-color: #e11d48; background: #fff1f2; }");
    expect(css).toContain(".opening-alert-band.is-attack { border-color: #059669; background: #ecfdf5; }");
    expect(css).toContain(".opening-alert-band.is-defend .oab-verdict b { color: #be123c; }");
    expect(css).toContain(".opening-alert-band.is-attack .oab-verdict b { color: #047857; }");
    // 旧极性（防守 teal / 进攻红，与总令条红停绿开反向）绝迹
    expect(css).not.toContain(".opening-alert-band.is-defend { border-color: #168c7c;");
    expect(css).not.toContain(".opening-alert-band.is-attack { border-color: #c83d3d;");
    expect(css).not.toContain(".oab-trend span.is-attack b { color: #c83d3d; }");
    expect(css).not.toContain(".oab-trend span.is-defend b { color: #168c7c; }");
  });

  it("总令条交通灯口径同向：defend=红 / caution=琥珀 / attack=青绿（与预警带、情绪门一致）", () => {
    expect(tickerSrc).toContain('defend: "bg-rose-600 text-white border-rose-700"');
    expect(tickerSrc).toContain('caution: "bg-amber-500 text-white border-amber-600"');
    expect(tickerSrc).toContain('attack: "bg-emerald-600 text-white border-emerald-700"');
  });

  it("情绪门开 = 青绿开闸（.chs-gate-pill.ok），与「红停绿开」指令灯一致", () => {
    expect(css).toMatch(/\.chs-gate-pill\.ok \{[^}]*background: rgba\(5, 150, 105, 0\.10\); color: #047857; border-color: rgba\(5, 150, 105, 0\.35\);/);
    expect(css).not.toMatch(/\.chs-gate-pill\.ok \{[^}]*var\(--up\)/);
    expect(css).toMatch(/\.dark \.chs-gate-pill\.ok \{[^}]*color: #6ee7b7;/);
    // ConsoleHeaderStrip 零渲染期读钟纪律不破
    const strip = read("../components/intraday/ConsoleHeaderStrip.tsx");
    expect(strip).not.toContain("dayjs");
    expect(strip).not.toContain("new Date");
    expect(strip).toContain('className={`chs-gate-pill${gateOk && !loadingPools && !poolsBroken ? " ok" : ""}`}');
  });

  it("行情数字保持 A 股红涨绿跌（盟主深低开=绿、广度涨红跌绿不被状态灯口径带走）", () => {
    expect(css).toContain(".oab-seat.is-deep { border-color: #168c7c; background: #eaf7f3; }");
    expect(css).toContain(".oab-seat.is-weak i.oab-now { color: #168c7c; }");
    expect(tickerSrc).toContain('<span className="text-rose-600 dark:text-rose-400">涨{marketBreadth.up_count}</span>');
    expect(tickerSrc).toContain('<span className="text-emerald-600 dark:text-emerald-400">跌{marketBreadth.down_count}</span>');
  });

  it("紧凑样式：主行独占一行、各芯片 nowrap 不横向溢出；带容器 flex-wrap 与生命周期末行样式保留", () => {
    expect(css).toMatch(/\.opening-alert-band \{ display: flex; flex-wrap: wrap;/);
    expect(css).toMatch(/\.oab-lifecycle \{ order: 99;[^}]*flex-basis: 100%;/);
    expect(css).toMatch(/\.oab-compact-row \{ flex-basis: 100%; min-width: 0; display: flex; flex-wrap: wrap;/);
    expect(css).toMatch(/\.oab-summary \{[^}]*white-space: nowrap; flex-shrink: 0; \}/);
    expect(css).toMatch(/\.oab-light \{[^}]*white-space: nowrap; flex-shrink: 0; \}/);
    expect(css).toMatch(/\.oab-details-toggle \{ margin-left: auto;[^}]*white-space: nowrap; \}/);
    // 内距收紧：原 8px 上下 → 6px（约 60px 紧凑带）
    expect(css).toMatch(/\.opening-alert-band \{[^}]*padding: 6px 12px;/);
  });

  it("情绪面板单栏：右栏下线后 .od-opening-grid 在 #intraday-sentiment 内单列铺满", () => {
    expect(css).toMatch(/#intraday-sentiment \.od-opening-grid \{ grid-template-columns: minmax\(0, 1fr\); margin-bottom: 14px; \}/);
  });
});

// =====================================================================
// ② 总令条 IntradayLiveTickerBar
// =====================================================================

type TickerProps = Parameters<typeof IntradayLiveTickerBar>[0];
const onPickStock = vi.fn();

async function mountTicker(props: Partial<TickerProps> = {}): Promise<Renderer> {
  return mount(createElement(IntradayLiveTickerBar, {
    gateOpen: true,
    brokenRatePct: 33.5,
    downTotal: 5,
    onPickStock,
    ...props,
  }));
}

const findButton = (renderer: Renderer, pred: (props: Record<string, unknown>) => boolean) =>
  renderer.root.find((n: ReactTestInstance) => n.type === "button" && pred(n.props));

const feedEvents: BroadcastEvent[] = [
  { id: "e1", dedupeKey: "skyeye:sector:机械设备", ts: 1, timeLabel: "10:05:12", priority: "p0", scope: "market", title: "板块起爆 · 机械设备", speech: "机械设备起爆" },
  { id: "e2", dedupeKey: "watch:sig:000721:seal_decay", ts: 2, timeLabel: "10:06:03", priority: "p1", scope: "mine", title: "自选预警 · 西安饮食 封单骤降", speech: "警惕", symbol: "000721", name: "西安饮食" },
];

describe("瘦身主包 · 总令条 IntradayLiveTickerBar", () => {
  it("炸板率胶囊去重：总令条不再重复顶栏的「炸板率 XX.X%」，唯一总令胶囊仍在", async () => {
    const renderer = await mountTicker({ brokenRatePct: 33.5 });
    const text = flatText(renderer.toJSON());
    expect(text).not.toContain("炸板率 33.5%");
    expect(JSON.stringify(renderer.toJSON())).not.toContain("统一炸板率口径");
    expect(renderer.root.findAll((n: ReactTestInstance) => n.type === "section" && n.props["aria-label"] === "副屏作战总令与实时事件播报带")).toHaveLength(1);
    // 保留项：reason、昨板溢价（有数据时）、广度（有数据时）、五闸进度条（有数据时）、语音控件、「刚发生」事件流
    for (const needle of ["刚发生", "试播", "仅核心突发", "全市场播报", "高标炸板/炸板潮 · 主力资金转流出 · 自选预警（仅播增量变化）"]) {
      expect(text).toContain(needle);
    }
    expect(tickerSrc).not.toContain("炸板率 {brokenRatePct.toFixed(1)}%");
    expect(tickerSrc).toContain("computeUnifiedEnvironment({");
  });

  it("竞价偏弱琥珀胶囊：auctionWeak=true 亮「⚠ 今日竞价偏弱」，否则不出现", async () => {
    const calm = await mountTicker({ auctionWeak: false });
    expect(flatText(calm.toJSON())).not.toContain("今日竞价偏弱");
    const weak = await mountTicker({ auctionWeak: true });
    const pill = findJson(weak.toJSON(), (el) => String(el.props?.className ?? "").includes("bg-amber-100") && flatText([el]).includes("今日竞价偏弱"));
    expect(flatText(weak.toJSON())).toContain("⚠ 今日竞价偏弱");
    expect(String(pill?.props?.className)).toContain("bg-amber-100");
    expect(String(pill?.props?.className)).toContain("text-amber-800");
    // 源码锁：可选 prop
    expect(tickerSrc).toContain("auctionWeak?: boolean;");
    expect(tickerSrc).toContain("auctionWeak = false,");
  });

  it("战报抽屉：战报(N) 带未读 P0 红角标，点开在总令条下方铺完整 feed（重播/清空/点击跳个股复盘）", async () => {
    const renderer = await mountTicker();
    const reportButton = () => findButton(renderer, (props) => String(props["aria-label"] ?? "").startsWith("盘中事件战报"));
    expect(reportButton().props["aria-expanded"]).toBe(false);
    expect(flatText(reportButton())).toBe("战报");
    expect(flatText(renderer.toJSON())).not.toContain("盘中事件战报列表");

    await act(async () => { appendBroadcastFeed(feedEvents); });
    expect(flatText(reportButton())).toBe("战报(2)1");
    expect(reportButton().props["aria-expanded"]).toBe(false);

    await act(async () => { reportButton().props.onClick(); });
    expect(reportButton().props["aria-expanded"]).toBe(true);
    // 打开即清未读角标
    expect(flatText(reportButton())).toBe("战报(2)");
    const open = flatText(renderer.toJSON());
    expect(open).toContain("盘中事件战报（2）");
    expect(open).toContain("P0急报");
    expect(open).toContain("板块起爆 · 机械设备");
    expect(open).toContain("自选预警 · 西安饮食 封单骤降");
    expect(findButton(renderer, (props) => props["aria-label"] === "清空战报")).toBeDefined();
    // 「刚发生」行与抽屉里各有一枚重播钮（同一 replayBroadcastEvent）
    expect(renderer.root.findAll((n: ReactTestInstance) => n.type === "button" && n.props["aria-label"] === "重播 板块起爆 · 机械设备").length).toBe(2);

    // 点击跳个股复盘（走页面传入的 onPickStock）
    const stockButton = findButton(renderer, (props) => props.children === "西安饮食");
    await act(async () => { stockButton.props.onClick(); });
    expect(onPickStock).toHaveBeenCalledWith("000721", "西安饮食");

    // 重播走 replayBroadcastEvent（不抛错；无音频环境静默）
    const replay = renderer.root.findAll((n: ReactTestInstance) => n.type === "button" && n.props["aria-label"] === "重播 板块起爆 · 机械设备");
    await act(async () => { replay[1].props.onClick(); await new Promise((resolve) => setTimeout(resolve, 0)); });

    // 清空
    await act(async () => { findButton(renderer, (props) => props["aria-label"] === "清空战报").props.onClick(); });
    expect(flatText(renderer.toJSON())).toContain("暂无增量播报");
    expect(flatText(reportButton())).toBe("战报");

    // 再点收起
    await act(async () => { reportButton().props.onClick(); });
    expect(reportButton().props["aria-expanded"]).toBe(false);
    expect(flatText(renderer.toJSON())).not.toContain("盘中事件战报列表");
  });

  it("语速切换：点 1.2x 循环到 1.4x（/intraday 唯一播报控制中心，悬浮条不再提供）", async () => {
    const renderer = await mountTicker();
    const rateButton = () => findButton(renderer, (props) => props.title === "切换播报语速");
    expect(flatText(rateButton())).toBe("1.2x");
    await act(async () => { rateButton().props.onClick(); });
    expect(flatText(rateButton())).toBe("1.4x");
    expect(tickerSrc).toContain("onClick={cycleBroadcastRate}");
  });
});

// =====================================================================
// 全局播报悬浮条 IntradayBroadcastDock：/intraday 隐藏浮条但不断播
// =====================================================================

describe("瘦身主包 · IntradayBroadcastDock 路由分流", () => {
  it("isIntradayRoute：/intraday 与尾斜杠归一为真，其余路由/null 为假", () => {
    expect(isIntradayRoute("/intraday")).toBe(true);
    expect(isIntradayRoute("/intraday/")).toBe(true);
    expect(isIntradayRoute("/")).toBe(false);
    expect(isIntradayRoute("/watch")).toBe(false);
    expect(isIntradayRoute("/intraday-x")).toBe(false);
    expect(isIntradayRoute("")).toBe(false);
    expect(isIntradayRoute(null)).toBe(false);
  });

  it("/intraday：不渲染左下角 <aside> 悬浮控制条（总令条已承接）", async () => {
    nav.pathname = "/intraday";
    const renderer = await mount(createElement(IntradayBroadcastDock));
    expect(renderer.root.findAllByType("aside")).toHaveLength(0);
    expect(flatText(renderer.toJSON())).not.toContain("盘中事件语音播报条");
  });

  it("/ 与 /watch：悬浮控制条原样保留（开关 / 档位 / 语速 / 战报）", async () => {
    for (const path of ["/", "/watch"]) {
      nav.pathname = path;
      const renderer = await mount(createElement(IntradayBroadcastDock));
      const aside = renderer.root.findByType("aside");
      expect(aside.props["aria-label"]).toBe("盘中事件语音播报条");
      expect(String(aside.props.className)).toContain("fixed bottom-2.5 left-3");
      const text = flatText(aside);
      for (const needle of ["静音", "仅核心", "全市场", "战报"]) {
        expect(text).toContain(needle);
      }
    }
  });

  it("绝不断播：/ → /intraday → /watch 切换路由，BroadcastActiveRunner 订阅数不变（不重挂）", async () => {
    nav.pathname = "/";
    const renderer = await mount(createElement(IntradayBroadcastDock));
    expect(subs.count).toBe(1);
    expect(subs.active).toBe(1);

    for (const path of ["/intraday", "/watch", "/intraday"]) {
      nav.pathname = path;
      await act(async () => { renderer.update(createElement(IntradayBroadcastDock)); });
      expect(subs.count).toBe(1);
      expect(subs.active).toBe(1);
    }
    // /intraday 上浮条确实不在，而订阅仍在 = 隐藏的是控件、不是播报
    nav.pathname = "/intraday";
    await act(async () => { renderer.update(createElement(IntradayBroadcastDock)); });
    expect(renderer.root.findAllByType("aside")).toHaveLength(0);
    expect(subs.active).toBe(1);
  });

  it("订阅只跟播报档位走：静音即退订、恢复即重订（与路由无关）", async () => {
    nav.pathname = "/intraday";
    const renderer = await mount(createElement(IntradayBroadcastDock));
    expect(subs.count).toBe(1);
    await act(async () => { setBroadcastMode("off"); });
    expect(subs.active).toBe(0);
    await act(async () => { setBroadcastMode("core"); });
    expect(subs.count).toBe(2);
    expect(subs.active).toBe(1);
    expect(renderer.root.findAllByType("aside")).toHaveLength(0);
  });

  it("静态预渲染安全：用 next/navigation 的 usePathname，不读 window.location；渲染期零读钟", () => {
    expect(dockSrc).toContain('import { usePathname } from "next/navigation";');
    expect(dockSrc).not.toMatch(/window\.location\./); // 注释可提及，代码不得读取
    expect(dockSrc).toContain("{!hideFloatingBar && (");
    expect(dockSrc.indexOf("<BroadcastActiveRunner")).toBeLessThan(dockSrc.indexOf("hideFloatingBar &&"));
    expect(tickerSrc).toContain('import { BroadcastFeedReport } from "@/components/IntradayBroadcastDock";');
  });
});

// =====================================================================
// ③ LinkagePlanCheckBar：默认折叠一行 + 去掉局部刷新钮
// =====================================================================

const chainStock = (industry: string): MarketLimitStock => ({
  symbol: industry, ts_code: industry, name: industry, industry,
  price: 10, pct_chg: 10, amount_yi: 5, turnover_pct: 10, sealed_amount_yi: 1,
  streak: 1, limit_days: 1, limit_count: 1, first_limit_time: "09:31", last_limit_time: "09:31", open_count: 0,
} as MarketLimitStock);

const planItem = (sector: string, overrides: Partial<LinkagePlanCheckItem> = {}): LinkagePlanCheckItem => ({
  sector, plan_state: "加速", state_reason: "净流入占比>6%且涨幅>2.5%（涨停≥3家确认）",
  plan_score: 80, live_pct: 2.1, verdict: "fulfilled", ...overrides,
});

const planView = (items: LinkagePlanCheckItem[], overrides: Partial<LinkagePlanCheckView> = {}): LinkagePlanCheckView => ({
  plan_date: "2026-11-04",
  live_at: "2026-11-05T10:00:00+08:00",
  live_trade_date: "2026-11-05",
  live_available: true,
  items,
  counts: {
    total: items.length,
    fulfilled: items.filter((i) => i.verdict === "fulfilled").length,
    weakening: items.filter((i) => i.verdict === "weakening").length,
    pending: items.filter((i) => i.verdict === "pending").length,
    missing: items.filter((i) => i.verdict === "missing").length,
  },
  ...overrides,
});

const readyChain = {
  date: "2026-11-05",
  poolTradeDate: "2026-11-05",
  poolError: "",
  upStocks: [chainStock("电子"), chainStock("电子"), chainStock("电子")],
  prevUpStocks: [chainStock("电子"), chainStock("电子"), chainStock("银行")],
  prevFailed: false,
  fundTradeDate: "2026-11-05",
  boardFundMap: new Map([["电子", { window: 1.2, today: 3.4 }]]),
};

async function mountPlanBar(view: LinkagePlanCheckView, chain: unknown = readyChain): Promise<Renderer> {
  vi.mocked(getLinkagePlanCheck).mockResolvedValue(view);
  // chain 以内联对象传入会触发 useMemo 重算——与页面 sectorChainInput（useMemo）同语义，此处显式传稳定引用
  return mount(createElement(LinkagePlanCheckBar, { chain: chain as never }));
}

describe("瘦身主包 · LinkagePlanCheckBar 默认折叠", () => {
  it("主行一行摘要：联动计划 + 盘后日期 + 实时计数 + 三源串联闸胶囊 + 展开钮；明细与板块清单不渲染", async () => {
    const renderer = await mountPlanBar(planView([planItem("电子"), planItem("算力", { verdict: "weakening", live_pct: -0.6 })]));
    const text = flatText(renderer.toJSON());
    for (const needle of ["联动计划", "盘后 2026-11-04", "实时 10:00", "兑现 1", "走弱 1", "等待 0", "缺实时 0", "三源串联闸 可串联 1", "展开明细 ▾"]) {
      expect(text).toContain(needle);
    }
    for (const gone of ["今日池 × 昨日池 × 实时计划 × 资金档", "资金窗", "→ 兑现", "→ 走弱", "收起明细 ▴"]) {
      expect(text).not.toContain(gone);
    }
    const toggle = renderer.root.findByType("button");
    expect(toggle.props["aria-expanded"]).toBe(false);
  });

  it("局部「刷新」钮退场：整条只剩展开钮一个 button，刷新统一走页面顶栏 refreshTick", async () => {
    const renderer = await mountPlanBar(planView([planItem("电子")]));
    const buttons = renderer.root.findAllByType("button");
    expect(buttons).toHaveLength(1);
    expect(flatText(buttons[0])).toBe("展开明细 ▾");
    expect(planBarSrc).not.toContain('aria-label="刷新联动计划验证"');
    expect(planBarSrc).not.toContain("刷新</button>");
    expect(planBarSrc).not.toContain("setInterval");
    expect(planBarSrc).toContain("void load();");
    expect(planBarSrc).toContain("}, [load, refreshTick]);");
    expect(page).toContain("refreshTick={planCheckTick}");
    expect(page).toContain("setPlanCheckTick((tick) => tick + 1)");
  });

  it("展开：三源串联闸明细（候选板块 / 涨停家数 / 资金窗）+ 板块清单（六态 + 判决 + 涨幅）全出，再点收起", async () => {
    // 首项「电子」与今日池/昨日池/资金档同名兑现 → 串联闸 ready；其余凑满 12 条验「前 10」上限
    const items = [
      planItem("电子"),
      ...Array.from({ length: 11 }, (_, i) => planItem(`板块${String(i + 2).padStart(2, "0")}`, {
        plan_state: i % 2 === 0 ? "加速" : "扩散",
        verdict: i === 0 ? "weakening" : "pending",
        live_pct: i === 0 ? -0.6 : 1.5,
      })),
    ];
    const renderer = await mountPlanBar(planView(items));
    const toggle = () => renderer.root.findByType("button");
    await act(async () => { toggle().props.onClick(); });
    expect(toggle().props["aria-expanded"]).toBe(true);
    const open = flatText(renderer.toJSON());
    expect(open).toContain("收起明细 ▴");
    expect(open).toContain("三源串联闸 可串联 1");
    for (const needle of ["今日池 × 昨日池 × 实时计划 × 资金档，同名精确匹配", "电子", "涨停3家", "续·昨2家", "资金窗+1.2亿", "→ 兑现", "→ 走弱", "→ 等待", "+2.10%", "-0.60%"]) {
      expect(open).toContain(needle);
    }
    // 清单上限 = 前 10（盘后计划只出进攻态前 10）
    expect(open).toContain("板块10");
    expect(open).not.toContain("板块11");
    expect(open).not.toContain("板块12");
    // 既有逻辑保留
    for (const needle of ["item.plan_state", "item.state_reason", "plan_reason", "buildSectorChainGate", "PLAN_LIST_LIMIT"]) {
      expect(planBarSrc).toContain(needle);
    }
    await act(async () => { toggle().props.onClick(); });
    expect(flatText(renderer.toJSON())).not.toContain("资金窗");
  });

  it("串联闸拦截态：主行灰胶囊「拦截」，展开可见拦截原因；实时源降级主行「缺实时」带原因 title", async () => {
    const blocked = await mountPlanBar(
      planView([planItem("电子")], { live_available: false, live_reason: "收盘后无实时板块快照" }),
      { ...readyChain, poolError: "pool unavailable", prevUpStocks: null, prevFailed: true },
    );
    const collapsed = flatText(blocked.toJSON());
    expect(collapsed).toContain("三源串联闸 拦截");
    expect(collapsed).toContain("缺实时");
    expect(collapsed).not.toContain("兑现 ");
    expect(String(blocked.root.findByType("button").props["aria-expanded"])).toBe("false");
    const missingChip = findJson(blocked.toJSON(), (el) => el.props?.className === "bar-chip chip-missing");
    expect(String(missingChip?.props?.title)).toBe("收盘后无实时板块快照");
    await act(async () => { blocked.root.findByType("button").props.onClick(); });
    const open = flatText(blocked.toJSON());
    expect(open).toContain("收盘后无实时板块快照");
    for (const reason of ["今日涨停池缺失", "昨日池缺失或为空（口径异常）"]) {
      expect(open).toContain(reason);
    }
  });
});

// =====================================================================
// ④ RoundChangeDigest 挂载下线 + AlertRail 抽屉全宽
// =====================================================================

describe("瘦身主包 · RoundChangeDigest 挂载下线（文件保留供单测与回退）", () => {
  it("页面不再 import/渲染 RoundChangeDigest；组件文件原样保留", () => {
    expect(page).not.toContain("<RoundChangeDigest");
    expect(page).not.toContain('from "./intraday/RoundChangeDigest"');
    const digest = read("../components/intraday/RoundChangeDigest.tsx");
    expect(digest).toContain("export function buildRoundChanges");
    expect(digest).toContain("export default function RoundChangeDigest");
  });

  it("AlertRail 抽屉内全宽直渲染 BreakWarningPanel；封单衰减视觉流与缩进锁原样", () => {
    expect(page).toContain("poolsLoading={pools.loading}\n              onPickStock={onPickReviewStock}");
    expect(page).toContain("sealDecayCount={sealDecayItems.length}");
    expect(page).toContain("onDecay={(d) => setSealDecayItems(d?.items ?? [])}");
    expect(page).toContain("const [sealDecayItems, setSealDecayItems] = useState<SealDecayRow[]>");
    // 两列 grid 包裹随 RoundChangeDigest 退场
    expect(page).not.toContain('<div className="grid gap-3 xl:grid-cols-2">');
    const railAt = page.indexOf("<AlertRail");
    const breakAt = page.indexOf("<BreakWarningPanel", railAt);
    const railClose = page.indexOf("</AlertRail>", railAt);
    expect(breakAt).toBeGreaterThan(railAt);
    expect(breakAt).toBeLessThan(railClose);
    expect(page.slice(railAt, railClose)).not.toContain("xl:grid-cols-2");
  });
});

// =====================================================================
// ⑤ IntradaySentimentPanel 单栏
// =====================================================================

function poolsOf(isLiveToday: boolean): LiveLimitPools {
  return {
    upStocks: [], downStocks: [], brokenStocks: [],
    upTotal: 0, downTotal: 0, brokenTotal: 0,
    snapshots: null,
    poolTradeDate: isLiveToday ? "2026-12-09" : "2026-12-08",
    prevTradeDate: "2026-12-08",
    fetchedAt: "10:30", loading: false, error: "", isLiveToday, currentBucket: null,
  };
}

describe("瘦身主包 · IntradaySentimentPanel 单栏铺满", () => {
  it("右栏「题材聚集 · 接力对照」下线：无 od-rotation-panel / 自拉池 / 重复请求，副标题去「题材接力」", () => {
    expect(sentimentSrc).not.toContain("od-rotation-panel");
    expect(sentimentSrc).not.toContain("od-relay");
    expect(sentimentSrc).not.toContain("ARROW_TEXT");
    expect(sentimentSrc).not.toContain("题材聚集 · 接力对照</h2>");
    expect(sentimentSrc).not.toContain("getMarketLimitPool("); // 调用点绝迹（头注释可提及）
    expect(sentimentSrc).not.toContain("compareRotation");
    expect(sentimentSrc).not.toContain("rotationPrevDate");
    expect(sentimentSrc).not.toContain("prevPoolCounts");
    expect(sentimentSrc).not.toContain("rotationRows");
    expect(sentimentSrc).not.toContain("sharedPrevPool");
    expect(sentimentSrc).toContain('{isLiveToday ? "较昨变化" : "归档对照"} · 周期位置</em>');
    expect(sentimentSrc.match(/getOpeningDashboard\(/g)).toHaveLength(1);
    expect(page).not.toContain("sharedPrevPool={"); // JSX 传参绝迹（注释可提及）
    expect(page).toContain("<IntradaySentimentPanel date={date} pools={pools} />");
  });

  it("渲染：LIVE / ARCHIVE 副标题均为「较昨变化|归档对照 · 周期位置」，单栏内保留 4 张较昨卡", () => {
    const live = renderToStaticMarkup(createElement(IntradaySentimentPanel, { date: "2026-12-09", pools: poolsOf(true) }));
    expect(live).toContain("较昨变化 · 周期位置</em>");
    expect(live).not.toContain("题材接力");
    const archive = renderToStaticMarkup(createElement(IntradaySentimentPanel, { date: "2026-12-08", pools: poolsOf(false) }));
    expect(archive).toContain("归档对照 · 周期位置</em>");
    expect(archive).not.toContain("较昨变化");
    for (const card of ["池量较昨", "高度较昨", "连板数", "炸板率较昨"]) {
      expect(archive).toContain(`<span>${card}</span>`);
    }
    expect((archive.match(/class="od-cycle-panel market-heat-panel"/g) ?? []).length).toBe(1);
  });
});

// =====================================================================
// ⑥ IntradayStateBand 默认收起
// =====================================================================

const boardRow = (code: string, name: string, pct: number) => ({ code, name, industry: "测试", amount_yi: 1.5, pct_chg: pct });

const stateBandData = {
  status: "recording",
  status_label: "盘中记录中",
  trade_date: "2026-12-09",
  market_state_label: "结构分化",
  market_conclusion: "测试结论",
  recorded_point_count: 1,
  snapshot_count: 1,
  expected_point_count: 9,
  missing_count: 0,
  latest_snapshot_at: "2026-12-09 09:35:00",
  timeline: [],
  band_timeline: [],
  current_snapshot: { status_label: "正常", items: [] },
  auction_snapshot: {
    status: "ready",
    status_label: "就绪",
    point_kind: "auction",
    trade_date: "2026-12-09",
    planned_at: "2026-12-09 09:25",
    captured_at: "2026-12-09 09:25:03",
    total_amount_yi: 80,
    valid_count: 30,
    balance_yi: 5,
    up_count: 1500,
    down_count: 900,
    sentiment: "balanced",
    sentiment_label: "均衡",
    strong_industries: [],
    weak_industries: [],
    boards: {
      grab: [boardRow("000001", "抢筹甲", 3.1), boardRow("000002", "抢筹乙", 2.2)],
      gap_up: [boardRow("000003", "高开丙", 5.5)],
      gap_down: [boardRow("000004", "低开丁", -4.4)],
    },
  },
  camp_flows: [{
    camp: "core",
    camp_label: "核心主线",
    flow_yi: 12.3,
    window_flow_yi: 4.5,
    reflow_count: 1,
    retreat_count: 0,
    item_count: 2,
    subgroups: [],
    members: [
      { member_key: "m1", sector: "机器人", sector_display: "机器人", flow_yi: 5, window_flow_yi: 2, pct_chg: 1.2, state_label: "回流", new_in_window: false },
      { member_key: "m2", sector: "算力", sector_display: "算力", flow_yi: 3, window_flow_yi: 1, pct_chg: -0.5, state_label: "退潮", new_in_window: true },
    ],
  }],
} as unknown as IntradayStateMonitor;

describe("瘦身主包 · IntradayStateBand 默认收起竞价三榜与阵营成员", () => {
  it("源码锁：boardsCollapsed 初始 true，阵营明细反转为 expandedCamps（初始空集）", () => {
    expect(stateBandSrc).toContain("const [boardsCollapsed, setBoardsCollapsed] = useState(true);");
    expect(stateBandSrc).toContain("const [expandedCamps, setExpandedCamps] = useState<Set<string>>(new Set());");
    expect(stateBandSrc).not.toContain("collapsedCamps");
    expect(stateBandSrc).toContain("{members.length > 0 && expandedCamps.has(campEntry.camp) && (");
  });

  it("默认收起：竞价异动三榜与阵营成员明细都不渲染，只留「展开 ▸」「成员2 ▸」开关", async () => {
    const renderer = await mount(createElement(IntradayStateBand, { data: stateBandData, loading: false, tradeDate: "2026-12-09" }));
    const text = flatText(renderer.toJSON());
    for (const hidden of ["抢筹榜", "抢筹甲", "高开丙", "低开风险榜", "机器人", "算力"]) {
      expect(text).not.toContain(hidden);
    }
    const boardsToggle = renderer.root.find((n: ReactTestInstance) => n.type === "button" && String(n.props.className ?? "").startsWith("intraday-auction-boards-toggle"));
    expect(flatText(boardsToggle)).toBe("展开 ▸");
    expect(boardsToggle.props["aria-expanded"]).toBe(false);
    const campToggle = renderer.root.find((n: ReactTestInstance) => n.type === "button" && String(n.props.className ?? "").startsWith("intraday-camp-toggle"));
    expect(flatText(campToggle)).toBe("成员2 ▸");
    expect(campToggle.props["aria-expanded"]).toBe(false);
    expect(campToggle.props.className).toContain("is-collapsed");
    // 竞价摘要行（总额/多空/强弱行业）仍在——收起的是个股三榜，不是竞价定性
    expect(text).toContain("竞价总额");
  });

  it("点开后各自展开、aria-expanded 翻转，再点收起", async () => {
    const renderer = await mount(createElement(IntradayStateBand, { data: stateBandData, loading: false, tradeDate: "2026-12-09" }));
    const boardsToggle = () => renderer.root.find((n: ReactTestInstance) => n.type === "button" && String(n.props.className ?? "").startsWith("intraday-auction-boards-toggle"));
    const campToggle = () => renderer.root.find((n: ReactTestInstance) => n.type === "button" && String(n.props.className ?? "").startsWith("intraday-camp-toggle"));
    await act(async () => { boardsToggle().props.onClick(); });
    expect(boardsToggle().props["aria-expanded"]).toBe(true);
    expect(flatText(boardsToggle())).toBe("收起 ▾");
    let text = flatText(renderer.toJSON());
    for (const shown of ["抢筹榜", "抢筹甲", "高开榜", "高开丙", "低开风险榜", "低开丁"]) {
      expect(text).toContain(shown);
    }
    // 两个开关互不影响（成员容器尚未挂载）
    const membersOf = () => findJson(renderer.toJSON(), (el) => el.props?.["aria-label"] === "核心主线真实成员");
    expect(membersOf()).toBeNull();
    await act(async () => { campToggle().props.onClick(); });
    expect(campToggle().props["aria-expanded"]).toBe(true);
    expect(flatText(campToggle())).toBe("成员2 ▾");
    expect(campToggle().props.className).not.toContain("is-collapsed");
    text = flatText(renderer.toJSON());
    expect(membersOf()).not.toBeNull();
    expect(text).toContain("机器人");
    expect(text).toContain("算力");
    await act(async () => { boardsToggle().props.onClick(); campToggle().props.onClick(); });
    text = flatText(renderer.toJSON());
    expect(text).not.toContain("抢筹甲");
    expect(membersOf()).toBeNull();
  });
});

// =====================================================================
// ⑦ 精简模式：仅 SkyeyeFeedPanel 保活，其余深钻区条件卸载；块序不变
// =====================================================================

describe("瘦身主包 · 精简模式条件挂载与块序", () => {
  const SECTION_ORDER: StageModule[] = ["digest", "curve", "balance", "ladder", "skyeye", "heatmap", "sentiment"];

  it("块序：digest → curve → balance → ladder → skyeye → heatmap → sentiment（= STAGE_TABS 去首项；12-11 节奏带下线）", () => {
    const positions = SECTION_ORDER.map((mod) => page.indexOf(`id={SECTION_ID_OF.${mod}}`));
    expect(positions.every((at) => at > -1)).toBe(true);
    expect([...positions].sort((a, b) => a - b)).toEqual(positions);
    expect(STAGE_TABS.map(({ value }) => value)).toEqual(["alerts", ...SECTION_ORDER]);
    // 2026-12-11 方案 A：节奏带锚点与挂载一并下线（文件保留供纯函数单测与回退）
    expect(page).not.toContain("id={SECTION_ID_OF.band}");
    expect(page).not.toContain("<IntradayStateBand");
    expect(page).not.toContain('from "./intraday/IntradayStateBand"');
  });

  it("仅 SkyeyeFeedPanel 用 className=\"hidden\" 保后台挂载（不在任何条件分支内）", () => {
    expect(page).toContain('className={compactCockpit ? "hidden" : "ird-card w-full scroll-mt-40"}');
    // 天梯条件块在 天眼 div 之前已闭合 `)}`，天眼 div 直接挂在 main 下
    expect(page).toMatch(
      /\{!compactCockpit && \(\s*<div id=\{SECTION_ID_OF\.ladder\}[\s\S]*?<\/div>\s*\)\}\s*\{\/\*[\s\S]*?\*\/\}\s*<div id=\{SECTION_ID_OF\.skyeye\} className=\{compactCockpit \? "hidden" : "ird-card w-full scroll-mt-40"\}>/,
    );
    const skyeyeAt = page.indexOf('id={SECTION_ID_OF.skyeye}');
    const prevOpen = page.lastIndexOf("{!compactCockpit && (", skyeyeAt);
    expect(page.slice(prevOpen, skyeyeAt)).toContain(")}"); // 上一个条件块已闭合
    expect(page).toContain("onEvents={onSkyeyeEvents}");
    expect(page).toContain("refreshTick={manualTick}");
    // 「hidden 隐藏态仍渲染」的旧形态对四深钻区/纪律卡绝迹
    expect(page).not.toContain('<div className={compactCockpit ? "hidden" : "space-y-3"}>');
    expect(page).not.toContain('<div className={compactCockpit ? "hidden" : ""}>');
  });

  it("IntradayDisciplineCard / LiveCoreLadder / IntradaySectorHeatmap / IntradaySentimentPanel 均为 !compactCockpit 条件挂载；节奏带零挂载（12-11 方案 A）", () => {
    expect(page).toContain("{!compactCockpit && (\n          <IntradayDisciplineCard auction={data?.auction_snapshot} pageDate={date} />");
    expect(page).toMatch(/\{!compactCockpit && \(\s*<div id=\{SECTION_ID_OF\.ladder\}[\s\S]*?<LiveCoreLadder pools=\{pools\} date=\{date\} onPickStock=\{onPickReviewStock\} \/>/);
    // 热力 / 情绪：同一个 !compactCockpit fragment（节奏带块已整体移除，不再夹在中间）
    expect(page).toMatch(
      /\{!compactCockpit && \(\s*<>\s*\{\/\* 板块轮动热力[\s\S]*?<div id=\{SECTION_ID_OF\.heatmap\} className="ird-card w-full scroll-mt-40">\s*<IntradaySectorHeatmap data=\{data\} loading=\{loading\} onSelect=\{onSelectHeatmapSector\} \/>\s*<\/div>\s*<div id=\{SECTION_ID_OF\.sentiment\} className="ird-card w-full scroll-mt-40">\s*<IntradaySentimentPanel date=\{date\} pools=\{pools\} \/>\s*<\/div>\s*<\/>\s*\)\}/,
    );
    // 每组件只挂载一次
    for (const tag of ["<IntradayDisciplineCard", "<LiveCoreLadder", "<SkyeyeFeedPanel", "<IntradaySectorHeatmap", "<IntradaySentimentPanel"]) {
      expect(page.split(tag).length - 1, tag).toBe(1);
    }
    // 节奏带：JSX 与 import 双双绝迹
    expect(page.split("<IntradayStateBand").length - 1).toBe(0);
    expect(page.split("IntradayStateBand").length - 1).toBe(0);
  });

  it("总令条接入竞价偏弱：auctionWeak 取 disciplineTone(竞价快照, 页面日).weak（纯函数，零渲染期读钟）", () => {
    expect(page).toContain("auctionWeak={disciplineTone(data?.auction_snapshot, date).weak}");
    expect(page).toContain('import IntradayDisciplineCard, { disciplineTone } from "./intraday/IntradayDisciplineCard";');
    const strip = read("../components/intraday/IntradayDisciplineCard.tsx");
    expect(strip).toContain("weak: auction?.sentiment === \"weak\"");
    expect(page).not.toContain("today={dayjs().format");
    expect(page).toContain('const isToday = date !== "" && date === mountedMaxDate;');
  });

  it("精简模式折叠提示钮保留（说明天眼与播报仍在后台运行）", () => {
    // 2026-12-11 方案 A：节奏带下线，折叠提示钮文案去掉「节奏带 / 」
    expect(page).toContain("副屏精简模式 · 已折叠盘后深钻区（天梯 / 天眼全量 / 热力 / 12日情绪，天眼与播报仍在后台实时运行）——点击展开全部");
    expect(page).not.toContain("节奏带 / 热力");
    expect(page).toContain("{compactCockpit && (");
    const hintAt = page.indexOf("副屏精简模式 · 已折叠盘后深钻区");
    const ladderAt = page.indexOf("id={SECTION_ID_OF.ladder}");
    const curveAt = page.indexOf("id={SECTION_ID_OF.curve}");
    // 2026-12-10 用户拍板：多空制衡盘中特别版（balance）紧跟资金分层（curve）、排在折叠提示钮之前——
    // 精简模式下同样常驻可见（零点击零展开）
    const balanceAt = page.indexOf("id={SECTION_ID_OF.balance}");
    expect(balanceAt).toBeGreaterThan(-1);
    expect(curveAt).toBeLessThan(balanceAt);
    expect(balanceAt).toBeLessThan(hintAt);
    expect(hintAt).toBeLessThan(ladderAt);
  });

  it("多空制衡盘中特别版常驻：紧跟资金分层卡片闭合处、不在任何 compactCockpit 条件分支内，也不属深钻区", () => {
    // 结构锁：资金分层卡片（IntradayTierCurve 自闭合 → 首个 </div> 即卡片闭合）→ 注释 → 制衡卡片，直接挂在 main 下
    expect(page).toMatch(
      /<div id=\{SECTION_ID_OF\.curve\} className="ird-card w-full scroll-mt-40">[\s\S]*?<IntradayTierCurve[\s\S]*?<\/div>\s*\{\/\*[\s\S]*?\*\/\}\s*<div id=\{SECTION_ID_OF\.balance\} className="ird-card w-full scroll-mt-40">/,
    );
    const balanceAt = page.indexOf("id={SECTION_ID_OF.balance}");
    // 往前找最近的 compactCockpit 条件分支：必须在制衡卡片之前就已闭合 `)}`（= 不在条件分支内）
    const prevCondAt = Math.max(
      page.lastIndexOf("{!compactCockpit && (", balanceAt),
      page.lastIndexOf("{compactCockpit && (", balanceAt),
    );
    expect(prevCondAt).toBeGreaterThan(-1);
    expect(page.slice(prevCondAt, balanceAt)).toContain(")}");
    // 制衡卡片自身到折叠提示钮之间：制衡卡片闭合后紧跟折叠提示钮的条件分支（卡片不在该分支内）
    const hintAt = page.indexOf("副屏精简模式 · 已折叠盘后深钻区");
    const balanceCardAt = page.lastIndexOf("<div id={SECTION_ID_OF.balance}", balanceAt);
    expect(balanceCardAt).toBeGreaterThan(-1);
    expect(page.slice(balanceCardAt)).toMatch(
      /^<div id=\{SECTION_ID_OF\.balance\} className="ird-card w-full scroll-mt-40">[\s\S]*?<IntradayBalanceRadar[\s\S]*?\/>\s*<\/div>\s*\{\/\*[\s\S]*?\*\/\}\s*\{compactCockpit && \(\s*<button/,
    );
    expect(page.indexOf("{compactCockpit && (", balanceAt)).toBeLessThan(hintAt);
    expect(page.indexOf("{compactCockpit && (", balanceAt)).toBeLessThan(hintAt);
    // 不属深钻区：深钻集合字面量不含 balance → 精简模式下 chip/数字键 4 直滚，不触发自动展开
    // （2026-12-11 方案 A：节奏带 band 下线，深钻区 = 天梯/天眼/热力/情绪）
    expect(page).toMatch(
      /const DEEP_DIVE_SECTIONS: ReadonlySet<StageModule> = new Set<StageModule>\(\[\s*"ladder",\s*"skyeye",\s*"heatmap",\s*"sentiment",\s*\]\);/,
    );
    // 组件只挂载一次，props 与页面数据同源
    expect(page.split("<IntradayBalanceRadar").length - 1).toBe(1);
    expect(page).toContain('import IntradayBalanceRadar from "./intraday/IntradayBalanceRadar";');
    expect(page).toContain("<IntradayBalanceRadar\n            tradeDate={data?.trade_date}\n            latestSnapshotAt={data?.latest_snapshot_at}\n            isLive={Boolean(data?.is_intraday_session)}\n          />");
    // 卡头：标题 + 只读防守透镜提示
    expect(page).toContain("多空制衡 · 盘中特别版");
    expect(page).toContain("只读防守透镜 · 近 20m 边际拉锯 / 峰值回落（不构成买点）");
  });
});

// =====================================================================
// ⑧ 数字键 5-8 自动展开 + IO + 监听只绑一次
// =====================================================================

describe("瘦身主包 · 数字键 5-8 在精简模式自动展开并滚到位", () => {
  it("页面接线：模块级 STAGE_SECTION_IDS + handleAnchorKey 复用 scrollToStage + 待滚目标 commit 后补滚", () => {
    expect(page).toContain("const STAGE_SECTION_IDS = STAGE_TABS.map(({ value }) => SECTION_ID_OF[value]);");
    expect(page).not.toContain("useAnchorNumberKeys(STAGE_TABS.map("); // 每帧新建数组退场
    expect(page).toContain("useAnchorNumberKeys(STAGE_SECTION_IDS, handleAnchorKey)");
    expect(page).toMatch(
      /const handleAnchorKey = \(id: string\) => \{\s*const hit = STAGE_TABS\.find\(\(\{ value \}\) => SECTION_ID_OF\[value\] === id\);\s*if \(!hit\) return false;\s*scrollToStage\(hit\.value\);\s*return true;\s*\};/,
    );
    // 深钻目标 + 精简模式 → 先登记待滚目标并展开（此刻节点未挂载，不滚）
    expect(page).toContain('const DEEP_DIVE_SECTIONS: ReadonlySet<StageModule> = new Set<StageModule>([');
    for (const mod of ["ladder", "skyeye", "heatmap", "sentiment"]) {
      expect(page).toContain(`"${mod}",`);
    }
    expect(page).not.toContain('"band",'); // 节奏带不再属深钻区（已下线）
    expect(page).toContain("const pendingScrollTargetRef = useRef<StageModule | null>(null);");
    expect(page).toMatch(
      /const scrollToStage = useCallback\(\(next: StageModule\) => \{\s*if \(compactCockpit && DEEP_DIVE_SECTIONS\.has\(next\)\) \{\s*pendingScrollTargetRef\.current = next;\s*setCompactCockpit\(false\);\s*return;\s*\}\s*requestAnimationFrame\(\(\) => \{\s*document\.getElementById\(SECTION_ID_OF\[next\]\)\?\.scrollIntoView\(\{ behavior: "smooth", block: "start" \}\);\s*\}\);\s*\}, \[compactCockpit\]\);/,
    );
    // commit 之后的 effect 再滚：条件卸载的区块此刻已真正进 DOM
    expect(page).toMatch(
      /useEffect\(\(\) => \{\s*if \(compactCockpit\) return;\s*const target = pendingScrollTargetRef\.current;\s*if \(!target\) return;\s*pendingScrollTargetRef\.current = null;\s*const targetId = SECTION_ID_OF\[target\];\s*requestAnimationFrame\(\(\) => \{\s*document\.getElementById\(targetId\)\?\.scrollIntoView\(\{ behavior: "smooth", block: "start" \}\);\s*\}\);\s*\}, \[compactCockpit\]\);/,
    );
  });

  it("IntersectionObserver 依赖 [compactCockpit]：精简切全览后新挂载区块重新观测", () => {
    expect(page).toMatch(/new IntersectionObserver\([\s\S]*?\{ rootMargin: "-144px 0px -55% 0px", threshold: 0 \},\s*\);\s*sections\.forEach\(\(el\) => observer\.observe\(el\)\);\s*return \(\) => observer\.disconnect\(\);\s*\}, \[compactCockpit\]\);/);
    expect(page).toContain('typeof IntersectionObserver === "undefined"');
    expect(page).toContain('aria-current={activeSection === value ? "true" : undefined}');
    expect(page).toContain("onClick={() => scrollToStage(value)}");
  });

  it("hook：onNavigate 返回 true 即接管（不再默认 scrollIntoView），ids/回调走 ref、监听只绑一次", () => {
    expect(hookSrc).toContain("onNavigate?: (id: string, index: number) => boolean | void,");
    expect(hookSrc).toContain("if (onNavigateRef.current?.(id, index) === true) return;");
    expect(hookSrc).toContain("const idsRef = useRef(ids);");
    expect(hookSrc).toContain("const onNavigateRef = useRef(onNavigate);");
    expect(hookSrc).toContain("window.removeEventListener(\"keydown\", handler);\n  }, []);");
    // 原有守卫与兜底原样
    for (const needle of ['tag === "input"', 'tag === "textarea"', 'tag === "select"', "if (e.altKey || e.ctrlKey || e.metaKey) return;", "el.scrollIntoView({ behavior: \"smooth\", block: \"start\" });", 'new HashChangeEvent("hashchange")']) {
      expect(hookSrc).toContain(needle);
    }
  });
});

describe("瘦身主包 · 数字键 1-8 → 模块路由契约（真实 hook + stageMode，onNavigate 复用 scrollToStage；12-11 节奏带下线）", () => {
  const DEEP_DIVE: ReadonlySet<StageModule> = new Set<StageModule>(["ladder", "skyeye", "heatmap", "sentiment"]);

  function KeyHarness({ onStage }: { onStage: (next: StageModule) => void }) {
    // 与页面 handleAnchorKey 同形：id → STAGE_TABS 命中 → scrollToStage → 返回 true 接管
    useAnchorNumberKeys(STAGE_TABS.map(({ value }) => SECTION_ID_OF[value]), (id) => {
      const hit = STAGE_TABS.find(({ value }) => SECTION_ID_OF[value] === id);
      if (!hit) return false;
      onStage(hit.value);
      return true;
    });
    return null;
  }

  let registrations: Array<[string, unknown]>;
  let getElementById: ReturnType<typeof vi.fn>;
  let scrollIntoView: ReturnType<typeof vi.fn>;
  let target: EventTarget;

  beforeEach(() => {
    registrations = [];
    scrollIntoView = vi.fn();
    // 模拟精简模式 DOM：只有常驻锚点（预警/定格/资金/制衡）在文档里，深钻区未挂载
    getElementById = vi.fn((id: string) => (
      ["intraday-sec-alerts", "intraday-sec-digest", "intraday-sec-curve", "intraday-sec-balance"].includes(id) ? { id, scrollIntoView } : null
    ));
    target = new EventTarget();
    const nativeAdd = target.addEventListener.bind(target);
    const nativeRemove = target.removeEventListener.bind(target);
    vi.stubGlobal("window", Object.assign(target, {
      location: { hash: "" },
      history: { pushState: vi.fn() },
      HashChangeEvent: class HashChangeEvent extends Event {},
      addEventListener: vi.fn((type: string, cb: EventListenerOrEventListenerObject, opts?: boolean | AddEventListenerOptions) => {
        registrations.push([type, cb]);
        nativeAdd(type, cb, opts);
      }),
      removeEventListener: vi.fn((type: string, cb: EventListenerOrEventListenerObject) => nativeRemove(type, cb)),
    }));
    vi.stubGlobal("document", { activeElement: null as { tagName: string } | null, getElementById });
  });

  const press = (key: string) => {
    const ev = new Event("keydown", { cancelable: true });
    Object.assign(ev, { key, altKey: false, ctrlKey: false, metaKey: false, shiftKey: false });
    act(() => { target.dispatchEvent(ev); });
  };

  it("键 5-8 命中深钻模块（ladder/skyeye/heatmap/sentiment）→ 一律交给 scrollToStage，不走落空的 scrollIntoView；键 9 无模块不接管", async () => {
    const onStage = vi.fn();
    await mount(createElement(KeyHarness, { onStage: onStage as never }));
    for (const key of ["5", "6", "7", "8", "9"]) {
      press(key);
    }
    expect(onStage.mock.calls.map(([mod]) => mod)).toEqual(["ladder", "skyeye", "heatmap", "sentiment"]);
    for (const [mod] of onStage.mock.calls) {
      expect(DEEP_DIVE.has(mod as StageModule)).toBe(true);
    }
    // 深钻区未挂载：默认 scrollIntoView / hashchange 兜底一次都不该发生
    expect(scrollIntoView).not.toHaveBeenCalled();
    expect(getElementById).not.toHaveBeenCalled();
    expect(registrations.filter(([type]) => type === "keydown")).toHaveLength(1);
  });

  it("键 1-4（预警/定格/资金/制衡，精简模式常驻区块）同样经 scrollToStage 统一下发——与点 chip 同径", async () => {
    const onStage = vi.fn();
    await mount(createElement(KeyHarness, { onStage: onStage as never }));
    for (const key of ["1", "2", "3", "4"]) press(key);
    expect(onStage.mock.calls.map(([mod]) => mod)).toEqual(["alerts", "digest", "curve", "balance"]);
    // 2026-12-10 用户拍板：制衡（键 4）不属深钻区 → scrollToStage 走直滚分支，不触发「先展开再滚」
    for (const [mod] of onStage.mock.calls) {
      expect(DEEP_DIVE.has(mod as StageModule)).toBe(false);
    }
    expect(scrollIntoView).not.toHaveBeenCalled();
  });

  it("监听只绑一次、卸载即解绑；越界键与修饰键组合不下发", async () => {
    const onStage = vi.fn();
    const renderer = await mount(createElement(KeyHarness, { onStage: onStage as never }));
    // 连续重渲染（每帧新建 ids 数组）不重绑
    for (let i = 0; i < 5; i += 1) {
      await act(async () => { renderer.update(createElement(KeyHarness, { onStage: onStage as never })); });
    }
    expect(registrations.filter(([type]) => type === "keydown")).toHaveLength(1);
    // 越界键（0 / 9 / 10 / 非数字）不下发：键位表只有 1-8（2026-12-11 方案 A 节奏带下线，9 退场）
    press("0");
    press("9");
    press("10");
    press("x");
    const withCtrl = new Event("keydown");
    Object.assign(withCtrl, { key: "4", ctrlKey: true, altKey: false, metaKey: false });
    act(() => { target.dispatchEvent(withCtrl); });
    expect(onStage).not.toHaveBeenCalled();
    const doc = globalThis.document as unknown as { activeElement: { tagName: string } | null };
    doc.activeElement = { tagName: "INPUT" };
    press("4");
    expect(onStage).not.toHaveBeenCalled();
    doc.activeElement = null;
    await unmount(renderer);
    expect(registrations.filter(([type]) => type === "keydown")).toHaveLength(1);
    press("4");
    expect(onStage).not.toHaveBeenCalled(); // 已解绑
  });
});
