import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { FLASH_SIGNALS, buildTickerItems, isFlashItem, tickerTime } from "@/lib/newsTicker";
import type { NewsItem } from "@/types";

const panel = readFileSync(new URL("../components/RealtimeNewsPanel.tsx", import.meta.url), "utf8");
const tickerView = readFileSync(new URL("../components/NewsTickerView.tsx", import.meta.url), "utf8");

function item(pubDate: string, overrides: Partial<NewsItem> = {}): NewsItem {
  return {
    source: "财联社电报",
    title: `t-${pubDate}`,
    detail: "",
    url: "",
    pub_date: pubDate,
    timestamp: 0,
    matched_entities: [],
    matched_signals: [],
    category: "宏观",
    ...overrides,
  };
}

describe("电报流纯函数", () => {
  it("时间倒序：最新在顶（故事流线索内是升序，电报流方向相反）", () => {
    const rows = buildTickerItems([
      item("2026-09-06 09:31:00"),
      item("2026-09-06 14:32:05"),
      item("2026-09-06 10:00:00"),
    ]);
    expect(rows.map((r) => r.pub_date)).toEqual([
      "2026-09-06 14:32:05",
      "2026-09-06 10:00:00",
      "2026-09-06 09:31:00",
    ]);
  });

  it("时间精确到秒（后端 pub_date 本就秒级，故事流刻意只显到分）", () => {
    expect(tickerTime("2026-09-06 14:32:05")).toBe("14:32:05");
    expect(tickerTime("2026-09-06 09:05:00")).toBe("09:05:00");
  });

  it("红字=命中强信号词，标题与正文都参与判定", () => {
    expect(isFlashItem(item("2026-09-06 10:00:00", { title: "央行宣布降息25个基点" }))).toBe(true);
    expect(isFlashItem(item("2026-09-06 10:00:00", { title: "某公司公告", detail: "涉出口管制清单调整" }))).toBe(true);
    expect(isFlashItem(item("2026-09-06 10:00:00", { title: "某公司发布新产品" }))).toBe(false);
  });

  it("「符合预期」不红（只有超预期/不及预期是强信号）", () => {
    expect(isFlashItem(item("2026-09-06 10:00:00", { title: "CPI符合预期" }))).toBe(false);
    expect(isFlashItem(item("2026-09-06 10:00:00", { title: "CPI超预期" }))).toBe(true);
  });

  it("ETF 溢价例行停牌不标红（P1-6），普通停牌仍标红", () => {
    expect(isFlashItem(item("2026-12-09 18:00:00", { title: "纳指ETF易方达将于明日开市起至10:30停牌" }))).toBe(false);
    expect(isFlashItem(item("2026-12-09 18:00:00", { title: "某上市公司筹划重大事项明日停牌" }))).toBe(true);
  });

  it("强信号词保持窄集：全集高亮等于没有高亮", () => {
    // 重点池每条都命中后端 117 词信号层，红字子集必须显著更小
    expect(FLASH_SIGNALS.length).toBeLessThanOrEqual(16);
  });

  it("源过滤单选可退（再点同源回全部），红字过滤与源过滤正交", () => {
    const rows = [
      item("2026-09-06 09:31:00", { source: "金十数据" }),
      item("2026-09-06 10:00:00", { source: "财联社电报", title: "降息" }),
      item("2026-09-06 14:00:00", { source: "财联社电报", title: "常规发布会" }),
    ];
    expect(buildTickerItems(rows, "财联社电报")).toHaveLength(2);
    expect(buildTickerItems(rows, null)).toHaveLength(3);
    expect(buildTickerItems(rows, "财联社电报", true).map((r) => r.title)).toEqual(["降息"]);
  });
});

describe("快讯两态视图（电报流新增、故事章节保留）", () => {
  it("头部两态切换：默认故事章节，点击切电报流", () => {
    expect(panel).toContain('useState<NewsView>("story")');
    expect(panel).toContain("VIEW_OPTIONS");
    expect(panel).toContain('key: "story", label: "故事章节"');
    expect(panel).toContain('key: "ticker", label: "电报流"');
    expect(panel).toContain('aria-label="快讯视图切换"');
  });

  it("故事流专属元素在电报模式下退场（进度条/键盘翻章/叙事 aria）", () => {
    expect(panel).toContain('view === "story" && (');
    expect(panel).toContain('tabIndex={view === "story" ? 0 : undefined}');
    expect(panel).toContain('onKeyDown={view === "story" ? handleStageKeyDown : undefined}');
  });

  it("电报流来源胶囊只列接口实际回传的源（格隆汇不在默认源，不硬编码五源）", () => {
    expect(tickerView).toContain("sources.map");
    expect(tickerView).toContain("setSourceFilter");
    expect(tickerView).not.toContain('"格隆汇"');
  });

  it("标的点击进个股复盘动线保留，悬停懒加载分时微图（250ms 防抖+按标的缓存）", () => {
    expect(tickerView).toContain("onPickStock?.(hit.ts_code, hit.name)");
    expect(tickerView).toContain("getStockIntraday(hit.ts_code)");
    expect(tickerView).toContain("trendCache");
    expect(tickerView).toContain("250");
  });

  it("板块片点击进主线决策动线保留（与故事流同款）", () => {
    expect(tickerView).toContain("decision-workbench");
    expect(tickerView).toContain("hit.family");
  });
});
