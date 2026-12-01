import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import {
  pickStatus, buildDayGroups, bestDayOf, PICK_BREAK_PCT,
  sameFireSectors, sortPicksSameFireFirst, scanRunsSignature, staleScreeners,
} from "@/components/screenerTrackerModel";
import type { ScreenerPick } from "@/types";

// 9/5 路径A改造（拍板）：行业筛选 select→点击胶囊、破位率/达标率百分比、
// 代码点击联动个股复盘。状态判定与日批次分组抽出组件文件（screenerTrackerModel）
// 供直接单测；组件接线沿用本库文本锁模式（moodTimeline.test.ts 同款）。

function makePick(overrides: Partial<ScreenerPick> = {}): ScreenerPick {
  return {
    id: 1,
    screener_id: 2,
    pick_date: "2026-09-04",
    symbol: "000001.SZ",
    name: "样例股",
    entry_close: 10,
    entry_trade_date: "2026-09-05",
    note: "",
    sector: "银行",
    risk_level: "",
    day_returns: [],
    max_return_pct: null,
    end_return_pct: null,
    next_day_return_pct: null,
    day_excess: [],
    max_excess_pct: null,
    end_excess_pct: null,
    next_day_excess_pct: null,
    settled: false,
    available_days: 0,
    evaluated_at: "",
    created_at: "",
    ...overrides,
  };
}

describe("pickStatus 判定优先级", () => {
  it("一字未买最优先：unbuyable 直接作废，不看收益", () => {
    expect(pickStatus(makePick({ unbuyable: true, day_returns: [20] }), 5)).toBe("void");
  });

  it("无逐日收益：未结算=待次日，已结算=数据缺失（两者语义不同）", () => {
    expect(pickStatus(makePick(), 5)).toBe("pending");
    expect(pickStatus(makePick({ settled: true }), 5)).toBe("nodata");
  });

  it("破位线 = PICK_BREAK_PCT(-5)：期内任一日累计触及即破位，优先于达标", () => {
    expect(PICK_BREAK_PCT).toBe(-5);
    expect(pickStatus(makePick({ day_returns: [3, -6], max_return_pct: 3 }), 5)).toBe("break");
    // 先摸高 8% 再跌破 5%：破位优先，不得记「已达标」
    expect(pickStatus(makePick({ day_returns: [8, -6], max_return_pct: 8 }), 5)).toBe("break");
  });

  it("达标：max_return_pct 优先，缺失时回退逐日最大值", () => {
    expect(pickStatus(makePick({ day_returns: [2, 5.5], max_return_pct: 5.5 }), 5)).toBe("hit");
    expect(pickStatus(makePick({ day_returns: [2, 5.5] }), 5)).toBe("hit");
  });

  it("未破位未达标按末日累计定浮盈/浮亏（A股口径红涨绿跌）", () => {
    expect(pickStatus(makePick({ day_returns: [2, 1] }), 5)).toBe("gain");
    expect(pickStatus(makePick({ day_returns: [2, -1] }), 5)).toBe("loss");
  });

  it("null 占位（10-05 停牌/缺价）：统计只在有效值上做，末位 null 不当 0 算浮盈", () => {
    // 尾部停牌占位：末个有效值 2 → 浮盈；null 不得被当成 0 参与比较
    expect(pickStatus(makePick({ day_returns: [2, null] }), 5)).toBe("gain");
    expect(pickStatus(makePick({ day_returns: [2, null, -1] }), 5)).toBe("loss");
    // 中间占位不遮蔽破位/达标判定
    expect(pickStatus(makePick({ day_returns: [3, null, -6] }), 5)).toBe("break");
    expect(pickStatus(makePick({ day_returns: [2, null, 5.5] }), 5)).toBe("hit");
    // 全窗口都是占位：与「无数据」同构（未结算待次日/已结算数据缺失）
    expect(pickStatus(makePick({ day_returns: [null, null] }), 5)).toBe("pending");
    expect(pickStatus(makePick({ day_returns: [null, null], settled: true }), 5)).toBe("nodata");
  });
});

describe("bestDayOf 最佳退出日", () => {
  it("返回最大累计涨幅所在 T+N；无逐日收益返回 null", () => {
    expect(bestDayOf(makePick({ day_returns: [1, 4, 2] }))).toBe(2);
    expect(bestDayOf(makePick())).toBeNull();
  });

  it("null 占位不参与最大值，T+N 序号按原数组位置（不压缩）", () => {
    expect(bestDayOf(makePick({ day_returns: [1, null, 4, 2] }))).toBe(3);
    expect(bestDayOf(makePick({ day_returns: [null, null] }))).toBeNull();
  });
});

describe("buildDayGroups 日批次分组", () => {
  const target = 5;
  const picks = [
    makePick({ id: 1, pick_date: "2026-09-04", day_returns: [7], max_return_pct: 7, end_return_pct: 7, end_excess_pct: 6 }),
    makePick({ id: 2, pick_date: "2026-09-04", day_returns: [-2], end_return_pct: -2, end_excess_pct: -3 }),
    makePick({ id: 3, pick_date: "2026-09-04", day_returns: [] }),
    makePick({ id: 4, pick_date: "2026-09-03", day_returns: [1], settled: true, end_return_pct: 1, end_excess_pct: 2 }),
  ];

  it("按日期分组且保持传入（后端日期降序）顺序，组头计数含各状态", () => {
    const groups = buildDayGroups(picks, target);
    expect(groups.map((g) => g.date)).toEqual(["2026-09-04", "2026-09-03"]);
    expect(groups[0].counts.hit).toBe(1);
    expect(groups[0].counts.loss).toBe(1);
    expect(groups[0].counts.pending).toBe(1);
    expect(groups[0].settledCount).toBe(0);
    expect(groups[1].settledCount).toBe(1);
  });

  it("组头均值只对有值的票求平均（null 字段不摊薄）", () => {
    const groups = buildDayGroups(picks, target);
    expect(groups[0].avgEnd).toBeCloseTo((7 + -2) / 2);
    expect(groups[0].avgExcess).toBeCloseTo((6 + -3) / 2);
    // 全组无结算值 → null 而非 0
    expect(buildDayGroups([makePick({ id: 9 })], target)[0].avgEnd).toBeNull();
  });

  it("旧规样本不计入组头汇总（与后端统计分轨一致），但仍展示在 items", () => {
    const legacy = makePick({
      id: 2, note: "旧规·2026-08-28前参数批", day_returns: [-20],
      end_return_pct: -20, settled: true,
    });
    const live = makePick({ id: 3, day_returns: [2], end_return_pct: 2, settled: true });
    const groups = buildDayGroups([legacy, live], 10);
    expect(groups).toHaveLength(1);
    expect(groups[0].items).toHaveLength(2);          // 旧规行仍展示
    expect(groups[0].counts.break).toBe(0);           // -20% 的旧规行不计破位
    expect(groups[0].counts.gain).toBe(1);            // 只统计现行样本
    expect(groups[0].settledCount).toBe(1);           // settled 计数也剔除旧规
    expect(groups[0].avgEnd).toBe(2);                 // 均值不被 -20% 摊入
  });

  it("影子票不计入组头汇总（2026-09-18 P2-10 前端侧，与战绩面板同口径），但仍展示", () => {
    const shadow = makePick({
      id: 5, note: "影子·防守日观察", day_returns: [15],
      end_return_pct: 15, end_excess_pct: 12, settled: true,
    });
    const live = makePick({ id: 6, day_returns: [1], end_return_pct: 1, end_excess_pct: -0.5, settled: true });
    const groups = buildDayGroups([shadow, live], 10);
    expect(groups[0].items).toHaveLength(2);          // 影子行仍展示
    expect(groups[0].settledCount).toBe(1);           // settled 计数剔除影子
    expect(groups[0].avgEnd).toBe(1);                 // 均值不被 +15% 抬高
    expect(groups[0].avgExcess).toBe(-0.5);           // 超额均值同口径
  });

  it("周几标签随日期生成", () => {
    expect(buildDayGroups(picks, target)[0].week).toBe("周五");
  });
});

describe("ScreenerTracker 接线锁（9/5 拍板：select 灭绝+胶囊+百分比+联动）", () => {
  const tracker = readFileSync(new URL("../components/ScreenerTracker.tsx", import.meta.url), "utf8");
  const page = readFileSync(new URL("../app/page.tsx", import.meta.url), "utf8");

  it("日批次全量折叠按钮方向正确（2026-09-18 P2-8：曾整组反向——点收起反而全展开）", () => {
    expect(tracker).toContain("setAllDays(!allCollapsed)");
  });

  it("行业筛选无原生 select：点击胶囊 + 超 10 个收纳进「更多」", () => {
    expect(tracker).not.toContain("<select");
    expect(tracker).not.toContain("stk-sector-select");
    expect(tracker).toContain('aria-label="按行业筛选"');
    expect(tracker).toContain("SECTOR_CAPSULE_LIMIT = 10");
    expect(tracker).toContain("sectorOptions.slice(0, SECTOR_CAPSULE_LIMIT)");
    expect(tracker).toContain("更多 ${sectorOptions.length - SECTOR_CAPSULE_LIMIT}");
  });

  it("破位/达标计数带百分比（破位率=全量picks口径，达标率=组内口径）", () => {
    expect(tracker).toContain("statusCounts.break / picks.length");
    // 2026-09-18 二轮：分母=剔影子/旧规后的组内样本数（分子分母同口径）
    expect(tracker).toContain("g.counts.hit / g.countableCount");
    expect(tracker).toContain("已结算 {g.settledCount}/{g.countableCount}");
  });

  it("代码可点击联动个股复盘：onPickStock prop 由 page.tsx 接到 onPickNewsStock", () => {
    expect(tracker).toContain("onPickStock?: (tsCode: string, name: string) => void");
    expect(tracker).toContain("stk-pick-link");
    expect(page).toContain("<ScreenerTracker reviewDate={date} onPickStock={onPickNewsStock} />");
  });

  it("状态判定纯逻辑已抽 screenerTrackerModel（组件不自带副本）", () => {
    expect(tracker).toContain('from "@/components/screenerTrackerModel"');
    expect(tracker).not.toContain("const PICK_BREAK_PCT");
  });
});

describe("T+1 退出对照与行业同火（2026-09-22 B1/B2）", () => {
  it("组头 avgNextExcess 聚合次日超额，旧规/影子同口径剔除（B1）", () => {
    const legacy = makePick({ id: 2, note: "旧规·x", next_day_excess_pct: 99, settled: true, day_returns: [1] });
    const a = makePick({ id: 3, next_day_excess_pct: 1.2, day_returns: [1] });
    const b = makePick({ id: 4, next_day_excess_pct: -0.2, day_returns: [1] });
    const c = makePick({ id: 5, day_returns: [1] }); // 次日超额缺失不计入分母
    const groups = buildDayGroups([legacy, a, b, c], 10);
    expect(groups[0].avgNextExcess).toBeCloseTo(0.5, 6); // (1.2 + -0.2) / 2
  });

  it("sameFireSectors：同行业≥2只才入集合，空/空白行业不计（B2）", () => {
    const items = [
      makePick({ id: 1, sector: "通信设备" }),
      makePick({ id: 2, sector: "通信设备" }),
      makePick({ id: 3, sector: "通信设备" }),
      makePick({ id: 4, sector: "银行" }),
      makePick({ id: 5, sector: "" }),
      makePick({ id: 6, sector: "" }),
    ];
    expect(sameFireSectors(items)).toEqual(new Set(["通信设备"]));
  });

  it("sortPicksSameFireFirst：同火置顶、组内原有相对序保持稳定（B2）", () => {
    const items = [
      makePick({ id: 1, sector: "银行" }),       // 独火（全天仅1只）
      makePick({ id: 2, sector: "通信设备" }),   // 同火（原第2）
      makePick({ id: 3, sector: "汽车" }),       // 独火（原第3）
      makePick({ id: 4, sector: "通信设备" }),   // 同火（原第4，仍在同火组第2）
      makePick({ id: 5, sector: "" }),           // 空行业（独火侧保原序）
    ];
    const sorted = sortPicksSameFireFirst(items);
    expect(sorted.map((p) => p.id)).toEqual([2, 4, 1, 3, 5]);
    expect(items.map((p) => p.id)).toEqual([1, 2, 3, 4, 5]); // 原数组不被就地改写
  });

  it("接线锁：组头渲染 T+1超额列，同火置顶/徽标全器生效（B1/B2；10-02 契约拆 #23 硬门）", () => {
    const tracker = readFileSync(new URL("../components/ScreenerTracker.tsx", import.meta.url), "utf8");
    expect(tracker).toContain("T+1超额");
    expect(tracker).toContain("avgNextExcess");
    // 10-02 跨器互通：#23 硬门拆除，同火置顶/徽标对所有器生效
    // （实证来源 9/16 #23 行业聚类；拆门后其余器作呈现分层不改出票）
    expect(tracker).not.toContain("selected.id === 23");
    expect(tracker).toContain("sortPicksSameFireFirst(g.items)");
    expect(tracker).toContain("同火");
  });
});

describe("扫描状态归属与刷新信号（2026-09-23 审查修复）", () => {
  it("staleScreeners 使用后端 scanned_today，零出票已完成的新器不误报", () => {
    const stale = staleScreeners([
      { id: 22, name: "埋伏", archived: false, latest_pick_date: "2026-09-22", scanned_today: false },
      { id: 24, name: "无门实验", archived: false, latest_pick_date: "2026-09-22", scanned_today: true },
      { id: 25, name: "蓄势", archived: false, latest_pick_date: "2026-09-22", scanned_today: true },
      { id: 13, name: "归档器", archived: true, latest_pick_date: "2026-09-22", scanned_today: false },
    ], "2026-09-23");
    expect(stale.map((s) => s.id)).toEqual([22]);
  });

  it("scanRunsSignature 只看两条链的 last_runs，状态文案抖动不触发正文重拉", () => {
    const base = {
      signal_chain: { last_runs: { sector: "2026-09-23" } },
      decision_chain: { last_runs: { offense: "2026-09-23" } },
    };
    expect(scanRunsSignature(base)).toBe(scanRunsSignature({
      signal_chain: { last_runs: { sector: "2026-09-23" } },
      decision_chain: { last_runs: { offense: "2026-09-23" } },
    }));
    expect(scanRunsSignature(base)).not.toBe(scanRunsSignature({
      signal_chain: { last_runs: { sector: "2026-09-23" } },
      decision_chain: { last_runs: { offense: "2026-09-22" } },
    }));
  });

  it("接线锁：前端不再维护 scan key → screener ID 映射", () => {
    const tracker = readFileSync(new URL("../components/ScreenerTracker.tsx", import.meta.url), "utf8");
    expect(tracker).not.toContain("SCAN_KEY_TO_SID");
    expect(tracker).toContain("staleScreeners(scanStatus.screeners, scanStatus.today)");
    expect(tracker).toContain("scanRunsSignature(next)");
  });
});

describe("证据层（2026-10-02）：分层排序 + 接线锁", () => {
  const tracker = readFileSync(new URL("../components/ScreenerTracker.tsx", import.meta.url), "utf8");

  it("sortOverviewSmart：分层→器分级→多器命中→代码序", async () => {
    const { sortOverviewSmart } = await import("@/components/screenerTrackerModel");
    const items = [
      { symbol: "600300", evidence_tier: "positive", strategies: [{ tier: "B" }] },
      { symbol: "600100", evidence_tier: "weak", strategies: [{ tier: "A" }, { tier: "B" }] },
      { symbol: "600200", evidence_tier: "strong", strategies: [{ tier: "A" }] },
      { symbol: "600150", evidence_tier: "positive", strategies: [{ tier: "A" }] },
      { symbol: "600400", evidence_tier: "positive", strategies: [{ tier: "B" }, { tier: "B" }] },
    ];
    const sorted = sortOverviewSmart(items);
    expect(sorted.map((x) => x.symbol)).toEqual(["600200", "600150", "600400", "600300", "600100"]);
  });

  it("分层缺省安全：无 evidence_tier 的旧响应按弱证据处理不炸", async () => {
    const { sortOverviewSmart } = await import("@/components/screenerTrackerModel");
    const sorted = sortOverviewSmart([
      { symbol: "600500", strategies: [] },
      { symbol: "600600", evidence_tier: "strong", strategies: [{ tier: "A" }] },
    ]);
    expect(sorted[0].symbol).toBe("600600");
  });

  it("总览有证据排序开关与分层徽标，红线降层文案在位", () => {
    expect(tracker).toContain("setSmartSort");
    expect(tracker).toContain("sortOverviewSmart");
    expect(tracker).toContain("EVIDENCE_TIER_META");
    expect(tracker).toContain("证据排序");
    expect(tracker).toContain("红线⚠");
  });

  it("单器票行有跨器命中 chip 与红线徽标（器间交互可见层）", () => {
    expect(tracker).toContain("亦中");
    expect(tracker).toContain("cross_hits");
  });

  it("器 chips 与归因表带准入分级标注", () => {
    expect(tracker).toContain("准入分级（预注册）");
    expect(tracker).toContain("{a.tier}");
  });
});

describe("盘面适配榜与条件跟踪通用化（2026-10-02 v2）", () => {
  const tracker = readFileSync(new URL("../components/ScreenerTracker.tsx", import.meta.url), "utf8");
  const thesis = readFileSync(new URL("../../backend/pick_thesis.py", import.meta.url), "utf8");

  it("适配榜接线：regime-fit 拉取 + 分层/分级徽标 + 点击切器", () => {
    expect(tracker).toContain("getScreenerRegimeFit");
    expect(tracker).toContain("今日盘面 · 器适配");
    expect(tracker).toContain("setSelectedId(it.screener_id)");
    expect(tracker).toContain("强→正→弱");
  });

  it("适配榜拉取与总览同批刷新（attribTick/scanTick 驱动，含版本守卫）", () => {
    expect(tracker).toContain('begin("regimeFit")');
  });

  it("条件跟踪 v2：价格代理通用评估器全器覆盖，专用评估器优先", () => {
    expect(thesis).toContain("_eval_generic");
    expect(thesis).toContain("价格代理·");
    // 专用评估器字典仍在（#22 资金持续代理优先于通用）
    expect(thesis).toContain('"埋伏·资金吸筹": _eval_22');
    // 刷新入口不再按 THESIS 名单早退
    expect(thesis).not.toContain("if name is None:\n        return 0");
  });
});
