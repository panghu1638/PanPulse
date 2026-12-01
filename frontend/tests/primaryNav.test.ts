import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

// 主导航三修（9/6 用户报告）：
// ①同视图再点（盘面总览里点盘面总览）= 平滑回顶部（大盘判词/各视图头部）
// ②跨页落地：/?view=today|screener|news 挂载时切视图并清参（不走 useState 初始值防 hydration 错配）
// ③独立路由页挂统一主导航，盘中节奏为当前态
describe("primary nav same-view & cross-page", () => {
  const page = readFileSync(new URL("../app/page.tsx", import.meta.url), "utf8");
  const intraday = readFileSync(new URL("../components/IntradayRhythmPage.tsx", import.meta.url), "utf8");
  const appNav = readFileSync(new URL("../components/AppNav.tsx", import.meta.url), "utf8");

  it("clicking the current view button scrolls back to top instead of no-op", () => {
    expect(page).toContain("if (nextView === appView) {");
    expect(page).toContain('window.scrollTo({ top: 0, behavior: "smooth" });');
  });

  it("landing with ?view= switches once on mount and cleans the param", () => {
    expect(page).toContain('const params = new URLSearchParams(window.location.search);');
    expect(page).toContain('params.get("view")');
    expect(page).toContain("window.history.replaceState(null");
    expect(page).toContain('target === "today" || target === "screener" || target === "hotmoney" || target === "news" || target === "market"');
  });

  it("intraday page mounts the unified seven-entry nav with itself as current", () => {
    expect(intraday).toContain('<AppNav active="intraday" variant="dark" />');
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
    expect(appNav).toContain('aria-current={isActive ? "page" : undefined}');
    // 旧单链接已升级，ArrowLeft 不再引用
    expect(intraday).not.toContain("ArrowLeft");
  });
});
