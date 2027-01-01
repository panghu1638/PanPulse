"""统一的 HTTP GET-JSON 助手（东财 push2/push2ex 等公开行情源）。

此前全仓 12+ 处独立实现：手工 UA 的 urlopen 五处、push2/push2delay 双主机
回退三处、requests.Session 一处、各自的重试与超时——超时与回退语义散落。
收敛到这里；各调用点原有的超时/回退/重试参数保持不变。

push2 主机对 Python urllib 的 TLS 指纹会直接掐连接（2026-08-17 实测，curl
可通），所以双主机回退是常态路径而非兜底：push2delay 的开盘价 9:25 定格、
昨收静态，对盘后复盘口径没有影响。
"""
from __future__ import annotations

import http.client
import json
import threading
import time
from contextlib import contextmanager
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import ProxyHandler, Request, build_opener

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/154.0.0.0 Safari/537.36"
    ),
    "Referer": "https://quote.eastmoney.com/",
    "Accept": "application/json,text/plain,*/*",
}

TENCENT_REFERER = "https://gu.qq.com/"
SINA_REFERER = "https://vip.stock.finance.sina.com.cn/"

PUSH2_HOSTS = ("https://push2.eastmoney.com", "https://push2delay.eastmoney.com")

# 腾讯 minute 分时单源多域链（2026-12-14 L2 进化审收口）：
# web.ifzq.gtimg.cn/appstock/app/minute/query 会在高频兜底期触发腾讯云 WAF HTTP 501
# （Server: stgw → waf.tencent.com/501page.html），而同厂备域 ifzq.gtimg.cn 与
# proxy.finance.qq.com/ifzqgtimg 返回同构 JSON。全仓统一走 get_tx_minute_json，
# 各域名独立熔断保护，禁止各模块再各自硬编码 web.ifzq 或绕过 emhttp 直调 requests。
TX_MINUTE_URLS = (
    "https://ifzq.gtimg.cn/appstock/app/minute/query",
    "https://proxy.finance.qq.com/ifzqgtimg/appstock/app/minute/query",
    "https://web.ifzq.gtimg.cn/appstock/app/minute/query",
)

# ---------------------------------------------------------------------------
# 上游分域熔断器（2026-12-08 拆分 push2ex；2026-12-14 L2 审查再拆 push2his + 腾讯 minute）：
# - push2：东财 push2/push2delay/N.push2 实时行情/板块/资金流域
# - push2his：东财历史/分时域（trends2/kline/daykline），避免被 ulist/clist/fflow 连坐掐死
# - push2ex：东财涨跌停专域（getTopicZTPool/DTPool/ZBPool）
# - tx_ifzq / tx_proxy_qq / tx_web_ifzq：腾讯分时三域独立熔断，遇 WAF 501/429 立即冷却防续封
# 半开状态仅放行单个探针线程（probe_in_flight 防惊群）；get_json_first_ok 内同桶多主机
# 复用同一探针槽，避免首个故障主机误杀后续健康主机造成假死锁。
# ---------------------------------------------------------------------------
_PUSH2_FAMILY_HOSTS = frozenset({
    "push2.eastmoney.com",
    "push2delay.eastmoney.com",
})
_PUSH2HIS_HOSTS = frozenset({
    "push2his.eastmoney.com",
})
_PUSH2EX_HOSTS = frozenset({
    "push2ex.eastmoney.com",
})
_EM_BKZJ_HOST = "data.eastmoney.com"
_SINA_MONEYFLOW_HOST = "vip.stock.finance.sina.com.cn"
_SINA_HOST_SUFFIXES = ("sina.com.cn", "sinajs.cn")
_TX_MINUTE_HOST_BUCKETS = {
    "ifzq.gtimg.cn": "tx_ifzq",
    "proxy.finance.qq.com": "tx_proxy_qq",
    "web.ifzq.gtimg.cn": "tx_web_ifzq",
}
_TENCENT_HOST_SUFFIXES = ("gtimg.cn", "finance.qq.com")
CIRCUIT_FAIL_THRESHOLD = 4
TX_WAF_FAIL_THRESHOLD = 1
CIRCUIT_BASE_COOLDOWN_SECONDS = 60.0
CIRCUIT_MAX_COOLDOWN_SECONDS = 600.0


def _new_circuit_bucket() -> dict:
    return {
        "fail_streak": 0,
        "trip_count": 0,
        "open_until": 0.0,
        "probe_in_flight": False,
        "last_reason": "",
    }


_circuit_lock = threading.Lock()
_CIRCUITS: dict[str, dict] = {
    "push2": _new_circuit_bucket(),
    "push2his": _new_circuit_bucket(),
    "push2ex": _new_circuit_bucket(),
    "em_bkzj": _new_circuit_bucket(),
    "sina_moneyflow": _new_circuit_bucket(),
    "tx_ifzq": _new_circuit_bucket(),
    "tx_proxy_qq": _new_circuit_bucket(),
    "tx_web_ifzq": _new_circuit_bucket(),
}
_probe_tls = threading.local()


class UpstreamCircuitOpen(RuntimeError):
    """上游分域熔断开启基类：调用方应按既有降级路径快速转兜底源。"""


class EastmoneyCircuitOpen(UpstreamCircuitOpen):
    """东财熔断开启：调用方应按既有降级路径快速转兜底源。"""


class TencentCircuitOpen(UpstreamCircuitOpen):
    """腾讯分时单域熔断开启（WAF 501/429 或连断冷却中）：快速切备域或降级。"""


class SinaCircuitOpen(UpstreamCircuitOpen):
    """新浪资金流域熔断开启（限流或连断冷却中）：快速降级。"""


def _is_tencent_host(host: str) -> bool:
    return any(host == s or host.endswith(f".{s}") for s in _TENCENT_HOST_SUFFIXES)


def _is_sina_host(host: str) -> bool:
    return any(host == s or host.endswith(f".{s}") for s in _SINA_HOST_SUFFIXES)


def _headers_for_url(url: str, headers: dict | None = None) -> dict:
    """按目标主机装配默认请求头：腾讯/新浪域剥离东财 Referer，避免跨厂头泄漏。"""
    base = dict(DEFAULT_HEADERS)
    try:
        host = (urlsplit(url).hostname or "").lower()
    except ValueError:
        host = ""
    if host and _is_tencent_host(host):
        base["Referer"] = TENCENT_REFERER
    elif host and _is_sina_host(host):
        base["Referer"] = SINA_REFERER
    if headers:
        base.update(headers)
    return base


def eastmoney_circuit_bucket(url: str) -> str | None:
    """按东财独立故障域返回熔断桶名（'push2' / 'push2his' / 'push2ex' / 'em_bkzj'），非东财源返回 None。"""
    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or "").lower()
        path = parsed.path or ""
    except ValueError:
        return None
    if host in _PUSH2EX_HOSTS:
        return "push2ex"
    if host in _PUSH2HIS_HOSTS:
        return "push2his"
    if host == _EM_BKZJ_HOST and "/dataapi/bkzj/" in path:
        return "em_bkzj"
    if host in _PUSH2_FAMILY_HOSTS or host.endswith(".push2.eastmoney.com"):
        return "push2"
    return None


def sina_moneyflow_circuit_bucket(url: str) -> str | None:
    """新浪 MoneyFlow 独立熔断桶（2026-12-18 资金分层 L3 容灾）。"""
    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or "").lower()
        path = parsed.path or ""
    except ValueError:
        return None
    if host == _SINA_MONEYFLOW_HOST and "/moneyflow." in path.lower():
        return "sina_moneyflow"
    return None


def tencent_minute_circuit_bucket(url: str) -> str | None:
    """腾讯 minute 分时端点按主机返回独立熔断桶名（fqkline 等其他路径不受连坐）。"""
    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or "").lower()
        path = parsed.path or ""
    except ValueError:
        return None
    if "/minute/query" in path:
        return _TX_MINUTE_HOST_BUCKETS.get(host)
    return None


def circuit_bucket(url: str) -> str | None:
    """返回 URL 所属的全局分域熔断桶名（东财、腾讯分时或新浪资金），非受控源返回 None。"""
    return (
        eastmoney_circuit_bucket(url)
        or tencent_minute_circuit_bucket(url)
        or sina_moneyflow_circuit_bucket(url)
    )


def is_push2_eastmoney_url(url: str) -> bool:
    """仅匹配东财 push2 族主机（不含独立域 push2his/push2ex），其他源直通。"""
    return eastmoney_circuit_bucket(url) == "push2"


def _is_tencent_bucket(bucket: str | None) -> bool:
    return bool(bucket and bucket.startswith("tx_"))


def _is_sina_bucket(bucket: str | None) -> bool:
    return bucket == "sina_moneyflow"


def _circuit_open_error(bucket: str, message: str) -> UpstreamCircuitOpen:
    if _is_tencent_bucket(bucket):
        return TencentCircuitOpen(message)
    if _is_sina_bucket(bucket):
        return SinaCircuitOpen(message)
    return EastmoneyCircuitOpen(message)


def _is_circuit_transport_error(exc: BaseException, bucket: str | None = None) -> bool:
    """网络断连/超时/HTTP 5xx 视为可用性故障；腾讯分时/新浪资金/bkzj 桶额外把 403/429 纳入熔断。"""
    if isinstance(exc, HTTPError):
        if (_is_tencent_bucket(bucket) or _is_sina_bucket(bucket) or bucket == "em_bkzj") and exc.code in (403, 429):
            return True
        return exc.code >= 500
    if isinstance(exc, (URLError, TimeoutError, OSError, http.client.HTTPException)):
        return True
    return False


def _is_immediate_waf_error(exc: BaseException, bucket: str | None) -> bool:
    """腾讯分时域收到 501/429 或新浪资金收到 429 立即熔断，避免高频续封。"""
    if not isinstance(exc, HTTPError):
        return False
    if _is_tencent_bucket(bucket) and exc.code in (429, 501):
        return True
    return (_is_sina_bucket(bucket) or bucket == "em_bkzj") and exc.code == 429


def reset_circuit(bucket: str | None = None) -> None:
    """重置分域熔断状态（默认重置全部分域桶；测试隔离与手动恢复用）。"""
    with _circuit_lock:
        targets = [bucket] if bucket in _CIRCUITS else list(_CIRCUITS.keys())
        for name in targets:
            _CIRCUITS[name] = _new_circuit_bucket()


def _bucket_snapshot(name: str, now: float) -> dict:
    st = _CIRCUITS[name]
    remaining = max(0.0, st["open_until"] - now)
    return {
        "open": remaining > 0.0,
        "remaining_seconds": round(remaining, 1),
        "fail_streak": st["fail_streak"],
        "trip_count": st["trip_count"],
        "probe_in_flight": st["probe_in_flight"],
        "last_reason": st["last_reason"],
    }


def circuit_state(bucket: str = "push2") -> dict:
    """返回当前熔断状态快照（默认兼容返回 push2 桶字段，并附 buckets 全域视角）。"""
    now = time.monotonic()
    with _circuit_lock:
        key = bucket if bucket in _CIRCUITS else "push2"
        snap = _bucket_snapshot(key, now)
        snap["buckets"] = {name: _bucket_snapshot(name, now) for name in _CIRCUITS}
        return snap


def _active_probe_scope() -> dict | None:
    return getattr(_probe_tls, "scope", None)


@contextmanager
def _deferred_probe_scope(repeated_buckets: set[str]):
    """在 get_json_first_ok 内跨同桶多主机复用半开探针槽，全部尝试完再判定重锁（支持嵌套帧隔离）。"""
    prev = _active_probe_scope()
    inherited_held = set(prev["held"]) if prev is not None else set()
    scoped_buckets = repeated_buckets - inherited_held
    if not scoped_buckets:
        yield
        return
    scope = {"defer": scoped_buckets, "held": {}, "prev": prev}
    _probe_tls.scope = scope
    try:
        yield
    finally:
        _probe_tls.scope = prev
        for bucket, last_exc in list(scope["held"].items()):
            if last_exc is not None:
                _record_circuit_failure(bucket, True, last_exc, force_finalize=True)
            else:
                with _circuit_lock:
                    _CIRCUITS[bucket]["probe_in_flight"] = False


def _find_held_scope(bucket: str) -> dict | None:
    scope = _active_probe_scope()
    while scope is not None:
        if bucket in scope["held"]:
            return scope
        scope = scope.get("prev")
    return None


def _acquire_circuit_slot(url: str) -> tuple[str | None, bool]:
    """返回 (bucket, is_probe)。冷却中或已有探针在途时立即抛对应 CircuitOpen 异常。"""
    bucket = circuit_bucket(url)
    if not bucket:
        return None, False
    now = time.monotonic()
    vendor = (
        "腾讯分时" if _is_tencent_bucket(bucket)
        else ("新浪资金" if _is_sina_bucket(bucket) else "东财")
    )
    with _circuit_lock:
        if _find_held_scope(bucket) is not None and _CIRCUITS[bucket]["probe_in_flight"]:
            return bucket, True
        st = _CIRCUITS[bucket]
        if now < st["open_until"]:
            remaining = max(1, int(st["open_until"] - now))
            raise _circuit_open_error(
                bucket,
                f"{vendor} {bucket} 族熔断冷却中（剩余约 {remaining}s，上次原因：{st['last_reason'] or '断连'}）",
            )
        if st["trip_count"] > 0:
            if st["probe_in_flight"]:
                raise _circuit_open_error(bucket, f"{vendor} {bucket} 族半开探测进行中，并发请求快速降级")
            st["probe_in_flight"] = True
            scope = _active_probe_scope()
            if scope is not None and bucket in scope["defer"]:
                scope["held"][bucket] = None
            return bucket, True
        return bucket, False


def _record_circuit_success(bucket: str | None, is_probe: bool) -> None:
    if not bucket:
        return
    held_scope = _find_held_scope(bucket)
    if held_scope is not None:
        held_scope["held"].pop(bucket, None)
    with _circuit_lock:
        st = _CIRCUITS[bucket]
        st["fail_streak"] = 0
        st["trip_count"] = 0
        st["open_until"] = 0.0
        if is_probe:
            st["probe_in_flight"] = False
        st["last_reason"] = ""


def _record_circuit_failure(
    bucket: str | None,
    is_probe: bool,
    exc: BaseException,
    *,
    force_finalize: bool = False,
) -> None:
    if not bucket:
        return
    held_scope = None if force_finalize else _find_held_scope(bucket)
    if is_probe and held_scope is not None:
        if _is_circuit_transport_error(exc, bucket):
            held_scope["held"][bucket] = exc
        return
    with _circuit_lock:
        st = _CIRCUITS[bucket]
        if is_probe:
            st["probe_in_flight"] = False
        if not _is_circuit_transport_error(exc, bucket):
            # 服务端已有正常 HTTP 响应（如 JSON/业务错），重置连续断连计数避免非连续累计误触发
            st["fail_streak"] = 0
            return
        st["fail_streak"] += 1
        st["last_reason"] = f"{type(exc).__name__}: {str(exc)[:120]}"
        threshold = TX_WAF_FAIL_THRESHOLD if _is_immediate_waf_error(exc, bucket) else CIRCUIT_FAIL_THRESHOLD
        if is_probe or st["fail_streak"] >= threshold:
            st["trip_count"] += 1
            cooldown = min(
                CIRCUIT_BASE_COOLDOWN_SECONDS * (2 ** (st["trip_count"] - 1)),
                CIRCUIT_MAX_COOLDOWN_SECONDS,
            )
            st["open_until"] = time.monotonic() + cooldown


def _fetch_json_value(
    url: str,
    *,
    expect_type: type,
    params: dict | None = None,
    timeout: float = 12.0,
    headers: dict | None = None,
    retries: int = 0,
    retry_sleep: float = 0.3,
):
    """GET 并解析指定根类型的 JSON（dict 或 list），统一复用直连与分域熔断。"""
    merged = _headers_for_url(url, headers)
    if params:
        url = f"{url}?{urlencode(params)}"
    last_error: Exception | None = None
    # 东财会掐本地代理与缩写 urllib 身份；空代理表强制直连。
    opener = build_opener(ProxyHandler({}))
    for attempt in range(max(1, retries + 1)):
        bucket, is_probe = _acquire_circuit_slot(url)
        try:
            request = Request(url, headers=merged)
            with opener.open(request, timeout=timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
            if not isinstance(payload, expect_type):
                raise ValueError(f"non-{expect_type.__name__} JSON payload: {url}")
            _record_circuit_success(bucket, is_probe)
            return payload
        except Exception as exc:  # noqa: BLE001 - 统一重试出口
            _record_circuit_failure(bucket, is_probe, exc)
            last_error = exc
            if is_probe or (bucket and circuit_state(bucket)["open"]):
                break
            if attempt < retries:
                time.sleep(retry_sleep * (attempt + 1))
        except BaseException:
            if bucket and is_probe and _find_held_scope(bucket) is None:
                with _circuit_lock:
                    _CIRCUITS[bucket]["probe_in_flight"] = False
            raise
    raise last_error or RuntimeError(f"GET 失败: {url}")


def get_json(
    url: str,
    *,
    params: dict | None = None,
    timeout: float = 12.0,
    headers: dict | None = None,
    retries: int = 0,
    retry_sleep: float = 0.3,
) -> dict:
    """GET 并解析 JSON dict。retries>0 时失败按次数线性退避重试。"""
    return _fetch_json_value(
        url, expect_type=dict, params=params, timeout=timeout,
        headers=headers, retries=retries, retry_sleep=retry_sleep,
    )


def get_json_list(
    url: str,
    *,
    params: dict | None = None,
    timeout: float = 12.0,
    headers: dict | None = None,
    retries: int = 0,
    retry_sleep: float = 0.3,
) -> list:
    """GET 并解析 JSON list（供新浪 MoneyFlow 等数组载荷接口复用分域熔断）。"""
    return _fetch_json_value(
        url, expect_type=list, params=params, timeout=timeout,
        headers=headers, retries=retries, retry_sleep=retry_sleep,
    )


def get_json_first_ok(
    urls: list[str],
    *,
    params: dict | None = None,
    timeout: float = 12.0,
    headers: dict | None = None,
    validate=None,
    retries: int = 0,
) -> dict:
    """依次尝试多个 URL（双主机回退/多源），返回第一个通过 validate 的载荷。

    validate(payload) 抛异常即视为该源失败，换下一个；全部失败抛最后一个错误。
    retries 转发给单源 get_json（每源各重试，2026-09-08 补参数：此前两处调用
    传 retries=1 直接 TypeError，东财全市场资金流历史路径被 tushare 兜底静默遮住）。
    """
    bucket_counts: dict[str, int] = {}
    for url in urls:
        b = circuit_bucket(url)
        if b:
            bucket_counts[b] = bucket_counts.get(b, 0) + 1
    repeated_buckets = {b for b, cnt in bucket_counts.items() if cnt >= 2}

    last_error: Exception | None = None
    last_real_error: Exception | None = None
    with _deferred_probe_scope(repeated_buckets):
        for url in urls:
            try:
                payload = get_json(url, params=params, timeout=timeout, headers=headers, retries=retries)
                if validate is not None:
                    validate(payload)
                return payload
            except UpstreamCircuitOpen as exc:
                last_error = exc
            except Exception as exc:  # noqa: BLE001 - 逐源回退
                last_error = exc
                last_real_error = exc
    raise last_real_error or last_error or RuntimeError(f"所有源均不可用: {urls}")


def get_tx_minute_json(tx_symbol: str, *, timeout: float = 8.0) -> dict:
    """腾讯分时单源多域获取（ifzq → proxy.finance.qq → web.ifzq，各自独立 WAF 熔断）。"""
    last_error: Exception | None = None
    last_real_error: Exception | None = None
    for url in TX_MINUTE_URLS:
        try:
            return get_json(url, params={"code": tx_symbol}, timeout=timeout)
        except UpstreamCircuitOpen as exc:
            last_error = exc
        except Exception as exc:  # noqa: BLE001 - 逐域回退
            last_error = exc
            last_real_error = exc
    raise last_real_error or last_error or RuntimeError(f"腾讯分时所有源均不可用: {tx_symbol}")
