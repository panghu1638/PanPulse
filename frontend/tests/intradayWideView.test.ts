import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

// 下拉式全览布局（2026-10-12 拍板，回改 9/27 主舞台 tab 模型）：页面 =
// 顶栏 + 纪律卡 + 时间轴 + 吸顶锚点条 + 八模块纵向平铺（整页滚动）+
// 预警窄条。所有模块常驻渲染不互斥——找回 21bc11a 确立的下拉式全览手感。
// tab/图钉/时段驱动自动切换退场，chips=锚点导航+滚动跟随高亮。本文件锁新契约。
// 2026-12-10 用户拍板：多空制衡盘中特别版（balance）紧跟资金分层（curve）常驻。
// 2026-12-11 方案 A 拍板：节奏带（IntradayStateBand）从 /intraday 挂载下线，九锚 → 八锚。
describe("intraday scroll-through panorama (dropdown-style)", () => {
  const page = readFileSync(
    new URL("../components/IntradayRhythmPage.tsx", import.meta.url),
    "utf8",
  );

  it("modules all render unconditionally as stacked full-width sections", () => {
    // 各区块各自独立锚点容器（SECTION_ID_OF 单源），无互斥分支
    // （2026-12-09 瘦身主包补充：副屏精简模式下 4 个深钻区改为 !compactCockpit 条件挂载、
    //  仅天眼保活——这是「精简/全览」视图开关而非舞台互斥；全览态下区块仍全部渲染，
    //  JSX 挂载点与顺序锁不变）
    expect(page).toContain(`id={SECTION_ID_OF.digest}`);
    expect(page).toContain(`id={SECTION_ID_OF.ladder}`);
    // 2026-12-11 方案 A：节奏带锚点与挂载一并下线（文件保留供纯函数单测与回退）
    expect(page).not.toContain(`id={SECTION_ID_OF.band}`);
    expect(page).not.toContain("IntradayStateBand");
    expect(page).toContain(`id={SECTION_ID_OF.curve}`);
    // 2026-12-10 用户拍板：多空制衡盘中特别版独立常驻区块（紧跟资金分层，精简/全览均可见）
    expect(page).toContain(`id={SECTION_ID_OF.balance}`);
    expect(page).toContain(`id={SECTION_ID_OF.sentiment}`);
    expect(page).toContain(`id={SECTION_ID_OF.skyeye}`);
    // 区块顺序=STAGE_TABS 顺序（2026-11-12 用户拍板：资金分层紧跟定格作第二确认层；
    // 2026-12-10 用户拍板：多空制衡盘中特别版紧跟资金分层常驻；
    // 2026-12-11 方案 A：节奏带下线，热力紧跟天眼）
    const order = [
      SECTION_ID_OF_marker(page, "digest"),
      SECTION_ID_OF_marker(page, "curve"),
      SECTION_ID_OF_marker(page, "balance"),
      SECTION_ID_OF_marker(page, "ladder"),
      SECTION_ID_OF_marker(page, "skyeye"),
      SECTION_ID_OF_marker(page, "heatmap"),
      SECTION_ID_OF_marker(page, "sentiment"),
    ];
    expect(order.every((at) => at > -1)).toBe(true);
    expect([...order].sort((a, b) => a - b)).toEqual(order);
    // 每组件挂载一次（无重复）；节奏带零挂载
    expect((page.match(/<LiveCoreLadder\b/g) || []).length).toBe(1);
    expect((page.match(/<IntradayStateBand\b/g) || []).length).toBe(0);
    expect((page.match(/<IntradayTierCurve\b/g) || []).length).toBe(1);
    expect((page.match(/<IntradayBalanceRadar\b/g) || []).length).toBe(1);
    expect((page.match(/<SectorLimitDigest\b/g) || []).length).toBe(1);
    expect((page.match(/<IntradaySentimentPanel\b/g) || []).length).toBe(1);
    expect((page.match(/<SkyeyeFeedPanel\b/g) || []).length).toBe(1);
    // 主舞台互斥模型不得回归：stage 条件渲染/图钉/时段驱动全退场
    expect(page).not.toContain("stage === ");
    expect(page).not.toContain("pinnedStage");
    expect(page).not.toContain("autoStageFor");
    // 旧布局形态也不得回归（两栏/聚焦/右栏切换）
    expect(page).not.toContain("layoutMode");
    expect(page).not.toContain("dual-column");
    expect(page).not.toContain("focus-center");
    expect(page).not.toContain("rightView");
    expect(page).not.toContain("intraday-wide-deck");
  });

  it("anchor chips scroll to sections, active section follows scroll (锚点即达+滚动跟随)", () => {
    // chips 点击=平滑滚到对应区块（不是切换渲染）
    expect(page).toContain("onClick={() => scrollToStage(value)}");
    expect(page).toContain('document.getElementById(SECTION_ID_OF[next])?.scrollIntoView({ behavior: "smooth", block: "start" })');
    // 滚动跟随高亮：IntersectionObserver 驱动 activeSection（jsdom 无 IO 静默跳过）
    expect(page).toContain("new IntersectionObserver(");
    expect(page).toContain('typeof IntersectionObserver === "undefined"');
    expect(page).toContain('aria-current={activeSection === value ? "true" : undefined}');
    // 数字键仍是直滚快捷键（10-17 起换共享 useAnchorNumberKeys，键位=chips 序；2026-12-09
    // 瘦身主包：锚点序提为模块级常量，onNavigate 接管并复用 scrollToStage——精简模式下
    // 按 5-8 先展开深钻区、commit 后再滚，IntersectionObserver 依赖 [compactCockpit] 重观测）
    expect(page).toContain("useAnchorNumberKeys(STAGE_SECTION_IDS, handleAnchorKey)");
    expect(page).toContain("const pendingScrollTargetRef = useRef<StageModule | null>(null);");
  });

  it("sticky anchor bar pinned below header (双粘头：主 header + 吸顶锚点条)", () => {
    expect(page).toContain("sticky top-28");
    expect(page).toContain('<header className="app-header">');
    // 共享 tab 样式单源不漂移（锚点 chips 沿用 ird-tab）；2026-12-10 chip 配套：chips 组可收缩、
    // 组内横向可滚（窄屏不把右侧模式钮/快照时间顶出视口；宽屏渲染零变化）
    expect(page).toContain('className="ird-tabs min-w-0 overflow-x-auto py-1 -my-1"');
    expect(page).toContain('className="ird-tab"');
    // 吸顶条在各区块之前（锚点顺序锁）
    const tabBarAt = page.indexOf("sticky top-28");
    const firstSectionAt = SECTION_ID_OF_marker(page, "digest");
    expect(tabBarAt).toBeGreaterThan(-1);
    expect(tabBarAt).toBeLessThan(firstSectionAt);
    // 吸顶条常驻快照时间（全览下滚到任何区块都看得见）
    expect(page).toContain("快照时间 {latestAt}");
  });

  it("modules scroll with the page — no inner scroll shell (下拉式核心)", () => {
    // 卡片内滚壳禁现：整页自然下拉，滚轮滚的是页面不是卡片内部
    expect(page).not.toContain("overflow-y-auto max-h-");
    expect(page).not.toContain("max-h-[calc(100vh-130px)]");
  });

  it("alert rail: collapsed one-liner with counters, children stay mounted (数据流不断)", () => {
    // 预警窄条常驻：高危/衰减/突变计数 + 抽屉展开；children 恒挂载只折叠
    // （BreakWarningPanel 的 onDecay 上抛、分钟轮询、Tab 标题联动不因折叠断流）
    expect(page).toContain("<AlertRail");
    expect(page).toContain("highRiskCount={highRiskCount}");
    expect(page).toContain("sealDecayCount={sealDecayItems.length}");
    expect(page).toContain("expanded={alertRailOpen}");
    const rail = readFileSync(new URL("../components/intraday/AlertRail.tsx", import.meta.url), "utf8");
    expect(rail).toContain("<div hidden={!expanded}");
    expect(rail).not.toContain("{expanded &&");
  });
});

function SECTION_ID_OF_marker(page: string, mod: string): number {
  return page.indexOf(`id={SECTION_ID_OF.${mod}}`);
}
