import { execSync } from "node:child_process";

// 运行代码的 git 提交（+脏标记），构建时烤进产物（2026-10-15 联审：
// 自动 git SHA 优于手动版本号——手动必忘 bump）。
// - generateBuildId：SHA 作为构建 ID → 资产 URL 自带指纹，浏览器/代理
//   永远拿到新包（只设 NEXT_PUBLIC 不设这个，会出现「角标显新 SHA 但
//   真包是旧的」的更糟状态——claude-partner 联审补充）
// - env：NEXT_PUBLIC_GIT_SHA 供右下角角标展示
const GIT_SHA = (() => {
  try {
    const sha = execSync("git rev-parse --short HEAD").toString().trim();
    const dirty = execSync("git status --porcelain").toString().trim();
    return sha ? (dirty ? `${sha}-dirty` : sha) : "unknown";
  } catch {
    return "unknown";
  }
})();

function normalizeBasePath(raw) {
  let value = (raw || "").trim();
  if (!value) return "";
  if (/^https?:\/\//i.test(value)) {
    try {
      value = new URL(value).pathname;
    } catch {
      return "";
    }
  }
  value = value.replace(/\/+$/, "");
  if (!value || value === "/") return "";
  return value.startsWith("/") ? value : `/${value}`;
}

const IS_DEMO_EXPORT = process.env.NEXT_DEMO_EXPORT === "1";
const DEMO_BASE_PATH = IS_DEMO_EXPORT
  ? normalizeBasePath(process.env.NEXT_PUBLIC_BASE_PATH)
  : "";

/** @type {import('next').NextConfig} */
const nextConfig = {
  reactStrictMode: true,
  generateBuildId: () => GIT_SHA,
  env: { NEXT_PUBLIC_GIT_SHA: GIT_SHA },
  ...(IS_DEMO_EXPORT
    ? {
        output: "export",
        trailingSlash: true,
        images: { unoptimized: true },
        env: {
          NEXT_PUBLIC_GIT_SHA: GIT_SHA,
          NEXT_PUBLIC_DEMO_MODE: "1",
          NEXT_PUBLIC_BASE_PATH: DEMO_BASE_PATH,
        },
        ...(DEMO_BASE_PATH ? { basePath: DEMO_BASE_PATH } : {}),
      }
    : {}),
  // 生产构建单独落 .next-prod：常驻生产服务（计划任务 next start）与
  // 临时起的开发服务（next dev）互不覆盖对方的构建产物；
  // 静态演示导出（NEXT_DEMO_EXPORT=1）默认落 out/，与 GitHub Pages 上传路径对齐。
  distDir: process.env.NEXT_DIST_DIR || (IS_DEMO_EXPORT ? "out" : ".next"),
  // 判词类冷接口可能超过 Next 代理默认 30s；与前端 60s 请求预算对齐
  experimental: { proxyTimeout: 60_000 },
  ...(IS_DEMO_EXPORT
    ? {}
    : {
        // 数据接口与页面同源：/api/* 由 Next 服务端代理到本机后端，
        // 远程设备（iPad 经 Tailscale）只连前端一个地址，无跨域与第二端口依赖
        async rewrites() {
          const backendOrigin = (
            process.env.BACKEND_ORIGIN ||
            process.env.NEXT_PUBLIC_API_BASE ||
            "http://127.0.0.1:8000"
          ).replace(/\/+$/, "");
          return [
            { source: "/api/:path*", destination: `${backendOrigin}/api/:path*` },
          ];
        },
        // HTML 页面必须带"用前校验"指令：Next 静态页默认只发 s-maxage（面向CDN），
        // Safari 会激进启发式缓存旧 HTML——旧页面引用已重建后消失的旧代码文件，
        // 页面冻结在预渲染的加载占位上（iPad 实测踩坑）。带指纹的 /_next/static
        // 分块保持默认永久缓存不动。
        async headers() {
          return [
            {
              source: "/",
              headers: [{ key: "Cache-Control", value: "no-cache, must-revalidate" }],
            },
            {
              source: "/:path((?!_next/static).*)",
              headers: [{ key: "Cache-Control", value: "no-cache, must-revalidate" }],
            },
          ];
        },
      }),
};

export default nextConfig;
