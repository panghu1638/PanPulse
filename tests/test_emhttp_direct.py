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
