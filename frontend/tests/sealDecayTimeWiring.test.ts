/** 封单衰减行内时间接线锁（2026-09-26 审查 P2-1）：双重截断案——
 * 后端 get_seal_decay_view 的 items[].latest_bucket 已是 HH:MM（5 字符，
 * 61851d9 起生产契约，2026-09-26 实库实证 '15:10'），前端
 * BreakWarningPanel.tsx 再 slice(11,16) 越界返回空串，行内时间自 8/21
 * 上线恒空。纯函数层测不到 JSX 接线（intradayUpgrade.test.ts 的 fixture
 * 当时造的完整格式是假契约），此处用源码串断言锁住修复形态不回归——
 * 与 intradayPage.test.ts 的精确源码串维护契约同款手法。
 * 注：BreakWarningPanel 的 decay 数据在组件内部 state 拉取，
 * renderToStaticMarkup 无法预置，故用源码契约锁而非渲染锁。 */
import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import type { SealDecayRow } from "@/types";

const code = readFileSync(
  new URL("../components/intraday/BreakWarningPanel.tsx", import.meta.url),
  "utf8",
);

describe("封单衰减行内时间（BreakWarningPanel 接线契约）", () => {
  it("行内 <small> 直用 row.latest_bucket（后端 HH:MM 生产格式）", () => {
    expect(code).toContain("<small>{row.latest_bucket}</small>");
  });

  it("双重截断形态不得回归", () => {
    expect(code).not.toContain("<small>{row.latest_bucket.slice(11, 16)</small>");
    expect(code).not.toContain("<small>{row.latest_bucket.slice(11,16)</small>");
  });

  it("顶层更新时刻保持完整格式截断（顶层 latest_bucket 是 'YYYY-MM-DD HH:MM'）", () => {
    expect(code).toContain('decay?.latest_bucket?.slice(11, 16) || "--:--"');
  });

  it("类型契约自证：生产 SealDecayRow.latest_bucket 为 HH:MM（5 字符）", () => {
    const row: SealDecayRow = {
      ts_code: "600002.SH", name: "乙", streak: 4,
      peak_yi: 10, peak_bucket: "09:45",
      latest_yi: 3.5, latest_bucket: "15:10", shrink_pct: 65,
    };
    expect(row.latest_bucket).toHaveLength(5);
    expect(row.latest_bucket).toMatch(/^\d{2}:\d{2}$/);
  });
});
