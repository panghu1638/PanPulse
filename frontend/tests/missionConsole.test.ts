import { readFileSync } from "node:fs";
import { createElement, type ReactNode } from "react";
import { act, create, type ReactTestInstance, type ReactTestRenderer } from "react-test-renderer";
import { afterEach, describe, expect, it, vi } from "vitest";

import AlertRail from "@/components/intraday/AlertRail";
import ConsoleHeaderStrip from "@/components/intraday/ConsoleHeaderStrip";
import type { LiveLimitPools } from "@/components/intraday/LiveCoreLadder";
import type { RhythmAlertEvent } from "@/components/intraday/rhythmAlerts";

/* 作战一屏驾驶舱（03 作战一屏阶段 3，2026-10-02）：
 * - ConsoleHeaderStrip 常驻条渲染（指数/情绪门/预警轨；2026-11-12 三池
 *   当前值与天梯顶栏重复，归顶栏胶囊唯一展示）；
 * - AlertRail 常驻化：当轮告警全部内联可见，不藏在抽屉展开里；
 * - 盯单右栏退场（2026-10-13 联审）：盘中页不再渲染 WatchRail，自选盯单
 *   走顶部导航 /watch 独立页；退场锁（页面无渲染/CSS 无 mission-rail/孤 key 清理）；
 * - 接线/渲染纪律/响应式 CSS 文件锁（iPad 宽度零横向溢出）。 */

/* ---------------- 渲染基建 ---------------- */

let renderer: ReactTestRenderer | null = null;

afterEach(async () => {
  if (renderer) await act(async () => renderer!.unmount());
  renderer = null;
  vi.clearAllMocks();
});

function html(): string {
  return renderer ? JSON.stringify(renderer.toJSON()) : "";
}

/** 拼接渲染树全部文本节点（JSX 插值断点会产生相邻文本子节点，
 *  toJSON 里是分段字符串——语义文案用本函数断言） */
function textOf(node: ReactTestInstance | ReactTestRenderer): string {
  const root = "root" in node ? node.root : node;
  const parts: string[] = [];
  const walk = (n: ReactTestInstance) => {
    const children = n.children ?? [];
    for (const child of children) {
      if (typeof child === "string") parts.push(child);
      else if (child && typeof child === "object") walk(child as ReactTestInstance);
    }
  };
  for (const child of root.children ?? []) {
    if (typeof child === "string") parts.push(child);
    else if (child && typeof child === "object") walk(child as ReactTestInstance);
  }
  return parts.join("");
}

function poolsFixture(overrides: Partial<LiveLimitPools> = {}): LiveLimitPools {
  return {
    upStocks: [
      { symbol: "600001.SH", name: "甲", streak: 5 },
      { symbol: "600002.SH", name: "乙", streak: 2 },
    ] as LiveLimitPools["upStocks"],
    downStocks: [{ symbol: "600003.SH", name: "丙", streak: 1 }] as LiveLimitPools["downStocks"],
    brokenStocks: [{ symbol: "600004.SH", name: "丁", streak: 3 }] as LiveLimitPools["brokenStocks"],
    upTotal: 42,
    downTotal: 3,
    brokenTotal: 7,
    snapshots: null,
    poolTradeDate: "2026-10-02",
    prevTradeDate: "2026-09-30",
    fetchedAt: "10:30",
    loading: false,
    error: "",
    isLiveToday: true,
    currentBucket: null,
    ...overrides,
  };
}

async function mountStrip(pools: LiveLimitPools, alertRail: ReactNode) {
  await act(async () => {
    renderer = create(createElement(ConsoleHeaderStrip, {
      pools,
      indexTrends: createElement("div", null, "指数分时占位"),
      alertRail,
    }));
  });
  return renderer;
}

/* ---------------- 常驻条渲染 ---------------- */

describe("ConsoleHeaderStrip 常驻条", () => {
  it("环境条一屏可见：指数条/情绪门/预警轨；三池当前值不重复", async () => {
    await mountStrip(poolsFixture(), createElement("div", null, "预警轨占位"));
    const text = textOf(renderer!);
    expect(text).toContain("指数分时占位");
    expect(text).toContain("情绪门");
    expect(text).toContain("预警轨占位");
    expect(text).not.toContain("涨停");
    expect(text).not.toContain("炸板");
    expect(text).not.toContain("跌停");
    expect(text).not.toContain("42");
    expect(text).not.toContain("7");
    expect(text).not.toContain("3");
  });

  it("情绪门与盘中情绪面板同口径：池≥40 开 / 高度≥4 开 / 双缺闭", async () => {
    // 池 42 ≥40 → 开
    await mountStrip(poolsFixture(), null);
    expect(textOf(renderer!)).toContain("情绪门开");

    // 池 12、最高板 5 ≥4 → 开（高度补门）
    await act(async () => { renderer!.unmount(); });
    const byHeight = poolsFixture({
      upTotal: 12,
      upStocks: [{ symbol: "600001.SH", name: "甲", streak: 5 }] as LiveLimitPools["upStocks"],
    });
    await mountStrip(byHeight, null);
    expect(textOf(renderer!)).toContain("情绪门开");

    // 池 12、最高板 3 → 闭
    await act(async () => { renderer!.unmount(); });
    const closed = poolsFixture({
      upTotal: 12,
      upStocks: [{ symbol: "600001.SH", name: "甲", streak: 3 }] as LiveLimitPools["upStocks"],
    });
    await mountStrip(closed, null);
    expect(textOf(renderer!)).toContain("情绪门闭");
  });

  it("常驻条零渲染期读钟：组件不读 dayjs/Date，数据全经 props", () => {
    const source = readFileSync(
      new URL("../components/intraday/ConsoleHeaderStrip.tsx", import.meta.url),
      "utf8",
    );
    expect(source).not.toContain("dayjs");
    expect(source).not.toContain("new Date");
    expect(source).not.toContain("Date.now");
    // 情绪门单源：与情绪面板共用同一纯函数，不复制 40/4 阈值字面量
    expect(source).toContain("sentimentGateOpen(live)");
    expect(source).not.toMatch(/pool\s*>=\s*40/);
  });
});

/* ---------------- AlertRail 常驻化 ---------------- */

describe("AlertRail 常驻化（告警不藏在展开里）", () => {
  const alerts: RhythmAlertEvent[] = [
    { kind: "break-surge", title: "5分钟内新炸3家", symbols: ["600001"] },
    { kind: "high-board-broken", title: "高标炸板：某某某", symbols: ["600002"] },
  ];

  it("折叠态当轮告警全部内联可见（不再只透最新一条）", async () => {
    await act(async () => {
      renderer = create(createElement(AlertRail, {
        highRiskCount: 2,
        alerts,
        sealDecayCount: 1,
        expanded: false,
        live: true,
        onToggle: () => {},
      } as never, createElement("div", null, "drawer-content")));
    });
    const text = textOf(renderer!);
    expect(text).toContain("5分钟内新炸3家");
    expect(text).toContain("高标炸板：某某某");
    expect(text).toContain("高危 2");
    expect(text).toContain("封单衰减 1");
    // 折叠态全量抽屉隐藏（children 恒挂载只折叠视图）
    expect(html()).toContain("\"hidden\":true");
  });

  it("内联告警截断上限：超量事件只显示前 3 条，其余进抽屉", async () => {
    const many: RhythmAlertEvent[] = [1, 2, 3, 4, 5].map((i) => ({
      kind: "break-surge" as const,
      title: `告警${i}号`,
      symbols: [],
    }));
    await act(async () => {
      renderer = create(createElement(AlertRail, {
        highRiskCount: 0,
        alerts: many,
        sealDecayCount: 0,
        expanded: false,
        live: true,
        onToggle: () => {},
      } as never, createElement("div", null, "drawer")));
    });
    const titles = renderer!.root.findAll((node) =>
      typeof node.props.children === "string" && /^告警\d号$/.test(node.props.children));
    expect(titles).toHaveLength(3);
  });

  it("抽屉行为保留：expanded 控制全量内容显隐（恒挂载不卸载）", async () => {
    await act(async () => {
      renderer = create(createElement(AlertRail, {
        highRiskCount: 0,
        alerts: [],
        sealDecayCount: 0,
        expanded: true,
        live: true,
        onToggle: () => {},
      } as never, createElement("div", null, "RoundChangeDigest-全量")));
    });
    expect(html()).toContain("RoundChangeDigest-全量");
  });
});

/* ---------------- 接线与渲染纪律（文件锁） ---------------- */

describe("驾驶舱接线与渲染纪律", () => {
  const read = (p: string) => readFileSync(new URL(p, import.meta.url), "utf8");
  const page = read("../components/IntradayRhythmPage.tsx");
  const watchPage = read("../components/watch/WatchlistMonitorPage.tsx");
  const hook = read("../components/watch/useWatchSnapshot.ts");
  const polling = read("../components/useIntradayMinutePolling.ts");
  const css = read("../app/globals.css");
  const watchRoute = read("../app/watch/page.tsx");

  it("盘中页接线：常驻条挂顶栏下方（main 第一格）；盯单右栏退场（2026-10-13 联审）", () => {
    expect(page).toContain("<ConsoleHeaderStrip");
    expect(page).not.toContain("WatchRail");   // import 与渲染一并退场
    // 常驻条在 main 的 error 提示之后、纪律卡之前（顶栏下方第一行）
    const stripAt = page.indexOf("<ConsoleHeaderStrip");
    const disciplineAt = page.indexOf("<IntradayDisciplineCard");
    expect(stripAt).toBeGreaterThan(-1);
    expect(stripAt).toBeLessThan(disciplineAt);
    // 下拉式全览六区块锚点原样（2026-10-12 布局拍板；scroll-mt-28=吸顶条
    // 高度，2026-10-09 tab 条吸顶拍板沿用）
    expect(page).toContain(`id={SECTION_ID_OF.digest}`);
    expect(page).toContain('className="ird-card w-full scroll-mt-40"');
  });

  it("指数条与预警轨以节点槽注入常驻条（接线与展开状态留页面）", () => {
    expect(page).toContain("<IndexTrendsStrip date={date} todayIsTradingDay={todayIsTradingDay} />");
    expect(page).toContain("<AlertRail");
    expect(page).toContain("highRiskCount={highRiskCount}");
    expect(page).toContain("sealDecayCount={sealDecayItems.length}");
    expect(page).toContain("expanded={alertRailOpen}");
  });

  it("/watch 行为零变化：路由与共享件消费形态", () => {
    expect(watchRoute).toContain("<WatchlistMonitorPage />");
    expect(watchPage).toContain("useWatchSnapshot()");
    expect(watchPage).toContain("<WatchTable");
    expect(watchPage).toContain("sortWatchRows(snapshot?.stocks ?? [], sortKey, sortDir)");
    // 写闸语义不变：移出按钮与判定仍在本页
    expect(watchPage).toContain("const [removingCode, setRemovingCode]");
  });

  it("轮询单源：闸门口径单函数，共享轮询语义注释在场", () => {
    expect(hook).toContain("WATCH_POLL_INTERVAL_MS = 10_000");
    expect(hook).toContain("intradayPollingTickAllowed");
    // store 引用计数语义注释在场（共享/互斥语义说明）
    expect(hook).toContain("第一个挂载的消费方启动**唯一**一条 10s interval");
    // 闸门纯函数单定义（hook 与 store 共用，不复制三道闸）
    expect(polling).toContain("export function intradayPollingTickAllowed");
    expect(polling).toContain("60 * 1000");
  });


  it("响应式 CSS：盯单右栏规则整体退场，常驻条样式在岗", () => {
    // 右栏退场（2026-10-13 联审）：让位/收起分支与全部 rail 专属规则清零
    expect(css).not.toContain("mission-rail");
    expect(css).not.toContain("watch-rail-collapsed");
    expect(css).not.toContain("mission-console-main { padding-right");
    // 常驻条样式落地
    expect(css).toContain(".console-header-strip");
    expect(css).toContain(".chs-gate-pill");
    expect(css).toContain(".alert-rail-inline");
  });
});

/* ---------------- 防溢出 + 紧凑化（2026-10-13 联审，用户实况修复） ---------------- */

describe("常驻条防溢出与盯单右栏退场（2026-10-13 联审）", () => {
  const css = readFileSync(new URL("../app/globals.css", import.meta.url), "utf8");
  const pageSrc = readFileSync(new URL("../components/IntradayRhythmPage.tsx", import.meta.url), "utf8");

  it("① chs-row 防溢出：情绪门列 max-content 锁死 + 行内 overflow:hidden 双保险", () => {
    expect(css).toMatch(/\.chs-row\s*{[\s\S]*?grid-template-columns:\s*minmax\(0,\s*1\.6fr\)\s+max-content;/s);
    const rowBlock = css.match(/\.chs-row\s*{[\s\S]*?}/)?.[0] ?? "";
    expect(rowBlock).toContain("overflow: hidden");
    expect(css).not.toContain("minmax(112px, auto)");   // 旧弹性列绝迹
  });

  it("② 盯单右栏整体退场：页面无 WatchRail 渲染/import，孤 key 挂载即清", () => {
    expect(pageSrc).not.toContain("WatchRail");
    expect(pageSrc).toContain('localStorage.removeItem("watch-rail-collapsed")');
    expect(pageSrc).toContain('classList.remove("watch-rail-collapsed")');
    // CSS 死规则不留：rail 专属类全绝迹
    expect(css).not.toContain("mission-rail");
    expect(css).not.toContain("mission-rail-fab");
    expect(css).not.toContain("watch-rail-collapsed");
  });
});
