import {
  SECTOR_GONE_TONE,
  brokenRateClass,
  mainlineTagText,
  relayToneClass,
} from "@/components/watch/watchFormat";
import { auctionGapOf, buildAuctionPreview } from "@/components/watch/AuctionPreviewStrip";
import { watchStatusLabel } from "@/components/watch/watchFormat";
import type { WatchRow } from "@/types";

/** 盘中自选增益（2026-09-17 两批）：主线徽标文案 / 环境条炸板率分档 /
 * 板块断线判因色调 / 接力判词色调 / 竞价预演模型——纯函数直测。 */

describe("mainlineTagText 主线徽标", () => {
  it("强度档=主线·N板，同频档=主线·同频", () => {
    expect(mainlineTagText({ resonance: false, limit_count: 3 })).toBe("主线·3板");
    expect(mainlineTagText({ resonance: false, limit_count: 2 })).toBe("主线·2板");
    expect(mainlineTagText({ resonance: true, limit_count: 1 })).toBe("主线·同频");
  });

  it("强度档家数缺省不渲染成「undefined板」", () => {
    expect(mainlineTagText({ resonance: false, limit_count: null })).toBe("主线·-板");
    expect(mainlineTagText({ resonance: false })).toBe("主线·-板");
  });
});

describe("brokenRateClass 环境条炸板率分档（百分数口径）", () => {
  it("≤20 健康（红=多头强）/ 20~35 变质（琥珀）/ >35 退潮（灰）", () => {
    expect(brokenRateClass(0)).toBe("is-ok");
    expect(brokenRateClass(20)).toBe("is-ok");
    expect(brokenRateClass(20.1)).toBe("is-warn");
    expect(brokenRateClass(35)).toBe("is-warn");
    expect(brokenRateClass(35.1)).toBe("is-rot");
    expect(brokenRateClass(80)).toBe("is-rot");
  });

  it("缺数据为空串（不冒充健康）", () => {
    expect(brokenRateClass(null)).toBe("");
  });
});

describe("SECTOR_GONE_TONE 板块断线判因", () => {
  it("断板=空头面（绿），失同频=中性（灰）", () => {
    expect(SECTOR_GONE_TONE["断板"]).toBe("r-down");
    expect(SECTOR_GONE_TONE["失同频"]).toBe("r-flat");
  });
});

describe("relayToneClass 接力判词色调", () => {
  it("接力日=红 / 半切换=琥珀 / 切换退潮=灰", () => {
    expect(relayToneClass("接力日")).toBe("is-relay");
    expect(relayToneClass("半切换")).toBe("is-half");
    expect(relayToneClass("切换/退潮")).toBe("is-switch");
  });
});

describe("auctionGapOf 竞价高低开分类", () => {
  it(">0 高开 / <0 低开 / =0 平开 / 停牌 null", () => {
    expect(auctionGapOf(3.2)).toBe("up");
    expect(auctionGapOf(-1.1)).toBe("down");
    expect(auctionGapOf(0)).toBe("flat");
    expect(auctionGapOf(null)).toBeNull();
  });
});

describe("buildAuctionPreview 竞价预演模型", () => {
  const row = (code: string, pct: number | null): WatchRow =>
    ({ code, name: `票${code}`, suspended: false, signals: [], pct_chg: pct }) as WatchRow;

  it("按竞价涨幅降序，停牌沉底；环境按高开/低开家数判定并点亮对应口诀", () => {
    const model = buildAuctionPreview([
      row("600001", -2.0), row("600002", 3.5), row("600003", null), row("600004", 0),
      row("600005", 1.0),
    ]);
    expect(model.rows.map((r) => r.code)).toEqual(["600002", "600005", "600004", "600001", "600003"]);
    expect(model.upCount).toBe(2);
    expect(model.downCount).toBe(1);
    expect(model.flatCount).toBe(1);
    expect(model.gapEnv).toBe("up");
    expect(model.litRule).toContain("高开看承接");
    expect(model.creed).toBe("弱则卖，不犹豫，不留念");
  });

  it("高开低开打平不点亮口诀（gapEnv=null）；低开多点亮低开修复", () => {
    const tie = buildAuctionPreview([row("600001", 1.0), row("600002", -1.0)]);
    expect(tie.gapEnv).toBeNull();
    expect(tie.litRule).toBeNull();
    const weak = buildAuctionPreview([row("600001", -0.5), row("600002", -2.0), row("600003", 1.0)]);
    expect(weak.gapEnv).toBe("down");
    expect(weak.litRule).toContain("低开看修复");
  });
});

describe("watchStatusLabel 主状态条时段标签（2026-09-17 复审 P3）", () => {
  const base = {
    clockReady: true,
    minuteOfDay: 10 * 60 + 30,
    weekday: 3,
    pollSeconds: 10,
  };

  it("时钟窗口优先于旧快照 in_session：午休整段不再挂着「盘中·10秒轮询」", () => {
    // 11:29 的最后一份快照 in_session=true，11:45 时钟必须压过它
    expect(watchStatusLabel({ ...base, minuteOfDay: 11 * 60 + 45, inSession: true }).label)
      .toBe("午休 · 13:00 续盘");
    // 收盘后同理（15:00-15:10 缓冲窗内快照可能还是 in_session=true 的旧值）
    expect(watchStatusLabel({ ...base, minuteOfDay: 15 * 60 + 5, inSession: true }).label)
      .toBe("已收盘 · 定格");
    // 13:00 后窗口重开：快照还是午休前的旧值也照样判「盘中」
    expect(watchStatusLabel({ ...base, minuteOfDay: 13 * 60 + 1, inSession: false }).live)
      .toBe(true);
  });

  it("交易日历最优先：非交易日不吃时钟窗口（周中节假日不得误标盘中）", () => {
    expect(watchStatusLabel({ ...base, isTradingDay: false, minuteOfDay: 10 * 60 }).label)
      .toBe("非交易日 · 定格");
  });

  it("时钟未落定退回快照兜底：clockReady 前 in_session 驱动，全无则「—」", () => {
    expect(watchStatusLabel({ ...base, clockReady: false, minuteOfDay: null, weekday: null, inSession: true }).live)
      .toBe(true);
    expect(watchStatusLabel({ ...base, clockReady: false, minuteOfDay: null, weekday: null }).label)
      .toBe("—");
  });

  it("早盘/开盘边界：9:29 待开盘，9:30 盘中；周末无日历时显式待开盘而非盘中", () => {
    expect(watchStatusLabel({ ...base, minuteOfDay: 9 * 60 + 29 }).label).toBe("待开盘 · 9:30 起跑");
    expect(watchStatusLabel({ ...base, minuteOfDay: 9 * 60 + 30 }).live).toBe(true);
    expect(watchStatusLabel({ ...base, weekday: 6, minuteOfDay: 10 * 60 }).label).toBe("待开盘 · 9:30 起跑");
  });
});
import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

describe("盘中盯单审查修复接线锁（2026-09-23）", () => {
  it("快照失败/降级不冒充空表，写删与刷新有忙态", () => {
    const page = readFileSync(new URL("../components/watch/WatchlistMonitorPage.tsx", import.meta.url), "utf8");
    expect(page).toContain('snapshot?.reason ? snapshot.reason');
    expect(page).toContain('error ? "自选快照暂不可用，请稍后重试"');
    expect(page).toContain("const refreshBusy = loading;");
    expect(page).toContain("disabled={refreshBusy}");
    expect(page).toContain("const [removingCode, setRemovingCode]");
    expect(page).toContain("disabled={removingCode === row.code}");
  });

  it("轮询日期来自挂载后时钟，不在渲染路径读当日日期", () => {
    const page = readFileSync(new URL("../components/watch/WatchlistMonitorPage.tsx", import.meta.url), "utf8");
    // 2026-10-22 推送区块下线：推送轮询随区块移除，today 中间变量一并退场
    expect(page).toContain('date: now.format("YYYY-MM-DD")');
    expect(page).not.toContain("const today = dayjs().format(\"YYYY-MM-DD\")");
  });

  it("排序按钮暴露 pressed 状态", () => {
    const page = readFileSync(new URL("../components/watch/WatchlistMonitorPage.tsx", import.meta.url), "utf8");
    expect(page).toContain("aria-pressed={sortKey === key}");
  });

  it("提醒音等待 resume 后试播；复制失败不显示已复制", () => {
    const sound = readFileSync(new URL("../components/watch/alertSound.ts", import.meta.url), "utf8");
    expect(sound).toContain("export async function unlockAudio()");
    expect(sound).toContain("await audioCtx.resume()");

    const row = readFileSync(new URL("../components/watch/WatchStockRow.tsx", import.meta.url), "utf8");
    expect(row).toContain('copyState === "failed" ? "复制失败"');
    expect(row).toContain("copyTimerRef.current");
  });
});
