import { readFileSync } from "node:fs";
import { createElement } from "react";
import {
  act,
  create,
  type ReactTestInstance,
  type ReactTestRenderer,
} from "react-test-renderer";
import { afterEach, describe, expect, it, vi } from "vitest";
import IndexTrendsStrip, {
  INDEX_SESSION_LABELS,
  indexSparklineGeometry,
} from "@/components/intraday/IndexTrendsStrip";
import { getIndexTrends } from "@/lib/api";
import type { IndexTrend, IndexTrendsResponse } from "@/types";

/* 指数分时条（03 作战一屏阶段 2，2026-10-02）：唯一获批新上游的三指数分时。
 * 渲染走 react-test-renderer（组件自取数，mock getIndexTrends + 轮询钩子）。
 * 红涨绿跌按 pct_chg、数据源小字、session 徽标（盘中实时/收盘）、降级
 * 显性不渲染假线、零渲染期读钟（组件不读时钟不读 URL）。 */

vi.mock("@/lib/api", () => ({
  getIndexTrends: vi.fn(),
}));
vi.mock("@/components/useIntradayMinutePolling", () => ({
  useIntradayMinutePolling: () => {},
}));

function trend(overrides: Partial<IndexTrend> = {}): IndexTrend {
  return {
    code: "000001.SH",
    name: "上证指数",
    points: [
      { t: "09:30", price: 3205.0 },
      { t: "10:30", price: 3218.0 },
      { t: "15:00", price: 3250.0 },
    ],
    last: 3250.0,
    prev_close: 3200.0,
    pct_chg: 1.56,
    session: "live",
    ...overrides,
  };
}

/** 正常盘中档：上证红涨 / 深成红涨 / 创业板绿跌（双色分支都覆盖） */
const fullResponse: IndexTrendsResponse = {
  source: "eastmoney",
  source_note: "东财 trends2 分时（作战一屏唯一获批新上游）；非交易时段为最近交易日全天线",
  session: "live",
  trade_date: "2026-10-02",
  indexes: [
    trend(),
    trend({
      code: "399001.SZ", name: "深证成指",
      points: [
        { t: "09:30", price: 10020.0 },
        { t: "10:30", price: 10060.0 },
        { t: "15:00", price: 10100.0 },
      ],
      last: 10100.0, prev_close: 10000.0, pct_chg: 1.0,
    }),
    trend({
      code: "399006.SZ", name: "创业板指",
      points: [
        { t: "09:30", price: 2115.0 },
        { t: "10:30", price: 2098.0 },
        { t: "15:00", price: 2079.0 },
      ],
      last: 2079.0, prev_close: 2100.0, pct_chg: -1.0,
    }),
  ],
  degraded: null,
  generated_at: "2026-10-02T10:30:00+08:00",
};

/** 盘后档：最近交易日全天线（session=closed，线不动） */
const closedResponse: IndexTrendsResponse = {
  ...fullResponse,
  session: "closed",
  indexes: fullResponse.indexes.map((item) => ({ ...item, session: "closed" as const })),
  generated_at: "2026-10-02T20:00:00+08:00",
};

/** 降级档（degraded parity）：字段与完整负载同构、indexes 空、不补零。
 *  note 与后端 _degraded 实产文案逐字一致（2026-10-02 备源补丁后含双源表述）。 */
const degradedResponse: IndexTrendsResponse = {
  source: "eastmoney",
  source_note: fullResponse.source_note,
  session: "closed",
  trade_date: "",
  indexes: [],
  degraded: {
    reason: "000001.SH:fetch_failed",
    reasons: ["000001.SH:fetch_failed", "399001.SZ:fetch_failed", "399006.SZ:fetch_failed"],
    note: "指数分时源不可用（东财 trends2 与腾讯 minute 备源均故障），不补零不伪造线，请稍后重试",
  },
  generated_at: "2026-10-02T10:30:00+08:00",
};

/** 腾讯备源档（2026-10-02 备源补丁）：东财掐连时后端逐指数回退腾讯 minute，
 *  source 标注 tencent——前端数据源小字如实显示备源，不冒充主源 */
const tencentResponse: IndexTrendsResponse = {
  ...fullResponse,
  source: "tencent",
  source_note: "腾讯 minute 分时（东财掐连备源，先例：个股分时同款跨厂冗余）；非交易时段为最近交易日全天线",
};

/* ---------------- 渲染基建（react-test-renderer，api/轮询已 mock） ---------------- */

let renderer: ReactTestRenderer | null = null;

afterEach(async () => {
  if (renderer) await act(async () => renderer!.unmount());
  renderer = null;
  vi.clearAllMocks();
});

async function mount(response: IndexTrendsResponse | Promise<never> | null) {
  const mocked = vi.mocked(getIndexTrends);
  if (response) mocked.mockResolvedValue(response as IndexTrendsResponse);
  await act(async () => {
    renderer = create(createElement(IndexTrendsStrip, {
      date: "2026-10-02",
      todayIsTradingDay: true,
    }));
  });
  return renderer;
}

function html(): string {
  return renderer ? JSON.stringify(renderer.toJSON()) : "";
}

function cells(): ReactTestInstance[] {
  return renderer!.root.findAll((node) =>
    typeof node.props.className === "string"
    && node.props.className.split(" ").includes("idx-cell"));
}

function polylines(): ReactTestInstance[] {
  return renderer!.root.findAll((node) => node.type === "polyline");
}

/* ---------------- 正常渲染 ---------------- */

describe("指数分时条 · 正常渲染", () => {
  it("三指数：名称 + 现值 + 涨跌幅（数据点齐备）", async () => {
    await mount(fullResponse);
    expect(cells()).toHaveLength(3);
    const htmlText = html();
    expect(htmlText).toContain("上证指数");
    expect(htmlText).toContain("深证成指");
    expect(htmlText).toContain("创业板指");
    expect(htmlText).toContain("3250.00");
    expect(htmlText).toContain("10100.00");
    expect(htmlText).toContain("2079.00");
    expect(htmlText).toContain("+1.56%");
    expect(htmlText).toContain("+1.00%");
    expect(htmlText).toContain("-1.00%");
  });

  it("红涨绿跌按 pct_chg 上色：折线类与涨跌幅文字同向", async () => {
    await mount(fullResponse);
    const lines = polylines();
    expect(lines).toHaveLength(3);
    const classes = lines.map((line) => line.props.className);
    expect(classes.filter((cls: string) => cls.includes("idx-spark-line up"))).toHaveLength(2);
    expect(classes.filter((cls: string) => cls.includes("idx-spark-line down"))).toHaveLength(1);
    // 文字着色与线同向（创业板绿跌 text-down）
    const pctTones = renderer!.root.findAll((node) =>
      typeof node.props.className === "string"
      && /^text-(up|down)$/.test(node.props.className))
      .map((node) => node.props.className);
    expect(pctTones).toContain("text-up");
    expect(pctTones).toContain("text-down");
    // 昨收参考线（虚线锚）随每条折线渲染
    const baseLines = renderer!.root.findAll((node) => node.type === "line");
    expect(baseLines).toHaveLength(3);
  });

  it("数据源小字（东财）+ 档案日；session=live 徽标「盘中实时」", async () => {
    await mount(fullResponse);
    const htmlText = html();
    // 相邻文本节点在 toJSON 里是两个 children（插值断点），分段断言
    expect(htmlText).toContain("数据源：东财 trends2");
    expect(htmlText).toContain("2026-10-02");
    expect(htmlText).toContain(INDEX_SESSION_LABELS.live);
    expect(htmlText).toContain(fullResponse.source_note); // title 悬停透出完整口径
  });

  it("session=closed（盘后口径）：徽标切「收盘」，全天线照常渲染", async () => {
    await mount(closedResponse);
    expect(html()).toContain(INDEX_SESSION_LABELS.closed);
    expect(html()).not.toContain(INDEX_SESSION_LABELS.live);
    expect(cells()).toHaveLength(3);
    expect(polylines()).toHaveLength(3);
  });

  it("腾讯备源档：source=tencent 时数据源小字如实标备源（不冒充东财主源）", async () => {
    await mount(tencentResponse);
    const htmlText = html();
    expect(htmlText).toContain("数据源：腾讯 minute（东财掐连备源）");
    expect(htmlText).not.toContain("数据源：东财 trends2");
    expect(htmlText).toContain(tencentResponse.source_note);
    expect(cells()).toHaveLength(3);
  });

  it("挂载后拉取一次（零渲染期读钟：首帧占位不炸不读钟）", async () => {
    vi.mocked(getIndexTrends).mockReturnValue(new Promise(() => {}));
    await act(async () => {
      renderer = create(createElement(IndexTrendsStrip, {
        date: "2026-10-02",
        todayIsTradingDay: true,
      }));
    });
    expect(html()).toContain("指数分时");
    expect(vi.mocked(getIndexTrends)).toHaveBeenCalledTimes(1);
    expect(vi.mocked(getIndexTrends)).toHaveBeenCalledWith(); // 无参：恒取最近交易时段
  });
});

/* ---------------- 降级与失败 ---------------- */

describe("指数分时条 · 降级与失败态", () => {
  it("degraded：显性降级原因，不渲染假线且头部不与降级态自相矛盾（不误显收盘/东财）", async () => {
    await mount(degradedResponse);
    const htmlText = html();
    expect(htmlText).toContain("指数分时降级");
    expect(htmlText).toContain("源降级");
    expect(htmlText).toContain("数据源：暂不可用");
    expect(htmlText).toContain("不补零不伪造线");
    expect(htmlText).not.toContain(INDEX_SESSION_LABELS.closed);
    expect(htmlText).not.toContain("数据源：东财 trends2");
    expect(cells()).toHaveLength(0);
    expect(polylines()).toHaveLength(0);
  });

  it("请求失败：错误文案显性，不伪造三指数", async () => {
    vi.mocked(getIndexTrends).mockReset();
    vi.mocked(getIndexTrends).mockRejectedValue(new Error("接口超时"));
    await act(async () => {
      renderer = create(createElement(IndexTrendsStrip, { date: "2026-10-02" }));
    });
    expect(html()).toContain("接口超时");
    expect(cells()).toHaveLength(0);
    expect(polylines()).toHaveLength(0);
  });
});

/* ---------------- 微曲线几何（纯函数口径） ---------------- */

describe("指数分时 · indexSparklineGeometry 纯函数", () => {
  it("值域并入昨收：上涨线全线在参考线上方（y 更小），下跌线在其下方", () => {
    const up = indexSparklineGeometry([11, 12, 13], 10)!;
    for (const point of up.points.split(" ")) {
      expect(parseFloat(point.split(",")[1])).toBeLessThan(up.baselineY);
    }
    const down = indexSparklineGeometry([9, 8, 7], 10)!;
    for (const point of down.points.split(" ")) {
      expect(parseFloat(point.split(",")[1])).toBeGreaterThan(down.baselineY);
    }
  });

  it("端点铺满画布（padding 内贴边），点数与价数一致", () => {
    const geo = indexSparklineGeometry([1, 2, 3, 4], 2.5, { width: 100, height: 30 })!;
    const parts = geo.points.split(" ");
    expect(parts).toHaveLength(4);
    expect(parseFloat(parts[0].split(",")[0])).toBeCloseTo(2, 1);
    expect(parseFloat(parts[3].split(",")[0])).toBeCloseTo(98, 1);
  });

  it("全平盘：线与昨收参考线重合（span 兜底 1 防除零）", () => {
    const geo = indexSparklineGeometry([5, 5, 5], 5)!;
    for (const point of geo.points.split(" ")) {
      expect(parseFloat(point.split(",")[1])).toBe(geo.baselineY);
    }
  });

  it("点数<2 或昨收非法不画线（null 兜底）", () => {
    expect(indexSparklineGeometry([1], 1)).toBeNull();
    expect(indexSparklineGeometry([1, 2], Number.NaN)).toBeNull();
    expect(indexSparklineGeometry([], 1)).toBeNull();
  });
});

/* ---------------- 接线与渲染纪律（文件锁） ---------------- */

describe("指数分时条 · 接线与渲染纪律", () => {
  const read = (p: string) => readFileSync(new URL(p, import.meta.url), "utf8");
  const strip = read("../components/intraday/IndexTrendsStrip.tsx");
  const page = read("../components/IntradayRhythmPage.tsx");
  const api = read("../lib/api.ts");
  const css = read("../app/globals.css");

  it("零渲染期读钟：组件不读 dayjs/Date，session 吃响应字段不本地判定", () => {
    expect(strip).not.toContain("dayjs");
    expect(strip).not.toContain("new Date");
    expect(strip).not.toContain("Date.now");
    // 时段口径在后端：live/closed 只从响应映射，不在前端读钟推导
    expect(strip).toContain("const session = data?.session ?? null;");
  });

  it("API 路径与合并缓存 key（后端 60s TTL，前端 30s 只去重同屏请求）", () => {
    expect(api).toContain("/api/stocks/market/index-trends");
    expect(api).toContain('cached("index-trends"');
  });

  it("盘中页顶部接线（阶段 2 临时挂载位：main 第一行，轮询闸透传）", () => {
    expect(page).toContain("<IndexTrendsStrip date={date} todayIsTradingDay={todayIsTradingDay} />");
  });

  it("样式：折线红涨绿跌、昨收参考线、时段徽标与降级态落地", () => {
    for (const cls of [
      ".idx-spark-line.up", ".idx-spark-line.down", ".idx-spark-base",
      ".idx-session.live", ".idx-session.closed", ".idx-session.degraded", ".idx-degraded",
      ".index-trends-strip",
    ]) {
      expect(css).toContain(cls);
    }
  });

  it("五指数防裁切契约（2026-12-09）：chs-index 全宽撑满 + 双行数值 + minmax>=200px", () => {
    const chsIndexBlock = css.match(/\.chs-index\s*{[^}]*}/)?.[0] ?? "";
    expect(chsIndexBlock).toContain("display: block");
    const chsStripBlock = css.match(/\.chs-index\s+\.index-trends-strip\s*{[^}]*}/)?.[0] ?? "";
    expect(chsStripBlock).toContain("width: 100%");
    expect(chsStripBlock).toContain("min-width: 0");

    const cellsBlock = css.match(/\.idx-strip-cells\s*{[^}]*}/)?.[0] ?? "";
    const minWidthMatch = cellsBlock.match(/minmax\((\d+)px,\s*1fr\)/);
    expect(minWidthMatch).not.toBeNull();
    expect(Number(minWidthMatch![1])).toBeGreaterThanOrEqual(200);

    const numsBlock = css.match(/\.idx-cell-nums\s*{[^}]*}/)?.[0] ?? "";
    expect(numsBlock).toContain("flex-direction: column");

    const cellBlock = css.match(/\.idx-cell\s*{[^}]*}/)?.[0] ?? "";
    expect(cellBlock).toContain("overflow: hidden");
  });
});
