"""全局测试隔离（2026-11-23 起；2026-11-27 补离线外网阻断守卫）。"""
import socket
import sys

import pytest

_REAL_SOCKET_CONNECT = socket.socket.connect
_LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost", "::ffff:127.0.0.1"}


@pytest.fixture(autouse=True)
def _block_unmarked_external_network(request, monkeypatch):
    """未标 @pytest.mark.external_data 的单测默认阻断外网 TCP/HTTP 连接。

    根治部分单测漏 mock 东财/腾讯/thsdk 导致在断网或代理超时下挂死 120s+ 的问题：
    降级链测试遇 OSError 毫秒级走 fallback 分支，真需实时外网的测试须显式打标。
    """
    if request.node.get_closest_marker("external_data") is not None:
        yield
        return

    def _guarded_connect(sock, address):
        host = address[0] if isinstance(address, tuple) else str(address)
        if host in _LOOPBACK_HOSTS or str(host).startswith("/") or host == "":
            return _REAL_SOCKET_CONNECT(sock, address)
        raise OSError(f"unit test external socket blocked ({address}); mock network or mark external_data")

    monkeypatch.setattr(socket.socket, "connect", _guarded_connect)
    yield


@pytest.fixture(autouse=True)
def _reset_watch_push2_breaker():
    """盯单 push2 熔断是进程级状态：故意让东财失败的用例会触发熔断，
    不复位会让后续用例的东财取数被熔断挡掉（顺序相关的假失败）。"""
    module = sys.modules.get("watchlist_monitor")
    if module is not None:
        module._push2_reset()
    yield
