"""Small browser-write guard for the localhost workbench.

Two independent, browser-verified conditions can authorise a write:

1. The custom ``X-Stock-Review-Client`` marker header. It is a non-simple
   header, so any cross-site browser request carrying it must pass a CORS
   preflight first, and FastAPI's CORS policy only allows the known local
   workbench origins. Non-browser local tools (scripts, tests) can also set
   this header explicitly.
2. An ``Origin`` header that is in the local workbench allow-list. Browsers
   attach ``Origin`` automatically to every cross-origin fetch (the workbench
   at :3000/:3100 talking to :8000 is cross-origin) and web content cannot
   forge it, so a malicious website's request always carries its own origin
   and is rejected here even for "simple" requests that skip preflight.

A request that carries neither (for example a cross-site form post from a
non-allowed page, or a probe without any identifying header) is rejected.
"""
from __future__ import annotations

import hmac
import os
from contextlib import suppress
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse


LOCAL_WRITE_HEADER = "X-Stock-Review-Client"
LOCAL_WRITE_VALUE = "decision-workbench"
ALLOWED_LOCAL_ORIGINS = {
    "http://localhost:3000",
    "http://127.0.0.1:3000",
    "http://localhost:3100",
    "http://127.0.0.1:3100",
}

# ---------------------------------------------------------------------------
# 本机脚本写密钥（2026-10-30 安全审查 C1 修复）：Next :3000 代理会把远程
# 非浏览器请求原样重起源成 loopback（转发全部客户端头、不带 XFF），旧口径
# 「loopback + 无浏览器头 = 本机脚本」因此把远程 curl 也放行了。修复分两层：
# ① frontend/middleware.ts 在代理层剥离 marker/secret 头（远程带不进来）；
# ② 这里对无浏览器头的写请求改持 per-install 密钥（GPGZT_WRITE_SECRET 内联
#    或 GPGZT_WRITE_SECRET_FILE 指向 0600 密钥文件，安装脚本生成）。
# 密钥未配置 → fail-closed（拒写），避免静默回到旧洞。浏览器路径不受影响
# （Origin 白名单判定不变，浏览器同源 POST 恒带 Origin）。
# ---------------------------------------------------------------------------
PROXY_SECRET_HEADER = "X-Stock-Review-Proxy-Secret"


def _load_proxy_secret() -> str:
    inline = os.environ.get("GPGZT_WRITE_SECRET", "")
    if inline:
        return inline.strip()
    secret_file = os.environ.get("GPGZT_WRITE_SECRET_FILE", "")
    if secret_file:
        with suppress(OSError):
            return Path(secret_file).read_text(encoding="utf-8").strip()
    return ""


_PROXY_SECRET = _load_proxy_secret()


def proxy_secret_configured() -> bool:
    return bool(_PROXY_SECRET)


def _proxy_secret_ok(request: Request) -> bool:
    supplied = request.headers.get(PROXY_SECRET_HEADER, "")
    return bool(_PROXY_SECRET) and bool(supplied) and hmac.compare_digest(supplied, _PROXY_SECRET)


def require_local_write(request: Request) -> None:
    """Reject browser writes that do not originate from the local workbench."""
    origin = (request.headers.get("origin") or "").rstrip("/")
    marker = request.headers.get(LOCAL_WRITE_HEADER)
    if origin and origin not in ALLOWED_LOCAL_ORIGINS:
        raise HTTPException(status_code=403, detail="不允许的本地写入来源")
    if marker == LOCAL_WRITE_VALUE:
        return
    if origin:
        # Browser-verified origin from the allow-list above.
        return
    raise HTTPException(status_code=403, detail="缺少本地工作台写入标识")


# ---------------------------------------------------------------------------
# 远程只读门禁（iPad/局域网设备经 Tailscale 或 Wi-Fi 访问时，写入一律 403）。
# 判定依据（Next 代理不转发 X-Forwarded-For，实测 x_forwarded_for=null）：
# 拓扑（2026-10-30 审查 C1 双实例修复）：本机浏览器连 loopback 边缘
# （127.0.0.1:3000，GPGZT_LOCAL_EDGE=1，保留 Origin/Referer、剥 marker/
# secret）；远程设备连全接口边缘（:3100，marker/secret/Origin/Referer 四类
# 凭据头全剥）——能带着浏览器头到这里的只可能是本机边缘转发或直连 loopback
# 的本机进程，远程伪造 Origin 在远程边缘已被剥除。
# 1. socket 直连非 loopback（局域网/虚拟网设备打 :8000，含伪造头）→ 拒绝；
# 2. socket 为 loopback 且带浏览器 Origin/Referer（经本机 Next 代理的同源写入，
#    浏览器不可伪造）→ host 必须是 localhost/127.0.0.1（本机浏览器），
#    远程主机名/100.x/192.168.x 等 → 拒绝；
# 3. socket 为 loopback 且无浏览器头 → 本机脚本/测试：须持 per-install
#    代理密钥（X-Stock-Review-Proxy-Secret）。旧口径直接放行——2026-10-30
#    安全审查 C1 实锤：Next :3000 代理把远程非浏览器请求重起源成 loopback
#    且转发全部客户端头（含公开 marker），远程 curl 即可冒充本机脚本拿到
#    全部 27 个写接口；现代理层已剥离 marker/secret（frontend/middleware.ts），
#    此处再要求密钥双保险。密钥未配置 → fail-closed 拒绝。
# GET 永远放行（远程设备只读浏览；GET 路径的惰性评估/付费拉取另见
# screener_api._may_lazy_evaluate，2026-10-30 C2）。
# ---------------------------------------------------------------------------
WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
REMOTE_READONLY_DETAIL = "远程访问只读：写入操作仅限本机工作台（localhost 打开）"


def _header_host_is_local(value: str) -> bool:
    try:
        host = (urlsplit(value).hostname or "").lower()
    except ValueError:
        return False
    return host in LOCAL_HOSTS


async def remote_readonly_guard(request: Request, call_next):
    if request.method in WRITE_METHODS:
        peer = (request.client.host if request.client else "") or ""
        peer_loopback = peer in LOCAL_HOSTS or peer in ("::ffff:127.0.0.1", "::ffff:7f00:1")
        if not peer_loopback:
            return JSONResponse(status_code=403, content={"detail": REMOTE_READONLY_DETAIL})
        origin = request.headers.get("origin")
        referer = request.headers.get("referer")
        if origin or referer:
            origin_ok = bool(origin) and _header_host_is_local(origin)
            referer_ok = bool(referer) and _header_host_is_local(referer)
            # 2026-12-08 Wave 4：凡携带 Origin 或 Referer 均须各自指向本地（堵跨站 Origin + 伪造本地 Referer 绕过）
            if (origin and not origin_ok) or (referer and not referer_ok):
                return JSONResponse(status_code=403, content={"detail": REMOTE_READONLY_DETAIL})
        elif not _proxy_secret_ok(request):
            # loopback 且无浏览器头：远程非浏览器请求经代理也是这个形状
            # （2026-10-30 C1），必须持 per-install 密钥才算本机脚本
            return JSONResponse(status_code=403, content={"detail": REMOTE_READONLY_DETAIL})
    return await call_next(request)
