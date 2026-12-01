import { describe, expect, it } from "vitest";
import {
  SECTION_ID_OF,
  STAGE_KEYS,
  STAGE_TABS,
  type StageModule,
} from "../components/intraday/stageMode";

// 下拉式全览布局（2026-10-12 拍板，回改 9/27 主舞台 tab 模型）：模块清单、
// 数字键映射与滚动锚点 id 的单源纯函数。autoStageFor 时段驱动与图钉随
// 主舞台模型退场——全览下所有模块常驻渲染，无「此刻盯什么」的互斥选择。
// 此处锁三表一致性（互为镜像、顺序即数字键、锚点 id 稳定可深链）。
describe("stageMode 下拉式全览三表", () => {
  it("STAGE_TABS 顺序即数字键（键位=chips 序=区块序；10-17 预警提到 1，其余顺延）", () => {
    STAGE_TABS.forEach(({ value }, index) => {
      expect(STAGE_KEYS[String(index + 1)]).toBe(value);
    });
    expect(Object.keys(STAGE_KEYS)).toHaveLength(STAGE_TABS.length);
  });

  it("SECTION_ID_OF 覆盖全部模块且锚点 id 稳定（锚点滚动契约）", () => {
    const modules: StageModule[] = ["alerts", "digest", "ladder", "band", "heatmap", "curve", "sentiment", "skyeye"];
    for (const mod of modules) {
      expect(SECTION_ID_OF[mod]).toBe(`intraday-sec-${mod}`);
    }
    // 三表键集一致：没有孤儿模块，也没有死锚点
    expect(new Set(STAGE_TABS.map(({ value }) => value))).toEqual(new Set(modules));
    expect(new Set(Object.keys(SECTION_ID_OF))).toEqual(new Set(modules));
  });

  it("labels 与拍板一致（预警/定格/资金/天梯/天眼/节奏带/热力/情绪；11-12 资金提前）", () => {
    expect(STAGE_TABS).toHaveLength(8);
    expect(new Set(STAGE_TABS.map((t) => t.value)).size).toBe(8);
    expect(STAGE_TABS.map(({ label }) => label)).toEqual([
      "预警", "定格", "资金", "天梯", "天眼", "节奏带", "热力", "情绪",
    ]);
    expect(STAGE_KEYS["1"]).toBe("alerts");
    expect(STAGE_KEYS["3"]).toBe("curve");
    expect(STAGE_KEYS["4"]).toBe("ladder");
    expect(STAGE_KEYS["5"]).toBe("skyeye");
    expect(STAGE_KEYS["6"]).toBe("band");
    expect(STAGE_KEYS["7"]).toBe("heatmap");
    expect(STAGE_KEYS["8"]).toBe("sentiment");
  });
});
