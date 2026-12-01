"""跨域来源白名单正则：放行本机/局域网/Tailscale 来源，拒绝公网域名与地址。

场景：iPad 或其他电脑经局域网 IP、Tailscale 虚拟网 IP（100.64~127.x.x.x 段）、
mDNS 主机名(.local)、MagicDNS 域名(.ts.net) 打开前端时，浏览器请求的 Origin
必须命中白名单，否则页面框架能出、数据全空。
"""
import re
import unittest

from main import CORS_ORIGIN_REGEX


class CorsOriginRegexTests(unittest.TestCase):
    def test_local_and_lan_origins(self):
        for origin in [
            "http://localhost:3000",
            "http://127.0.0.1:3100",
            "http://192.168.100.198:3000",
            "http://192.168.1.5:3100",
            "http://10.0.0.2:3000",
            "http://172.20.3.4:8000",
        ]:
            with self.subTest(origin=origin):
                self.assertRegex(origin, CORS_ORIGIN_REGEX)

    def test_tailscale_cgnat_ips(self):
        # CGNAT 段 100.64~127.x.x.x：Tailscale 给每台设备分配的虚拟固定 IP
        for origin in [
            "http://100.64.0.1:3000",
            "http://100.101.102.103:3000",
            "http://100.127.255.255:8000",
        ]:
            with self.subTest(origin=origin):
                self.assertRegex(origin, CORS_ORIGIN_REGEX)

    def test_tailscale_and_mdns_hostnames(self):
        # MagicDNS 短主机名 / 完整 .ts.net 域名 / mDNS .local 主机名
        for origin in [
            "http://mac-mini:3000",
            "http://Mac-mini.local:3000",
            "http://mac-mini.tail1234.ts.net:3000",
        ]:
            with self.subTest(origin=origin):
                self.assertRegex(origin, CORS_ORIGIN_REGEX)

    def test_blocked_origins(self):
        for origin in [
            # 公网 IP（含 CGNAT 段边界外）
            "http://8.8.8.8:3000",
            "http://100.63.0.1:3000",
            "http://100.128.0.1:3000",
            "http://192.169.1.1:3000",
            # 公网域名与 https
            "http://evil.com:3000",
            "https://example.com",
            "https://mac-mini.tail1234.ts.net",
            # 非完整 Origin 形态
            "null",
            "",
        ]:
            with self.subTest(origin=origin):
                self.assertNotRegex(origin, CORS_ORIGIN_REGEX)
