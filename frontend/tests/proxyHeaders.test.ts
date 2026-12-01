import { describe, expect, it } from "vitest";

import {
  stripProxyCredentialHeaders,
  WRITE_CREDENTIAL_HEADERS,
} from "@/lib/proxyHeaders";

describe("stripProxyCredentialHeaders（2026-10-30 审查 C1 双实例剥离）", () => {
  it("本机边缘：只剥 marker/secret，保留 Origin/Referer", () => {
    const headers = new Headers({
      "X-Stock-Review-Client": "decision-workbench",
      "X-Stock-Review-Proxy-Secret": "abc",
      Origin: "http://localhost:3000",
      Referer: "http://localhost:3000/x",
      "Content-Type": "application/json",
    });
    const out = stripProxyCredentialHeaders(headers, true);
    expect(out).not.toBeNull();
    for (const h of WRITE_CREDENTIAL_HEADERS) expect(out!.has(h)).toBe(false);
    expect(out!.get("Origin")).toBe("http://localhost:3000");
    expect(out!.get("Referer")).toBe("http://localhost:3000/x");
    expect(out!.get("Content-Type")).toBe("application/json");
  });

  it("远程边缘：伪造的 Origin/Referer 也一并剥离（防冒充本机浏览器写）", () => {
    const headers = new Headers({
      "X-Stock-Review-Client": "decision-workbench",
      Origin: "http://localhost:3000",
      Referer: "http://127.0.0.1:3000/api/x",
    });
    const out = stripProxyCredentialHeaders(headers, false);
    expect(out).not.toBeNull();
    expect(out!.has("origin")).toBe(false);
    expect(out!.has("referer")).toBe(false);
    expect(out!.has("x-stock-review-client")).toBe(false);
  });

  it("无凭据头时返回 null（免克隆）", () => {
    const headers = new Headers({ "Content-Type": "application/json" });
    expect(stripProxyCredentialHeaders(headers, false)).toBeNull();
    expect(stripProxyCredentialHeaders(headers, true)).toBeNull();
  });
});

describe("本地启动脚本安全边界（公开版开箱不 403 且远程只读）", () => {
  it("dev/start 默认经 run-next.mjs 走 127.0.0.1 + GPGZT_LOCAL_EDGE=1，start:remote 走只读", async () => {
    const { readFileSync } = await import("node:fs");
    const pkg = JSON.parse(readFileSync(new URL("../package.json", import.meta.url), "utf8"));
    const launcher = readFileSync(new URL("../scripts/run-next.mjs", import.meta.url), "utf8");

    expect(pkg.scripts.dev).toBe("node scripts/run-next.mjs dev");
    expect(pkg.scripts.start).toBe("node scripts/run-next.mjs start");
    expect(pkg.scripts["start:remote"]).toBe("node scripts/run-next.mjs start --remote");
    expect(launcher).toContain('defaultHost = isRemote ? "0.0.0.0" : "127.0.0.1"');
    expect(launcher).toContain('LOOPBACK_HOSTS = new Set(["127.0.0.1", "localhost", "::1"])');
    expect(launcher).toContain("isTrustedLoopback = !isRemote && LOOPBACK_HOSTS.has(effectiveHost)");
    expect(launcher).toContain('env.GPGZT_LOCAL_EDGE = "1"');
    expect(launcher).toContain("delete env.GPGZT_LOCAL_EDGE");
  });
});
