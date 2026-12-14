import { existsSync, readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

const routeUrl = new URL("../app/intraday/page.tsx", import.meta.url);
const pageUrl = new URL("../components/IntradayRhythmPage.tsx", import.meta.url);
const navUrl = new URL("../components/market-heat/MarketSectionNav.tsx", import.meta.url);
const workspaceUrl = new URL("../app/page.tsx", import.meta.url);
const appNavUrl = new URL("../components/AppNav.tsx", import.meta.url);
const bandUrl = new URL("../components/intraday/IntradayStateBand.tsx", import.meta.url);
const globalsUrl = new URL("../app/globals.css", import.meta.url);

describe("standalone intraday rhythm page", () => {
  it("keeps the dedicated route in global navigation without duplicating it among page anchors", () => {
    expect(existsSync(routeUrl)).toBe(true);
    const nav = readFileSync(navUrl, "utf8");
    const workspace = readFileSync(workspaceUrl, "utf8");
    const appNav = readFileSync(appNavUrl, "utf8");
    // 主导航不带复盘日期（2026-09-17 实报推翻 9/6 旧设计：复盘日停在昨日时，
    // 主导航一点就进昨日定格视图且显式历史不自动翻页——主导航语义=去看实时。
    // 历史上下文入口原由总览的盘中节奏入口卡按快照日期自带；该卡已随
    // 2026-10-11 总览精简（R4）卸载，历史回放走盘中页自身日期控件。
    // 2026-10-02 导航收敛：主页手抄清单退场改渲染 AppNav，盘中节奏条目
    // 单一事实源在 AppNav.NAV_ITEMS
    expect(appNav).toContain('href: "/intraday"');
    expect(appNav).toContain('label: "盘中节奏"');
    expect(workspace).toContain("<AppNav ");
    expect(workspace).not.toContain("/intraday?date=${date}");
    expect(nav).not.toContain("/intraday");
    expect(nav).not.toContain("盘中节奏");
  });

  it("loads only the intraday monitor on its first screen", () => {
    expect(existsSync(pageUrl)).toBe(true);
    const source = readFileSync(pageUrl, "utf8");
    expect(source).toContain("getIntradayState(requestedDate)");
    expect(source).not.toContain("getMarketOverview");
    expect(source).not.toContain("MarketHeatDashboard");
  });

  it("rejects a stale date for today's weekday session", () => {
    const source = readFileSync(pageUrl, "utf8");
    expect(source).toContain("isStaleCurrentSessionResponse");
    expect(source).toContain("result.trade_date");
    expect(source).toContain("今日盘中数据尚未就绪");
  });

  it("refreshes independently and while the page becomes visible", () => {
    // 2026-08-30 轮询守卫收口 useIntradayMinutePolling：页面只接线，interval
    // 与 visibilitychange 在 hook 里（页面级轮询带 refreshOnVisible 立即补拉）
    const source = readFileSync(pageUrl, "utf8");
    const hook = readFileSync(new URL("../components/useIntradayMinutePolling.ts", import.meta.url), "utf8");
    expect(source).toContain("useIntradayMinutePolling(refreshCurrentSession");
    expect(source).toContain("refreshOnVisible: true");
    expect(source).toContain("void load(date)");
    expect(hook).toContain("window.setInterval");
    expect(hook).toContain('document.addEventListener("visibilitychange"');
  });

  it("fetches limit pools once at page level and shares them across panels", () => {
    // 2026-08-30 池单源化：情绪面板不再自拉当日 up/broken 池，也不再自建轮询
    // 2026-12-09 瘦身主包：右栏「题材聚集·接力对照」下线，原唯一保留的 getMarketLimitPool
    // （题材接力昨日对照基准）随之退场——情绪面板零池请求，页面也不再传 sharedPrevPool
    const source = readFileSync(pageUrl, "utf8");
    const sentiment = readFileSync(new URL("../components/intraday/IntradaySentimentPanel.tsx", import.meta.url), "utf8");
    expect(source).toContain("useLiveLimitPools(date, todayIsTradingDay)");
    expect(source).toContain("<IntradaySentimentPanel date={date} pools={pools} />");
    expect(source).not.toContain("sharedPrevPool={");
    expect(source).toContain("<LiveCoreLadder pools={pools} date={date} onPickStock={onPickReviewStock} />");
    expect(sentiment).not.toContain("getMarketLimitPool("); // 调用点绝迹（头注释可提及）
    expect(sentiment).not.toContain("window.setInterval");
  });

  it("uses one page heading and the checkpoint label while loading", () => {
    const page = readFileSync(pageUrl, "utf8");
    const band = readFileSync(bandUrl, "utf8");
    // 9/3 定格重构后：h1 带样式类，品牌类换为主标题文案
    expect(page.match(/<h1[\s>]/g)).toHaveLength(1);
    expect(page).toContain("板块涨停定格 · 盘中主战场");
    expect(band).toContain('data?.timeline_mode || "checkpoints"');
  });

  it("does not render no-op sector buttons on the standalone page", () => {
    const band = readFileSync(bandUrl, "utf8");
    expect(band).toContain("function SectorControl");
    expect(band).toContain("if (!onSelect)");
    expect(band).toContain('className={`${className} is-static`}');
  });

  it("stacks the dynamic flow ranking inside the single mobile column", () => {
    const css = readFileSync(globalsUrl, "utf8");
    expect(css).toContain(".intraday-dynamic-ranking { grid-column: 1; grid-template-columns: 1fr; }");
  });

  it("labels subgroup flow as reflow or retreat instead of only showing money", () => {
    const band = readFileSync(bandUrl, "utf8");
    const css = readFileSync(globalsUrl, "utf8");

    expect(band).toContain("subgroupFlowStatus");
    expect(band).toContain("回流");
    expect(css).toContain(".intraday-camp-subgroup-state");
    expect(css).toContain(".intraday-camp-subgroup-state.is-reflow");
  });
});
