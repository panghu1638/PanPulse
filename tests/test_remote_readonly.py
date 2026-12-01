"""远程只读门禁单测：非本机来源的写请求一律 403，读请求永远放行。

场景矩阵（Next 代理实测不转发 X-Forwarded-For，靠 Origin/Referer 区分）：
- Mac 本机浏览器（localhost 打开）写入 → 放行
- iPad 经 Tailscale（mac-mini / 100.x / 192.168.x 主机名）写入 → 403
- 局域网/虚拟网设备直打 :8000（伪造任何头）→ 403
- 本机脚本/测试（无浏览器头）→ 须持 per-install 代理密钥（2026-10-30
  安全审查 C1：Next 代理把远程非浏览器请求重起源成 loopback 且转发全部
  客户端头，旧口径「loopback+无浏览器头=本机脚本」会放行远程 curl；现代理
  层剥离 marker/secret + 此处密钥校验双保险，密钥未配置 fail-closed）
"""
import asyncio
import types
import unittest

from fastapi.responses import JSONResponse

import local_security
from local_security import PROXY_SECRET_HEADER, remote_readonly_guard

# conftest 已注入 GPGZT_WRITE_SECRET=ci-test-secret（本模块 import 期读取）
TEST_SECRET = local_security._PROXY_SECRET


class FakeHeaders(dict):
    def get(self, key, default=None):
        return super().get(key.lower(), default)


class FakeRequest:
    def __init__(self, method, headers=None, client_host="127.0.0.1"):
        self.method = method
        self.headers = FakeHeaders({k.lower(): v for k, v in (headers or {}).items()})
        self.client = types.SimpleNamespace(host=client_host, port=50000)


PASS_SENTINEL = "passed"


async def _call_next(_request):
    return PASS_SENTINEL


def _run(request):
    return asyncio.run(remote_readonly_guard(request, _call_next))


def _is_blocked(result) -> bool:
    return isinstance(result, JSONResponse) and result.status_code == 403


class RemoteReadonlyGuardTests(unittest.TestCase):
    def test_read_always_allowed(self):
        # iPad（100.x）与局域网设备的 GET 永远放行
        for host in ("100.72.6.105", "192.168.100.50", "127.0.0.1"):
            with self.subTest(host=host):
                self.assertIs(_run(FakeRequest("GET", client_host=host)), PASS_SENTINEL)

    def test_remote_socket_write_blocked_even_with_forged_headers(self):
        # 直连 :8000 的非 loopback socket，伪造本机 Origin 也没用
        req = FakeRequest(
            "POST",
            headers={"Origin": "http://localhost:3000",
                     "X-Stock-Review-Client": "decision-workbench"},
            client_host="192.168.100.50",
        )
        self.assertTrue(_is_blocked(_run(req)))

    def test_local_browser_write_allowed(self):
        req = FakeRequest("POST", headers={"Origin": "http://localhost:3000"})
        self.assertIs(_run(req), PASS_SENTINEL)

    def test_remote_browser_write_via_proxy_blocked(self):
        # iPad 经 Next 代理：socket 是 loopback，但 Origin 主机名不是本机
        for origin in (
            "http://mac-mini:3000",
            "http://100.69.17.103:3000",
            "http://192.168.100.198:3000",
        ):
            with self.subTest(origin=origin):
                req = FakeRequest(
                    "POST",
                    headers={"Origin": origin,
                             "X-Stock-Review-Client": "decision-workbench"},
                )
                self.assertTrue(_is_blocked(_run(req)))

    def test_local_script_write_allowed_with_secret(self):
        # 无浏览器头（curl/测试/调度脚本）且 socket loopback：须持代理密钥
        req = FakeRequest("POST", headers={PROXY_SECRET_HEADER: TEST_SECRET})
        self.assertIs(_run(req), PASS_SENTINEL)

    def test_loopback_marker_without_secret_blocked(self):
        # 2026-10-30 审查 C1 实锤的攻击形状：loopback + 公开 marker、无密钥、
        # 无浏览器头 = 远程非浏览器客户端经 Next 代理进来的样子（代理层已剥离
        # marker/secret；若剥离层失效，此处兜底拒写）
        req = FakeRequest("POST", headers={"X-Stock-Review-Client": "decision-workbench"})
        self.assertTrue(_is_blocked(_run(req)))

    def test_loopback_bare_write_without_secret_blocked(self):
        self.assertTrue(_is_blocked(_run(FakeRequest("POST"))))

    def test_loopback_wrong_secret_blocked(self):
        req = FakeRequest("POST", headers={PROXY_SECRET_HEADER: "wrong-secret"})
        self.assertTrue(_is_blocked(_run(req)))

    def test_unconfigured_secret_fails_closed(self):
        # 密钥未配置 → 无浏览器头的写一律拒绝（fail-closed，不静默回旧洞）
        original = local_security._PROXY_SECRET
        local_security._PROXY_SECRET = ""
        try:
            self.assertTrue(_is_blocked(_run(FakeRequest("POST", headers={
                "X-Stock-Review-Client": "decision-workbench"}))))
        finally:
            local_security._PROXY_SECRET = original

    def test_referer_fallback(self):
        # 同源 POST 万一没带 Origin，Referer 也能判定
        ok = FakeRequest("POST", headers={"Referer": "http://localhost:3000/intraday?date=2026-08-17"})
        self.assertIs(_run(ok), PASS_SENTINEL)
        blocked = FakeRequest("POST", headers={"Referer": "http://mac-mini:3000/"})
        self.assertTrue(_is_blocked(_run(blocked)))

    def test_delete_and_put_covered(self):
        for method in ("PUT", "PATCH", "DELETE"):
            with self.subTest(method=method):
                req = FakeRequest(method, headers={"Origin": "http://mac-mini:3000"})
                self.assertTrue(_is_blocked(_run(req)))
                ok = FakeRequest(method, headers={"Origin": "http://127.0.0.1:3000"})
                self.assertIs(_run(ok), PASS_SENTINEL)
