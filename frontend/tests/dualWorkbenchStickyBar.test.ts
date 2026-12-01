import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

// 下拉式全览（2026-10-12 拍板回改 9/4 双核分栏，复刻 2895488 前的下拉式）：
// 市场/决策/候选/个股四段全宽纵向平铺整页滚动，review-anchor-nav 锚点导航
// 吸顶直达。视图切换（全景/简报/候选池/门禁）与布局模式（双核/个股/决策）
// 随双核分栏退场。本文件锁锚点导航几何与四段常驻契约。
describe("review workbench scroll-through anchors", () => {
  it("anchor nav stacks below the sticky app header, never covering the primary nav", () => {
    const css = readFileSync(new URL("../app/globals.css", import.meta.url), "utf8");
    // 锚点导航贴 header(65px) 之下，z-40 低于 header 的 z-50（9/6 三级堆叠教训）
    expect(css).toContain("md:top-[65px] z-40");
    expect(css).toContain("@apply sticky top-0 z-50 border-b border-black/20");
    expect(css).toContain(".app-header { position: static; }");
    // 四区块锚点滚动留白=header(65)+导航(48)之和
    expect(css).toContain("#market-gate, #decision-brief, #review-pool, #stock-workspace { scroll-margin-top: 128px; }");
    // 深色模式锚点导航背景适配
    expect(css).toContain(".dark .review-anchor-nav");
  });

  it("four sections render unconditionally stacked full-width, nav anchors match", () => {
    const workbench = readFileSync(
      new URL("../components/DualReviewWorkbench.tsx", import.meta.url),
      "utf8",
    );
    // 锚点导航四链与区块 id 一一对应
    for (const anchor of ['href="#market-gate"', 'href="#decision-brief"', 'href="#review-pool"', 'href="#stock-workspace"']) {
      expect(workbench).toContain(anchor);
    }
    // 四区块按 市场→决策→候选→个股 纵向顺序平铺（顺序锁）
    const order = ["market-gate", "decision-brief", "review-pool", "stock-workspace"];
    const at = order.map((id) => workbench.indexOf(`id="${id}"`));
    expect(at.every((pos) => pos > -1)).toBe(true);
    expect([...at].sort((a, b) => a - b)).toEqual(at);
    // 双核分栏与视图切换不得回归：无互斥条件渲染、无分栏栅格
    for (const gone of ["layoutMode", "leftView", "marketGateExpanded", "xl:grid-cols-12", "col-span-4", "col-span-8"]) {
      expect(workbench).not.toContain(gone);
    }
    // 风险速览常驻锚点导航（持仓/未设防守）
    expect(workbench).toContain("只未设防守价");
  });

  it("stock workspace scrolls with the page — no inner scroll shell (下拉式核心)", () => {
    const workspace = readFileSync(
      new URL("../components/StockWorkspace.tsx", import.meta.url),
      "utf8",
    );
    // 双核时代右栏 sticky+max-h 内滚壳退场：滚轮滚整页
    expect(workspace).not.toContain("xl:sticky xl:top-[125px]");
    expect(workspace).not.toContain("max-h-[calc(100vh-9rem)]");
  });
});
