import React from "react";
import { act, create, type ReactTestInstance, type ReactTestRenderer } from "react-test-renderer";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import ScreenerCourtPanel from "@/components/ScreenerCourtPanel";
import * as api from "@/lib/api";

vi.mock("@/lib/api", () => ({
  getScreenerCourt: vi.fn(),
  getScreenerCourtDetail: vi.fn(),
  createScreenerCourtSnapshot: vi.fn(),
  listScreenerCourtSnapshots: vi.fn(),
}));

function text(node: ReactTestInstance | string): string {
  return typeof node === "string" ? node : node.children.map(text).join("");
}

const sampleCourt: api.ScreenerCourtResponse = {
  contract_version: "court-v1",
  code_hash: "abc1234",
  params: {
    cost: 0.2,
    costs_sensitivity: [0.1, 0.2, 0.3],
    min_n: 50,
    min_days: 20,
    boot: 10000,
    seed: 20261103,
    stop_loss_pct: -5.0,
    high_open_chase_pct: 5.0,
  },
  trial_space: {
    active_count: 2,
    archived_count: 1,
    archived_with_live_trials: 1,
    total_trials: 3,
    archive_max_date: "20261102",
    use_live_batches_filter: true,
  },
  reconciliation: {
    total_reviews: 14,
    matched_n: 0,
    avg_entry_slippage_pct: null,
    tolerance_pct: 0.3,
    min_trades: 30,
    status: "insufficient_reviews",
    status_label: "实盘样本不足(0/30笔)",
  },
  items: [
    {
      screener_id: 19,
      name: "一进二·换手首板",
      hold_days: 1,
      benchmark: "000300.SH",
      archived: false,
      verdict: {
        code: "inconclusive",
        label: "证据不足",
        locked: false,
        reason: "聚类95%区间跨越0",
      },
      audit_verdict: "证据不足",
      audit_verdict_bonf: "证据不足",
      shadow: { n: 0, days: 0, mean: null, lo: null, hi: null },
      stats: {
        n: 98, days: 25, mean: 0.56, day_mean: 0.41, median: 0.2,
        lo: -0.76, hi: 1.95, blo: -1.36, bhi: 2.54, block_lo: -0.8, block_hi: 1.8,
        p_value: 0.42, q_value: 0.76, dsr: 0.30, win: 50, avg_win: 4.4, avg_loss: -3.3,
        payoff: 1.34, trimmed_mean: 0.13, cvar5: -9.06, top3_share_pct: 28.5, skew: 0.4, needed_days: 120,
      },
      microstructure: {
        total_n: 98, archive_covered_n: 45, archive_coverage_pct: 45.9, archive_max_date: "20261102",
        minute_covered_n: 9, minute_coverage_pct: 9.2, minute_note: "仅抽样",
        mfe_median: 5.24, mfe_mean: 5.8, mae_median: -3.86, mae_mean: -4.2,
        stop_hit_rates: { "3": 55, "5": 36, "7": 18 },
        waterfall: {
          paper_mean: 0.76, unbuyable_count: 5, unbuyable_rate_pct: 4.9,
          high_open_covered_n: 45, high_open_chase_rate_pct: 22.2, ex_chase_net_mean: 0.35,
          cost_drag: -0.2, limit_down_exit_count: 1, limit_down_exit_rate_pct: 2.2,
          stop_loss_pct: -5.0, stop_adjusted_net_mean: 0.18, net_expectancy: 0.56,
        },
      },
      counterfactual: {
        basis: "t0_close", basis_note: "同基线 t0_close",
        covered_n: 45, total_n: 98, coverage_pct: 45.9,
        pick_t0_mean: 1.1, market_ew_mean: 0.74, alpha_vs_ew_mean: 0.36, ci_lo: -0.9, ci_hi: 1.6,
      },
      overlap: { overlap_rate_pct: 12.2, unique_n: 86, unique_mean_net: 0.62 },
      walk_forward: {
        days: 25, early_half_mean: 0.7, recent_half_mean: 0.4, delta_recent_minus_early: -0.3,
        decay_status: "stable", decay_label: "相对稳定",
        windows: [{ start_date: "2026-09-08", end_date: "2026-10-10", days: 10, n: 40, net_mean: 0.7 }],
      },
      posture_buckets: {
        attack: { n: 10, days: 4, mean: 1.2, lo: -1.0, hi: 3.1, eligible: false },
        trial: { n: 40, days: 11, mean: 0.4, lo: -1.1, hi: 1.9, eligible: false },
        defend: { n: 48, days: 10, mean: 0.6, lo: -0.8, hi: 2.0, eligible: false },
      },
      excluded: {},
    },
    {
      screener_id: 27,
      name: "活口·该弱不弱",
      hold_days: 2,
      benchmark: "000300.SH",
      archived: false,
      verdict: {
        code: "insufficient",
        label: "样本不足·锁死",
        locked: true,
        reason: "需同时满足 n≥50 且 交易日≥20（当前 6 笔 / 3 日）",
      },
      audit_verdict: "样本不足",
      audit_verdict_bonf: "样本不足",
      shadow: { n: 12, days: 4, mean: 1.1, lo: -0.5, hi: 2.8 },
      stats: {
        n: 6, days: 3, mean: 1.59, day_mean: 1.59, median: 1.2,
        lo: 0.74, hi: 3.79, blo: 0.74, bhi: 3.79, block_lo: 0.74, block_hi: 3.79,
        p_value: 0.1, q_value: 0.2, dsr: null, win: 67, avg_win: 7.3, avg_loss: -9.8,
        payoff: 0.74, trimmed_mean: null, cvar5: -10.55, top3_share_pct: 90, skew: null, needed_days: 15,
      },
      microstructure: {
        total_n: 6, archive_covered_n: 0, archive_coverage_pct: 0, archive_max_date: "20261102",
        minute_covered_n: 0, minute_coverage_pct: 0, minute_note: "仅抽样",
        mfe_median: null, mfe_mean: null, mae_median: null, mae_mean: null,
        stop_hit_rates: { "3": null, "5": null, "7": null },
        waterfall: {
          paper_mean: 1.79, unbuyable_count: 0, unbuyable_rate_pct: 0,
          high_open_covered_n: 0, high_open_chase_rate_pct: null, ex_chase_net_mean: null,
          cost_drag: -0.2, limit_down_exit_count: 0, limit_down_exit_rate_pct: null,
          stop_loss_pct: -5.0, stop_adjusted_net_mean: null, net_expectancy: 1.59,
        },
      },
      counterfactual: {
        basis: "t0_close", basis_note: "同基线 t0_close",
        covered_n: 0, total_n: 6, coverage_pct: 0,
        pick_t0_mean: null, market_ew_mean: null, alpha_vs_ew_mean: null, ci_lo: null, ci_hi: null,
      },
      overlap: { overlap_rate_pct: 0, unique_n: 6, unique_mean_net: 1.59 },
      walk_forward: {
        days: 3, early_half_mean: null, recent_half_mean: null, delta_recent_minus_early: null,
        decay_status: "insufficient", decay_label: "交易日不足", windows: [],
      },
      posture_buckets: {},
      excluded: {},
    },
  ],
};

let renderer: ReactTestRenderer;

beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(api.getScreenerCourt).mockResolvedValue(sampleCourt);
  vi.mocked(api.listScreenerCourtSnapshots).mockResolvedValue({ items: [] });
  vi.mocked(api.getScreenerCourtDetail).mockResolvedValue({
    contract_version: "court-v1",
    code_hash: "abc1234",
    trial_space: sampleCourt.trial_space,
    params: sampleCourt.params,
    reconciliation: sampleCourt.reconciliation,
    item: sampleCourt.items[0],
    cost_sensitivity: [
      { cost: 0.1, mean: 0.66, lo: -0.66, hi: 2.05, verdict: sampleCourt.items[0].verdict },
      { cost: 0.2, mean: 0.56, lo: -0.76, hi: 1.95, verdict: sampleCourt.items[0].verdict },
      { cost: 0.3, mean: 0.46, lo: -0.86, hi: 1.85, verdict: sampleCourt.items[0].verdict },
    ],
  });
  vi.mocked(api.createScreenerCourtSnapshot).mockResolvedValue({
    id: 1,
    snapshot_date: "2026-12-09",
    contract_version: "court-v1",
    code_hash: "abc1234",
    total_trials: 3,
    sha256_digest: "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
  });
});

afterEach(async () => {
  if (renderer) await act(async () => renderer.unmount());
});

describe("ScreenerCourtPanel 单源实证法庭", () => {
  it("展示试验空间、幸存者分母、硬锁状态与交易可执行性显微镜", async () => {
    const onSelect = vi.fn();
    await act(async () => {
      renderer = create(
        React.createElement(ScreenerCourtPanel, {
          selectedId: 19,
          onSelectScreener: onSelect,
          refreshKey: 0,
        }),
      );
    });
    const out = text(renderer.root);
    expect(out).toContain("策略实证法庭 · 单源裁判");
    expect(out).toContain("N=3");
    expect(out).toContain("实盘样本不足(0/30笔)");
    expect(out).toContain("样本不足·锁死");
    expect(out).toContain("执行损耗瀑布");
    expect(out).toContain("盘中路径风险");
    expect(out).toContain("反事实基准");
    expect(out).toContain("影12");
  });

  it("点击固化前向快照写入 SHA-256 账本提示", async () => {
    await act(async () => {
      renderer = create(
        React.createElement(ScreenerCourtPanel, {
          selectedId: 27,
          onSelectScreener: vi.fn(),
          refreshKey: 0,
        }),
      );
    });
    const outBefore = text(renderer.root);
    expect(outBefore).toContain("硬锁状态");
    const snapBtn = renderer.root
      .findAllByType("button")
      .find((b) => text(b).includes("固化前向快照"))!;
    await act(async () => {
      snapBtn.props.onClick();
    });
    expect(api.createScreenerCourtSnapshot).toHaveBeenCalledWith(0.2);
    expect(text(renderer.root)).toContain("SHA-256 0123456789");
  });
});
