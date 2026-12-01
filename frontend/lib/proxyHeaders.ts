// 代理层写凭据剥离（2026-10-30 安全审查 C1/C3 轮修复，纯函数便于测试）。
//
// 背景：Next :3000 的 rewrites 代理把 /api/* 原样转发到 loopback:8000（转发
// 全部客户端头、不带真源 IP）。远程非浏览器客户端（LAN/Tailscale 上的
// curl/脚本）可以伪造 JS bundle 里公开的 marker 头，甚至伪造
// Origin/Referer: http://localhost:3000 冒充本机浏览器拿到全部写接口。
//
// 拓扑解法（双实例，见 frontend/scripts/run-next.mjs）：
// - 本机边缘实例（npm run dev / npm run start）：-H 127.0.0.1 -p 3000，
//   GPGZT_LOCAL_EDGE=1——只有本机进程能连上，保留 Origin/Referer（本机浏览器
//   写凭据），仅剥离 marker/secret；
// - 远程边缘实例（npm run start:remote）：-H 0.0.0.0 -p 3100——远程设备
//   （iPad/局域网等）只读浏览专用，marker/secret/Origin/Referer 四类凭据头
//   一律剥离，到后端即裸请求：读放行、写 403。
// 伪造路径全封死：远程够不到本机实例（loopback 绑定）、经远程实例的凭据头
// 全被剥、直连 :8000 不可能（loopback 绑定）。

// 任何经代理的请求都不该携带的凭据：marker 是公开常量（可伪造），
// secret 绝不经代理（本机脚本直连 :8000 才持有）。
export const WRITE_CREDENTIAL_HEADERS = [
  "x-stock-review-client",
  "x-stock-review-proxy-secret",
];

// 远程边缘额外剥离：非浏览器客户端可任意伪造 Origin/Referer 冒充本机浏览器，
// 后端无法区分——在远程边缘直接剥掉，远程请求永远成不了"浏览器写"。
const BROWSER_IDENTITY_HEADERS = ["origin", "referer"];

/**
 * 按边缘实例角色剥离写凭据头；无命中返回 null（免克隆开销）。
 * trusted=true（本机边缘）：只剥 marker/secret，保留 Origin/Referer。
 * trusted=false（远程边缘）：四类全剥。
 */
export function stripProxyCredentialHeaders(
  headers: Headers,
  trusted: boolean,
): Headers | null {
  const strip = trusted
    ? WRITE_CREDENTIAL_HEADERS
    : [...WRITE_CREDENTIAL_HEADERS, ...BROWSER_IDENTITY_HEADERS];
  let stripped = false;
  const next = new Headers(headers);
  for (const header of strip) {
    if (next.has(header)) {
      next.delete(header);
      stripped = true;
    }
  }
  return stripped ? next : null;
}
