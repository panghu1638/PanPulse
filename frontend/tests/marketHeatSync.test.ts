import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

const page = readFileSync(new URL("../app/page.tsx", import.meta.url), "utf8");
const dashboard = readFileSync(new URL("../components/MarketHeatDashboard.tsx", import.meta.url), "utf8");
const trust = readFileSync(new URL("../components/market-heat/DataTrustBar.tsx", import.meta.url), "utf8");

describe("market heat date and export consistency", () => {
  it("lifts the market date into the parent workspace", () => {
    // verdictOverride 注入（2026-08-30）：工作台已持跟日判词，嵌入仪表盘停自拉免同页双请求
    // onPickStock 注入（2026-09-05）：盘面总览梯队列/龙虎榜/断板高危行内 ↗ 直达个股复盘
    expect(page).toContain('<MarketHeatDashboard embedded date={date} latestTradeDate={latestTradeDate} onDateChange={onDashboardDateChange} initialSelectedSector={drilledSector} initialSelectedFamily={drilledFamily} verdictOverride={marketVerdict} onPickStock={onPickNewsStock} holdingSectorAlerts={holdingSectorAlerts} macroEvents={macroEvents} onOpenHotMoney={() => changeAppView("hotmoney")} />');
    expect(page).not.toContain("void refreshMarket(today).then");
    expect(dashboard).toContain("date?: string");
    expect(dashboard).toContain("verdictOverride?: MarketVerdictResponse | null;");
    expect(dashboard).toContain("onDateChange?: (value: string) => void");
    expect(dashboard).toContain("const date = controlledDate || internalDate;");
    expect(dashboard).toContain("if (onDateChange) onDateChange(result.trade_date);");
  });

  it("does not fetch the market overview twice on initial load", () => {
    // 2026-09-18 P2-2：渲染期读日烧构建时刻已改空串占位+挂载落定（防 hydration 错配）
    expect(page).toContain('const [date, setDate] = useState("");');
    expect(page).not.toContain("void refreshMarket(today)");
  });

  it("awaits deferred evidence modules before exporting PNG", () => {
    expect(dashboard).toContain("const loadEvidence = useCallback");
    expect(dashboard).toContain("loadBoards()");
    // 龙虎榜 2026-11-04 恢复总览常驻；03 核验矩阵同随证据懒加载
    expect(dashboard).toContain("verificationMatrix.load(tradeDate)");
    expect(dashboard).toContain("loadHotMoney(tradeDate)");
    expect(dashboard).toContain("lowEtf.load(tradeDate)");
    expect(dashboard).toContain("loadTechnologyFlow(tradeDate)");
    expect(dashboard).toContain("await loadEvidence(date, true)");
  });

  it("labels deferred evidence instead of pretending it is loading", () => {
    expect(trust).toContain("待进入证据区加载");
    expect(trust).toContain("待加载");
    expect(dashboard).toContain("deferred={!evidenceActivated}");
  });
});
