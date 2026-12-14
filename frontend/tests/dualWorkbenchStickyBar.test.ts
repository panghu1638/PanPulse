import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

// 2026-12-09 拍板（Wave 1 三段流水线终端重构）：
// 顶部升级为单行紧凑 ReviewDisciplineHud（复用盘面总览同源 entryGate + Fail-Closed 红线 + 备忘/自检轻抽屉），
// 撤除旧版重复挂载的 MarketCommandPanel / DailyDecisionBriefing；
// 主体改左常驻待审队列（ReviewPool sidebar）+ 右流式 StockWorkspace（中图表证据 + 右纪律外骨骼与分层极速表单，整页自然滚动无内滚壳）。
describe("review workbench three-stage terminal geometry (2026-12-09)", () => {
  it("discipline HUD stacks below sticky app header (z-40 < z-50), never covering primary nav", () => {
    const css = readFileSync(new URL("../app/globals.css", import.meta.url), "utf8");
    expect(css).toContain("@apply sticky top-0 z-50 border-b border-black/20");
    expect(css).toContain(".app-header { position: static; }");
    expect(css).toContain(".rv-hud {");
    expect(css).toContain("z-index: 40;");
    expect(css).toContain(".rv-hud { top: 65px; }");
    expect(css).toContain(".rv-terminal-shell {");
  });

  it("mounts ReviewDisciplineHud + ReviewPool sidebar + StockWorkspace, without duplicate overview panels", () => {
    const workbench = readFileSync(
      new URL("../components/DualReviewWorkbench.tsx", import.meta.url),
      "utf8",
    );
    expect(workbench).toContain("<ReviewDisciplineHud");
    expect(workbench).toContain("<ReviewPool");
    expect(workbench).toContain('variant="sidebar"');
    expect(workbench).toContain("<StockWorkspace");
    expect(workbench).toContain("rv-terminal-shell");
    // 不再重复挂载旧版大盘总览面板与冲突自造闸门
    expect(workbench).not.toContain("<MarketCommandPanel");
    expect(workbench).not.toContain("<DailyDecisionBriefing");
    // 仍不使用旧双核 12 列互斥布局
    for (const gone of ["layoutMode", "leftView", "marketGateExpanded", "xl:grid-cols-12", "col-span-4", "col-span-8"]) {
      expect(workbench).not.toContain(gone);
    }
  });

  it("stock workspace right column scrolls with the page — no inner scroll shell", () => {
    const workspace = readFileSync(
      new URL("../components/StockWorkspace.tsx", import.meta.url),
      "utf8",
    );
    expect(workspace).not.toContain("xl:sticky xl:top-[125px]");
    expect(workspace).not.toContain("max-h-[calc(100vh-9rem)]");
  });
});
