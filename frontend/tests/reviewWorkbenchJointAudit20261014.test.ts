import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

// 2026-10-14 复盘工作台联审（pi-advisor × claude-partner，报告见
// audit_reports/review_workbench_联审_20261014.md）六项修复的接线锁：
// M1 池写入守卫、M2 DisciplineCard 写入入口收口、C1 流转器排序同源、
// C2 保存时组合风险重算、C3 科创板 CDR 689 涨停档、C4 快捷键修饰键。
describe("review workbench joint audit fixes (2026-10-14)", () => {
  const page = readFileSync(new URL("../app/page.tsx", import.meta.url), "utf8");
  const workspace = readFileSync(new URL("../components/StockWorkspace.tsx", import.meta.url), "utf8");
  const reviewForm = readFileSync(new URL("../components/ReviewForm.tsx", import.meta.url), "utf8");

  it("M1: pool results from auto-review never bypass the version guard by writing state directly", () => {
    // 两处 autoReviewPool 的结果都必须经 refreshPool 落地，handler 体内不得 setPool 直写
    // （refreshPool 守卫内的 setPool(items) 是合法落地，不在禁断言范围）
    const addBody = page.slice(page.indexOf("const onAddPoolCodes"), page.indexOf("const onAutoReviewAll"));
    const allBody = page.slice(page.indexOf("const onAutoReviewAll"), page.indexOf("const onPickPool"));
    expect(addBody).not.toContain("setPool(");
    expect(allBody).not.toContain("setPool(");
    // onAddPoolCodes：批量生成后走守卫刷新
    expect(addBody.indexOf("await refreshPool(date);")).toBeGreaterThan(addBody.indexOf("await autoReviewPool(date, addedSymbols);"));
    // onAutoReviewAll：同族守卫 + 守卫返回空时的计数回退
    expect(allBody).toContain("const refreshed = await refreshPool(date);");
    expect(allBody).toContain("refreshed.length > 0 ? refreshed : items");
  });

  it("M2: DisciplineCard applies recommendations through ReviewForm's patch entry, not parent state", () => {
    expect(reviewForm).toContain("export type ReviewFormHandle");
    expect(reviewForm).toContain("useImperativeHandle(ref, () => ({");
    expect(reviewForm).toContain("applyPatch: (patch: Partial<Review>) => {");
    expect(workspace).toContain("useRef<ReviewFormHandle | null>(null)");
    expect(workspace).toContain("reviewFormRef.current?.applyPatch({ next_action: action })");
    // 采用建议不得直改父 review state（那会绕过本地防抖草稿）
    expect(workspace).not.toContain("onApplyRecommendation={(action) => setReview");
    // ReviewForm 挂 ref，入口真正接上
    expect(workspace.indexOf("ref={reviewFormRef}")).toBeGreaterThan(workspace.indexOf("<ReviewForm"));
  });

  it("C1: queue navigation uses the same sortActionItems order as the pool display", () => {
    expect(workspace).toContain("import { sortActionItems } from \"@/components/DailyDecisionBriefing\"");
    expect(workspace).toContain("const orderedPool = sortActionItems(pool);");
    expect(workspace).not.toContain("pool.findIndex((item) => item.symbol === symbol)");
  });

  it("C2: onSave recomputes portfolio risk from the draft being saved", () => {
    const saveBody = page.slice(page.indexOf("const onSave = async"), page.indexOf("const onPickHistory"));
    expect(saveBody).toContain("current: reviewToSave, pool, settings: riskSettings");
    expect(saveBody).toContain("totalCapitalYuan: riskNow.investedCapitalYuan, portfolioRisk: riskNow");
  });

  it("C3: STAR market CDR (689) falls into the 20cm limit bucket", () => {
    expect(workspace).toContain('symbol.startsWith("688") || symbol.startsWith("689") || symbol.startsWith("30")');
  });

  it("C4: queue shortcuts ignore modifier key combos", () => {
    expect(workspace).toContain("if (e.metaKey || e.ctrlKey || e.altKey) return;");
  });
});
