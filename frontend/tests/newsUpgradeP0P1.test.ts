import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import {
  buildTickerItems,
  formatCorroborationBadge,
  formatLagSeconds,
  formatStockChipMeta,
  isBreakingItem,
  isFlashItem,
  mergeIncrementalNews,
  sourceColorOf,
} from "@/lib/newsTicker";
import {
  createSmartAnnouncer,
  DEFAULT_NEWS_ALERT_SETTINGS,
  topicKeyOf,
  type WatchStock,
} from "@/lib/newsWatch";
import type { NewsItem, NewsResponse } from "@/types";

const panel = readFileSync(new URL("../components/RealtimeNewsPanel.tsx", import.meta.url), "utf8");
const tickerView = readFileSync(new URL("../components/NewsTickerView.tsx", import.meta.url), "utf8");

function makeItem(overrides: Partial<NewsItem> = {}): NewsItem {
  return {
    id: 1,
    seq: 1,
    source: "财联社电报",
    title: "测试电报标题",
    detail: "",
    url: "",
    pub_date: "2026-12-20 10:00:00",
    timestamp: 1_797_732_000_000,
    matched_entities: ["英伟达"],
    canonical_entities: ["英伟达"],
    matched_signals: ["订单"],
    category: "AI算力",
    ...overrides,
  };
}

describe("2026-12-20 P0+P1 快讯纯函数回归", () => {
  it("原生 importance_level 恢复红标与特级突发，仍屏蔽 ETF 例行停牌", () => {
    expect(isFlashItem(makeItem({ title: "常规公司发布进展", importance_level: 1 }))).toBe(true);
    expect(isBreakingItem(makeItem({ importance_level: 2 }))).toBe(true);
    expect(isBreakingItem(makeItem({ importance_level: 1 }))).toBe(false);
    expect(
      isFlashItem(makeItem({ title: "纳指ETF溢价停牌一小时", importance_level: 1 })),
    ).toBe(false);
  });

  it("首发归因与传播时滞徽章格式化", () => {
    expect(formatLagSeconds(0)).toBe("同刻");
    expect(formatLagSeconds(12)).toBe("+12s");
    expect(formatLagSeconds(480)).toBe("+8m");

    const badge = formatCorroborationBadge(
      makeItem({
        first_mover_source: "金十数据",
        corroboration_lag_sec: 480,
        corroborating_sources: ["金十数据", "财联社电报", "东方财富", "同花顺7×24"],
      }),
    );
    expect(badge?.label).toBe("金十首发 · +8m · 4源印证");
    expect(badge?.title).toContain("首发：金十数据");
    expect(formatCorroborationBadge(makeItem({ corroborating_sources: ["金十数据"] }))).toBeNull();
  });

  it("个股芯片涨跌幅、连板身位与非当日行情基准日披露", () => {
    const meta = formatStockChipMeta(
      {
        ts_code: "002045.SZ",
        name: "国光电器",
        pct_chg: 9.97,
        quote_date: "2026-12-18",
        limit_streak: 3,
        streak_label: "3连板",
      },
      "2026-12-20",
    );
    expect(meta).toEqual({
      pctText: "+10.0%",
      pctTone: "up",
      streakLabel: "3连板",
      staleDateLabel: "12-18",
    });

    const todayMeta = formatStockChipMeta(
      { ts_code: "300750.SZ", name: "宁德时代", pct_chg: -0.69, quote_date: "2026-12-20", limit_streak: 1 },
      "2026-12-20",
    );
    expect(todayMeta.pctText).toBe("-0.7%");
    expect(todayMeta.pctTone).toBe("down");
    expect(todayMeta.streakLabel).toBe("首板");
    expect(todayMeta.staleDateLabel).toBeNull();
  });

  it("since_seq 增量游标合并：新增置顶，已有事件印证/T0 更新原地替换不重复", () => {
    const base: NewsResponse = {
      items: [
        makeItem({ id: 10, seq: 10, title: "科德教育回购进展", timestamp: 1000 }),
      ],
      sources: ["金十数据", "财联社电报"],
      total: 1,
      latest_seq: 10,
      incremental: false,
      filter_version: "soft_tag_v6",
      errors: [],
      updated_at: "2026-12-20 10:00:00",
    };

    // 空增量包不清空现有列表
    const emptyDelta: NewsResponse = {
      ...base,
      items: [],
      incremental: true,
      updated_at: "2026-12-20 10:00:15",
    };
    const afterEmpty = mergeIncrementalNews(base, emptyDelta);
    expect(afterEmpty.items).toHaveLength(1);
    expect(afterEmpty.updated_at).toBe("2026-12-20 10:00:15");

    // 增量包包含：旧事件印证+T0 挂载刷新 + 全新事件
    const delta: NewsResponse = {
      ...base,
      items: [
        makeItem({
          id: 10,
          seq: 12,
          title: "科德教育回购进展",
          timestamp: 1000,
          corroborating_sources: ["金十数据", "财联社电报"],
          t0_filings: [
            { id: 12, title: "[科德教育] 进展公告", url: "https://static.cninfo.com.cn/1.pdf", pub_date: "2026-12-20 10:01:00", symbol: "300192", name: "科德教育" },
          ],
        }),
        makeItem({ id: 13, seq: 13, title: "全新重磅快讯", timestamp: 2000 }),
      ],
      total: 2,
      latest_seq: 13,
      incremental: true,
      updated_at: "2026-12-20 10:01:15",
    };
    const merged = mergeIncrementalNews(base, delta);
    expect(merged.items).toHaveLength(2);
    expect(merged.items[0].title).toBe("全新重磅快讯");
    expect(merged.items[1].corroborating_sources).toEqual(["金十数据", "财联社电报"]);
    expect(merged.items[1].t0_filings).toHaveLength(1);
    expect(merged.latest_seq).toBe(13);

    // 跨 30 分钟边界且第二源改写标题时，通过 member_ids 原地替换旧单源卡不重复
    const clusteredRephrased: NewsResponse = {
      ...base,
      items: [
        makeItem({
          id: 20,
          seq: 20,
          member_ids: [13, 20],
          title: "全新重磅快讯（第二源改写标题）",
          timestamp: 2000 + 25 * 60 * 1000,
          corroborating_sources: ["财联社电报", "新浪7×24"],
        }),
      ],
      total: 2,
      latest_seq: 20,
      incremental: true,
      updated_at: "2026-12-20 10:31:00",
    };
    const merged2 = mergeIncrementalNews(merged, clusteredRephrased);
    expect(merged2.items).toHaveLength(2);
    expect(merged2.items[0].id).toBe(20);
    expect(merged2.items[0].corroborating_sources).toEqual(["财联社电报", "新浪7×24"]);
  });

  it("智能播报器：2h 新颖度静音拦截同主线重复复述，持仓预警无条件豁免", () => {
    const announce = createSmartAnnouncer({ maxPerBatch: 3 });
    const t0 = 1_797_732_000_000;
    const holding: WatchStock = { symbol: "300192.SZ", name: "科德教育", status: "holding" };

    // 1) 首批仅建基线，不播报旧消息
    const baseItem = makeItem({ id: 1, title: "历史旧消息", timestamp: t0 - 60_000, importance_level: 1 });
    const r0 = announce([baseItem], new Map(), t0, DEFAULT_NEWS_ALERT_SETTINGS, t0);
    expect(r0.announcements).toEqual([]);

    // 2) 新主线「英伟达」红标首条播报；10 分钟后同主线第二条红标被 2h 新颖度静音拦截
    const nv1 = makeItem({ id: 2, title: "英伟达发布新架构芯片", timestamp: t0 + 10_000, importance_level: 1, canonical_entities: ["英伟达"] });
    const nv2 = makeItem({ id: 3, title: "英伟达新芯片获大厂追加订单", timestamp: t0 + 600_000, importance_level: 1, canonical_entities: ["英伟达"] });
    expect(topicKeyOf(nv1)).toBe("ent:英伟达");

    const r1 = announce([baseItem, nv1], new Map(), t0, DEFAULT_NEWS_ALERT_SETTINGS, t0 + 10_000);
    expect(r1.announcements.map((a) => a.title)).toEqual(["英伟达发布新架构芯片"]);

    const r2 = announce([baseItem, nv1, nv2], new Map(), t0, DEFAULT_NEWS_ALERT_SETTINGS, t0 + 600_000);
    expect(r2.announcements).toEqual([]);
    expect(r2.suppressedCount).toBe(1);

    // 3) 持仓股「科德教育」2h 内连续两条动态：均豁免新颖度静音
    const h1 = makeItem({ id: 4, title: "科德教育发布回购进展", timestamp: t0 + 700_000, canonical_entities: ["科德教育"] });
    const h2 = makeItem({ id: 5, title: "科德教育补充风险提示公告", timestamp: t0 + 800_000, canonical_entities: ["科德教育"] });
    const hits = new Map<NewsItem, WatchStock>([
      [h1, holding],
      [h2, holding],
    ]);
    const r3 = announce([baseItem, nv1, nv2, h1, h2], hits, t0, DEFAULT_NEWS_ALERT_SETTINGS, t0 + 800_000);
    expect(r3.announcements).toHaveLength(2);
    expect(r3.announcements.every((a) => a.isHolding)).toBe(true);

    // 4) 超过 2 小时后，同主线「英伟达」恢复播报
    const nv3 = makeItem({ id: 6, title: "英伟达晚间财报超预期", timestamp: t0 + 2 * 3600_000 + 20_000, importance_level: 1, canonical_entities: ["英伟达"] });
    const r4 = announce([nv3], new Map(), t0, DEFAULT_NEWS_ALERT_SETTINGS, t0 + 2 * 3600_000 + 20_000);
    expect(r4.announcements).toHaveLength(1);
    expect(r4.announcements[0].title).toBe("英伟达晚间财报超预期");
  });

  it("多源配色函数与组件接线完整（含增量轮询、T0 挂载、芯片涨跌连板、折叠播报抽屉与双视图优化）", () => {
    expect(sourceColorOf("巨潮公告")).toBe("#0f766e");
    expect(sourceColorOf("同花顺7×24")).toBe("#d35400");
    expect(panel).toContain("since_seq");
    expect(panel).toContain("INCREMENTAL_POLL_MS");
    expect(panel).toContain("news-t0-filings");
    expect(panel).toContain("news-alert-drawer");
    expect(panel).toContain("2h 新颖度静音");
    expect(panel).toContain("gpgzt.news.view");
    expect(panel).toContain("storyNewestFirst");
    expect(tickerView).toContain("news-t0-filings");
    expect(tickerView).toContain("news-stock-streak");
    expect(tickerView).toContain("formatCorroborationBadge");
    expect(tickerView).toContain("仅看T0公告");
    expect(tickerView).toContain("仅看多源印证");
    expect(tickerView).toContain("仅看关联个股");
    expect(tickerView).toContain("news-ticker-expand");
  });

  it("电报流实战快筛（T0公告 / 多源印证 / 关联个股）正交可组合", () => {
    const sample = [
      makeItem({
        id: 1,
        pub_date: "2026-12-20 10:05:00",
        source_tier: "T0",
        stock_hits: [{ ts_code: "301259.SZ", name: "艾布鲁" }],
      }),
      makeItem({
        id: 2,
        pub_date: "2026-12-20 10:04:00",
        corroborating_sources: ["财联社电报", "金十数据"],
        stock_hits: [{ ts_code: "300192.SZ", name: "科德教育" }],
        t0_filings: [{ id: 9, title: "进展公告", url: "https://cninfo/1.pdf", pub_date: "2026-12-20 10:00:00", symbol: "300192", name: "科德教育" }],
      }),
      makeItem({
        id: 3,
        pub_date: "2026-12-20 10:03:00",
        corroborating_sources: ["财联社电报", "新浪7×24"],
        stock_hits: [],
      }),
      makeItem({
        id: 4,
        pub_date: "2026-12-20 10:02:00",
        stock_hits: [],
      }),
    ];
    expect(buildTickerItems(sample, null, false, { t0Only: true }).map((i) => i.id)).toEqual([1, 2]);
    expect(buildTickerItems(sample, null, false, { corroboratedOnly: true }).map((i) => i.id)).toEqual([2, 3]);
    expect(buildTickerItems(sample, null, false, { stocksOnly: true }).map((i) => i.id)).toEqual([1, 2]);
    expect(buildTickerItems(sample, null, false, { t0Only: true, corroboratedOnly: true, stocksOnly: true }).map((i) => i.id)).toEqual([2]);
  });
});
