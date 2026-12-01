import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import VerdictHeroStrip from "@/components/market-heat/VerdictHeroStrip";
import type { MarketVerdictResponse, VolumePriceState } from "@/types";

export function verdict(patch: Partial<MarketVerdictResponse> = {}): MarketVerdictResponse {
  return {
    trade_date: "2026-10-23",
    phase: "repair",
    phase_label: "修复",
    candidate: "repair",
    candidate_label: "修复",
    streak: 1,
    pending_note: null,
    posture: "前排试错",
    posture_class: "trial",
    posture_class_label: "试错",
    effective_permission: "forbidden",
    effective_max_position_pct: 0,
    permission_reasons: [],
    display_title: "风控未解除 · 只观察不开仓",
    display_action: "只处理持仓，不开新仓；情绪信号仅作观察",
    emotion_subtitle: "情绪相位：修复 · 前排试错",
    permission_gates: [
      { label: "上证MA20", current: "3690.48 / 3803.88", target: "收盘≥MA20", achieved: false },
      { label: "板块确认", current: "0个", target: "≥1个", achieved: false },
      { label: "涨停广度", current: "82家", target: "≥70家", achieved: true },
      { label: "跌停收敛", current: "6家", target: "≤10家", achieved: true },
      { label: "趋势相位", current: "修复期", target: "修复期", achieved: true },
      { label: "融资杠杆", current: "加速去杠杆", target: "非defense", achieved: false },
    ],
    summary: "",
    action: "小范围验证主线前排，不追被动跟涨",
    avoid: "",
    unlock_conditions: [
      { label: "修复继续扩散", current: "上涨81%", target: "≥50%", achieved: true },
    ],
    title: "接力抱团 · 只做核心",
    scope: "局部抱团",
    combined_note: null,
    up_ratio: 81,
    down_ratio: 15,
    regime: { phase: "修复期", detail: "", confirmed: true, streak: 1, transition: "" },
    evidence: {
      up_ratio: 81,
      down_ratio: 15,
      limit_up: 82,
      limit_down: 6,
      premium: 3.38,
      premium_samples: 33,
      promotion_rate: 40,
      highest_board: 2,
      zha_ban_rate: null,
      limit_down_feedback: null,
      mainline_count: 0,
      estimated: false,
    },
    is_preview: false,
    previous_verdict: null,
    posture_stats: [],
    transition_stats: [],
    stats_note: "",
    generated_at: "2026-10-24T05:00:00+08:00",
    ...patch,
  } as MarketVerdictResponse;
}

function render(value: MarketVerdictResponse | null) {
  return renderToStaticMarkup(createElement(VerdictHeroStrip, {
    verdict: value,
    readout: {
      verdict: "备用读数",
      scope: "备用范围",
      repairFailed: false,
      previousLimitUp: 33,
      previousLimitDown: 6,
      limitUpChangePct: 100,
      damageConverging: true,
      sectorNames: [],
      leaderNames: [],
      riskNames: [],
      verification: "",
    },
  }));
}

describe("VerdictHeroStrip permission alignment", () => {
  it("renders a three-line verdict summary with permission, gate count, and phase sequence", () => {
    const html = render(verdict({
      phase_sequence: [
        { trade_date: "2026-10-23", phase: "repair", phase_label: "修复", posture_class: "trial" },
      ],
      phase_flips_10d: 7,
    }));
    expect(html).toContain("风控未解除 · 只观察不开仓");
    expect(html).toContain("<strong>做：</strong>只处理持仓，不开新仓");
    expect(html).toContain("<strong>不做：</strong>--");
    // D3（2026-11-04）：权限看判词卡只留权限词，数字上限看闸卡——徽章不再带「（上限 X%）」
    expect(html).toContain("禁止新开仓");
    expect(html).not.toContain("上限");
    expect(html).toContain("仓位门槛 3/6");
    expect(html).toContain("当前：修复 · 持续1日");
    expect(html).toContain("近10日切换7次，轮动反复，非趋势");
    expect(html).not.toContain('title="2026-10-23 修复"');
    expect(html).not.toContain("接力抱团 · 只做核心");
  });

  it("keeps gate details, emotion conditions, volume state, and posture table in collapsed evidence details", () => {
    const html = renderToStaticMarkup(createElement(VerdictHeroStrip, {
      verdict: verdict({
        posture_stats: [{
          posture_class: "defend",
          posture_class_label: "防守",
          next_eqw_samples: 12,
          next_eqw_return_pct: 0.5,
        }] as MarketVerdictResponse["posture_stats"],
      }),
      readout: {
        verdict: "备用读数",
        scope: "备用范围",
        repairFailed: false,
        previousLimitUp: 33,
        previousLimitDown: 6,
        limitUpChangePct: 100,
        damageConverging: true,
        sectorNames: [],
        leaderNames: [],
        riskNames: [],
        verification: "",
      },
      volumePriceState: {
        status: "ok",
        grid: "放量上涨",
        ratio: 1.23,
        verdict_note: "量价状态参考",
      } as VolumePriceState,
    }));
    expect(html).toContain("仓位门槛");
    expect(html).toContain("上证MA20");
    expect(html).toContain("情绪转强条件");
    expect(html).toContain("情绪相位：修复 · 前排试错");
    // 占比只出现一次且在依据区：emotion_subtitle 恒有值，写成 || 回退会让占比整句消失
    expect(html).toContain("上涨 81% / 下跌 15%");
    expect(html.indexOf("上涨 81% / 下跌 15%")).toBeGreaterThan(html.indexOf('<details class="verdict-evidence-drawer">'));
    expect(html).toContain("今日量价状态");
    expect(html).toContain("防守");
    expect(html).toContain("MA20未站上时，阶梯四条全满足且杠杆非defense可替代解锁");
    expect(html).toContain('<details class="verdict-evidence-drawer">');
    expect(html.indexOf('<details class="verdict-evidence-drawer">')).toBeLessThan(html.indexOf("上证MA20"));
  });

  it("falls back to legacy fields when new fields are missing", () => {
    const html = render(verdict({
      display_title: undefined,
      display_action: undefined,
      emotion_subtitle: undefined,
      permission_gates: undefined,
    }));
    expect(html).toContain("接力抱团 · 只做核心");
    expect(html).toContain("小范围验证主线前排");
    expect(html).toContain("交易姿态 前排试错");
    expect(html).not.toContain("仓位门槛");
  });
});
