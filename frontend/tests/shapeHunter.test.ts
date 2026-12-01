import { readFileSync } from "node:fs";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  ShapeHistogram,
  ShapePatternDescription,
  ShapePendingNote,
  ShapeResultBlock,
  ShapeSamplesTable,
  ShapeStatsRow,
  shapeDegradedText,
} from "@/components/ShapeHunterPanel";
import { getShapePatterns, getShapeScan } from "@/lib/api";
import { invalidate } from "@/lib/cache";
import type { ShapePatternsCatalog, ShapeScanResponse } from "@/types";

/* 形态猎人（10-01-shape-hunter）：面板闭环、口径说明、pending 说明、degraded
 * 同构、复制兜底、零渲染期读钟、api 路径。
 * 项目测试惯例（node 环境无 jsdom）：纯展示子组件走 renderToStaticMarkup；
 * 交互闭环用源码接线锁；api 走 stubbed fetch。降级 fixture 忠实镜像后端
 * degraded payload（字段同构：stats 为 null、coverage 含 source 等全字段），
 * 不拿全量 fixture 外挂 degraded 字段充数（market-gps spec 教训）。 */

const panelSource = readFileSync(
  new URL("../components/ShapeHunterPanel.tsx", import.meta.url),
  "utf8",
);
const trackerSource = readFileSync(
  new URL("../components/ScreenerTracker.tsx", import.meta.url),
  "utf8",
);
const apiSource = readFileSync(new URL("../lib/api.ts", import.meta.url), "utf8");
const cssSource = readFileSync(new URL("../app/globals.css", import.meta.url), "utf8");

const SOURCE_NOTE =
  "stock_daily_archive 本地表（205 交易日 × 全市场 high/low/close + adj_factor），零上游调用；价格按窗口末日复权因子归一（前复权口径，#23 同式）";
const UNIVERSE_NOTE =
  "按代码前缀剔科创板(688/689)/北交所(4/8/9 开头)；日档无股票名称，ST/退市无法剔除（样本可能含 ST）；无市值/量能数据，身份层过滤 v2 需 daily_basic 联查";

const catalogFixture: ShapePatternsCatalog = {
  patterns: [
    {
      id: "v_right_slope",
      name: "V形右坡（谷底回升N%确认）",
      description:
        "深跌后右侧爬坡的首次确认日。对齐 #23 核心形状条件并参数化；无量无开：谷底取 low、回升取收盘口径，不涉量价配合。样本=首次确认日（今日成立昨日不成立，失守后再确认=新样本）。",
      params: [
        { key: "trough_lookback", label: "谷底回看窗（根）", type: "int", default: 40, min: 10, max: 120 },
        { key: "crash_pct", label: "深跌幅度门（%）", type: "float", default: 40, min: 10, max: 90 },
        { key: "rebound_pct", label: "V起幅度门（%）", type: "float", default: 20, min: 3, max: 200 },
      ],
    },
    {
      id: "box_breakout",
      name: "平台突破（N日箱体收盘破上沿）",
      description:
        "前 box_days 根构成箱体，确认日收盘首次站上箱体上沿。近似口径：日档无量，「放量突破」的量能确认缺席；无开盘价，只看收盘 vs 上沿。",
      params: [
        { key: "box_days", label: "箱体根数", type: "int", default: 20, min: 5, max: 60 },
        { key: "box_range_pct", label: "箱体最大高度（%）", type: "float", default: 20, min: 5, max: 100 },
        { key: "margin_pct", label: "破沿余量（%）", type: "float", default: 0, min: 0, max: 10 },
      ],
    },
    { id: "box_pullback", name: "箱体回踩（突破后回踩上沿不破）", description: "近似口径：无量无开——「缩量回踩」与盘中假破无法判定，均为形状近似。", params: [] },
    { id: "new_high_yang", name: "N日新高长阳（形状近似）", description: "近似口径：原形态为「N 日新高放量长阳」——日档无量，「放量」不可判。", params: [] },
    { id: "decline_reversal_yang", name: "连续阴跌后长阳（近似）", description: "近似口径：原形态为「连续缩量阴跌后长阳」——日档无量，「缩量」不可判。", params: [] },
  ],
  t_options: [1, 3, 5],
  t_default: 3,
  t_min: 1,
  t_max: 10,
  min_samples: 20,
  source: "stock_daily_archive",
  source_note: SOURCE_NOTE,
  universe_note: UNIVERSE_NOTE,
};

/** 正常扫描 payload：镜像后端 _scan_payload（stats 满额、7 桶直方、样本含 pending） */
const scanFixture: ShapeScanResponse = {
  pattern: {
    id: "box_breakout",
    name: "平台突破（N日箱体收盘破上沿）",
    description: "近似口径：日档无量，「放量突破」的量能确认缺席。",
  },
  params: { box_days: 20, box_range_pct: 20, margin_pct: 0 },
  t: 3,
  trade_date: "2027-02-02",
  stats: {
    sample_count: 24,
    evaluable: 23,
    pending: 1,
    win_rate_pct: 52.2,
    mean_pct: 0.62,
    median_pct: 0.25,
  },
  histogram: [
    { label: "≤-3%", count: 3 },
    { label: "-3~-1%", count: 3 },
    { label: "-1~0%", count: 6 },
    { label: "0~1%", count: 3 },
    { label: "1~3%", count: 3 },
    { label: "3~5%", count: 3 },
    { label: ">5%", count: 3 },
  ],
  samples: [
    { code: "200007", name: "", confirm_date: "2027-01-29", confirm_chg_pct: 5.0, t0_close: 10.5, ret_tn: 6.0 },
    { code: "200006", name: "", confirm_date: "2027-01-29", confirm_chg_pct: 5.0, t0_close: 10.5, ret_tn: -5.0 },
    { code: "200000", name: "", confirm_date: "2027-02-02", confirm_chg_pct: 5.0, t0_close: 10.5, ret_tn: null },
  ],
  coverage: {
    symbols_total: 24,
    symbols_excluded: 1,
    symbols_skipped_invalid: 0,
    symbols_scanned: 23,
    bars_window: 30,
    window_start: "2027-01-04",
    sample_count: 24,
    min_samples: 20,
    source: "stock_daily_archive",
    source_note: SOURCE_NOTE,
    universe_note: UNIVERSE_NOTE,
  },
  compute_ms: 1523.7,
  elapsed_ms: 1524.2,
  cached: false,
  degraded: null,
  generated_at: "2026-10-02T18:05:00+08:00",
};

/** 降级 payload：忠实镜像后端空日档分支（stats null、coverage 全字段在场） */
const degradedArchiveEmpty: ShapeScanResponse = {
  ...scanFixture,
  trade_date: "",
  stats: null,
  histogram: [],
  samples: [],
  coverage: {
    symbols_total: 0,
    symbols_excluded: 0,
    symbols_skipped_invalid: 0,
    symbols_scanned: 0,
    bars_window: 0,
    window_start: "",
    sample_count: 0,
    min_samples: 20,
    source: "stock_daily_archive",
    source_note: SOURCE_NOTE,
    universe_note: UNIVERSE_NOTE,
  },
  compute_ms: 0,
  elapsed_ms: 0,
  cached: false,
  degraded: { reason: "archive_empty", reasons: ["archive_empty"], sample_count: 0, min_samples: 20 },
};

/** 样本不足降级：统计不出但样本列表仍是真实匹配（保留渲染） */
const degradedInsufficient: ShapeScanResponse = {
  ...scanFixture,
  stats: null,
  histogram: [],
  samples: [scanFixture.samples[0]],
  degraded: { reason: "insufficient_samples", reasons: ["insufficient_samples"], sample_count: 2, min_samples: 20 },
};

// ---------------- 降级文案（两种 reason 语义不同，不许一句糊弄） ----------------

describe("形态猎人 · 降级文案", () => {
  it("archive_empty：说明日档为空待入库，不出伪空统计", () => {
    const text = shapeDegradedText({ reason: "archive_empty", reasons: ["archive_empty"], sample_count: 0, min_samples: 20 });
    expect(text).toContain("日档为空");
    expect(text).toContain("不出伪空统计");
  });

  it("insufficient_samples：带样本数与下限，指引放宽参数", () => {
    const text = shapeDegradedText({ reason: "insufficient_samples", reasons: ["insufficient_samples"], sample_count: 2, min_samples: 20 });
    expect(text).toContain("样本不足");
    expect(text).toContain("2");
    expect(text).toContain("20");
    expect(text).toContain("放宽参数");
  });

  it("未知 reason 原样透出，不静默吞掉", () => {
    expect(shapeDegradedText({ reason: "weird_state", reasons: ["weird_state"], sample_count: 0, min_samples: 20 }))
      .toContain("weird_state");
  });
});

// ---------------- 结果区闭环（统计 / 直方 / 样本 / 脚注） ----------------

describe("形态猎人 · 结果区渲染", () => {
  it("统计行：样本/可评价/胜率/均值/中位 + 耗时与缓存命中小字", () => {
    const html = renderToStaticMarkup(createElement(ShapeStatsRow, {
      stats: scanFixture.stats!, computeMs: 1523.7, cached: false,
    }));
    expect(html).toContain("样本");
    expect(html).toContain(">24<");
    expect(html).toContain("可评价");
    expect(html).toContain(">23<");
    expect(html).toContain("52.2%");
    expect(html).toContain("+0.62%");
    expect(html).toContain("+0.25%");
    expect(html).toContain("耗时 1524ms");
    expect(html).toContain("实算");
  });

  it("统计行缓存命中态与 50% 胜率分色（≥50 红涨口径，与选股页胜率条同款）", () => {
    const html = renderToStaticMarkup(createElement(ShapeStatsRow, {
      stats: { sample_count: 30, evaluable: 30, pending: 0, win_rate_pct: 40.0, mean_pct: null, median_pct: null },
      computeMs: 1.2,
      cached: true,
    }));
    expect(html).toContain("缓存命中");
    expect(html).toContain("40%");
    expect(html).toContain("text-gray-700");   // <50 灰
    expect(html).toContain("--");              // 均值/中位缺失显 -- 不伪造
  });

  it("分布条形：7 桶标签与计数齐全，条宽按最大计数占比", () => {
    const html = renderToStaticMarkup(createElement(ShapeHistogram, { histogram: scanFixture.histogram }));
    // ">5%" 标签在静态标记里按 HTML 转义为 &gt;5%
    for (const label of ["≤-3%", "-3~-1%", "-1~0%", "0~1%", "1~3%", "3~5%", "&gt;5%"]) {
      expect(html).toContain(label);
    }
    expect((html.match(/shape-hist-row/g) || []).length).toBe(7);
    // 最大计数 6 → 100%，计数 3 → 50%
    expect(html).toContain('style="width:100%"');
    expect(html).toContain('style="width:50%"');
    expect((html.match(/width:50%/g) || []).length).toBe(6);
  });

  it("分布条形配色：负桶（前三桶值域≤0）绿 is-neg、正桶红 is-pos（A股红涨绿跌）", () => {
    const html = renderToStaticMarkup(createElement(ShapeHistogram, { histogram: scanFixture.histogram }));
    expect((html.match(/shape-hist-bar is-neg/g) || []).length).toBe(3);
    expect((html.match(/shape-hist-bar is-pos/g) || []).length).toBe(4);
    // CSS 锁：正桶用 --up、负桶用 --down（与选股页 T+N day-chip 同语义）
    expect(cssSource).toContain(".shape-hist-bar.is-pos { background: var(--up); }");
    expect(cssSource).toContain(".shape-hist-bar.is-neg { background: var(--down); }");
  });

  it("pending 说明：尾部确认日 T+N 未满不计入胜率分母", () => {
    const html = renderToStaticMarkup(createElement(ShapePendingNote, { pending: 1, t: 3 }));
    expect(html).toContain("另有 1 个确认日贴近日档尾部");
    expect(html).toContain("T+3 未满");
    expect(html).toContain("不计入胜率分母");
  });

  it("样本表：代码可点进复盘、名称空显占位不伪造、pending 收益显待出、正负分色", () => {
    const picks: string[] = [];
    const html = renderToStaticMarkup(createElement(ShapeSamplesTable, {
      samples: scanFixture.samples,
      t: 3,
      onPickStock: (symbol, name) => picks.push(symbol, name),
    }));
    expect((html.match(/stk-table-link/g) || []).length).toBe(3);
    expect(html).toContain("200007 ↗");
    expect(html).toContain("200000 ↗");
    expect((html.match(/<td class="stk-table-plain">—<\/td>/g) || []).length).toBe(3); // 日档无名称
    expect(html).toContain("2027-01-29");
    expect(html).toContain("+5.00%");
    expect(html).toContain("+6.00%");
    expect(html).toContain("-5.00%");
    expect(html).toContain("待出");
    expect(html).toContain("text-up");
    expect(html).toContain("text-down");
    expect(html).toContain("stk-table-wrap");  // iPad 窄宽溢出保护容器
  });

  it("样本表无跳转通道时代码退化为纯文本（不渲染死按钮）", () => {
    const html = renderToStaticMarkup(createElement(ShapeSamplesTable, {
      samples: scanFixture.samples, t: 3,
    }));
    expect(html).not.toContain("stk-table-link");
    expect(html).toContain("200007");
  });

  it("完整结果块：统计 + 直方 + 样本表 + 宇宙/生效参数脚注一屏齐", () => {
    const html = renderToStaticMarkup(createElement(ShapeResultBlock, {
      result: scanFixture,
      onPickStock: () => undefined,
    }));
    expect(html).toContain("shape-stats");
    expect(html).toContain("shape-hist");
    expect(html).toContain("shape-samples-title");
    expect(html).toContain("宇宙 23/24 只");
    expect(html).toContain("剔科创板/北交所 1");
    expect(html).toContain("窗口 30 根");
    expect(html).toContain("数据截至 2027-02-02");
    expect(html).toContain("生效参数 box_days=20 · box_range_pct=20 · margin_pct=0");
    expect(html).toContain("ST/退市无法剔除");
    // pending>0 时脚注同屏（stats.pending=1）
    expect(html).toContain("不计入胜率分母");
  });

  it("空日档降级：banner 说明 + 不出统计/直方/样本（不伪造空分布）", () => {
    const html = renderToStaticMarkup(createElement(ShapeResultBlock, {
      result: degradedArchiveEmpty, onPickStock: () => undefined,
    }));
    expect(html).toContain("shape-degraded");
    expect(html).toContain("降级 · 未出统计");
    expect(html).toContain("日档为空");
    expect(html).not.toContain("shape-stats");
    expect(html).not.toContain("shape-hist-bar");
    expect(html).not.toContain("stk-table-link");
    expect(html).not.toContain("全市场无匹配样本"); // 降级不是「无匹配」，不许混淆两态
  });

  it("样本不足降级：banner 说明 + 真实匹配样本仍可见", () => {
    const html = renderToStaticMarkup(createElement(ShapeResultBlock, {
      result: degradedInsufficient, onPickStock: () => undefined,
    }));
    expect(html).toContain("样本不足");
    expect(html).toContain("仅匹配 2 个样本（下限 20）");
    expect(html).toContain("200007 ↗");       // 真实样本保留
    expect(html).not.toContain("shape-stats");
    expect(html).not.toContain("shape-hist-bar");
  });

  it("正常零匹配（非降级）：显性空态指引放宽阈值", () => {
    const html = renderToStaticMarkup(createElement(ShapeResultBlock, {
      result: { ...scanFixture, samples: [] },
      onPickStock: () => undefined,
    }));
    expect(html).toContain("当前参数下全市场无匹配样本");
    expect(html).not.toContain("shape-degraded");
  });
});

// ---------------- 口径说明（诚实边界默认展开） ----------------

describe("形态猎人 · 口径说明", () => {
  it("默认展开：description 全文直接可见，aria-expanded 如实", () => {
    const html = renderToStaticMarkup(createElement(ShapePatternDescription, {
      pattern: catalogFixture.patterns[0],
      open: true,
      onToggle: () => undefined,
    }));
    expect(html).toContain('aria-expanded="true"');
    expect(html).toContain("无量无开：谷底取 low、回升取收盘口径");
    expect(html).toContain("近似说明");
  });

  it("折叠态：说明收起，标题提示已折叠", () => {
    const html = renderToStaticMarkup(createElement(ShapePatternDescription, {
      pattern: catalogFixture.patterns[0],
      open: false,
      onToggle: () => undefined,
    }));
    expect(html).toContain('aria-expanded="false"');
    expect(html).toContain("已折叠");
    expect(html).not.toContain("谷底取 low");
  });

  it("面板源码：口径块默认展开（useState(true)），诚实边界不是脚注", () => {
    expect(panelSource).toContain("const [descOpen, setDescOpen] = useState(true);");
  });
});

// ---------------- 面板闭环接线（源码锁：node 环境无 jsdom） ----------------

describe("形态猎人 · 面板闭环接线", () => {
  it("挂载只拉目录不自动扫描：getShapeScan 全文件仅一处且唯一调用点是扫描按钮 onClick", () => {
    // 挂载 effect 只读目录
    expect(panelSource).toContain("getShapePatterns()");
    // 扫描入口只有按钮 onClick 一处（自动扫描会在此出现第二处）
    expect((panelSource.match(/void onScan\(\)/g) || []).length).toBe(1);
    expect((panelSource.match(/getShapeScan\(/g) || []).length).toBe(1);
    expect(panelSource).toContain('onClick={() => void onScan()}');
  });

  it("扫描闭环：目录默认参数进输入草稿 → 校验 → getShapeScan(selected.id, tOption, params) → setResult", () => {
    expect(panelSource).toContain("setParamDraft(defaultsOf(first));");
    expect(panelSource).toContain("const data = await getShapeScan(selected.id, tOption, params);");
    expect(panelSource).toContain("setResult(data);");
  });

  it("参数前置校验：空/非数字不外发，本地报参数名；后端 422 detail 经 jget 透出", () => {
    expect(panelSource).toContain("不是数字");
    expect(panelSource).toContain("Number.isFinite(value)");
    expect(panelSource).toContain("setScanErr((error as Error).message);");
  });

  it("换形态/换 T 档位：参数回默认、旧结果清掉防口径错配", () => {
    expect(panelSource).toContain("setParamDraft(defaultsOf(entry));");
    expect(panelSource).toContain("cur && cur.t !== value ? null : cur");
  });

  it("样本点击走全站统一复盘通道 useNavigateToReviewStock", () => {
    expect(panelSource).toContain("const navigateToReviewStock = useNavigateToReviewStock();");
    expect(panelSource).toContain("onPickStock={navigateToReviewStock}");
  });

  it("复制匹配代码：共享 copyText 兜底，成败都有提示（近 30 样本去重每行一个）", () => {
    expect(panelSource).toContain('from "@/lib/clipboard"');
    expect(panelSource).toContain("copyText(sampleCodes.text)");
    expect(panelSource).toContain("已复制");
    expect(panelSource).toContain("复制失败：浏览器未授权剪贴板");
    expect(panelSource).toContain("每行一个");
  });

  it("形态 chips 选中态 + 参数控件按目录 schema 渲染数值输入（含 min/max 提示）", () => {
    expect(panelSource).toContain('aria-selected={selectedId === entry.id}');
    expect(panelSource).toContain('type="number"');
    expect(panelSource).toContain("paramDraft[spec.key] ?? \"\"");
    expect(panelSource).toContain("${spec.min}~${spec.max}");
    expect(panelSource).toContain("catalog.t_options.map((option)");
  });

  it("挂进选股跟踪页（不加导航项）：ScreenerTracker 尾部分区 + 网格 order 5", () => {
    expect(trackerSource).toContain("<ShapeHunterPanel />");
    expect(cssSource).toContain(".stk .stk-panel-shape { order: 5; }");
  });
});

// ---------------- 零渲染期读钟（静态预渲染纪律） ----------------

describe("形态猎人 · 渲染纪律", () => {
  it("面板源码零读钟零读 URL（日期/耗时一律来自响应数据）", () => {
    for (const source of [panelSource]) {
      expect(source).not.toContain("dayjs");
      expect(source).not.toContain("new Date");
      expect(source).not.toContain("Date.now");
      expect(source).not.toContain("window.location");
    }
  });
});

// ---------------- api 封装（路径、缓存策略、422 detail 透传） ----------------

describe("形态猎人 · api 封装", () => {
  afterEach(() => {
    invalidate("");
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  function okFetch(body: unknown, status = 200) {
    return {
      ok: status >= 200 && status < 300,
      status,
      statusText: "",
      json: () => Promise.resolve(body),
    };
  }

  it("两条路径贴后端路由：目录长 TTL 合并缓存；扫描参数按 pattern+t+数值参数拼接", async () => {
    vi.stubGlobal("window", { setTimeout, clearTimeout });
    const calls: string[] = [];
    vi.stubGlobal("fetch", vi.fn((url: string) => {
      calls.push(url);
      return Promise.resolve(okFetch({}));
    }));

    await getShapePatterns();
    await getShapePatterns();                       // 长 TTL 内合并为一次
    await getShapeScan("box_breakout", 3, { box_days: 5, box_range_pct: 12.5 });

    expect(calls[0]).toContain("/api/stocks/shape-hunter/patterns");
    expect(calls).toHaveLength(2);
    expect(calls[1].endsWith("/api/stocks/shape-hunter/scan?pattern=box_breakout&t=3&box_days=5&box_range_pct=12.5")).toBe(true);
  });

  it("扫描不做前端合并缓存：重复点击各自打后端（后端按日档最新日缓存才是权威层）", async () => {
    vi.stubGlobal("window", { setTimeout, clearTimeout });
    const fetchMock = vi.fn(() => Promise.resolve(okFetch(scanFixture)));
    vi.stubGlobal("fetch", fetchMock);

    await getShapeScan("box_breakout", 3, {});
    await getShapeScan("box_breakout", 3, {});
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("422 参数错误：后端 detail 透出且错误携带 status（供面板显示校验原因）", async () => {
    vi.stubGlobal("window", { setTimeout, clearTimeout });
    vi.stubGlobal("fetch", vi.fn(() => Promise.resolve(okFetch({ detail: "参数 box_days 不是数字：'abc'" }, 422))));

    const error = await getShapeScan("box_breakout", 3, { box_days: Number("abc") })
      .catch((scanError: Error & { status?: number }) => scanError);
    expect(error).toBeInstanceOf(Error);
    expect((error as Error & { status?: number }).status).toBe(422);
    expect((error as Error).message).toBe("参数 box_days 不是数字：'abc'");
  });

  it("api 源码：只打 /api/stocks/shape-hunter 前缀（零上游外呼）", () => {
    expect(apiSource).toContain("/api/stocks/shape-hunter/patterns");
    expect(apiSource).toContain("/api/stocks/shape-hunter/scan?");
  });
});
