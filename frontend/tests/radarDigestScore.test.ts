import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

const strip = readFileSync(new URL("../components/RadarDigestStrip.tsx", import.meta.url), "utf8");
const globalStyles = readFileSync(new URL("../app/globals.css", import.meta.url), "utf8");
const backend = readFileSync(new URL("../../backend/tushare_client.py", import.meta.url), "utf8");

describe("雷达摘要：分数徽章与判词降级路由", () => {
  it("摘要行展示雷达结构分（与作战条同源），缺分/零分不渲染", () => {
    expect(strip).toContain('className="radar-digest-score"');
    expect(strip).toContain("Math.round(item.score)");
    expect(strip).toContain("item.score != null && item.score > 0");
    expect(globalStyles).toContain(".radar-digest-score {");
  });

  it("后端降级路由：撤退/兑现进风险组，不再一律扔回流观察（真单测在 tests/test_radar_digest.py）", () => {
    expect(backend).toContain('state in ("retreat", "distribution")');
    expect(backend).toContain("demoted_risks");
    expect(backend).toContain('digest["risks"] = demoted_risks + risks');
    // decision_label 与 state_label 必须同步覆盖，防降级条目顶着雷达旧文案。
    // 三处：watch 分流、risks 分流，以及 strong_industries/weak_industries 对齐
    // （2026-10-24 新增，确认主线为 0 时不许残留「主线确认」）。
    expect(backend.match(/"decision_label": label,/g)).toHaveLength(3);
  });
});
