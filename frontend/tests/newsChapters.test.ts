import { describe, expect, it } from "vitest";
import {
  MIN_THEME_ITEMS,
  OTHER_THEME,
  buildNewsChapters,
  dayLabelOf,
  newsDigest,
  rangeLabelOf,
} from "@/lib/newsChapters";
import type { NewsItem } from "@/types";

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

describe("关键字线索分章", () => {
  it("按归属条数降序排线索，故事从最强线索讲起", () => {
    const chapters = buildNewsChapters([
      item("2026-08-25 09:31:00", { matched_entities: ["央行"] }),
      item("2026-08-25 10:02:00", { matched_entities: ["伊朗"] }),
      item("2026-08-25 10:47:00", { matched_entities: ["伊朗"] }),
      item("2026-08-25 11:20:00", { matched_entities: ["伊朗"] }),
      item("2026-08-25 13:15:00", { matched_entities: ["央行"] }),
      item("2026-08-25 14:00:00", { matched_entities: ["央行"] }),
      item("2026-08-25 14:30:00", { matched_entities: ["央行"] }),
    ]);
    expect(chapters.map((c) => c.keyword)).toEqual(["央行", "伊朗"]);
    expect(chapters[0].items).toHaveLength(4);
    expect(chapters[1].items).toHaveLength(3);
  });

  it("归属规则：实体∩信号重叠优先于纯实体，纯实体优先于纯信号", () => {
    const chapters = buildNewsChapters([
      // 重叠层：同条里 X 是纯实体、Y 是重叠 → 归 Y
      item("2026-08-25 09:31:00", { matched_entities: ["X", "Y"], matched_signals: ["Y"] }),
      item("2026-08-25 09:35:00", { matched_entities: ["Y"] }),
      item("2026-08-25 09:40:00", { matched_signals: ["Y"] }),
      // 实体层优先：同条里 X 是实体、R 只是信号 → 归 X
      item("2026-08-25 09:45:00", { matched_entities: ["X"], matched_signals: ["R"] }),
      item("2026-08-25 09:50:00", { matched_entities: ["X"] }),
      item("2026-08-25 09:55:00", { matched_entities: ["X"] }),
    ]);
    expect(chapters.find((c) => c.keyword === "Y")?.items).toHaveLength(3);
    expect(chapters.find((c) => c.keyword === "X")?.items).toHaveLength(3);
    // R 从未成为主归属，不成线也不进「其他」以外任何章
    expect(chapters.some((c) => c.keyword === "R")).toBe(false);
    expect(chapters.some((c) => c.keyword === OTHER_THEME)).toBe(false);
  });

  it("同层多候选时归全局频次更高的线索（小线索让大线索）", () => {
    const chapters = buildNewsChapters([
      // 大线索：强 4 条
      item("2026-08-25 09:31:00", { matched_entities: ["强"] }),
      item("2026-08-25 09:35:00", { matched_entities: ["强"] }),
      item("2026-08-25 09:40:00", { matched_entities: ["强"] }),
      item("2026-08-25 09:45:00", { matched_entities: ["强"] }),
      // 小线索：弱 3 条（频次更低）
      item("2026-08-25 10:00:00", { matched_entities: ["弱"] }),
      item("2026-08-25 10:05:00", { matched_entities: ["弱"] }),
      item("2026-08-25 10:10:00", { matched_entities: ["弱"] }),
      // 双命中条：实体层 [强, 弱] 同层 → 归频次更高的「强」
      item("2026-08-25 10:15:00", { matched_entities: ["弱", "强"] }),
    ]);
    expect(chapters.find((c) => c.keyword === "强")?.items).toHaveLength(5);
    expect(chapters.find((c) => c.keyword === "弱")?.items).toHaveLength(3);
  });

  it("不足成线门槛的长尾归「其他」压轴", () => {
    expect(MIN_THEME_ITEMS).toBe(3);
    const chapters = buildNewsChapters([
      item("2026-08-25 09:31:00", { matched_entities: ["伊朗"] }),
      item("2026-08-25 09:35:00", { matched_entities: ["伊朗"] }),
      item("2026-08-25 09:40:00", { matched_entities: ["伊朗"] }),
      item("2026-08-25 10:00:00", { matched_entities: ["孤词"] }),
      item("2026-08-25 10:05:00", { category: "宏观" }),
    ]);
    expect(chapters.map((c) => c.keyword)).toEqual(["伊朗", OTHER_THEME]);
    expect(chapters[1].items).toHaveLength(2);
    expect(chapters[1].id).toBe("theme|__other__");
  });

  it("乱序回传先排好，线索内时间升序", () => {
    const chapters = buildNewsChapters([
      item("2026-08-25 10:47:00", { matched_entities: ["伊朗"] }),
      item("2026-08-25 09:31:00", { matched_entities: ["伊朗"] }),
      item("2026-08-25 10:02:00", { matched_entities: ["伊朗"] }),
    ]);
    expect(chapters[0].items.map((i) => i.pub_date.slice(11, 16))).toEqual(["09:31", "10:02", "10:47"]);
    expect(chapters[0].timeRange).toBe("09:31 – 10:47");
  });

  it("跨天线索时间范围带日期并标记 spanDays", () => {
    const chapters = buildNewsChapters([
      item("2026-08-24 15:30:00", { matched_entities: ["伊朗"] }),
      item("2026-08-25 09:31:00", { matched_entities: ["伊朗"] }),
      item("2026-08-25 10:02:00", { matched_entities: ["伊朗"] }),
    ]);
    expect(chapters[0].spanDays).toBe(true);
    expect(chapters[0].timeRange).toBe("08-24 15:30 – 08-25 10:02");
  });

  it("空输入给空章节列表", () => {
    expect(buildNewsChapters([])).toEqual([]);
  });

  it("优先按 canonical_entities 归章，同义实体不再分裂成多章（P1-5）", () => {
    const chapters = buildNewsChapters([
      item("2026-12-09 09:31:00", { matched_entities: ["谷歌"], canonical_entities: ["谷歌"] }),
      item("2026-12-09 10:00:00", { matched_entities: ["Alphabet"], canonical_entities: ["谷歌"] }),
      item("2026-12-09 10:30:00", { matched_entities: ["TPU"], canonical_entities: ["谷歌"] }),
    ]);
    expect(chapters).toHaveLength(1);
    expect(chapters[0].keyword).toBe("谷歌");
    expect(chapters[0].items).toHaveLength(3);
  });
});

describe("日期标签", () => {
  it("输出中文日期与星期且不受时区影响", () => {
    expect(dayLabelOf("2026-08-25")).toBe("8月25日 周二");
    expect(dayLabelOf("2026-08-23")).toBe("8月23日 周日");
    expect(dayLabelOf("bad-date")).toBe("bad-date");
  });

  it("覆盖范围标签：单日/多日两种形态", () => {
    expect(rangeLabelOf([item("2026-08-25 09:31:00"), item("2026-08-25 15:00:00")])).toBe("8月25日 周二");
    expect(rangeLabelOf([item("2026-08-23 09:31:00"), item("2026-08-25 15:00:00")])).toBe(
      "8月23日 周日 — 8月25日 周二",
    );
    expect(rangeLabelOf([])).toBe("");
  });
});

describe("newsDigest 开场速览", () => {
  it("统计条数与信源数（线索 chips 直接取章节，口径不分叉）", () => {
    const digest = newsDigest([
      item("2026-08-25 09:31:00", { source: "财联社电报" }),
      item("2026-08-25 10:02:00", { source: "华尔街见闻" }),
    ]);
    expect(digest).toEqual({ total: 2, sourceCount: 2 });
  });
});
