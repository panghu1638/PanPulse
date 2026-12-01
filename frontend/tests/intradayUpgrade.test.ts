/** 盘中节奏升级（2026-09-08 拍板三步）纯函数测试：三态/变化构造器/板组指标。 */
import { describe, expect, it } from "vitest";
import { moduleStatus } from "@/components/intraday/moduleStatus";
import { buildRoundChanges } from "@/components/intraday/RoundChangeDigest";
import { buildBoardMetrics } from "@/components/intraday/SectorLimitDigest";
import type {
  IntradayStatePoint,
  MarketLimitSnapshotBucket,
  MarketLimitStock,
  SealDecayRow,
} from "@/types";

describe("第 1 步 · moduleStatus 四验收场景", () => {
  it("跨日进程：数据属前一日 → frozen（不得当今日展示）", () => {
    expect(moduleStatus({ date: "2026-09-08", today: "2026-09-08", dataDate: "2026-09-07" })).toBe("frozen");
  });
  it("切历史日期 → frozen（数据再新也是档案）", () => {
    expect(moduleStatus({ date: "2026-09-07", today: "2026-09-08", dataDate: "2026-09-07" })).toBe("frozen");
  });
  it("单源失败 → partial（判词暂停，不解释成健康/退潮）", () => {
    expect(moduleStatus({ date: "2026-09-08", today: "2026-09-08", dataDate: "2026-09-08", error: "源超时" })).toBe("partial");
  });
  it("午休恢复：数据属今日 → live", () => {
    expect(moduleStatus({ date: "2026-09-08", today: "2026-09-08", dataDate: "2026-09-08" })).toBe("live");
  });
});

const STOCK = (symbol: string, name: string, board: string, streak = 1): MarketLimitStock =>
  ({ symbol, ts_code: `${symbol}.SH`, name, board_display: board, industry: board, streak } as MarketLimitStock);

describe("第 2 步 · buildRoundChanges", () => {
  const buckets: MarketLimitSnapshotBucket[] = [
    { bucket: "2026-09-08 10:00", up: 10, down: 1, broken: 2, broken_rate: 0.17, highest_board: 3,
      new_up: null, gone_up: null, new_up_symbols: [], new_broken: null, new_broken_symbols: [],
      new_down: null, new_down_symbols: [] },
    { bucket: "2026-09-08 10:05", up: 13, down: 1, broken: 3, broken_rate: 0.19, highest_board: 4,
      new_up: 3, gone_up: 0, new_up_symbols: ["600001", "600002", "300003"],
      new_broken: 1, new_broken_symbols: ["600009"], new_down: null, new_down_symbols: [] },
    { bucket: "2026-09-08 10:10", up: 14, down: 1, broken: 4, broken_rate: 0.22, highest_board: 4,
      new_up: 1, gone_up: 0, new_up_symbols: ["600004"],
      new_broken: 1, new_broken_symbols: ["600009"], new_down: null, new_down_symbols: [] },
  ];
  const upStocks = [
    STOCK("600001", "甲", "PCB", 2), STOCK("600002", "乙", "PCB", 4),
    STOCK("300003", "丙", "液冷", 1), STOCK("600004", "丁", "PCB", 2),
  ];
  const brokenStocks = [STOCK("600009", "戊", "PCB", 3)];
  const timeline = [{
    snapshot_at: "2026-09-08 10:05", market_state: "mixed", market_state_label: "分歧",
    state_changes: [{
      sector: "PCB", sector_display: "PCB", side: "technology",
      from_state: "neutral", from_label: "中性", to_state: "strong", to_label: "转强",
      confirmation: "confirmed", confirmation_label: "已确认",
    }],
  } as unknown as IntradayStatePoint];
  const decay: SealDecayRow[] = [{
    // 2026-09-26 审查 P2-1：bucket 字段契约改为生产实测格式（后端
    // limit_pool_snapshots.get_seal_decay_view 已截成 HH:MM 5 字符）——
    // 此前 fixture 造完整格式是假契约，双重截断缺陷漏过全部测试
    ts_code: "600002.SH", name: "乙", streak: 4, peak_yi: 10, peak_bucket: "09:45",
    latest_yi: 3.5, latest_bucket: "10:10", shrink_pct: 65,
  } as SealDecayRow];

  it("板块新增涨停按板归并，同板多桶只留最新一条", () => {
    const events = buildRoundChanges({ buckets, upStocks, brokenStocks });
    const pcb = events.find((e) => e.key === "up:PCB");
    expect(pcb?.time).toBe("10:10");
    expect(pcb?.text).toContain("PCB 新增1家涨停");
    const first = events.find((e) => e.key === "up:液冷");
    expect(first?.text).toContain("液冷 新增1家涨停");
  });

  it("最高板晋级与板块状态确认三态都成事件", () => {
    const events = buildRoundChanges({ buckets, upStocks, brokenStocks, monitorTimeline: timeline });
    expect(events.find((e) => e.key === "height")?.text).toContain("最高板升至 4 板");
    const state = events.find((e) => e.key === "state:PCB");
    expect(state?.text).toBe("PCB 中性→转强·已维持");
  });

  it("封单衰减成弱事件并带点击定位", () => {
    const events = buildRoundChanges({ buckets, upStocks, brokenStocks, sealDecayItems: decay });
    const seal = events.find((e) => e.key === "seal:600002.SH");
    expect(seal?.dir).toBe("weak");
    expect(seal?.text).toContain("封单较峰值缩 65%");
    expect(seal?.symbol).toBe("600002");
  });

  it("seal 事件时间取 HH:MM 双格式兜底：5 字符生产契约不被 hhmm() 再截断", () => {
    // 2026-09-26 审查 P2-1 行为锁：后端吐 '10:10'（5 字符）时事件时间原样，
    // 完整格式（历史假想契约）仍截到 HH:MM——hhmm() 的兜底两格式都必须活
    const events = buildRoundChanges({ buckets: [], upStocks: [], brokenStocks: [], sealDecayItems: decay });
    expect(events.find((e) => e.key === "seal:600002.SH")?.time).toBe("10:10");
    const legacy: SealDecayRow[] = [{
      ts_code: "600005.SH", name: "己", peak_yi: 8, peak_bucket: "2026-09-08 09:45",
      latest_yi: 4, latest_bucket: "2026-09-08 10:10", shrink_pct: 50,
    } as SealDecayRow];
    expect(events && buildRoundChanges({ buckets: [], upStocks: [], brokenStocks: [], sealDecayItems: legacy })
      .find((e) => e.key === "seal:600005.SH")?.time).toBe("10:10");
  });

  it("阵营资金窗口低于门槛不上屏", () => {
    const events = buildRoundChanges({
      buckets: [], upStocks: [], brokenStocks: [],
      campFlows: [{ camp: "科技", camp_label: "科技", flow_yi: 1, window_flow_yi: 1.2, reflow_count: 0, retreat_count: 0, item_count: 5 } as never],
      monitorLatestAt: "2026-09-08 10:10",
    });
    expect(events.find((e) => e.key === "flow:科技")).toBeUndefined();
  });
});

describe("第 3 步 · buildBoardMetrics", () => {
  const latestBucket = {
    bucket: "2026-09-08 10:10", up: 14, down: 1, broken: 4, broken_rate: 0.22, highest_board: 4,
    new_up: 1, gone_up: 0, new_up_symbols: ["600004"],
    new_broken: 1, new_broken_symbols: ["600009"], new_down: null, new_down_symbols: [],
  } as MarketLimitSnapshotBucket;
  const groupStocks = [
    STOCK("600001", "甲", "PCB", 2), STOCK("600002", "乙", "PCB", 4),
    STOCK("600004", "丁", "PCB", 2),
  ];
  const prevUp = [STOCK("600002", "乙", "PCB", 3), STOCK("600009", "戊", "PCB", 2)];

  it("新增/新炸按板过滤，梯队分布降序", () => {
    const m = buildBoardMetrics({
      board: "PCB", groupStocks, latestBucket, prevUpStocks: prevUp,
      upCodes: new Set(["600001", "600002", "600004"]),
      brokenCodes: new Set(["600009"]),
      brokenBoardCodes: new Set(["600009"]),
    });
    expect(m.newUp).toBe(1);       // 600004 属本板
    expect(m.newBroken).toBe(1);   // 600009 属本板
    expect(m.topStreak).toBe(4);
    expect(m.ladderText).toBe("4板×1·2板×2");
    expect(m.prevCoreText).toBe("乙涨停·戊炸板");
  });

  it("无昨核心无梯队时对应字段为空（分列展示，不硬造）", () => {
    const m = buildBoardMetrics({
      board: "孤板", groupStocks: [STOCK("600100", "己", "孤板", 1)],
      latestBucket: null, prevUpStocks: [],
      upCodes: new Set(["600100"]), brokenCodes: new Set(),
    });
    expect(m.newUp).toBe(0);
    expect(m.ladderText).toBe("");
    expect(m.prevCoreText).toBe("");
  });
});

describe("第 3 步第四项 · 板块资金窗口（camp_flows members，零新端点）", () => {
  it("有资金档的板显示窗口净额，无档不硬凑", () => {
    const withFund = buildBoardMetrics({
      board: "PCB",
      groupStocks: [STOCK("600001", "甲", "PCB", 3)],
      latestBucket: null, prevUpStocks: [],
      upCodes: new Set(["600001"]), brokenCodes: new Set(),
      boardFund: { window: 3.24, today: 8.1, state: "持续流入" },
    });
    expect(withFund.fundWindowYi).toBe(3.24);
    expect(withFund.fundTodayYi).toBe(8.1);
    const noFund = buildBoardMetrics({
      board: "无档板",
      groupStocks: [STOCK("600100", "己", "无档板", 1)],
      latestBucket: null, prevUpStocks: [],
      upCodes: new Set(["600100"]), brokenCodes: new Set(),
    });
    expect(noFund.fundWindowYi).toBeNull();
  });

  it("页面侧成员映射：camp_flows.members 按板块名建 Map", async () => {
    // 与页面 useMemo 同构的最小验证：members 是板块级且带 window_flow_yi
    const members = [
      { member_key: "BK1", sector: "PCB", sector_display: "PCB", board_code: "BK1",
        flow_yi: 8.1, window_flow_yi: 3.24, pct_chg: 2.1, state: "sustained_inflow", state_label: "持续流入" },
    ];
    const map = new Map<string, { window: number | null; today: number | null; state?: string }>();
    for (const m of members) {
      map.set(m.sector_display || m.sector, {
        window: m.window_flow_yi ?? null, today: m.flow_yi ?? null, state: m.state_label,
      });
    }
    expect(map.get("PCB")?.window).toBe(3.24);
    expect(map.get("不存在")).toBeUndefined();
  });
});
