import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

const read = (path: string) =>
  readFileSync(fileURLToPath(new URL(path, import.meta.url)), "utf8");

const home = read("../app/page.tsx");
const intraday = read("../components/IntradayRhythmPage.tsx");
const watch = read("../components/watch/WatchlistMonitorPage.tsx");
const css = read("../app/globals.css");

describe("全局主导航统一落位", () => {
  it("三个承载页使用同一个 header-inner 网格，导航固定在右侧（/linkage 已退役重定向）", () => {
    expect(home).toContain('className="app-shell header-inner"');
    expect(intraday).toContain('className="app-shell header-inner intraday-page-header"');
    expect(watch).toContain('className="app-shell header-inner intraday-page-header"');
    expect(css).toMatch(/\.header-inner\s*\{[^}]*@apply[^;}]*\bgrid\b/s);
    expect(css).toMatch(/\.header-inner\s*\{[^}]*grid-template-columns:\s*minmax\(0,\s*1fr\)\s+max-content;/s);
  });

  it("所有页面使用同一深色导航形态，避免条目宽度和坐标漂移", () => {
    expect(home).toContain('<AppNav active={appView} onNavigate={changeAppView} variant="dark" />');
    expect(intraday).toContain('<AppNav active="intraday" variant="dark" />');
    expect(watch).toContain('<AppNav active="watch" variant="dark" />');
    expect(css).toMatch(/\.primary-nav\s*\{[^}]*@apply[^;}]*\bflex-nowrap\b/s);
  });

  it("复盘工具栏独占第二行，不参与主导航横向布局", () => {
    expect(css).toMatch(/\.header-tools\s*\{[^}]*grid-column:\s*1\s*\/\s*-1;/s);
  });

  it("盯单页不再把 AppNav 包进第二层 nav", () => {
    expect(watch).not.toContain('className="primary-nav" aria-label="盘中盯单导航"');
  });
});
