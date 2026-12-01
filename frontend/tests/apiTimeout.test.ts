import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

describe("API 请求预算", () => {
  it("核验矩阵的浏览器与 Next 代理均沿用判词类 60s 预算", () => {
    const api = readFileSync(new URL("../lib/api.ts", import.meta.url), "utf8");
    const nextConfig = readFileSync(new URL("../next.config.mjs", import.meta.url), "utf8");
    const match = api.match(/export function getVerificationMatrix[\s\S]*?\n}/);

    expect(match).not.toBeNull();
    expect(api).toMatch(/^const VERDICT_TIMEOUT_MS = 60_000;$/m);
    expect(match?.[0]).toMatch(
      /jget<VerificationMatrixResponse>\(\s*`[^`]+`,\s*VERDICT_TIMEOUT_MS,?\s*\)/,
    );
    expect(nextConfig).toMatch(/experimental:\s*\{\s*proxyTimeout:\s*60_000,?\s*\}/);
  });
});
