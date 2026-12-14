import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

/* 9/18 七板块审查修复的接线锁（前端行为以源码锁+模型纯函数为准） */

const page = readFileSync(new URL("../app/page.tsx", import.meta.url), "utf8");
const rhythm = readFileSync(new URL("../components/IntradayRhythmPage.tsx", import.meta.url), "utf8");
const ladder = readFileSync(new URL("../components/market-heat/MarketCoreLadder.tsx", import.meta.url), "utf8");
const digest = readFileSync(new URL("../components/intraday/SectorLimitDigest.tsx", import.meta.url), "utf8");
const roundDigest = readFileSync(new URL("../components/intraday/RoundChangeDigest.tsx", import.meta.url), "utf8");

describe("9/18 审查修复接线锁", () => {
  it("P2-3：总览/节奏两大渲染体 error 分支不再整体隐藏保留数据", () => {
    // 有保留数据时错误降级为顶部提示条；只有「错误且无数据」才整块报错
    expect(ladder).toContain("error && upStocks.length + downStocks.length + brokenStocks.length === 0");
    expect(ladder).toContain("本桶刷新失败，下方仍为最近成功数据");
    expect(digest).toContain("error && empty ?");
    expect(digest).toContain("本轮三池刷新失败，下方仍为最近成功数据");
  });

  it("P2-4：本轮重点变化传入桶快照真实归属日（盘前/非交易日不再冒充实时）", () => {
    // 2026-12-09 瘦身主包：RoundChangeDigest 挂载下线（文件保留供单测与回退）——页面上不再有
    // 「本轮重点变化」渲染体，自然不会冒充实时；组件自身的归属日守卫原样保留，回退挂载即生效
    expect(rhythm).not.toContain("<RoundChangeDigest");
    expect(rhythm).not.toContain('from "./intraday/RoundChangeDigest"');
    expect(roundDigest).toContain("dataDate: snapshots && snapshots.length > 0 ? snapshotsDate ?? undefined : null");
  });

  // 2026-10-22 推送区块下线：盯单新上榜轻音（P2-5）随推送流一并移除，测例退场

  it("P2-2：主页渲染期不再读日（空串占位+挂载落定）", () => {
    expect(page).toContain('const [date, setDate] = useState("");');
  });
});
