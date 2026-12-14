"""Eastmoney HTTP helper must not inherit the Mac system proxy."""

import emhttp

_FULL_MACOS_CHROME_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/154.0.0.0 Safari/537.36"
)


class _Response:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return b'{"rc": 0, "data": {"ok": true}}'


def test_get_json_uses_direct_opener_full_ua_and_existing_semantics(monkeypatch):
    captured = {}

    class _DirectOpener:
        def open(self, request, timeout):
            captured["request"] = request
            captured["timeout"] = timeout
            return _Response()

    def fake_proxy_handler(proxies):
        captured["proxies"] = proxies
        return "proxy-handler"

    def fake_build_opener(*handlers):
        captured["handlers"] = handlers
        return _DirectOpener()

    monkeypatch.setattr(emhttp, "ProxyHandler", fake_proxy_handler)
    monkeypatch.setattr(emhttp, "build_opener", fake_build_opener)

    def unexpected_urlopen(*args, **kwargs):
        raise AssertionError("emhttp.get_json must not call inherited-proxy urlopen")

    monkeypatch.setattr(emhttp, "urlopen", unexpected_urlopen, raising=False)

    payload = emhttp.get_json("https://push2delay.example/api", timeout=1.25)

    assert payload == {"rc": 0, "data": {"ok": True}}
    assert captured["proxies"] == {}
    assert captured["handlers"] == ("proxy-handler",)
    assert captured["timeout"] == 1.25
    headers = dict(captured["request"].header_items())
    assert headers["User-agent"] == _FULL_MACOS_CHROME_UA
    assert headers["Referer"] == "https://quote.eastmoney.com/"
    assert headers["Accept"] == "application/json,text/plain,*/*"


def test_push2_circuit_trips_after_threshold_and_skips_non_push2(monkeypatch):
    import http.client
    import pytest

    emhttp.reset_circuit()
    calls = []

    class _FlakyOpener:
        def open(self, request, timeout):
            calls.append(request.full_url)
            if "push2" in request.full_url:
                raise http.client.RemoteDisconnected("closed")
            return _Response()

    monkeypatch.setattr(emhttp, "build_opener", lambda *a, **kw: _FlakyOpener())

    # 连续触发到达阈值（push2 / push2delay 同族共享计数）
    for idx in range(emhttp.CIRCUIT_FAIL_THRESHOLD):
        host = emhttp.PUSH2_HOSTS[idx % len(emhttp.PUSH2_HOSTS)]
        with pytest.raises(http.client.RemoteDisconnected):
            emhttp.get_json(f"{host}/api/qt/ulist.np/get", timeout=1.0)

    assert emhttp.circuit_state()["open"] is True
    calls_before_open = len(calls)

    # 冷却期内 push2 族零网络直接抛 EastmoneyCircuitOpen
    with pytest.raises(emhttp.EastmoneyCircuitOpen):
        emhttp.get_json("https://1.push2.eastmoney.com/api/qt/clist/get", timeout=1.0)
    assert len(calls) == calls_before_open

    # 非东财 push2 族 URL 直通不受熔断影响
    payload = emhttp.get_json("https://qt.gtimg.cn/q=sh000001", timeout=1.0)
    assert payload == {"rc": 0, "data": {"ok": True}}
    assert len(calls) == calls_before_open + 1


def test_push2_circuit_ignores_json_error_and_half_open_single_probe(monkeypatch):
    import http.client
    import threading
    import pytest

    emhttp.reset_circuit()

    class _BadJsonResponse:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return b"not-json"

    class _BadJsonOpener:
        def open(self, request, timeout):
            return _BadJsonResponse()

    monkeypatch.setattr(emhttp, "build_opener", lambda *a, **kw: _BadJsonOpener())
    for _ in range(emhttp.CIRCUIT_FAIL_THRESHOLD + 2):
        with pytest.raises(ValueError):
            emhttp.get_json("https://push2.eastmoney.com/api/qt/ulist.np/get", timeout=1.0)
    assert emhttp.circuit_state()["open"] is False

    # 人为进入冷却到期后的半开态，验证仅放行单探针线程、并发线程立抛、探针成功合闸
    clock = [1000.0]
    monkeypatch.setattr(emhttp.time, "monotonic", lambda: clock[0])

    class _FailOpener:
        def open(self, request, timeout):
            raise http.client.RemoteDisconnected("closed")

    monkeypatch.setattr(emhttp, "build_opener", lambda *a, **kw: _FailOpener())
    for _ in range(emhttp.CIRCUIT_FAIL_THRESHOLD):
        with pytest.raises(http.client.RemoteDisconnected):
            emhttp.get_json("https://push2.eastmoney.com/api/qt/ulist.np/get", timeout=1.0)
    assert emhttp.circuit_state()["open"] is True

    # 推进时间超过基础冷却进入半开态
    clock[0] += emhttp.CIRCUIT_BASE_COOLDOWN_SECONDS + 1.0
    probe_entered = threading.Event()
    release_probe = threading.Event()

    class _SlowOkOpener:
        def open(self, request, timeout):
            probe_entered.set()
            release_probe.wait(timeout=3.0)
            return _Response()

    monkeypatch.setattr(emhttp, "build_opener", lambda *a, **kw: _SlowOkOpener())
    result_box = []
    t = threading.Thread(
        target=lambda: result_box.append(
            emhttp.get_json("https://push2delay.eastmoney.com/api/qt/ulist.np/get", timeout=1.0)
        )
    )
    t.start()
    assert probe_entered.wait(timeout=2.0)

    # 探针在途时，第二个并发请求立即被挡，不惊群
    with pytest.raises(emhttp.EastmoneyCircuitOpen):
        emhttp.get_json("https://push2.eastmoney.com/api/qt/ulist.np/get", timeout=1.0)

    release_probe.set()
    t.join(timeout=3.0)
    assert result_box == [{"rc": 0, "data": {"ok": True}}]
    assert emhttp.circuit_state()["open"] is False
    assert emhttp.circuit_state()["trip_count"] == 0


def test_push2_circuit_does_not_block_independent_push2ex_limit_pool(monkeypatch):
    """2026-12-08 13:01 事故回归：push2delay 熔断不得连坐掐死 push2ex 涨跌停池，push2ex 各自独立熔断。"""
    import http.client
    import pytest

    emhttp.reset_circuit()
    calls = []

    class _Push2OnlyFailOpener:
        def open(self, request, timeout):
            calls.append(request.full_url)
            if "push2ex.eastmoney.com" in request.full_url:
                return _Response()
            raise http.client.RemoteDisconnected("push2 closed")

    monkeypatch.setattr(emhttp, "build_opener", lambda *a, **kw: _Push2OnlyFailOpener())

    for _ in range(emhttp.CIRCUIT_FAIL_THRESHOLD):
        with pytest.raises(http.client.RemoteDisconnected):
            emhttp.get_json("https://push2delay.eastmoney.com/api/qt/ulist.np/get", timeout=1.0)

    assert emhttp.circuit_state("push2")["open"] is True
    assert emhttp.circuit_state("push2ex")["open"] is False
    assert emhttp.eastmoney_circuit_bucket("https://push2ex.eastmoney.com/getTopicZTPool") == "push2ex"

    # push2 冷却期内，push2ex 涨跌停专域依然直通放行
    payload = emhttp.get_json("https://push2ex.eastmoney.com/getTopicZTPool", timeout=1.0)
    assert payload == {"rc": 0, "data": {"ok": True}}

    # 当 push2ex 自身连续断连达到阈值，push2ex 桶独立熔断
    class _Push2ExFailOpener:
        def open(self, request, timeout):
            raise http.client.RemoteDisconnected("push2ex closed")

    monkeypatch.setattr(emhttp, "build_opener", lambda *a, **kw: _Push2ExFailOpener())
    for _ in range(emhttp.CIRCUIT_FAIL_THRESHOLD):
        with pytest.raises(http.client.RemoteDisconnected):
            emhttp.get_json("https://push2ex.eastmoney.com/getTopicZTPool", timeout=1.0)
    assert emhttp.circuit_state("push2ex")["open"] is True
    with pytest.raises(emhttp.EastmoneyCircuitOpen):
        emhttp.get_json("https://push2ex.eastmoney.com/getTopicDTPool", timeout=1.0)
