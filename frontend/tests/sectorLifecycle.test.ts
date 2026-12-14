/** 板块资金生命周期：提醒事件纯函数 + 展示块 + 页面接线（任务 11-22-sector-fund-lifecycle-alert）。 */
import { readFileSync } from "node:fs";
import { createElement } from "react";
import { act, create } from "react-test-renderer";
import { describe, expect, it } from "vitest";

import SectorLifecycleBlock from "@/components/intraday/SectorLifecycleBlock";
import { alertTabTitle, detectSectorLifecycleAlerts } from "@/components/intraday/rhythmAlerts";
import type { SectorFundLifecycle, SectorLifecycleBoard } from "@/types";

const read = (path: string) => readFileSync(new URL(path, import.meta.url), "utf8");

function flatText(node: unknown): string {
  if (typeof node === "string") return node;
  if (Array.isArray(node)) return node.map(flatText).join("");
  if (node && typeof node === "object" && "children" in (node as Record<string, unknown>)) {
    return flatText((node as { children: unknown }).children);
  }
  return "";
}

function board(over: Partial<SectorLifecycleBoard> = {}): SectorLifecycleBoard {
  return {
    board_code: "BK1",
    board_name: "机器人",
    aliases: ["人形机器人"],
    limit_up_count: 3,
    d0_tag: "有潜伏",
    leader: { symbol: "600001", ts_code: "600001.SH", name: "甲龙头", streak: 3 },
    followers: [],
    d2: { state: "pullback", state_label: "冲高回落", high_pct: 2.4, cur_pct: 1.0, net_yi: -1, bucket: "10:20", reason: "" },
    diagnosis: "retreat",
    diagnosis_label: "退潮 / 一日游",
    action: "冲高减或清，不抄回落，板块冷却 3–5 天",
    invalidation: "龙头回封或整板资金转正",
    tags: ["低情绪·看资金留存"],
    leader_net_yi: -0.3,
    follower_residual_yi: -0.7,
    reason: "",
    ...over,
  };
}

function payload(boards: SectorLifecycleBoard[], over: Partial<SectorFundLifecycle> = {}): SectorFundLifecycle {
  return {
    status: "ok",
    rule_version: 1,
    trade_date: "2026-11-23",
    is_today_live: true,
    d1_date: "2026-11-20",
    tier: "cold",
    tier_label: "情绪不高",
    threshold: 2,
    boards,
    disclaimer: "观察提醒，不是交易指令",
    ...over,
  };
}

describe("detectSectorLifecycleAlerts", () => {
  it("首轮静默建基线，不补响已存在的诊断", () => {
    const { events, seen } = detectSectorLifecycleAlerts(payload([board()]), null);
    expect(events).toEqual([]);
    expect(seen.has("2026-11-23:BK1:retreat")).toBe(true);
  });

  it("新诊断报一次，同诊断不重复；诊断变化再报", () => {
    const first = detectSectorLifecycleAlerts(payload([]), null);
    const second = detectSectorLifecycleAlerts(payload([board()]), first.seen);
    expect(second.events).toHaveLength(1);
    expect(second.events[0].kind).toBe("sector-lifecycle");
    expect(second.events[0].title).toBe("机器人·退潮 / 一日游");
    expect(second.events[0].symbols).toEqual(["600001"]);
    const third = detectSectorLifecycleAlerts(payload([board()]), second.seen);
    expect(third.events).toEqual([]);
    const changed = detectSectorLifecycleAlerts(
      payload([board({ diagnosis: "diverge", diagnosis_label: "分化：板块 β 结束，龙头独撑" })]),
      third.seen,
    );
    expect(changed.events).toHaveLength(1);
  });

  it("判不了 / 无诊断 / 历史日 / 降级档都不报，且不改动基线", () => {
    const base = detectSectorLifecycleAlerts(payload([]), null).seen;
    const unknown = board({ diagnosis: "unknown", diagnosis_label: "判不了" });
    expect(detectSectorLifecycleAlerts(payload([unknown, board({ diagnosis: null })]), base).events).toEqual([]);
    expect(detectSectorLifecycleAlerts(payload([board()], { is_today_live: false }), base).events).toEqual([]);
    const degraded = detectSectorLifecycleAlerts(payload([board()], { status: "degraded" }), base);
    expect(degraded.events).toEqual([]);
    expect(degraded.seen.size).toBe(base.size);
  });

  it("Tab 标题带板块与诊断", () => {
    expect(alertTabTitle({ kind: "sector-lifecycle", title: "机器人·退潮 / 一日游", symbols: [] }))
      .toBe("[⚠板块·机器人·退潮 / 一日游] 盘中节奏");
  });
});

describe("SectorLifecycleBlock", () => {
  const render = (data?: SectorFundLifecycle) => {
    let renderer: ReturnType<typeof create> | null = null;
    act(() => {
      renderer = create(createElement(SectorLifecycleBlock, { data }));
    });
    return flatText(renderer!.toJSON());
  };

  it("渲染诊断、动作、失效条件与免责", () => {
    const text = render(payload([board()]));
    expect(text).toContain("情绪不高（≥2 家涨停算发动）");
    expect(text).toContain("机器人");
    expect(text).toContain("同 人形机器人");
    expect(text).toContain("甲龙头 3板");
    expect(text).toContain("退潮 / 一日游");
    expect(text).toContain("跟风 -0.70亿");
    expect(text).toContain("动作：冲高减或清");
    expect(text).toContain("失效：龙头回封或整板资金转正");
    expect(text).toContain("观察提醒，不是交易指令");
  });

  it("判不了显示原因，不当正常", () => {
    const text = render(payload([board({
      diagnosis: "unknown", diagnosis_label: "判不了", reason: "龙头分钟资金缺失",
    })]));
    expect(text).toContain("判不了：龙头分钟资金缺失");
    expect(text).not.toContain("动作：");
  });

  it("不可用 / 未接入兜底", () => {
    expect(render(payload([], { status: "unavailable", reason: "D1（2026-11-20）情绪相位缺失" })))
      .toContain("情绪相位缺失");
    expect(render(undefined)).toContain("暂未接入");
    expect(render(payload([]))).toContain("D1 无发动板块");
  });
});

describe("页面接线", () => {
  it("开盘预警带挂块并上抛；预警轨与标题用合并后的提醒（RoundChangeDigest 2026-12-09 挂载下线）", () => {
    const band = read("../components/intraday/OpeningAlertBand.tsx");
    expect(band).toContain("<SectorLifecycleBlock data={data.sector_fund_lifecycle} />");
    expect(band).toContain("onSectorLifecycle?.(data?.sector_fund_lifecycle ?? null)");
    const page = read("../components/IntradayRhythmPage.tsx");
    expect(page).toContain("<OpeningAlertBand date={date} todayIsTradingDay={todayIsTradingDay} onSectorLifecycle={onSectorLifecycle}");
    expect(page).toContain("useTabTitleAlerter(railAlerts)");
    expect(page).toContain("alerts={railAlerts}");
    // 2026-12-09 瘦身主包：RoundChangeDigest 挂载下线（文件保留供单测与回退）——原传给它的
    // alerts={rhythmAlerts} 随之退场；rhythmAlerts 仍并入 railAlerts，驱动预警轨与标题闪烁
    expect(page).not.toContain("<RoundChangeDigest");
    expect(page).not.toContain("alerts={rhythmAlerts}");
    expect(page).toContain("const railAlerts = useMemo(() => [...sectorAlerts, ...rhythmAlerts]");
    expect(page).toContain("setRhythmAlerts(events)");
  });

  it("生命周期块独占末行：预警带可换行，否则 flex-basis:100% 会把同行块压成 0 宽竖排（11-23 实况）", () => {
    const css = read("../app/globals.css");
    expect(css).toMatch(/\.opening-alert-band \{ display: flex; flex-wrap: wrap;/);
    expect(css).toMatch(/\.oab-lifecycle \{ order: 99;[^}]*flex-basis: 100%;/);
  });
});
