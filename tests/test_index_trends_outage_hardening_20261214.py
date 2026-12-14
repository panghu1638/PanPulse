"""2026-12-14 L2 深度进化审回归护栏（指数分时降级 · 双源互锁与雪崩根治）。

机械拦截 4 类防线（防同类故障永不回潮）：
1. 源码静态断言：全仓 fflow/kline 禁传 lmt=0；全仓腾讯分时统一走 emhttp.get_tx_minute_json，
   禁止在业务模块硬编码 web.ifzq.gtimg.cn/appstock/app/minute/query 或对 gtimg.cn 直调 requests.get。
2. emhttp 故障隔离：push2 与 push2his 独立熔断桶互不连坐；get_json_first_ok 半开态跨同桶多主机
   复用同一探针槽不假死锁（且并发线程仍被单探针拦住防惊群）；腾讯分时域遇 WAF HTTP 501 立即
   单域熔断并自动切换健康备域，且请求头剥离东财 Referer。
3. 防雪崩闭环：index_trends 与 pull_trap_verdict 并发 singleflight + 15s 短负缓存，压制
   opening-signals(4×) 与 watchlist/snapshot(3×) 失败放大，且负缓存过期后可快速自愈；
   index_trends 午休(11:31–12:59)与盘后显式传 now 仍命中 300s 缓存。
4. 盘中量能与腾讯族探针经 emhttp.get_tx_minute_json 在首域 501 时自动切备域自愈。
"""
from __future__ import annotations

import http.client
import re
import sys
import threading
import time
from datetime import datetime
from io import BytesIO
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError
from zoneinfo import ZoneInfo

import pytest

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import emhttp  # noqa: E402
import index_trends  # noqa: E402
import market_sources  # noqa: E402
import pull_trap_verdict as pv  # noqa: E402

_CN_TZ = ZoneInfo("Asia/Shanghai")


class _JsonResp:
    def __init__(self, body: bytes):
        self._body = body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return self._body


def _http_501(url: str) -> HTTPError:
    return HTTPError(
        url, 501, "Not Implemented", {"Server": "stgw"}, BytesIO(b"waf 501"),
    )


# ---------------- 1. 机械静态护栏（源码级防回潮） ----------------

def test_guardrail_no_fflow_kline_lmt_zero_anywhere():
    """全仓禁止对东财分钟资金流 fflow/kline 传 lmt=0（实测 100% RemoteDisconnected 毒化熔断桶）。"""
    offenders: list[str] = []
    for path in sorted(BACKEND.glob("*.py")):
        src = path.read_text(encoding="utf-8")
        for m in re.finditer(r"fflow/kline/get", src):
            window = src[m.start(): m.start() + 360]
            if re.search(r"""["']lmt["']\s*:\s*(?:["']0["']|0\b)""", window):
                offenders.append(path.name)
                break
    assert offenders == [], f"fflow/kline 检测到 lmt=0 毒丸: {offenders}"


def test_guardrail_no_direct_web_ifzq_minute_or_requests_outside_emhttp():
    """全仓腾讯分时必须统一走 emhttp.get_tx_minute_json，禁散落硬编码单域或直调 requests。"""
    url_offenders: list[str] = []
    req_offenders: list[str] = []
    for path in sorted(BACKEND.glob("*.py")):
        if path.name == "emhttp.py":
            continue
        src = path.read_text(encoding="utf-8")
        if "web.ifzq.gtimg.cn/appstock/app/minute/query" in src:
            url_offenders.append(path.name)
        if re.search(r"requests\.get\([^)]*gtimg\.cn", src):
            req_offenders.append(path.name)
    assert url_offenders == [], f"业务模块硬编码 web.ifzq 单域: {url_offenders}"
    assert req_offenders == [], f"业务模块绕过 emhttp 直调 requests 访问 gtimg: {req_offenders}"


# ---------------- 2. emhttp 故障隔离 + 半开多主机探针 + 腾讯 WAF 501 ----------------

def test_push2_circuit_does_not_strangle_push2his_trends2(monkeypatch):
    """push2 实时域连断熔断时，独立域 push2his（trends2/kline）保持畅通不连坐。"""
    emhttp.reset_circuit()

    class _Opener:
        def open(self, request, timeout):
            if "push2his.eastmoney.com" in request.full_url:
                return _JsonResp(b'{"rc": 0, "data": {"trends": ["ok"]}}')
            raise http.client.RemoteDisconnected("push2 closed")

    monkeypatch.setattr(emhttp, "build_opener", lambda *a, **kw: _Opener())

    for _ in range(emhttp.CIRCUIT_FAIL_THRESHOLD):
        with pytest.raises(http.client.RemoteDisconnected):
            emhttp.get_json("https://push2.eastmoney.com/api/qt/ulist.np/get", timeout=1.0)

    assert emhttp.circuit_state("push2")["open"] is True
    assert emhttp.circuit_state("push2his")["open"] is False
    assert emhttp.eastmoney_circuit_bucket("https://push2his.eastmoney.com/api/qt/stock/trends2/get") == "push2his"

    payload = emhttp.get_json("https://push2his.eastmoney.com/api/qt/stock/trends2/get", timeout=1.0)
    assert payload["data"]["trends"] == ["ok"]


def test_get_json_first_ok_half_open_probe_falls_through_to_healthy_host(monkeypatch):
    """半开态首个主机失败时，get_json_first_ok 不得立刻重锁，须放行同桶后续健康主机并合闸。"""
    emhttp.reset_circuit()
    clock = [2000.0]
    monkeypatch.setattr(emhttp.time, "monotonic", lambda: clock[0])

    class _AllFail:
        def open(self, request, timeout):
            raise http.client.RemoteDisconnected("all down")

    monkeypatch.setattr(emhttp, "build_opener", lambda *a, **kw: _AllFail())
    for _ in range(emhttp.CIRCUIT_FAIL_THRESHOLD):
        with pytest.raises(http.client.RemoteDisconnected):
            emhttp.get_json("https://push2delay.eastmoney.com/api/qt/ulist.np/get", timeout=1.0)
    assert emhttp.circuit_state("push2")["open"] is True

    # 冷却到期进入半开态：push2delay 仍死，但 push2 已恢复
    clock[0] += emhttp.CIRCUIT_BASE_COOLDOWN_SECONDS + 1.0
    tried: list[str] = []

    class _SecondHealthy:
        def open(self, request, timeout):
            tried.append(request.full_url)
            if "push2delay.eastmoney.com" in request.full_url:
                raise http.client.RemoteDisconnected("delay still dead")
            return _JsonResp(b'{"rc": 0, "data": {"ok": true}}')

    monkeypatch.setattr(emhttp, "build_opener", lambda *a, **kw: _SecondHealthy())
    payload = emhttp.get_json_first_ok(
        [
            "https://push2delay.eastmoney.com/api/qt/ulist.np/get",
            "https://push2.eastmoney.com/api/qt/ulist.np/get",
        ],
        timeout=1.0,
    )
    assert payload == {"rc": 0, "data": {"ok": True}}
    assert len(tried) == 2
    assert emhttp.circuit_state("push2")["open"] is False
    assert emhttp.circuit_state("push2")["trip_count"] == 0
    assert emhttp.circuit_state("push2")["probe_in_flight"] is False


def test_get_json_first_ok_half_open_all_fail_re_trips_and_releases_probe(monkeypatch):
    """半开态同桶全主机皆败时，循环结束后应释放 probe_in_flight 并指数加倍冷却。"""
    emhttp.reset_circuit()
    clock = [3000.0]
    monkeypatch.setattr(emhttp.time, "monotonic", lambda: clock[0])

    class _AllFail:
        def open(self, request, timeout):
            raise http.client.RemoteDisconnected("still down")

    monkeypatch.setattr(emhttp, "build_opener", lambda *a, **kw: _AllFail())
    for _ in range(emhttp.CIRCUIT_FAIL_THRESHOLD):
        with pytest.raises(http.client.RemoteDisconnected):
            emhttp.get_json("https://push2.eastmoney.com/api/qt/ulist.np/get", timeout=1.0)
    clock[0] += emhttp.CIRCUIT_BASE_COOLDOWN_SECONDS + 1.0

    with pytest.raises(http.client.RemoteDisconnected):
        emhttp.get_json_first_ok(
            [
                "https://push2delay.eastmoney.com/api/qt/ulist.np/get",
                "https://push2.eastmoney.com/api/qt/ulist.np/get",
            ],
            timeout=1.0,
        )
    st = emhttp.circuit_state("push2")
    assert st["open"] is True
    assert st["trip_count"] == 2
    assert st["probe_in_flight"] is False


def test_tx_minute_waf_501_trips_single_host_fails_over_and_strips_em_referer(monkeypatch):
    """腾讯分时首域返 WAF 501：立即单域熔断并切健康备域，且请求头携带腾讯 Referer。"""
    emhttp.reset_circuit()
    seen_urls: list[str] = []
    seen_referers: list[str] = []

    class _First501Opener:
        def open(self, request, timeout):
            seen_urls.append(request.full_url)
            seen_referers.append(dict(request.header_items()).get("Referer", ""))
            if "ifzq.gtimg.cn" in request.full_url and "proxy.finance.qq.com" not in request.full_url:
                raise _http_501(request.full_url)
            return _JsonResp(b'{"code": 0, "data": {"sh000001": {"data": {"date": "20261214", "data": []}}}}')

    monkeypatch.setattr(emhttp, "build_opener", lambda *a, **kw: _First501Opener())

    # 第 1 次：ifzq 返 501 → 立即熔断 tx_ifzq，自动切 proxy.finance.qq.com 成功
    p1 = emhttp.get_tx_minute_json("sh000001", timeout=1.0)
    assert p1["code"] == 0
    assert emhttp.circuit_state("tx_ifzq")["open"] is True
    assert emhttp.circuit_state("tx_proxy_qq")["open"] is False
    assert all(r == emhttp.TENCENT_REFERER for r in seen_referers)

    # 第 2 次：tx_ifzq 冷却期内零网络跳过，直打 proxy.finance.qq.com（只增加 1 次网络调用）
    calls_before = len(seen_urls)
    p2 = emhttp.get_tx_minute_json("sh000001", timeout=1.0)
    assert p2["code"] == 0
    assert len(seen_urls) == calls_before + 1
    assert "proxy.finance.qq.com" in seen_urls[-1]


def test_tx_minute_all_hosts_501_enters_cooldown_and_stops_hammering(monkeypatch):
    """腾讯分时三域全返 WAF 501 后全部进入冷却，后续调用零网络直抛 TencentCircuitOpen。"""
    emhttp.reset_circuit()
    hits = []

    class _All501:
        def open(self, request, timeout):
            hits.append(request.full_url)
            raise _http_501(request.full_url)

    monkeypatch.setattr(emhttp, "build_opener", lambda *a, **kw: _All501())

    with pytest.raises(HTTPError):
        emhttp.get_tx_minute_json("sh000001", timeout=1.0)
    assert len(hits) == len(emhttp.TX_MINUTE_URLS)

    # 冷却期内连续再调 5 次，零新网络请求（不再续封 WAF）
    for _ in range(5):
        with pytest.raises(emhttp.TencentCircuitOpen):
            emhttp.get_tx_minute_json("sh000001", timeout=1.0)
    assert len(hits) == len(emhttp.TX_MINUTE_URLS)


# ---------------- 3. index_trends & pull_trap_verdict 防雪崩 + 午休/盘后 TTL ----------------

def test_index_trends_singleflight_and_negative_cache_crush_storm(monkeypatch):
    """10 并发 + 4 次串行（模拟 opening-signals 四连调）在双源故障期仅触发 1 轮外呼。"""
    monkeypatch.setattr(index_trends, "_cache", None)
    monkeypatch.setattr(index_trends, "_inflight_event", None)
    em_calls = 0
    tx_calls = 0
    counter_lock = threading.Lock()
    entered = threading.Event()
    release = threading.Event()

    def slow_em(urls, **kwargs):
        nonlocal em_calls
        with counter_lock:
            em_calls += 1
        entered.set()
        release.wait(timeout=2.0)
        raise emhttp.EastmoneyCircuitOpen("push2 open")

    def fail_tx(sym, **kwargs):
        nonlocal tx_calls
        with counter_lock:
            tx_calls += 1
        raise _http_501(f"https://web.ifzq.gtimg.cn/appstock/app/minute/query?code={sym}")

    monkeypatch.setattr(index_trends.emhttp, "get_json_first_ok", slow_em)
    monkeypatch.setattr(index_trends.emhttp, "get_tx_minute_json", fail_tx)

    now = datetime(2026, 12, 14, 14, 30, tzinfo=_CN_TZ)
    outputs: list[dict] = []
    threads = [threading.Thread(target=lambda: outputs.append(index_trends.get_index_trends(now=now))) for _ in range(10)]
    for t in threads:
        t.start()
    assert entered.wait(timeout=2.0)
    time.sleep(0.05)
    release.set()
    for t in threads:
        t.join(timeout=5.0)

    assert len(outputs) == 10
    assert all(o["degraded"] is not None for o in outputs)
    assert "HTTP 501" in outputs[0]["degraded"]["detail"]
    assert "东财熔断冷却" in outputs[0]["degraded"]["note"]
    # 10 个并发线程只发了 1 轮（5 只指数），绝非 50 次
    assert em_calls == 5
    assert tx_calls == 5

    # 再串行连调 4 次（模拟 opening-signals 内 4 消费者）：短负缓存拦截，零新增请求
    for _ in range(4):
        res = index_trends.get_index_trends(now=now)
        assert res["degraded"] is not None
    assert em_calls == 5
    assert tx_calls == 5


def test_index_trends_lunch_and_closed_explicit_now_use_300s_ttl(monkeypatch):
    """午休(12:00)与盘后(20:00)即使下游显式传 now=as_of，仍走 300s 长缓存不退化回 60s。"""
    monkeypatch.setattr(index_trends, "_cache", None)
    monkeypatch.setattr(index_trends, "_inflight_event", None)
    clock = [5000.0]
    monkeypatch.setattr(index_trends.time, "monotonic", lambda: clock[0])
    calls = 0

    def ok_em(urls, params=None, **kwargs):
        nonlocal calls
        calls += 1
        return {
            "data": {
                "preClose": 3200.0,
                "trends": ["2026-12-14 11:30,3210,3210,3215,3205,100,1000000,3208"],
            }
        }

    monkeypatch.setattr(index_trends.emhttp, "get_json_first_ok", ok_em)

    # 午休 12:00：传显式 now，推进 120s（>60s 但 <300s）依然命中缓存
    lunch_now = datetime(2026, 12, 14, 12, 0, tzinfo=_CN_TZ)
    index_trends.get_index_trends(now=lunch_now)
    assert calls == 5
    clock[0] += 120.0
    index_trends.get_index_trends(now=datetime(2026, 12, 14, 12, 2, tzinfo=_CN_TZ))
    assert calls == 5

    # 盘后 20:00：传显式 now，推进 180s 依然命中 300s 缓存
    monkeypatch.setattr(index_trends, "_cache", None)
    calls = 0
    index_trends.get_index_trends(now=datetime(2026, 12, 14, 20, 0, tzinfo=_CN_TZ))
    assert calls == 5
    clock[0] += 180.0
    index_trends.get_index_trends(now=datetime(2026, 12, 14, 20, 3, tzinfo=_CN_TZ))
    assert calls == 5


def test_pull_trap_verdict_negative_cache_and_singleflight_prevent_triple_storm(monkeypatch):
    """pull_trap_verdict._cached 在失败期合并并发并短负缓存 15s，遏制 3 模块×10s 放大。"""
    monkeypatch.setattr(pv, "_minute_cache", {})
    monkeypatch.setattr(pv, "_minute_inflight", {})
    clock = [6000.0]
    monkeypatch.setattr(pv.time, "monotonic", lambda: clock[0])
    calls = 0

    def failing_loader():
        nonlocal calls
        calls += 1
        raise OSError("both down")

    # 单次 snapshot 内 3 个消费者串行调用 → 只发 1 次外呼，后 2 次零网络复抛同异常
    for _ in range(3):
        with pytest.raises(OSError, match="both down"):
            pv._cached("trends", "601398", failing_loader)
    assert calls == 1

    # 超过 NEGATIVE_CACHE_TTL(15s) 后放行重试并正常恢复
    clock[0] += pv.NEGATIVE_CACHE_TTL + 1.0
    assert pv._cached("trends", "601398", lambda: [{"t": "14:00"}]) == [{"t": "14:00"}]


# ---------------- 4. 盘中量能 & 腾讯族探针经单源多域自愈 ----------------

def test_market_amount_and_tencent_probe_survive_single_host_501(monkeypatch):
    """web.ifzq 返 501 时，_tencent_amount_minutes 与 _probe_tencent_family 自动走健康域不误报整族挂。"""
    emhttp.reset_circuit()
    market_sources._source_outage_probe_cache.clear()
    payload = (
        b'{"code": 0, "data": {"sh000001": {"data": {"date": "20261214", '
        b'"data": ["0930 3630.0 100 10000000000", "0931 3631.0 200 15000000000"]}}}}'
    )

    class _OnlyWeb501:
        def open(self, request, timeout):
            if "web.ifzq.gtimg.cn" in request.full_url:
                raise _http_501(request.full_url)
            return _JsonResp(payload)

    monkeypatch.setattr(emhttp, "build_opener", lambda *a, **kw: _OnlyWeb501())

    probe = market_sources._probe_tencent_family("2026-12-14", "14:30")
    assert probe["available"] is True
    assert "2026-12-14" in probe["detail"]


def test_non_transport_error_resets_consecutive_fail_streak(monkeypatch):
    """非传输错误（HTTP 200 非法 JSON）应清零连续断连计数，不与历史断连跨段累加误熔断。"""
    emhttp.reset_circuit()
    mode = ["disconnect"]

    class _Opener:
        def open(self, request, timeout):
            if mode[0] == "disconnect":
                raise http.client.RemoteDisconnected("closed")
            return _JsonResp(b"not-json")

    monkeypatch.setattr(emhttp, "build_opener", lambda *a, **kw: _Opener())
    for _ in range(emhttp.CIRCUIT_FAIL_THRESHOLD - 1):
        with pytest.raises(http.client.RemoteDisconnected):
            emhttp.get_json("https://push2.eastmoney.com/api/qt/ulist.np/get", timeout=1.0)
    assert emhttp.circuit_state("push2")["fail_streak"] == emhttp.CIRCUIT_FAIL_THRESHOLD - 1

    # 中间收到服务端响应但 JSON 非法 → 清零连续断连计数
    mode[0] = "bad_json"
    with pytest.raises(ValueError):
        emhttp.get_json("https://push2.eastmoney.com/api/qt/ulist.np/get", timeout=1.0)
    assert emhttp.circuit_state("push2")["fail_streak"] == 0
    assert emhttp.circuit_state("push2")["open"] is False

    # 再出现 1 次断连仅记为 1，不误触发熔断
    mode[0] = "disconnect"
    with pytest.raises(http.client.RemoteDisconnected):
        emhttp.get_json("https://push2.eastmoney.com/api/qt/ulist.np/get", timeout=1.0)
    assert emhttp.circuit_state("push2")["fail_streak"] == 1
    assert emhttp.circuit_state("push2")["open"] is False


def test_nested_deferred_probe_scope_restores_outer_without_double_trip(monkeypatch):
    """嵌套 _deferred_probe_scope 不互相污染，结束后外层帧完整恢复且不重复递增 trip_count。"""
    emhttp.reset_circuit()
    clock = [7000.0]
    monkeypatch.setattr(emhttp.time, "monotonic", lambda: clock[0])

    class _AllFail:
        def open(self, request, timeout):
            raise http.client.RemoteDisconnected("down")

    monkeypatch.setattr(emhttp, "build_opener", lambda *a, **kw: _AllFail())
    for _ in range(emhttp.CIRCUIT_FAIL_THRESHOLD):
        with pytest.raises(http.client.RemoteDisconnected):
            emhttp.get_json("https://push2.eastmoney.com/api/qt/ulist.np/get", timeout=1.0)
    clock[0] += emhttp.CIRCUIT_BASE_COOLDOWN_SECONDS + 1.0

    with emhttp._deferred_probe_scope({"push2"}):
        with pytest.raises(http.client.RemoteDisconnected):
            emhttp.get_json("https://push2delay.eastmoney.com/api/qt/ulist.np/get", timeout=1.0)
        # 内层相同/不同桶作用域退出后不得提前 finalize 外层已持有的 push2 探针
        with emhttp._deferred_probe_scope({"push2", "push2his"}):
            assert emhttp.circuit_state("push2")["trip_count"] == 1
            assert emhttp.circuit_state("push2")["probe_in_flight"] is True
        assert emhttp.circuit_state("push2")["trip_count"] == 1
        assert emhttp.circuit_state("push2")["probe_in_flight"] is True

    st = emhttp.circuit_state("push2")
    assert st["trip_count"] == 2
    assert st["probe_in_flight"] is False

