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

  it("盘面总览：数字键 1-5 直滚五区（与模块导航 chips 同序；2026-12-09 Wave 2 驾驶舱重排）", () => {
    const nav = read("../components/market-heat/MarketSectionNav.tsx");
    expect(nav).toContain("useAnchorNumberKeys(ANCHOR_IDS)");
    // 五区 id 序 = 键序 = 页面顺序（01 战术HUD → 02 终端工作区 → 梯队图谱Tab → 03 证据 → 龙虎榜）
    const ids = ["market-verdict", "decision-workbench", "market-leaders", "evidence", "hot-money"];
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
    // 2026-12-09 瘦身主包：锚点 id 序提为模块级稳定常量 STAGE_SECTION_IDS（不再在 render 里
    // 每帧 .map 新建数组导致 keydown 监听逐帧重绑），并由 handleAnchorKey 接管导航——
    // 复用 scrollToStage，精简模式下数字键 4-8 先自动展开深钻区、commit 后再滚到位
    expect(page).toContain("const STAGE_SECTION_IDS = STAGE_TABS.map(({ value }) => SECTION_ID_OF[value]);");
    expect(page).toContain("useAnchorNumberKeys(STAGE_SECTION_IDS, handleAnchorKey)");
    expect(page).not.toContain("useAnchorNumberKeys(STAGE_TABS.map("); // render 内每帧新建数组退场
    expect(page).not.toContain("STAGE_KEYS[e.key]"); // 内联键盘处理退场
  });
});
