import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

/** 方案A 闪动盯防（2026-10-22 用户拍板回退）：驾驶舱 v1/v2（双栏/行内展开卡/
 *  密度/列显隐/⌘K/暗色）整体下线，回到原单栏表格布局，只保留纯动效两件：
 *  变化闪动 + 新信号行脉冲。本文件锁三件事：
 *  1. 动效还在（闪动/脉冲的源码契约——方案A 的全部内容）；
 *  2. 驾驶舱特征不再出现（回退干净，不留死代码死样式）；
 *  3. 列对齐单源（表头与行都只吃 globals.css 的 .watch-grid 静态 13 列模板。
 *     v2 教训：行组件内联 gridTemplateColumns + min-width:max-content 把 fr
 *     弹性列（名称 1.5fr）顶到 max-content 宽度而表头仍按 1190px 分配，两套
 *     实际列宽漂移 → 涨幅/现价/涨速5m 等全部数值列与表头错位，用户实报）。 */

const read = (path: string) => readFileSync(new URL(path, import.meta.url), "utf8");
const page = () => read("../components/watch/WatchlistMonitorPage.tsx");
const table = () => read("../components/watch/WatchTable.tsx");
const row = () => read("../components/watch/WatchStockRow.tsx");
const css = () => read("../app/globals.css");

describe("方案A 动效源码契约", () => {
  it("变化闪动：现价/主力/涨速与上轮数值比较，变化处红/绿闪 0.65s 自清", () => {
    const source = row();
    expect(source).toContain("prevNumsRef");
    expect(source).toContain("wt-flash-${flash.price}");
    expect(source).toContain("wt-flash-${flash.mainNet}");
    expect(source).toContain("wt-flash-${flash.speed}");
    expect(source).toContain("setFlash({}), 650"); // 0.65s 自清
    // null↔有值不闪：闪动判定要求 before/after 都非空
    expect(source).toContain("after == null || before == null || after === before");
  });

  it("新信号行脉冲：本行新出现的信号 key 触发整行脉冲 0.9s + 左缘色条", () => {
    const source = row();
    expect(source).toContain("seenSignalsRef");
    expect(source).toContain("is-sig-new-${sigPulse}");
    expect(source).toContain('setSigPulse(""), 900');
  });

  it("动效样式在 CSS：闪动/脉冲 keyframes 齐全", () => {
    const styles = css();
    expect(styles).toContain("@keyframes wt-flash-up");
    expect(styles).toContain("@keyframes wt-flash-down");
    expect(styles).toContain("@keyframes wt-sig-pulse");
    expect(styles).toContain(".watch-grid-row.is-sig-new-warn::before");
  });
});

describe("驾驶舱回退干净（无双栏/展开卡/视图控件）", () => {
  it("页面：无双栏容器、视图控件、主题切换、⌘K、本机偏好键", () => {
    const source = page();
    const banned = [
      "watch-cockpit-grid", "watch-view-controls", "data-theme", "watch-density",
      "watch-hidden-cols", "watch-theme", "WatchSideRail",
      "WatchRowDetailCard", "WatchCommandPalette", "WatchColumnSettings",
      "watchCockpit", "watchColumns", "expandedCode",
    ];
    for (const token of banned) expect(source).not.toContain(token);
  });

  it("共享组件：无展开/列显隐注入 props（WatchRail 路径零变化）", () => {
    for (const token of ["expandToggle", "hiddenCols", "onToggleExpand", "renderExpanded", "watchColumns"]) {
      expect(table()).not.toContain(token);
      expect(row()).not.toContain(token);
    }
  });

  it("CSS：驾驶舱样式类全部移除", () => {
    const styles = css();
    for (const token of ["cockpit", "watch-side-rail", "watch-row-detail", "watch-view-controls",
      "watch-popover", "watch-palette", "watch-col-settings", "watch-expand-btn",
      "watch-detail-", "watch-board-window", "watch-cockpit-main"]) {
      expect(styles).not.toContain(token);
    }
  });

  it("原布局回归：规则提醒流回到主表之后的页尾区块", () => {
    const source = page();
    expect(source).toContain("watch-rule-feed");
    const feedAt = source.indexOf("watch-rule-feed");
    const tableAt = source.indexOf("<WatchTable");
    expect(tableAt).toBeGreaterThan(0);
    expect(feedAt).toBeGreaterThan(tableAt); // 提醒流在表格之后（页尾），不再搬侧栏
  });
});

describe("列对齐单源（用户实报「涨幅/现价/涨速5m 无法对齐」根因锁）", () => {
  it("表头与行都不内联 grid 模板：13 列模板只在 globals.css .watch-grid 一处", () => {
    expect(table()).not.toContain("gridTemplateColumns");
    expect(row()).not.toContain("gridTemplateColumns");
    expect(row()).not.toContain("max-content"); // v2 错位根因：行 min-width:max-content
    const styles = css();
    expect(styles).toContain("minmax(158px, 1.5fr)"); // 13 列静态模板仍在
    expect(styles).toContain("minmax(150px, 1.7fr)");
  });

  it("数据修复不受回退影响：fund_flow 缺源标签保留", () => {
    expect(page()).toContain('fund_flow: "主力资金"');
  });
});
