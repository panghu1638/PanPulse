import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

// 各视图工具条吸顶（9/6 拍板全视图统一）：与双核控制栏同款——贴主导航
// header(65px,z-50) 之下、z-40、毛玻璃底；手机断点 header 是 static 故回 top:0。
// 覆盖：盘面总览模块导航(既有 sticky 只差 1px 对齐)/财经快讯工具条(+修
// overflow:hidden sticky 杀手与左轨被盖 bug)/选股跟踪筛选条/复盘库标题条。
describe("all views sticky toolbar", () => {
  const raw = readFileSync(new URL("../app/globals.css", import.meta.url), "utf8");
  const css = raw.replace(/\r\n/g, "\n");

  it("market section nav aligns exactly under the 65px header", () => {
    expect(css).toContain(".market-section-nav {\n  position: sticky;\n  top: 65px;\n  z-index: 30;");
  });

  it("news view keeps its internal-scroll model: head lives above the scrolling stage", () => {
    // news-stage 是 overflow-y:auto 内滚容器（body 不滚），工具条在 stage 外天然常驻，
    // 无需吸顶；panel 的 overflow:hidden 保留（sticky 让路不再需要，别再为快讯加 sticky）
    expect(css).toMatch(/\.news-stage \{[^}]*overflow-y: auto;/);
    expect(css).toMatch(/\.realtime-news-panel \{[^}]*overflow: hidden;/);
    expect(css).not.toMatch(/\.realtime-news-head \{[^}]*position: sticky/);
  });

  it("screener picks panel head and library titlebar stick too", () => {
    expect(css).toMatch(/\.stk-panel-picks \.stk-panel-head \{[^}]*position: sticky;\s*top: 65px;/);
    expect(css).toMatch(/\.library-titlebar \{[^}]*position: sticky;\s*top: 65px;/);
  });

  it("mobile breakpoint drops every toolbar back to top:0 (header is static there)", () => {
    // 直接锁定吸顶集中段的手机回退块（快讯无吸顶故不在列）
    const block = css.slice(css.indexOf("手机断点 header 是 static"));
    expect(block).toContain(".market-section-nav");
    expect(block.slice(0, 400)).toContain(".stk-panel-picks .stk-panel-head");
    expect(block.slice(0, 400)).toContain(".library-titlebar");
    expect(block.slice(0, 400)).not.toContain(".realtime-news-head");
  });
});
