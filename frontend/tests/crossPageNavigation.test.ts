import { readdirSync, readFileSync, statSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

// 驾驶舱阶段 1（2026-10-02）：跨页零刷新 + 导航收敛。
// ① 文件锁：全站不允许跨页整页刷新（window.location.assign/replace、
//    location.href 赋值、裸 <a href="/…"> 内部锚点）；真正的外部 URL 打开
//    不受此锁约束（外部链接本就应开新页，现有代码用 <a href="https://…">）。
// ② 深链回归：三种深链形态的目标页读取逻辑与发起方构造一致。
// ③ 导航单一事实源：主页渲染 AppNav，不再手抄清单。
const root = fileURLToPath(new URL("..", import.meta.url));

function listSourceFiles(dir: string): string[] {
  const out: string[] = [];
  for (const entry of readdirSync(dir)) {
    if (entry === "node_modules" || entry.startsWith(".next") || entry.startsWith(".")) continue;
    const full = join(dir, entry);
    if (statSync(full).isDirectory()) out.push(...listSourceFiles(full));
    else if (/\.(ts|tsx)$/.test(entry)) out.push(full);
  }
  return out;
}

const sourceFiles = [
  ...listSourceFiles(join(root, "app")),
  ...listSourceFiles(join(root, "components")),
  ...listSourceFiles(join(root, "lib")),
  ...listSourceFiles(join(root, "types")),
];

const read = (p: string) => readFileSync(new URL(p, import.meta.url), "utf8");
const home = read("../app/page.tsx");
const appNav = read("../components/AppNav.tsx");
const intraday = read("../components/IntradayRhythmPage.tsx");
const watch = read("../components/watch/WatchlistMonitorPage.tsx");
const drawer = read("../components/SectorDrilldownDrawer.tsx");
const dash = read("../components/MarketHeatDashboard.tsx");
const newsPanel = read("../components/RealtimeNewsPanel.tsx");
const newsTicker = read("../components/NewsTickerView.tsx");
const reviewNavHook = read("../components/useReviewStockNavigation.ts");

describe("cross-page navigation file lock (no full-page reloads)", () => {
  it("no window.location.assign / replace or location.href assignment anywhere", () => {
    expect(sourceFiles.length).toBeGreaterThan(50);
    for (const file of sourceFiles) {
      const src = readFileSync(file, "utf8");
      const rel = file.replace(`${root}/`, "");
      expect(src, `${rel} 出现 window.location.assign——跨页跳转须用 next/link Link 或 useRouter().push`).not.toMatch(/window\.location\.assign\s*\(/);
      expect(src, `${rel} 出现 window.location.replace——同上`).not.toMatch(/window\.location\.replace\s*\(/);
      expect(src, `${rel} 对 location.href 赋值——同上（读取不受限）`).not.toMatch(/(?:window\.)?location\.href\s*=[^=]/);
    }
  });

  it("internal links use next/link, not plain <a href=\"/…\"> anchors", () => {
    for (const file of sourceFiles) {
      const src = readFileSync(file, "utf8");
      const rel = file.replace(`${root}/`, "");
      // 裸 <a> 内部链接会绕过客户端路由整页刷新；外部 https:// 链接不在此列
      expect(src.match(/<a\b[^>]*href="\//), `${rel} 存在裸内部 <a href="/…">——须改 next/link 的 Link`).toBe(null);
    }
  });
});

describe("review-stock deep link: /?view=today&symbol=&name=", () => {
  it("single shared implementation builds the URL and normalizes the code", () => {
    // PickableStockName 同款归一：ts_code → 6 位码（主页 onPickAuditStock 按 6 位装载）
    expect(reviewNavHook).toContain('symbol.split(".")[0]');
    expect(reviewNavHook).toContain('new URLSearchParams({ view: "today", symbol: code, name })');
    expect(reviewNavHook).toContain("router.push(`/?${params.toString()}`)");
  });

  it("all three jump sites consume the shared hook (intraday / watch / linkage drawer)", () => {
    expect(intraday).toContain("const onPickReviewStock = useNavigateToReviewStock();");
    expect(watch).toContain("useNavigateToReviewStock");
    expect(drawer).toContain("useNavigateToReviewStock");
  });

  it("home lands the params once on mount and clears them", () => {
    expect(home).toContain('params.get("view")');
    expect(home).toContain('params.get("symbol")');
    expect(home).toContain('params.get("name")');
    expect(home).toContain('if (target === "today" && symbolParam) {');
    expect(home).toContain("pendingEntryRef.current = { symbol: symbolParam, name: nameParam || symbolParam };");
    expect(home).toContain("window.history.replaceState(null");
  });
});

describe("sector drill deep link: /?sector=&family=#decision-workbench", () => {
  it("intraday band drill keeps the deep-link shape with client-side push", () => {
    expect(intraday).toContain("router.push(`/?${params.toString()}#decision-workbench`)");
    expect(intraday).toContain('new URLSearchParams({ sector })');
    expect(intraday).toContain('params.set("family", family)');
  });

  it("home reads sector/family on mount and the dashboard applies the selection", () => {
    expect(home).toContain('new URLSearchParams(window.location.search).get("sector")');
    expect(home).toContain('new URLSearchParams(window.location.search).get("family")');
    expect(home).toContain("initialSelectedSector={drilledSector} initialSelectedFamily={drilledFamily}");
    // 运行时下钻（同页板块片）与挂载深链共用同一落点：prop 变化同步进 selectedSector
    expect(dash).toContain("setSelectedSector(initialSelectedSector);");
  });

  it("hash anchor landing stays wired through the deferred hash scroll", () => {
    expect(dash).toContain("useDeferredHashScroll(Boolean(data), MARKET_PAGE_ANCHORS)");
    expect(dash).toContain('"decision-workbench"');
  });

  it("news board chips (home-internal) drill in-page via callback, not URL round-trip", () => {
    // 主页内组件→主页：客户端导航不重挂载、挂载期读参不会重跑，必须走回调 state
    expect(newsTicker).toContain("onPickSector?.(hit.sector, hit.family)");
    expect(newsPanel).toContain("onPickSector?.(hit.sector, hit.family)");
    expect(newsPanel).toContain("onPickSector={onPickSector}");
    expect(home).toContain("<RealtimeNewsPanel onPickStock={onPickNewsStock} onPickSector={onPickNewsSector} />");
    expect(home).toContain("const onPickNewsSector = (sector: string, family?: string | null) => {");
    expect(home).toContain("setDrilledSector(sector);");
    expect(home).toContain('navigateToPageAnchor("decision-workbench");');
  });
});

describe("/linkage entries（2026-11-03 退役收编）", () => {
  it("/linkage 前端零入口：导航无项、总览无链接，旧路由重定向兜底", () => {
    // 2026-11-03 用户拍板全退役：三件套收编总览 LinkageDrillPanel，
    // 盘面层不迁（总览大盘判词覆盖）；AppNav 不再有 linkage 项。
    expect(watch).not.toMatch(/<Link\b[\s\S]*?href="\/linkage"/);
    expect(dash).not.toContain('className="linkage-entry-link"');
    expect(dash).not.toContain('href="/linkage"');
    expect(appNav).not.toContain('/linkage');
    expect(appNav).not.toContain('联动雷达');
  });
});

describe("navigation single source of truth", () => {
  it("home renders AppNav instead of a hand-written nav list", () => {
    expect(home).toContain('<AppNav active={appView} onNavigate={changeAppView} variant="dark" />');
    expect(home).not.toContain('className="primary-nav"');
    expect(home).not.toContain('className="nav-link"');
    // 手抄清单退场：七个板块文案不再以导航条目形态出现在主页（联动雷达已退役）
    for (const label of ["盘面总览", "盘中节奏", "盘中盯单", "个股复盘", "选股跟踪", "打新底仓", "财经快讯"]) {
      expect(home.match(new RegExp(`>${label}</(button|a|Link)`)), `主页不应再手抄导航条目「${label}」`).toBe(null);
    }
  });

  it("AppNav remains the only nav definition with the seven sections（/linkage 退役）", () => {
    for (const [key, label] of [
      ["market", "盘面总览"],
      ["intraday", "盘中节奏"],
      ["watch", "盘中盯单"],
      ["today", "个股复盘"],
      ["screener", "选股跟踪"],
      ["dxc", "打新底仓"],
      ["news", "财经快讯"],
    ] as const) {
      expect(appNav).toContain(`key: "${key}"`);
      expect(appNav).toContain(`label: "${label}"`);
    }
    // onNavigate 只收主页五视图键（changeAppView 可直接传入，无需适配层）
    expect(appNav).toContain("export type AppNavMainView");
  });
});
