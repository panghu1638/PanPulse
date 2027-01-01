import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { disciplineTone } from "../components/intraday/IntradayDisciplineCard";

// 盘中纪律卡（9/6 拍板方案一）：用户口诀四条常驻盘中页，
// 竞价高开/低开家数点亮对应纪律行；双峰破位与总则全天常亮。
describe("intraday discipline card", () => {
  const read = (p: string) => readFileSync(new URL(p, import.meta.url), "utf8");
  const card = read("../components/intraday/IntradayDisciplineCard.tsx");
  const page = read("../components/IntradayRhythmPage.tsx");

  it("disciplineTone: gap by auction up/down counts, weak by sentiment", () => {
    // 高开环境
    expect(
      disciplineTone({ sentiment: "strong", up_count: 1200, down_count: 800 } as never),
    ).toEqual({ gap: "up", weak: false, summary: "今日竞价 高开1200 · 低开800 → 高开环境" });
    // 低开环境
    expect(
      disciplineTone({ sentiment: "weak", up_count: 700, down_count: 1500 } as never),
    ).toEqual({ gap: "down", weak: true, summary: "今日竞价 高开700 · 低开1500 → 低开环境" });
    // 家数打平：不点亮任何行（勿让平局随机选边）
    expect(
      disciplineTone({ sentiment: "balanced", up_count: 900, down_count: 900 } as never),
    ).toEqual({ gap: null, weak: false, summary: "今日竞价 高开900 · 低开900" });
    // 无竞价数据：summary 为 null，不点亮
    expect(disciplineTone(undefined)).toEqual({ gap: null, weak: false, summary: null });
    expect(disciplineTone(null)).toEqual({ gap: null, weak: false, summary: null });
    // 有家数但 sentiment 缺失：正常判定 gap，weak=false
    expect(
      disciplineTone({ up_count: 10, down_count: 20 } as never).gap,
    ).toBe("down");
  });

  it("disciplineTone 归属日校验（9/26 审查 P2-2）：档案日≠页面日不冒充今日环境", () => {
    // 节假日/回退档：昨日 ready 档案——不点亮、不转弱警示、summary 带档案日标注
    const stale = disciplineTone(
      { trade_date: "2026-09-25", sentiment: "strong", up_count: 1200, down_count: 800 } as never,
      "2026-09-26",
    );
    expect(stale).toEqual({
      gap: null,
      weak: false,
      summary: "档案日 09/25 竞价 · 非本日环境",
    });
    // weak 档案同样不点亮今日弱警示（昨日偏弱≠今日偏弱）
    const staleWeak = disciplineTone(
      { trade_date: "2026-09-25", sentiment: "weak", up_count: 700, down_count: 1500 } as never,
      "2026-09-26",
    );
    expect(staleWeak.weak).toBe(false);
    expect(staleWeak.gap).toBeNull();
    // 归属日=页面日：正常判定（真实今日竞价）
    const fresh = disciplineTone(
      { trade_date: "2026-09-26", sentiment: "strong", up_count: 1200, down_count: 800 } as never,
      "2026-09-26",
    );
    expect(fresh.gap).toBe("up");
    expect(fresh.summary).toContain("今日竞价");
    // 归属日缺失（旧存档）或页面日缺失（未传参）：按原行为判定，不误伤
    expect(
      disciplineTone({ sentiment: "strong", up_count: 1200, down_count: 800 } as never, "2026-09-26").gap,
    ).toBe("up");
    expect(
      disciplineTone({ trade_date: "2026-09-25", sentiment: "strong", up_count: 1200, down_count: 800 } as never).gap,
    ).toBe("up");
  });

  it("carries the four creed lines verbatim with collapse and aria label", () => {
    expect(card).toContain("高开看承接");
    expect(card).toContain("高开高走拿着，高开不冲就走");
    expect(card).toContain("低开看修复");
    expect(card).toContain("快速补缺口可留，不补就走");
    expect(card).toContain("双峰破位卖");
    expect(card).toContain("分时双顶不过前高 → 卖，破早盘低点 → 卖");
    expect(card).toContain("弱则卖，不犹豫，不留念");
    // 可收起：默认展开 + 收起后总则仍在标题行可见（与 MoodTimeline 同款习惯）
    expect(card).toContain("useState(true)");
    expect(card).toContain('{!expanded && (');
    expect(card).toContain('aria-label="盘中纪律');
  });

  it("renders one row of four cells with the three tone colors (9/6 拍板改版)", () => {
    // 一排四格：三纪律格 + 总则格（手机 1 列 / 平板 2 列堆叠）
    expect(card).toContain("xl:grid-cols-4");
    // 三色=纪律性质，全页面既有色：teal 持有观察 / amber 防守观察 / rose 离场信号
    expect(card).toContain('tone: "teal"');
    expect(card).toContain('tone: "amber"');
    expect(card).toContain('tone: "rose"');
    // 顶边 3px 色条（KPI 卡同款基因），适用全饱和/不适用 25% 透明
    expect(card).toContain('"bg-teal-600"');
    expect(card).toContain('"bg-teal-600/25"');
    expect(card).toContain('"bg-amber-500"');
    expect(card).toContain('"bg-rose-500"');
    // 浸染=今日适用：格底淡色（bg-50），不适用白底灰显
    expect(card).toContain("bg-teal-50 dark:bg-teal-950/40");
    expect(card).toContain("bg-amber-50 dark:bg-amber-950/40");
    expect(card).toContain("bg-rose-50 dark:bg-rose-950/40");
    // 双峰常亮（always）
    expect(card).toContain('tone: "rose", always: true }');
  });

  it("mounts right below ConsoleHeaderStrip and above ticker/auction blocks in the intraday page", () => {
    expect(page).toContain('<IntradayDisciplineCard auction={data?.auction_snapshot} pageDate={date} />');
    const headerStripAt = page.indexOf("<ConsoleHeaderStrip");
    const disciplineAt = page.indexOf("<IntradayDisciplineCard");
    const tickerAt = page.indexOf("<IntradayLiveTickerBar");
    const auctionAt = page.indexOf("<AuctionPreviewPanel");
    // 2026-12-23 拍板方案 A：紧跟常驻条下方、总令条/竞价窗之前，防止再被挤到首屏底
    expect(headerStripAt).toBeGreaterThan(-1);
    expect(disciplineAt).toBeGreaterThan(headerStripAt);
    expect(disciplineAt).toBeLessThan(tickerAt);
    expect(disciplineAt).toBeLessThan(auctionAt);
  });
});
