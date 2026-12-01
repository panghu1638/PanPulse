import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

// 2026-08-22 审计六发现修复的接线锁。结构断言只锁
// 「守卫必须存在且在正确的写状态位置」，行为语义由
// requestVersionGuard / reviewWorkspace 两个纯函数测试负责。
describe("workspace race guards", () => {
  const page = readFileSync(new URL("../app/page.tsx", import.meta.url), "utf8");
  const reviewForm = readFileSync(new URL("../components/ReviewForm.tsx", import.meta.url), "utf8");
  const reviewPool = readFileSync(new URL("../components/ReviewPool.tsx", import.meta.url), "utf8");

  it("snapshots the workspace token before saving and skips UI writes once stale", () => {
    expect(page).toContain('current: currentRequest');
    expect(page).toContain('const wsToken = currentRequest("load-stock");');
    // 保存返回后必须先验身份再写工作区，自动跳下一条也不允许抢用户的切换
    expect(page.indexOf("if (!isRequestLatest(wsToken)) return;")).toBeGreaterThan(page.indexOf("const wsToken = currentRequest"));
  });

  it("verifies the draft still belongs to the workspace before merging symbol/date", () => {
    expect(page).toContain("reviewDraftMismatch(reviewToSave, symbol, date)");
  });

  it("resets the stale draft when switching stocks from pool, library, or auto draft", () => {
    expect(page).toContain("const beginStockSwitch = ");
    for (const handler of ["onPickPool", "onPickHistory", "onApplyAutoDraft", "onSelectStock", "onPickAuditStock"]) {
      const body = page.slice(page.indexOf(`const ${handler}`));
      expect(body.slice(0, body.indexOf("loadStock")).includes("beginStockSwitch(")).toBe(true);
    }
  });

  it("guards date-scoped pool, market, verdict, and daily memo writes", () => {
    expect(page).toContain('beginRequest("pool")');
    expect(page).toContain('beginRequest("market")');
    expect(page).toContain('beginRequest("daily-memo")');
    // 请求序守卫之外还要对当前日期：保存流里的 refreshPool(旧日期) 可能是
    // pool 键上最新的一次 begin，仅靠版本号拦不住，须比对 dateRef
    expect(page).toContain("dateRef.current !== requestedDate");
    // loadStock 直写 market 绕过 market 键，须作废在飞的 refreshMarket
    expect(page).toContain('invalidateRequest("market")');
    // 判词跟总览同源：verdict 的 then 回调也要在守卫内
    expect(page).toContain(".then((verdict) => { if (isRequestLatest(token)) setMarketVerdict(verdict); })");
  });

  it("disables saving while the workspace is loading", () => {
    // 9/4 双核重构收口：StockWorkspace 收进 DualReviewWorkbench 右栏，
    // ReviewForm 由其内部渲染——断言精确指向 DualReviewWorkbench（勿回 || 宽对齐）
    const dualWorkbench = readFileSync(new URL("../components/DualReviewWorkbench.tsx", import.meta.url), "utf8");
    expect(dualWorkbench).toContain("<StockWorkspace");
    expect(dualWorkbench).toContain("loading={loading}");
    const workspace = readFileSync(new URL("../components/StockWorkspace.tsx", import.meta.url), "utf8");
    expect(workspace).toContain("<ReviewForm");
    expect(reviewForm).toContain("saving || loading ||");
  });

  it("refreshes the version list after saving a new version", () => {
    expect(page).toContain("setVersionRevision((v) => v + 1)");
    expect(page).toContain("versionRevision={versionRevision}");
    expect(reviewForm).toContain("[draft.id, versionRevision]");
  });

  it("freezes batch auto-review on historical dates", () => {
    const dualWorkbench = readFileSync(new URL("../components/DualReviewWorkbench.tsx", import.meta.url), "utf8");
    expect(page).toContain("latestTradeDate");
    // 冻结闸在 DualReviewWorkbench 的 ReviewPool 上（精确断言，勿回 || 宽对齐）
    expect(dualWorkbench).toContain("frozen={Boolean(latestTradeDate) && date !== latestTradeDate}");
    expect(reviewPool).toContain("历史判词已冻结");
    expect(reviewPool).toContain("|| frozen");
  });
});
