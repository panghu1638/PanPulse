import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

// 9/5 拍板两连：①AI 复盘简报全局暂停（前端入口移除，后端 ai_briefing.py
// 保留待恢复——无调度零调用即事实暂停）②回到顶部双形态（整页 fixed +
// 双核右栏容器内嵌），滚动超阈值出现、平滑滚回。
describe("back to top wiring", () => {
  const read = (p: string) => readFileSync(new URL(p, import.meta.url), "utf8");
  const btn = read("../components/BackToTop.tsx");
  const page = read("../app/page.tsx");
  const workspace = read("../components/StockWorkspace.tsx");

  it("renders nothing below threshold and scrolls smooth with passive listener", () => {
    expect(btn).toContain("if (!show) return null");
    expect(btn).toContain("threshold = 400");
    expect(btn).toContain('{ passive: true }');
    expect(btn).toContain('scrollTo({ top: 0, behavior: "smooth" })');
  });

  it("page mounts the window-level floating button covering all views", () => {
    expect(page).toContain("<BackToTop />");
    expect(page).toContain('import BackToTop from "@/components/BackToTop"');
  });

  it("stock workspace no longer mounts the dead container button (A1 fix)", () => {
    // 2026-10-17 联审 A1：右栏 sticky+max-h 内滚壳已于 2026-10-12 拆除，
    // 容器模式按钮 scrollTop 恒 0 永不出现（死功能），删除后由 page.tsx
    // 整页 BackToTop 统一接管。此用例锁定"不得回装死按钮"。
    // 注释里允许提及历史名，但不得再 import 或挂载
    expect(workspace).not.toMatch(/import.*BackToTop/);
    expect(workspace).not.toContain("<BackToTop");
    expect(workspace).not.toContain("rightScrollRef");
    expect(workspace).toContain("xl:col-span-5 self-start");
  });
});

describe("ai briefing paused (frontend entry removed)", () => {
  const read = (p: string) => readFileSync(new URL(p, import.meta.url), "utf8");

  it("workbench and page no longer mount the briefing panel", () => {
    expect(read("../components/DualReviewWorkbench.tsx")).not.toContain("AiBriefingPanel");
    expect(read("../app/page.tsx")).not.toContain("AiBriefingPanel");
  });

  it("frontend api client and briefing styles are gone (no silent revival)", () => {
    expect(read("../lib/api.ts")).not.toContain("getAiBriefing");
    expect(read("../app/globals.css")).not.toContain("ai-briefing-panel");
  });
});
