/** 板块资金加速度接线：雷达明细表标注不回退（2026-10-11）。 */
import React from "react";
import { readFileSync } from "node:fs";
import { act, create, type ReactTestRenderer } from "react-test-renderer";
import { describe, expect, it } from "vitest";
import { SectorMainlineRadarDetails } from "@/components/SectorMainlineRadar";
import type { DirectSectorFundSnapshot } from "@/types";

const radar = readFileSync(
  new URL("../components/SectorMainlineRadar.tsx", import.meta.url),
  "utf8",
);
const types = readFileSync(new URL("../types/index.ts", import.meta.url), "utf8");

function text(value: unknown): string {
  if (typeof value === "string" || typeof value === "number") return String(value);
  if (Array.isArray(value)) return value.map(text).join("");
  if (value && typeof value === "object" && "children" in value) {
    return text((value as { children?: unknown }).children);
  }
  return "";
}

describe("板块资金加速度（边际变化列观察层标注）", () => {
  it("明细表渲染加速度小标与口径悬停", () => {
    expect(radar).toContain("flow_accel_pp");
    expect(radar).toContain("加速度");
    expect(radar).toContain("动量衰竭");
    expect(radar).toContain("观察层标注，不进评分");
    // 阈值分层：≥+20 红（加速）、≤-20 绿（衰竭）、中间默认色
    expect(radar).toContain('item.flow_accel_pp >= 20 ? "text-up"');
    expect(radar).toContain('item.flow_accel_pp <= -20 ? "text-down"');
  });

  it("类型契约与表头口径注", () => {
    expect(types).toContain("flow_accel_pp?: number | null");
    expect(types).toContain("flow_accel_pct?: number | null");
    expect(radar).toContain("snapshot.flow_accel?.base_date");
  });

  it("表头使用后端返回的加速度基期", async () => {
    const snapshot = {
      schema_version: 3,
      status: "ready",
      status_label: "ready",
      trade_date: "2026-10-09",
      generated_at: "2026-10-09 15:00",
      source: "test",
      source_label: "test",
      method: "test",
      detail: "test",
      items: [{
        sector: "半导体",
        cluster: "科技",
        conclusion: "test",
        board_code: "BK1036",
        board_name: "半导体",
        board_kind: "industry",
        today_net_yi: 1,
        five_day_net_yi: 2,
        ten_day_net_yi: 3,
        pct_chg: 1,
        amount_yi: 100,
        turnover_pct: 1,
        up: 1,
        down: 1,
        flat: 1,
        up_ratio: 50,
        state: "active",
        state_label: "active",
        is_dynamic: false,
        flow_rate_pct: 1,
        flow_delta_yi: 1,
        score: 80,
        lifecycle: "attack",
        lifecycle_label: "attack",
        is_new_entry: false,
        flow_accel_pp: 20,
        flow_accel_pct: 80,
      }],
      radar: {},
      flow_accel: {
        ready: true,
        sessions: 35,
        lag: 5,
        trade_date: "2026-10-09",
        base_date: "2026-09-24",
      },
    } as unknown as DirectSectorFundSnapshot;
    let renderer: ReactTestRenderer | undefined;
    await act(async () => {
      renderer = create(React.createElement(SectorMainlineRadarDetails, { snapshot, sourceRouting: [] }));
    });
    const content = renderer!.root.findAllByType("small").map((node) => text(node.props.children)).join("");
    expect(content).toContain("较2026-09-24变化");
    expect(content).not.toContain("较5个交易日前");
    renderer!.unmount();

    const replayMeta = snapshot.flow_accel;
    if (!replayMeta) throw new Error("test snapshot must contain flow_accel");
    replayMeta.base_date = "2026-09-26";
    await act(async () => {
      renderer = create(React.createElement(SectorMainlineRadarDetails, { snapshot, sourceRouting: [] }));
    });
    const replayContent = renderer!.root.findAllByType("small").map((node) => text(node.props.children)).join("");
    expect(replayContent).toContain("较2026-09-26变化");
    expect(replayContent).not.toContain("较2026-09-24变化");
    renderer!.unmount();
  });
});
