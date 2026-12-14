import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import {
  gateHint,
  holdingActionText,
  pickSummaryText,
  pickTooltip,
  rhythmActionText,
  shadowTooltipNote,
  sortByTier,
  totalPickCount,
  type PickCountItem,
} from "@/components/tomorrowAdviceModel";

const panel = readFileSync(new URL("../components/MarketOverviewPanel.tsx", import.meta.url), "utf8");
const workbench = readFileSync(new URL("../components/DualReviewWorkbench.tsx", import.meta.url), "utf8");
const globalStyles = readFileSync(new URL("../app/globals.css", import.meta.url), "utf8");

describe("tomorrowAdviceModel", () => {
  const picks: PickCountItem[] = [
    { id: 11, name: "趋势确立·超跌反转", count: 2 },
    { id: 13, name: "左侧企稳·主线低吸", count: 0 },
    { id: 17, name: "板块内最强·资金集中", count: 1 },
  ];

  it("pickSummaryText 零票器剔除、紧凑 #id×n 格式", () => {
    expect(pickSummaryText(picks)).toBe("#11×2 · #17×1");
    expect(pickSummaryText(picks.slice(1, 2))).toBe("");
  });

  it("pickTooltip 逐行带全名，零票为空", () => {
    expect(pickTooltip(picks)).toBe("#11 趋势确立·超跌反转 ×2\n#17 板块内最强·资金集中 ×1");
    expect(pickTooltip(picks.slice(1, 2))).toBe("");
  });

  it("totalPickCount 汇总各器", () => {
    expect(totalPickCount(picks)).toBe(3);
    expect(totalPickCount([])).toBe(0);
  });

  it("rhythmActionText 权限优先：forbidden/observe 不给情绪相位动作", () => {
    expect(rhythmActionText("forbidden", "只减不加，等待指数与融资余额同步止跌", "小范围验证主线前排，不追被动跟涨"))
      .toBe("只减不加，等待指数与融资余额同步止跌");
    expect(rhythmActionText("observe", "只观察", "小范围验证主线前排")).toBe("只观察");
    expect(rhythmActionText("trial", "只做确认主线试错", "小范围验证主线前排")).toBe("小范围验证主线前排");
    expect(rhythmActionText("normal", "按计划分批建仓", null)).toBe("按计划分批建仓");
  });

  it("holdingActionText 分级：空仓 > 缺防守价 > 未确认条件单 > 无待办", () => {
    expect(holdingActionText(undefined)).toContain("空仓");
    expect(holdingActionText({ holdingCount: 0, missingStopCount: 0, unconfirmedOrderCount: 0 })).toContain("空仓");
    expect(holdingActionText({ holdingCount: 5, missingStopCount: 2, unconfirmedOrderCount: 1 }))
      .toBe("先补 2 只持仓的防守价，再考虑任何新仓");
    expect(holdingActionText({ holdingCount: 5, missingStopCount: 0, unconfirmedOrderCount: 1 }))
      .toBe("确认 1 只持仓的止损条件单");
    expect(holdingActionText({ holdingCount: 5, missingStopCount: 0, unconfirmedOrderCount: 0 }))
      .toBe("持仓止损已全部确认，无持仓待办");
  });

  it("gateHint 仅 forbidden/observe 提示闸门，trial/normal 为 null", () => {
    expect(gateHint("forbidden")).toContain("纪律闸门");
    expect(gateHint("observe")).toContain("纪律闸门");
    expect(gateHint("trial")).toBeNull();
    expect(gateHint("normal")).toBeNull();
  });

  it("sortByTier A现役排前、级内保序、未登记默认B（2026-09-16 拍板C）", () => {
    const items: PickCountItem[] = [
      { id: 2, name: "板块·右侧异动", count: 3, tier: "B" },
      { id: 22, name: "埋伏·资金吸筹", count: 4, tier: "B" },
      { id: 19, name: "一进二·换手首板", count: 5, tier: "A" },
      { id: 8, name: "点火·超跌首板", count: 2 },
    ];
    expect(sortByTier(items).map((i) => i.id)).toEqual([19, 2, 22, 8]);
    // 不改原数组
    expect(items[0].id).toBe(2);
  });

  it("shadowTooltipNote 影子票只在合计>0 时提示（不进出票汇总）", () => {
    expect(shadowTooltipNote([{ id: 20, name: "回调·核心低吸", count: 3, shadowCount: 2 }]))
      .toContain("影子票 2 只");
    expect(shadowTooltipNote([{ id: 20, name: "回调·核心低吸", count: 3 }])).toBeNull();
    expect(shadowTooltipNote([{ id: 20, name: "回调·核心低吸", count: 3, shadowCount: 0 }])).toBeNull();
  });
});

describe("MarketCommandPanel 次日交易建议卡", () => {
  it("建议/权限两态切换，默认建议态，旧标题保留", () => {
    expect(panel).toContain("useState(true)");
    expect(panel).toContain("setAdviceMode(true)");
    expect(panel).toContain("setAdviceMode(false)");
    expect(panel).toContain("次日交易建议");
    expect(panel).toContain("明日交易权限");
  });

  it("① 风控底线标签 + 止损纪律检查两种模式下都保留", () => {
    expect(panel).toContain('market-advice-base-tag">风控底线');
    expect(panel.match(/<StopLossDisciplineCheck/g)).toHaveLength(1);
  });

  it("② 判定依据渲染 reasons 且封顶六条", () => {
    expect(panel).toContain("market-advice-reasons");
    expect(panel).toContain("plan.reasons.slice(0, 6)");
  });

  it("③ 行动清单：持仓/新仓/退出/节奏四行 + 选股跟踪直达链接 + 闸门灰字条件渲染", () => {
    expect(panel).toContain("明日行动清单");
    expect(panel).toContain("holdingActionText(holdingRiskSummary)");
    expect(panel).toContain('href="/?view=screener"');
    expect(panel).toContain("各器无出票");
    expect(panel).toContain("hint ? <p className=\"market-advice-gate\">{hint}</p> : null");
    // ① 退出纪律行（2026-09-16 拍板）+ 影子票不进汇总只进 tooltip
    expect(panel).toContain("<em>退出</em>");
    expect(panel).toContain("getFamilyExitDiscipline");
    expect(panel).toContain("startsWith(\"影子·\")");
    expect(panel).toContain("shadowTooltipNote(pickStats.items)");
    // 2026-10-18 审查 P3：38票次≠38只，跨器重复按 symbol 去重
    expect(panel).toContain("uniqueCount: new Set(");
  });

  it("③a 节奏行走权限优先函数，forbidden 日不再出现攻击动作", () => {
    expect(panel).toContain("rhythmActionText(plan.permission");
    expect(panel).not.toContain("{verdict?.action || plan.primary_action}");
  });

  it("③b 退出纪律口径（10-05）：信号T→T+1买入→最早T+2可卖，T+1仅浮盈观察；旧「T+1兑现」退场", () => {
    // A股 T+1 制度：T+1 开盘买入当日不可卖——旧文案把 T+1 浮盈写成可兑现收益
    expect(panel).toContain("信号T→T+1买入→最早T+2可卖");
    expect(panel).toContain("T+1浮盈仅观察");
    expect(panel).toContain("T+1收盘仅浮盈观察");
    expect(panel).toContain("最早可卖≠推荐退出、不保证成交");
    expect(panel).not.toContain("默认次日(T+1)兑现");
  });

  it("保留窄容器两列查询样式以兼容 MarketCommandPanel 独立挂载（2026-12-09 拍板：复盘页已迁至 ReviewDisciplineHud）", () => {
    expect(workbench).toContain("<ReviewDisciplineHud");
    expect(globalStyles).toContain(".market-gate-scope { container-type: inline-size; }");
    expect(globalStyles).toContain("@container (max-width: 960px)");
    expect(globalStyles).toContain(".market-command-risk { grid-column: 1 / -1;");
  });
});
