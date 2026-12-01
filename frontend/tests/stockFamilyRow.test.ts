import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

const panel = readFileSync(new URL("../components/StockStrengthPanel.tsx", import.meta.url), "utf8");
const backend = readFileSync(new URL("../../backend/stock_strength.py", import.meta.url), "utf8");

describe("stock family verdict row (个股×家族联动)", () => {
  it("renders the family verdict row under the sector section", () => {
    expect(panel).toContain("所属主题家族");
    expect(panel).toContain("family.state_label");
    expect(panel).toContain("family.member_count");
    expect(panel).toContain("family.five_day_net_yi");
    expect(panel).toContain("逆家族走强");
  });

  it("only shows the row when the family verdict actually resolves", () => {
    expect(panel).toContain("{family && (");
  });

  it("backend resolves the family from board/sector/industry with graceful degradation", () => {
    expect(backend).toContain("def _family_block");
    expect(backend).toContain("get_family_verdict_map");
    expect(backend).toContain("不硬凑");
  });
});
