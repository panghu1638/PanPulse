import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

// 盘中节奏页直达个股复盘（9/6 补齐 + 同日拍板改形态「不要 ↗ 图标，点击个股名字直达」）：
// 盘中页股票名 → 跳 /?view=today&symbol=&name= → 主页挂载 effect 落地装载。
// 2026-10-02 阶段 1：整页跳转收口 useNavigateToReviewStock（客户端导航 router.push，
// URL 形态与主页读取逻辑均不变）。形态=PickableStockName（名字可点，hover teal
// 下划线；未传 onPickStock 退化纯文本）。
describe("intraday pick-stock links", () => {
  const read = (p: string) => readFileSync(new URL(p, import.meta.url), "utf8");
  const page = read("../components/IntradayRhythmPage.tsx");
  const reviewNavHook = read("../components/useReviewStockNavigation.ts");
  const home = read("../app/page.tsx");
  const ladder = read("../components/intraday/LiveCoreLadder.tsx");
  const digest = read("../components/intraday/SectorLimitDigest.tsx");
  const breakPanel = read("../components/intraday/BreakWarningPanel.tsx");
  const auction = read("../components/intraday/AuctionPreviewPanel.tsx");
  const mood = read("../components/intraday/MoodTimeline.tsx");
  const hotMoney = read("../components/market-heat/seats/HotMoneyPanel.tsx");

  it("intraday page defines the cross-page handler and threads it into all four modules", () => {
    // 跳转收口到共享 hook：客户端导航带 view+symbol+name（与「我的池」徽标同款模式）
    expect(page).toContain("const onPickReviewStock = useNavigateToReviewStock();");
    expect(reviewNavHook).toContain('new URLSearchParams({ view: "today", symbol: code, name })');
    expect(reviewNavHook).toContain("router.push(`/?${params.toString()}`)");
    // 四模块全部接线（含板块涨停定格，用户指出「板块涨停定格这些没有」后补）
    expect(page).toContain('<MoodTimeline buckets={pools.snapshots?.buckets} isLive={pools.isLiveToday} upStocks={pools.upStocks} brokenStocks={pools.brokenStocks} downStocks={pools.downStocks} onPickStock={onPickReviewStock} />');
    expect(page).toContain("<LiveCoreLadder pools={pools} date={date} onPickStock={onPickReviewStock} />");
    expect(page).toContain("onDismiss={() => setAuctionDismissed(true)}\n            onPickStock={onPickReviewStock}");
    expect(page).toContain("poolsLoading={pools.loading}\n              onPickStock={onPickReviewStock}");
    // 全览定格区块是独立调用（不走 LiveCoreLadder），同样接线
    expect(page).toContain('poolMode={pools.isLiveToday ? "live" : "archive"}\n              onPickStock={onPickReviewStock}');
  });

  it("home mount effect lands ?view=today&symbol=&name= and clears params", () => {
    expect(home).toContain('params.get("symbol")');
    expect(home).toContain('params.get("name")');
    expect(home).toContain('if (target === "today" && symbolParam) {');
    // 2026-09-18 二轮：date 空串初值下直达入口等总览解析出交易日再装载
    expect(home).toContain("pendingEntryRef.current = { symbol: symbolParam, name: nameParam || symbolParam };");
    expect(home).toContain("if (!entry || !date) return;");
    expect(home).toContain("onPickAuditStock(entry.symbol, entry.name)");
  });

  it("every stock name row is clickable via PickableStockName (no ↗ icon)", () => {
    // 天梯：LiveCoreLadder 只透传 MarketCoreLadder（板块定格已归定格区块，防同屏重复）
    expect((ladder.match(/onPickStock=\{onPickStock\}/g) || []).length).toBe(1);
    expect(digest).toContain('<PickableStockName name={stock.name} tsCode={stock.ts_code} onPickStock={onPickStock} />');
    // 炸板预警：HighRiskList 透传 + 封单衰减行名字可点
    expect(breakPanel).toContain("onPickStock={onPickStock}");
    expect(breakPanel).toContain('<PickableStockName name={row.name} tsCode={row.ts_code} onPickStock={onPickStock} />');
    // 竞价预演：三榜行 + 昨日断板高危行
    expect(auction).toContain('className="font-semibold text-slate-800 dark:text-slate-100 truncate" name={row.name} tsCode={row.code} onPickStock={onPickStock}');
    expect(auction).toContain('className="font-semibold text-slate-800 dark:text-slate-100 truncate" name={stock.name} tsCode={stock.ts_code} onPickStock={onPickStock}');
    // 情绪时间轴：桶钻取名单
    expect(mood).toContain('className="font-semibold text-slate-800 dark:text-slate-100" name={info?.name || stockCode6(sym)} tsCode={sym} onPickStock={onPickStock}');
    // 龙虎榜四处（总览，统一名字可点形态）
    expect((hotMoney.match(/<PickableStockName /g) || []).length).toBe(4);
    // ↗ 图标形态全站退场（仅选股跟踪「代码↗」自实现保留）
    for (const src of [ladder, digest, breakPanel, auction, mood, hotMoney]) {
      expect(src).not.toContain("StockReviewLink");
    }
  });
});
