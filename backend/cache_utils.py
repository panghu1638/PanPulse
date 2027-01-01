"""公共读缓存并发合并（SingleFlight）与盘后冻结 TTL 策略（唯一真源）。

2026-12-22 L2 进化审收敛：
- 消除多请求并发刷新时对重型读接口（ETF 份额 / 龙虎榜 / 联动雷达 / 判词 / 7日资金流）
  的重复冷算雪崩：同 key 并发请求由首个线程计算，其余线程等待并共享结果或重抛异常；
- 收口「盘后数据冻结」TTL 规则：历史日或当日收盘（>= 15:15 Asia/Shanghai）且底层归档已
  ready 时，读缓存 TTL 自动拉长（默认 6 小时），仅在归档写入钩子显式失效；盘中或归档未
  ready 时维持原有短 TTL，保证新数据落库后及时可见。
"""
from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
import threading
from typing import TypeVar, cast
from zoneinfo import ZoneInfo

_SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")
POST_CLOSE_START_MINUTE = 15 * 60 + 15
DEFAULT_POST_CLOSE_TTL_SECONDS = 6 * 3600.0

T = TypeVar("T")


def _normalize_iso_date(trade_date: str | None) -> str:
    raw = str(trade_date or "").strip()
    if len(raw) == 8 and raw.isdigit():
        return f"{raw[:4]}-{raw[4:6]}-{raw[6:8]}"
    return raw[:10]


def post_close_ttl(
    trade_date: str | None,
    *,
    live_ttl: float,
    archive_ready: bool = True,
    frozen_ttl: float = DEFAULT_POST_CLOSE_TTL_SECONDS,
    now: datetime | None = None,
) -> float:
    """统一盘后冻结 TTL 判定。

    - 历史交易日（trade_date < 今日上海日期）且归档就绪：返回 frozen_ttl（6h）；
    - 当日交易日且已过收盘（>= 15:15）且归档就绪：返回 frozen_ttl（6h）；
    - 盘中、或归档尚未就绪、或日期无效：维持 live_ttl。
    """
    iso = _normalize_iso_date(trade_date)
    if len(iso) != 10 or not archive_ready:
        return float(live_ttl)
    current = (now or datetime.now(_SHANGHAI_TZ)).astimezone(_SHANGHAI_TZ)
    today_iso = current.date().isoformat()
    if iso < today_iso:
        return float(frozen_ttl)
    if iso == today_iso:
        now_minute = current.hour * 60 + current.minute
        if now_minute >= POST_CLOSE_START_MINUTE:
            return float(frozen_ttl)
    return float(live_ttl)


class _Flight:
    __slots__ = ("event", "value", "error")

    def __init__(self) -> None:
        self.event = threading.Event()
        self.value: object = None
        self.error: BaseException | None = None


class SingleFlight:
    """按 key 合并并发重算：同 key 在飞时，其余并发调用等待首飞结果。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._flights: dict[object, _Flight] = {}

    def do(self, key: object, fn: Callable[[], T]) -> T:
        with self._lock:
            existing = self._flights.get(key)
            if existing is None:
                flight = _Flight()
                self._flights[key] = flight
                leader = True
            else:
                flight = existing
                leader = False

        if not leader:
            flight.event.wait()
            if flight.error is not None:
                raise flight.error
            return cast(T, flight.value)

        try:
            value = fn()
            flight.value = value
            return value
        except BaseException as exc:
            flight.error = exc
            raise
        finally:
            with self._lock:
                if self._flights.get(key) is flight:
                    del self._flights[key]
            flight.event.set()
