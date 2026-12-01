import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

// 2026-08-23 开盘啦对标两功能的接线锁（L1 竞价异动个股三榜 + L2 封单衰减榜）：
// 后端契约 = auction_snapshot.boards{grab,gap_up,gap_down} 与 /market/seal-decay
// （2026-08-30 封单衰减并入炸板预警面板 BreakWarningPanel）
describe("kpl benchmark boards wiring", () => {
  const band = readFileSync(new URL("../components/intraday/IntradayStateBand.tsx", import.meta.url), "utf8");
  const page = readFileSync(new URL("../components/IntradayRhythmPage.tsx", import.meta.url), "utf8");
  const warning = readFileSync(new URL("../components/intraday/BreakWarningPanel.tsx", import.meta.url), "utf8");
  const api = readFileSync(new URL("../lib/api.ts", import.meta.url), "utf8");
  const types = readFileSync(new URL("../types/index.ts", import.meta.url), "utf8");
  const sources = readFileSync(new URL("../../backend/market_sources.py", import.meta.url), "utf8");
  const snapshots = readFileSync(new URL("../../backend/limit_pool_snapshots.py", import.meta.url), "utf8");
  const stocksApi = readFileSync(new URL("../../backend/stocks_api.py", import.meta.url), "utf8");

  it("renders three auction boards from auction_snapshot.boards", () => {
    expect(band).toContain("auction?.boards");
    expect(band).toContain('title="抢筹榜"');
    expect(band).toContain('title="高开榜"');
    expect(band).toContain('title="低开风险榜"');
    expect(band).toContain("auction.boards.grab");
    expect(band).toContain("auction.boards.gap_up");
    expect(band).toContain("auction.boards.gap_down");
  });

  it("backend curates boards and never ships full auction items", () => {
    expect(sources).toContain("def _auction_boards(");
    expect(sources).toContain('key != "items"');
    // 抢筹榜必须是高开×竞价额：pct_chg > 0 的票才有资格
    expect(sources).toContain('if i["pct_chg"] > 0');
  });

  it("persists seal amounts per bucket with migration for old tables", () => {
    expect(snapshots).toContain("ADD COLUMN seals TEXT");
    expect(snapshots).toContain('row.get("sealed_amount_yi") is not None');
    expect(snapshots).toContain("def get_seal_decay_view(");
    // 峰值门槛必须存在：小封单的缩水百分比是噪声
    expect(snapshots).toContain("SEAL_DECAY_PEAK_MIN_YI");
  });

  it("exposes seal decay endpoint and frontend fetches it uncached", () => {
    expect(stocksApi).toContain("/market/seal-decay");
    expect(api).toContain("/market/seal-decay");
    expect(types).toContain("interface SealDecayResponse");
  });

  it("mounts the merged break-warning panel in the alert rail behind the holiday gate", () => {
    // 断板高危（规则）+ 封单衰减 合并面板：同一决策「会不会炸」两路信号一屏
    // 2026-09-27 主舞台模型：面板迁入预警窄条抽屉（AlertRail），恒挂载只折叠
    expect(page).toContain("<BreakWarningPanel");
    expect(page).toContain("<AlertRail");
    expect(warning).toContain("buildLiveHighRisk");
    expect(warning).toContain("getMarketSealDecay");
    // 节假日/交易窗口闸统一走 useIntradayMinutePolling（todayIsTradingDay=false 停轮询）
    expect(warning).toContain("useIntradayMinutePolling");
    // 换日清残影：旧日榜单加载期间不得渲染
    expect(warning.indexOf("setDecay(null)")).toBeLessThan(warning.indexOf("void loadDecay(date)"));
  });

  it("keeps danger signals reachable: alert rail one-liner with high-risk badge (2026-09-27 主舞台)", () => {
    // 高危摘要与面板同一规则源 buildLiveHighRisk；预警窄条常驻页面底部
    // （高危/衰减/突变计数一行，点开抽屉看全量），危险信号零点击可见
    expect(page).toContain('from "@/lib/openingDashboard"');
    expect(page).toContain("buildLiveHighRisk(pools.upStocks)");
    // 计算链完整：pools.upStocks → highRiskCount（useMemo）→ AlertRail 高危徽标
    expect(page).toContain("const highRiskCount = useMemo(");
    expect(page).toContain("highRiskCount={highRiskCount}");
    const rail = readFileSync(new URL("../components/intraday/AlertRail.tsx", import.meta.url), "utf8");
    expect(rail).toContain('{live ? "高危" : "档案高危"} {highRiskCount}');
    expect(rail).toContain("封单衰减 {sealDecayCount}");
  });
});
