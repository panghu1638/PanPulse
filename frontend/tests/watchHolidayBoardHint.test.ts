/** 自选盯单板块对照三态显示契约（2026-10-02 休市实报 → 10-03 复查扩三态）。
 *
 * 复查结论：EM 板块池断供与休市无关（9/30 交易日实锤），「行情可见但板块
 * 对照缺失」交易日同样发生。三态各自明确显示：
 * - 休市（is_trading_day=false 且 board_pct 缺失）→「休市·无对照」（非故障）；
 * - 板块缺源（source_gaps 含 board_index）→「板块缺源」（行情不受影响）；
 * - 正常缺省（行业失配/无行业）→「无板块对照」原文案。
 * board_pct 有值时无论何种状态照常渲染（零回归）。 */
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import React from "react";
import { act, create, type ReactTestRenderer } from "react-test-renderer";
import { describe, expect, it, vi } from "vitest";

import WatchStockRow from "@/components/watch/WatchStockRow";
import type { WatchRow } from "@/types";

/* Clipboard 兜底真实实现即可（无 navigator.clipboard 也不抛——只在点击时用）。 */

function row(over: Partial<WatchRow> = {}): WatchRow {
  return {
    code: "601811",
    name: "新华文轩",
    industry: "出版",
    suspended: false,
    signals: [],
    price: 21.12,
    pct_chg: 0.5,
    ...over,
  };
}

function textOf(tree: ReactTestRenderer): string {
  return JSON.stringify(tree.toJSON());
}

async function renderRow(
  r: WatchRow,
  isTradingDay?: boolean | null,
  boardSourceDown?: boolean,
) {
  let renderer!: ReactTestRenderer;
  await act(async () => {
    renderer = create(
      React.createElement(WatchStockRow, {
        row: r,
        isTradingDay,
        boardSourceDown,
        onGoReview: vi.fn(),
        actions: React.createElement("button", { type: "button" }, "复盘"),
      }),
    );
  });
  return renderer;
}

describe("休市日板块对照提示（行为）", () => {
  it("休市 + board_pct 缺失 → 「休市」提示，不再显示「无板块对照」", async () => {
    const tree = await renderRow(row({ board_pct: null, excess: null }), false);
    const text = textOf(tree);
    expect(text).toContain("休市");
    expect(text).not.toContain("无板块对照");
  });

  it("休市 + 板块缺源同现 → 休市优先（休市日语义上无实时对照，缺源不再多说）", async () => {
    const tree = await renderRow(row({ board_pct: null, excess: null }), false, true);
    const text = textOf(tree);
    expect(text).toContain("休市");
    expect(text).not.toContain("板块缺源");
    expect(text).not.toContain("无板块对照");
  });

  it("交易日 + board_pct 缺失（数据源降级）→ 保留「无板块对照」原文案", async () => {
    const tree = await renderRow(row({ board_pct: null, excess: null }), true);
    expect(textOf(tree)).toContain("无板块对照");
  });

  it("未传 isTradingDay（缺省）→ 沿用原文案（旧调用方零回归）", async () => {
    const tree = await renderRow(row({ board_pct: null, excess: null }));
    expect(textOf(tree)).toContain("无板块对照");
  });

  it("board_pct 有值（含休市日 EM 健康时）→ 照常渲染板块涨幅与超额，零回归", async () => {
    const tree = await renderRow(row({ board_pct: 1.2, excess: 0.8 }), false);
    const text = textOf(tree);
    expect(text).toContain("1.2");
    expect(text).toContain("0.8");
    expect(text).not.toContain("休市");
    expect(text).not.toContain("无板块对照");
  });
});

describe("板块缺源三态显示（2026-10-03 复查：交易日同样发生）", () => {
  it("交易日 + 板块源断供（boardSourceDown）→ 「板块缺源」，不误显「无板块对照」", async () => {
    const tree = await renderRow(row({ board_pct: null, excess: null }), true, true);
    const text = textOf(tree);
    expect(text).toContain("板块缺源");
    expect(text).not.toContain("无板块对照");
    expect(text).not.toContain("休市");
  });

  it("缺省交易日旗 + 板块缺源 → 仍显示「板块缺源」（降级优先于正常缺省）", async () => {
    const tree = await renderRow(row({ board_pct: null, excess: null }), undefined, true);
    expect(textOf(tree)).toContain("板块缺源");
  });

  it("板块缺源 + board_pct 有值（THS 兜底命中）→ 照常渲染数值，不显示缺源", async () => {
    const tree = await renderRow(row({ board_pct: -2.0, excess: 0.5 }), true, true);
    const text = textOf(tree);
    expect(text).toContain("-2");
    expect(text).not.toContain("板块缺源");
    expect(text).not.toContain("无板块对照");
  });

  it("交易日 + 无缺源旗 + 行业失配 → 「无板块对照」正常缺省原文案", async () => {
    const tree = await renderRow(row({ board_pct: null, excess: null }), true, false);
    expect(textOf(tree)).toContain("无板块对照");
  });
});

describe("休市日板块对照提示（接线源契约）", () => {
  const rowSrc = readFileSync(
    fileURLToPath(new URL("../components/watch/WatchStockRow.tsx", import.meta.url)),
    "utf8",
  );
  const tableSrc = readFileSync(
    fileURLToPath(new URL("../components/watch/WatchTable.tsx", import.meta.url)),
    "utf8",
  );
  const pageSrc = readFileSync(
    fileURLToPath(new URL("../components/watch/WatchlistMonitorPage.tsx", import.meta.url)),
    "utf8",
  );

  it("WatchStockRow 声明 isTradingDay 可选透传", () => {
    expect(rowSrc).toContain("isTradingDay");
  });

  it("WatchTable 把 isTradingDay 传给每行", () => {
    expect(tableSrc).toContain("isTradingDay");
  });

  it("盯单页从快照传 is_trading_day（右栏退场后 /watch 为唯一口径）", () => {
    expect(pageSrc).toMatch(/isTradingDay=\{snapshot\?\.is_trading_day/);
  });

  it("WatchStockRow/WatchTable 声明并透传 boardSourceDown", () => {
    expect(rowSrc).toContain("boardSourceDown");
    expect(tableSrc).toContain("boardSourceDown");
  });

  it("盯单页从 source_gaps 推导 boardSourceDown 传入", () => {
    expect(pageSrc).toMatch(/boardSourceDown=\{boardSourceDown\}/);
    expect(pageSrc).toContain('includes("board_index")');
  });

  it("状态条缺源标签表收录 board_index（板块对照）", () => {
    expect(pageSrc).toContain('board_index: "板块对照"');
  });
});
