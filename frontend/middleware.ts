import { NextResponse, type NextRequest } from "next/server";

import { stripProxyCredentialHeaders } from "@/lib/proxyHeaders";

// 2026-10-30 安全审查 C1 修复（配套 backend/local_security.py 代理密钥门禁）：
// 双实例拓扑下的代理层凭据剥离，规则与威胁模型见 frontend/lib/proxyHeaders.ts。
// - 本机边缘（loopback:3000，GPGZT_LOCAL_EDGE=1）：保留 Origin/Referer（本机
//   浏览器写凭据），剥离 marker/secret；
// - 远程边缘（全接口:3100，无该环境变量）：四类凭据头全剥——远程只读。
// Next 会把 middleware 的 request headers 原样套到转发请求上
// （resolve-routes.js x-middleware-override-headers → router-server.js proxyRequest）。
const TRUSTED_LOCAL_EDGE = process.env.GPGZT_LOCAL_EDGE === "1";

export function middleware(request: NextRequest) {
  if (request.nextUrl.pathname.startsWith("/api/")) {
    const headers = stripProxyCredentialHeaders(request.headers, TRUSTED_LOCAL_EDGE);
    if (headers) {
      return NextResponse.next({ request: { headers } });
    }
  }
  return NextResponse.next();
}

export const config = { matcher: "/api/:path*" };
