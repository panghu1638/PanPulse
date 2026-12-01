import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

// 全天情绪心跳时间轴接线锁（9/4 创新模块）：
// 数据=既有 5 分钟桶快照（零新后端），页面级单源 pools.snapshots 直供
describe("mood timeline wiring", () => {
  const page = readFileSync(new URL("../components/IntradayRhythmPage.tsx", import.meta.url), "utf8");
  const timeline = readFileSync(new URL("../components/intraday/MoodTimeline.tsx", import.meta.url), "utf8");

  it("page mounts the timeline above the main grid, fed by pool snapshots + 三池取名（2026-10-16 报障修复）", () => {
    expect(page).toContain("<MoodTimeline");
    expect(page).toContain("buckets={pools.snapshots?.buckets}");
    expect(page).toContain("isLive={pools.isLiveToday}");
    // 钻取名板取名范围：新封后炸板/回落的票在炸板池取名，不再只剩代码
    expect(page).toContain("brokenStocks={pools.brokenStocks}");
    expect(page).toContain("downStocks={pools.downStocks}");
  });

  it("trade axis skips the lunch break (09:30-11:30 + 13:00-15:00 → 0-240)", () => {
    expect(timeline).toContain("export function tradeMinuteOfDay");
    // 上午映射 0 起、下午 +120 偏移、盘前/午休/盘后桶不入轴
    expect(timeline).toContain("minutes - 570");
    expect(timeline).toContain("minutes - 780 + 120");
  });

  it("堆叠三色柱：柱总高=三池合计，三段按占比分配（2026-10-16 用户拍板三色柱）", () => {
    expect(timeline).toContain("export function stackedSegments");
    // 段序固定：涨停底→炸板中→跌停顶；三色 A股红涨绿跌直觉
    expect(timeline).toContain('mk("up", "涨停", u), mk("broken", "炸板", b), mk("down", "跌停", d)');
    expect(timeline).toContain("bg-rose-500/85");
    expect(timeline).toContain("bg-amber-500/85");
    expect(timeline).toContain("bg-emerald-500/85");
    // 柱高基准=三池合计（旧口径 maxUp 纯涨停数废弃）
    expect(timeline).toContain("(b.up || 0) + (b.broken || 0) + (b.down || 0)");
    expect(timeline).not.toContain("maxUp");
    // 副标题标明新柱高语义（联审要求：旧高度校准失效需 legend 明示）
    expect(timeline).toContain("柱高=涨停+炸板+跌停");
    // 悬停读数补跌停（旧版跌停无视觉编码/无读数）；默认态不复制顶栏当前值
    expect(timeline).toContain("{hoveredBar.down} 跌停");
    // 缺数据桶不整柱变灰：降透明+灰虚线描边，段照常渲染
    expect(timeline).toContain("outline-dashed");
  });

  it("latest bucket pulses only in live mode", () => {
    expect(timeline).toContain("isLast && isLive");
  });

  it("tri-column layout is fully removed (9/4 拍板删三栏)", () => {
    expect(page).not.toContain('value === "tri-column"');
    expect(page).not.toContain('"tri-column"');
    expect(page).not.toContain("leftView");
  });
});

describe("盘中节奏审查 #1/#2 回归（2026-09-08）", () => {
  it("tradeMinuteOfDay 接受后端真实桶格式 YYYY-MM-DD HH:MM", async () => {
    const mod = await import("@/components/intraday/MoodTimeline");
    const pure = (mod as unknown as { tradeMinuteOfDay: (s: string) => number | null }).tradeMinuteOfDay;
    expect(pure("2026-09-08 10:00")).toBe(30);       // 上午 10:00 → 30
    expect(pure("2026-09-08 13:05")).toBe(125);      // 下午 13:05 → 125
    expect(pure("10:00")).toBe(30);                  // 裸 HH:mm 兼容
    expect(pure("2026-09-08 09:05")).toBeNull();     // 盘前不入轴
    expect(pure("2026-09-08 12:00")).toBeNull();     // 午休不入轴
  });

  it("stackedSegments 柱内占比归一、非零段像素硬底、零计数段剔除（2026-10-16 三色柱）", async () => {
    const mod = await import("@/components/intraday/MoodTimeline");
    const pure = (mod as unknown as {
      stackedSegments: (u: number, b: number, d: number) => { total: number; segments: Array<{ key: string; count: number; pct: number; minPx: number }> };
    }).stackedSegments;
    // 常规桶：总高=合计，段占比 Σ≈100，段序 涨停底→炸板中→跌停顶
    const r = pure(60, 20, 4);
    expect(r.total).toBe(84);
    expect(r.segments.map((s) => s.key)).toEqual(["up", "broken", "down"]);
    expect(r.segments.map((s) => s.pct).reduce((a, b) => a + b, 0)).toBeCloseTo(100, 0);
    // 非零段像素硬底（防 0-2 只跌停在 80px 图里被吃掉）；零计数段 minPx=0
    expect(r.segments[2]).toMatchObject({ count: 4, minPx: 4 });
    // 联审定稿：不用占比膨胀（那会失真炸板率视觉比例）——占比仍是真实占比
    expect(r.segments[2].pct).toBeCloseTo((4 / 84) * 100, 0);
    // 零计数段：渲染层应剔除（count=0 不出段）
    const r2 = pure(50, 0, 0);
    expect(r2.segments.filter((s) => s.count > 0).map((s) => s.key)).toEqual(["up"]);
    // 全零桶：total=0 无段（渲染层画 dim 占位）
    expect(pure(0, 0, 0).total).toBe(0);
    expect(pure(0, 0, 0).segments).toEqual([]);
  });
});

describe("2026-10-15 柱高塌陷根治回归（无头浏览器实测 50 柶全高 0，模块自 9/4 上线柱带从未可见）", () => {
  const timeline = readFileSync(new URL("../components/intraday/MoodTimeline.tsx", import.meta.url), "utf8");

  it("柱列 button 占满图表全高（inset-y-0）：百分比高度有确定父级可解析，整列可点可悬停", () => {
    // 原 bug：button absolute bottom-0 无高（auto），柱体 height:X% 对 auto
    // 父级解析为 0——全部柱塌陷不可见
    expect(timeline).toContain("group absolute inset-y-0");
    expect(timeline).not.toContain('className="absolute bottom-0 p-0');
  });

  it("柱 wrapper absolute bottom-0 + origin-bottom：整柱锚在柱底，回放 scale-y-105 不穿出图表底线（三色柱改版后 wrapper 不再自带圆角，顶段圆角）", () => {
    expect(timeline).toContain("absolute bottom-0 left-0 w-full origin-bottom");
    expect(timeline).toContain("rounded-t-sm"); // 顶段/单段圆角
  });

  it("图表高度 h-20 + 悬停十字参考线与悬停读数接线", () => {
    expect(timeline).toContain("relative h-20");
    expect(timeline).toContain("setHoveredIndex");
    expect(timeline).toContain("悬停读数");
    expect(timeline).toContain("{hoveredBar && (");
    expect(timeline).not.toContain("hoveredBar ?? latest");
  });

  it("末桶右缘钳位不溢出图表（15:00 柶左 100% 位置右溢 1.4%）", () => {
    expect(timeline).toContain("100 - BAR_WIDTH_PCT");
  });
});

describe("盘中节奏审查 2026-09-10 方案4 回归：钻取名板映射键归一", () => {
  it("buildNameBoardMap 键=六位代码，带后缀 ts_code（桶快照口径）可命中", async () => {
    const mod = await import("@/components/intraday/MoodTimeline");
    const build = (mod as unknown as {
      buildNameBoardMap: (s: Array<Partial<import("@/types").MarketLimitStock>> | null | undefined, ...extra: Array<Array<Partial<import("@/types").MarketLimitStock>> | null | undefined>) => Map<string, { name: string; board: string }>;
    }).buildNameBoardMap;
    const map = build([
      { symbol: "301390", name: "经纬股份", board_display: "电网设备" },
      { symbol: "002980", name: "华盛昌", industry: "医疗器械" },
    ]);
    // 池内六位 symbol 直查
    expect(map.get("301390")).toEqual({ name: "经纬股份", board: "电网设备" });
    // 桶快照 new_up_symbols 是带后缀 ts_code：查找方走 stockCode6 归一后命中
    // （原六位键对带后缀代码恒不命中——钻取名单只显示裸代码的根因）
    const { stockCode6 } = await import("@/lib/stockCode");
    expect(map.get(stockCode6("301390.SZ"))).toEqual({ name: "经纬股份", board: "电网设备" });
    expect(map.get(stockCode6("002980.SZ"))).toEqual({ name: "华盛昌", board: "医疗器械" });
    expect(map.get(stockCode6("600000.SH"))).toBeUndefined();
  });

  it("buildNameBoardMap 合并三池取名：新封后炸板的票从炸板池查到名（2026-10-16 报障），up 优先不回封覆盖（联审语义锁）", async () => {
    const mod = await import("@/components/intraday/MoodTimeline");
    const build = (mod as unknown as {
      buildNameBoardMap: (
        s: Array<Partial<import("@/types").MarketLimitStock>> | null | undefined,
        ...extra: Array<Array<Partial<import("@/types").MarketLimitStock>> | null | undefined>
      ) => Map<string, { name: string; board: string }>;
    }).buildNameBoardMap;
    // 000503 新封后炸板离池：不在 upStocks、在 brokenStocks → 能取名
    const map = build(
      [{ symbol: "600252", name: "江淮汽车", board_display: "低空经济" }],
      [{ symbol: "000503", name: "海虹控股", industry: "油气资源" }],
      null, // downStocks 未到位不崩（联审：冷启动 ?? [] 防护）
    );
    expect(map.get("000503")).toEqual({ name: "海虹控股", board: "油气资源" });
    // 回封票同在两池：upStocks 优先，不被炸板池覆盖
    const resealed = build(
      [{ symbol: "002362", name: "汉王科技", board_display: "AI 算力" }],
      [{ symbol: "002362", name: "汉王科技", industry: "软件开发" }],
    );
    expect(resealed.get("002362")?.board).toBe("AI 算力");
  });

  it("钻取兜底渲染去重：无名字时六位代码只渲染一次（旧版双重拼接「000503.SZ000503.SZ」）", () => {
    const src = readFileSync(new URL("../components/intraday/MoodTimeline.tsx", import.meta.url), "utf8");
    // 旧版：PickableStockName name=sym + 兜底 span 再渲染 sym → 代码双重拼接
    expect(src).not.toContain('{!info && <span className="ml-1 text-slate-400 font-mono">{sym}</span>}');
    // 新版：name 直接用六位代码（与回放行兜底同口径），不再另加兜底 span
    expect(src).toContain("name={info?.name || stockCode6(sym)}");
  });
});
