/** 数字键直滚共享接线（2026-10-17：三页统一 useAnchorNumberKeys）。 */
import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

const read = (path: string) => readFileSync(new URL(path, import.meta.url), "utf8");

describe("useAnchorNumberKeys 三页接线", () => {
  it("共享 hook：输入框不抢键/修饰键不拦截/键1..N=锚点序/平滑滚动", () => {
    const hook = read("../components/useAnchorNumberKeys.ts");
    expect(hook).toContain("input");
    expect(hook).toContain("textarea");
    expect(hook).toContain("select");
    expect(hook).toContain("altKey");
    expect(hook).toContain("scrollIntoView");
    expect(hook).toContain("smooth");
  });

  it("盘面总览：数字键 1-5 直滚五区（与模块导航 chips 同序；2026-11-04 龙虎榜常驻总览）", () => {
    const nav = read("../components/market-heat/MarketSectionNav.tsx");
    expect(nav).toContain("useAnchorNumberKeys(ANCHOR_IDS)");
    // 五区 id 序 = 键序 = 页面顺序
    const ids = ["market-verdict", "market-leaders", "decision-workbench", "evidence", "hot-money"];
    const positions = ids.map((id) => nav.indexOf(`"${id}"`));
    expect(positions.every((p) => p > -1)).toBe(true);
    expect([...positions].sort((a, b) => a - b)).toEqual(positions);
    expect(nav).toContain('"hot-money"');
    // 落点 CSS 已配 116px 吸顶避让
    const css = read("../app/globals.css");
    expect(css).toMatch(/#market-verdict, #decision-workbench, #evidence[\s\S]{0,300}?scroll-margin-top: 116px/);
  });

  it("盘中页：换用共享 hook，键位表（STAGE_KEYS）退场由 STAGE_TABS 序推导", () => {
    const page = read("../components/IntradayRhythmPage.tsx");
    expect(page).toContain("useAnchorNumberKeys(STAGE_TABS.map(({ value }) => SECTION_ID_OF[value]))");
    expect(page).not.toContain("STAGE_KEYS[e.key]"); // 内联键盘处理退场
  });
});
