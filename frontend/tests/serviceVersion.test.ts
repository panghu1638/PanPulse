/** 部署版本可见性（2026-10-15 联审定稿）：
 * 自动 git SHA 优于手动版本号（手动必忘 bump）——
 * - next.config.mjs：SHA 烤进 generateBuildId（资产 URL 指纹，杜绝旧包配新角标）
 *   + env NEXT_PUBLIC_GIT_SHA
 * - layout.tsx：右下角角标一眼验收「前端更新生效没」
 * 后端对偶端点是 /api/health（见 tests/test_api_smoke.py）。纯源码锁直测。 */
import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

const nextConfig = readFileSync(
  new URL("../next.config.mjs", import.meta.url),
  "utf8",
);
const layout = readFileSync(
  new URL("../app/layout.tsx", import.meta.url),
  "utf8",
);
const css = readFileSync(
  new URL("../app/globals.css", import.meta.url),
  "utf8",
);

describe("构建版本可见性", () => {
  it("next.config 烤 SHA 进构建 ID 与 NEXT_PUBLIC env", () => {
    expect(nextConfig).toContain("generateBuildId: () => GIT_SHA");
    expect(nextConfig).toContain("env: { NEXT_PUBLIC_GIT_SHA: GIT_SHA }");
    // 脏标记：有未提交改动混进运行代码时角标必须能看出来
    expect(nextConfig).toContain("-dirty");
  });

  it("layout 右下角角标展示构建版本", () => {
    expect(layout).toContain("service-version-badge");
    expect(layout).toContain("process.env.NEXT_PUBLIC_GIT_SHA");
  });

  it("角标样式存在且不挡交互", () => {
    expect(css).toContain(".service-version-badge");
    expect(css).toContain("pointer-events: none");
  });
});
