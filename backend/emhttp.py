"""统一的 HTTP GET-JSON 助手（东财 push2/push2ex 等公开行情源）。

此前全仓 12+ 处独立实现：手工 UA 的 urlopen 五处、push2/push2delay 双主机
回退三处、requests.Session 一处、各自的重试与超时——超时与回退语义散落。
收敛到这里；各调用点原有的超时/回退/重试参数保持不变。

push2 主机对 Python urllib 的 TLS 指纹会直接掐连接（2026-08-17 实测，curl
可通），所以双主机回退是常态路径而非兜底：push2delay 的开盘价 9:25 定格、
昨收静态，对盘后复盘口径没有影响。
"""
from __future__ import annotations

import json
import time
from urllib.parse import urlencode
from urllib.request import ProxyHandler, Request, build_opener

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/154.0.0.0 Safari/537.36"
    ),
    "Referer": "https://quote.eastmoney.com/",
    "Accept": "application/json,text/plain,*/*",
}

PUSH2_HOSTS = ("https://push2.eastmoney.com", "https://push2delay.eastmoney.com")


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
    merged = {**DEFAULT_HEADERS, **(headers or {})}
    if params:
        url = f"{url}?{urlencode(params)}"
    last_error: Exception | None = None
    # 东财会掐本地代理与缩写 urllib 身份；空代理表强制直连。
    opener = build_opener(ProxyHandler({}))
    for attempt in range(max(1, retries + 1)):
        try:
            request = Request(url, headers=merged)
            with opener.open(request, timeout=timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
            if not isinstance(payload, dict):
                raise ValueError(f"non-dict JSON payload: {url}")
            return payload
        except Exception as exc:  # noqa: BLE001 - 统一重试出口
            last_error = exc
            if attempt < retries:
                time.sleep(retry_sleep * (attempt + 1))
    raise last_error or RuntimeError(f"GET 失败: {url}")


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
    last_error: Exception | None = None
    for url in urls:
        try:
            payload = get_json(url, params=params, timeout=timeout, headers=headers, retries=retries)
            if validate is not None:
                validate(payload)
            return payload
        except Exception as exc:  # noqa: BLE001 - 逐源回退
            last_error = exc
    raise last_error or RuntimeError(f"所有源均不可用: {urls}")
