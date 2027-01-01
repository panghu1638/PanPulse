"""THS 统一适配与双桶熔断会话层（2026-12-18 升级适配 thsdk==2.0.3）。

全项目仅通过本模块的 `ths_query`
访问同花顺 SDK（由 `tests/test_ths_session.py` AST 测试机械锁死）。对外保留
5 个历史方法名与 `list[dict] | None` 返回契约（None 即 fail-closed 降级，
由调用方按原逻辑处理，绝不虚报或炸采集主链）：

- **免登问财 HTTP 桶（`public`）**：`wencai_nlp` → `thsdk.query_wencai_nlp`
  （`public=True`，无需登录、不写 `account.session`）。驱动全天资金分层
  `ths_market_v1`、09:25 竞价快照与盯单逐股主力兜底。
- **鉴权 TCP 桶（`tcp`）**：`ths_industry`、`ths_concept`、`block_constituents`、
  `market_data_block`。按需调用 `thsdk.auth()`（仅使用 `THS_USERNAME`/
  `THS_PASSWORD`（可选 `THS_MAC`）、已有 `account.session` 或临时账户；
  **按 2026-12-18 用户拍板，绝不调用 `auth_qrcode()`**）。
  - 注意：`thsdk.logout()` 会删除工作目录 `account.session`，本模块不在
    临时失败或 `ths_reset()` 中自动调用，避免误删已保存会话；会话失效由
    `thsdk` 内部清除 `_authenticated` 并在下次 `auth()` 重连。
  - 注意：`thsdk 2.0.3` 的 `IndustryBlockQuote` / `BlockIndexQuote` 已移除
    `涨停家数` / `跌停家数` / `领涨股`，`market_data_block` 映射为 `0` / `0` / `""`
    （`sector_screener` 遇 `limit_ups=0` 自然 fail-closed，不产假信号）。

两桶拥有独立锁与独立熔断退避（`60s → 180s → 300s`，冷态最多 2 次尝试，
半开期仅放行 1 次探针）。TCP 游客/鉴权失败**绝不**连坐阻断 `wencai_nlp`，
也不污染 `get_ths_health()` 顶层健康态（`state` / `cooldown_active` 反映主轨
`wencai_nlp`，TCP 健康态通过 `tcp_*` 字段单独披露）。
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
import importlib
import logging
import math
import os
import re
import threading
import time
from typing import Any

logger = logging.getLogger(__name__)

# 2026-12-18 拍板：连接/请求连续失败熔断退避（秒）。单次冷态两试全败入 60s 冷却；
# 冷却到期半开仅放行 1 次探针，连败升级 180s → 300s，任一次成功清零恢复。
# 独立 _state_lock 保护元数据与冷却时间戳，避免慢查询持锁时阻塞健康态读取。
_CONNECT_BACKOFF_SECONDS = (60.0, 180.0, 300.0)
_PUBLIC_QUERY_TIMEOUT_SECONDS = 12.0
_TCP_QUERY_TIMEOUT_SECONDS = 10.0
_BLOCK_CONSTITUENTS_LIMIT = 1000
_TCP_METHODS = frozenset(
    {"ths_industry", "ths_concept", "block_constituents", "market_data_block"}
)
_BARE_BLOCK_CODE_RE = re.compile(r"^\d{6}$")
_URFI_BLOCK_CODE_RE = re.compile(r"^URFI\d{6}$", re.IGNORECASE)


@dataclass
class _CircuitState:
    consecutive_failures: int = 0
    cooldown_until: float = 0.0
    last_error: str = ""
    last_ok_at: str | None = None
    last_fail_at: str | None = None

    def reset(self) -> None:
        self.consecutive_failures = 0
        self.cooldown_until = 0.0
        self.last_error = ""
        self.last_ok_at = None
        self.last_fail_at = None


# 锁序约定：_public_lock → _tcp_lock → _state_lock（严禁反向嵌套）
_public_lock = threading.Lock()
_tcp_lock = threading.Lock()
_state_lock = threading.Lock()

_public_state = _CircuitState()
_tcp_state = _CircuitState()
_tcp_authenticated = False
_block_names: dict[str, str] = {}


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _auth_mode() -> str:
    if os.getenv("THS_USERNAME", "").strip() and os.getenv("THS_PASSWORD", "").strip():
        return "account"
    return "guest"


def _load_thsdk() -> Any:
    return importlib.import_module("thsdk")


def _safe_int(value: Any) -> int:
    if value is None or isinstance(value, bool):
        return 0
    try:
        num = float(value)
    except (TypeError, ValueError):
        return 0
    return int(num) if math.isfinite(num) else 0


def _safe_float(value: Any) -> float:
    if value is None or isinstance(value, bool):
        return 0.0
    try:
        num = float(value)
    except (TypeError, ValueError):
        return 0.0
    return num if math.isfinite(num) else 0.0


def _normalize_block_code(raw: str) -> str:
    code = raw.strip()
    if _BARE_BLOCK_CODE_RE.match(code):
        return f"URFI{code}"
    if _URFI_BLOCK_CODE_RE.match(code):
        return code.upper()
    return code


def _remember_block_name(code: str, name: str) -> None:
    c = code.strip()
    n = name.strip()
    if c and n:
        with _state_lock:
            _block_names[c] = n
            _block_names[c.upper()] = n


def _lookup_block_name(code: str) -> str | None:
    c = code.strip()
    if not c:
        return None
    with _state_lock:
        return _block_names.get(c) or _block_names.get(c.upper())


def _is_bucket_cooling(state: _CircuitState, connected: bool, now_mono: float) -> bool:
    return (not connected) and state.cooldown_until > now_mono


def _record_success(state: _CircuitState) -> None:
    state.consecutive_failures = 0
    state.cooldown_until = 0.0
    state.last_error = ""
    state.last_ok_at = _now_iso()


def _record_failure(bucket_name: str, state: _CircuitState, last_err: str, *, trip_circuit: bool) -> None:
    state.last_error = last_err
    state.last_fail_at = _now_iso()
    if not trip_circuit:
        return
    state.consecutive_failures += 1
    idx = min(state.consecutive_failures - 1, len(_CONNECT_BACKOFF_SECONDS) - 1)
    backoff = _CONNECT_BACKOFF_SECONDS[idx]
    state.cooldown_until = time.monotonic() + backoff
    logger.warning(
        "ths_session_circuit_open bucket=%s failures=%d cooldown_s=%d auth_mode=%s reason=%s",
        bucket_name,
        state.consecutive_failures,
        int(backoff),
        _auth_mode(),
        last_err,
    )


def _bucket_health(state: _CircuitState, connected: bool, now_mono: float) -> tuple[str, bool, int]:
    remaining = (
        max(0, int(math.ceil(state.cooldown_until - now_mono)))
        if _is_bucket_cooling(state, connected, now_mono)
        else 0
    )
    cooldown_active = remaining > 0
    if cooldown_active:
        label = "unavailable"
    elif state.consecutive_failures > 0:
        label = "degraded"
    elif connected or state.last_ok_at is not None:
        label = "ready"
    else:
        label = "idle"
    return label, cooldown_active, remaining


def _ensure_tcp_auth(thsdk_mod: Any) -> None:
    user = os.getenv("THS_USERNAME", "").strip()
    pwd = os.getenv("THS_PASSWORD", "").strip()
    mac = os.getenv("THS_MAC", "").strip() or None
    if user and pwd:
        ok = thsdk_mod.auth(user, pwd, mac)
    else:
        ok = thsdk_mod.auth()
    if not ok:
        raise RuntimeError("THS TCP 认证未完成")


def _fetch_block_quote(thsdk_mod: Any, norm_code: str) -> Any | None:
    items = None
    if norm_code.upper().startswith("URFI881"):
        fn = getattr(thsdk_mod, "industry_block_quotes_by_code", None)
        if callable(fn):
            items = fn([norm_code], timeout=_TCP_QUERY_TIMEOUT_SECONDS)
    if not items:
        fn_idx = getattr(thsdk_mod, "block_index_quotes_by_code", None)
        if callable(fn_idx):
            items = fn_idx([norm_code], timeout=_TCP_QUERY_TIMEOUT_SECONDS)
    if not items:
        return None
    return items[0]


def _quote_to_legacy_block_row(quote: Any, fallback_code: str) -> dict[str, Any]:
    code = str(getattr(quote, "ths_code", None) or fallback_code).strip()
    name = str(getattr(quote, "name", None) or "").strip()
    _remember_block_name(code, name)
    return {
        "代码": code,
        "名称": name,
        "上涨家数": _safe_int(getattr(quote, "advancing_count", None)),
        "下跌家数": _safe_int(getattr(quote, "declining_count", None)),
        # thsdk 2.0.3 板块报价模型不再提供涨停/跌停家数与领涨股，保守置空/0（fail-closed）
        "涨停家数": 0,
        "跌停家数": 0,
        "总金额": _safe_float(getattr(quote, "turnover", None)),
        "领涨股": "",
        "涨幅": _safe_float(getattr(quote, "change_percent", None)),
        "主力净流入": _safe_float(getattr(quote, "main_force_net_inflow", None)),
    }


def _dispatch_tcp(thsdk_mod: Any, method: str, args: tuple[Any, ...]) -> list[dict[str, Any]] | None:
    if method == "ths_industry":
        items = thsdk_mod.industry_block_quotes(offset=0, limit=0, timeout=_TCP_QUERY_TIMEOUT_SECONDS)
        if not isinstance(items, list):
            raise RuntimeError("THS 行业板块列表返回为空")
        rows: list[dict[str, Any]] = []
        for q in items:
            code = str(getattr(q, "ths_code", None) or "").strip()
            name = str(getattr(q, "name", None) or "").strip()
            if code:
                _remember_block_name(code, name)
                rows.append({"代码": code, "名称": name})
        return rows

    if method == "ths_concept":
        items = thsdk_mod.concept_block_quotes(offset=0, limit=0, timeout=_TCP_QUERY_TIMEOUT_SECONDS)
        if not isinstance(items, list):
            raise RuntimeError("THS 概念板块列表返回为空")
        rows = []
        for q in items:
            code = str(getattr(q, "ths_code", None) or "").strip()
            name = str(getattr(q, "name", None) or "").strip()
            if code:
                _remember_block_name(code, name)
                rows.append({"代码": code, "名称": name})
        return rows

    if method == "block_constituents":
        if not args:
            return None
        raw_target = args[0]
        target: int | str
        if isinstance(raw_target, int) and not isinstance(raw_target, bool):
            target = raw_target
        else:
            raw_str = str(raw_target or "").strip()
            if not raw_str:
                return None
            norm = _normalize_block_code(raw_str)
            # thsdk 2.0.3 block_constituents 仅接受内部整型 Block.id 或板块名称（不认 URFI 代码）；
            # 先查内存映射，未命中（如独立子进程）再通过按代码报价补查名称。
            cached_name = _lookup_block_name(raw_str) or _lookup_block_name(norm)
            if cached_name:
                target = cached_name
            elif _URFI_BLOCK_CODE_RE.match(norm):
                quote = _fetch_block_quote(thsdk_mod, norm)
                q_name = str(getattr(quote, "name", None) or "").strip() if quote is not None else ""
                if q_name:
                    _remember_block_name(norm, q_name)
                    target = q_name
                else:
                    return None
            else:
                target = raw_str
        res = thsdk_mod.block_constituents(target, start=0, count=_BLOCK_CONSTITUENTS_LIMIT)
        if res is None:
            return None
        securities = getattr(res, "securities", None)
        if securities is None:
            return None
        out: list[dict[str, Any]] = []
        for item in securities:
            code = str(getattr(item, "ths_code", None) or getattr(item, "full_code", None) or "").strip()
            name = str(getattr(item, "name", None) or "").strip()
            if code:
                out.append({"代码": code, "名称": name})
        return out

    if method == "market_data_block":
        if not args:
            return None
        raw_code = str(args[0] or "").strip()
        if not raw_code:
            return None
        norm = _normalize_block_code(raw_code)
        quote = _fetch_block_quote(thsdk_mod, norm)
        if quote is None:
            return None
        return [_quote_to_legacy_block_row(quote, norm)]

    return None


def _query_public_wencai(query: str) -> list[dict[str, Any]] | None:
    q = str(query or "").strip()
    if not q:
        return None
    with _state_lock:
        if _is_bucket_cooling(_public_state, False, time.monotonic()):
            return None
    with _public_lock:
        now_mono = time.monotonic()
        with _state_lock:
            if _is_bucket_cooling(_public_state, False, now_mono):
                return None
            half_open = _public_state.consecutive_failures > 0
        attempts = (1,) if half_open else (1, 2)
        last_err = ""
        for attempt in attempts:
            try:
                thsdk_mod = _load_thsdk()
                res = thsdk_mod.query_wencai_nlp(q, timeout=_PUBLIC_QUERY_TIMEOUT_SECONDS)
                if res is None:
                    raise RuntimeError("问财免登返回空响应")
                status_code = getattr(res, "status_code", None)
                if status_code not in (None, "", "0", 0):
                    msg = str(getattr(res, "status_message", None) or "").strip()
                    raise RuntimeError(f"问财业务异常 status={status_code} {msg}".strip())
                raw_rows = getattr(res, "rows", None)
                if raw_rows is None:
                    raise RuntimeError("问财免登缺少 rows 字段")
                rows: list[dict[str, Any]] = []
                for row in raw_rows:
                    vals = getattr(row, "values", None)
                    if isinstance(vals, Mapping):
                        rows.append(dict(vals))
                with _state_lock:
                    _record_success(_public_state)
                return rows
            except Exception as exc:
                last_err = str(exc)[:200]
                logger.warning("ths_session_public_attempt%d_failed(wencai_nlp): %s", attempt, exc)
        with _state_lock:
            _record_failure("public", _public_state, last_err, trip_circuit=True)
        return None


def _query_tcp(method: str, args: tuple[Any, ...]) -> list[dict[str, Any]] | None:
    global _tcp_authenticated
    with _state_lock:
        if _is_bucket_cooling(_tcp_state, _tcp_authenticated, time.monotonic()):
            return None
    with _tcp_lock:
        now_mono = time.monotonic()
        with _state_lock:
            if _is_bucket_cooling(_tcp_state, _tcp_authenticated, now_mono):
                return None
            half_open = (not _tcp_authenticated) and _tcp_state.consecutive_failures > 0
        attempts = (1,) if half_open else (1, 2)
        last_err = ""
        for attempt in attempts:
            with _state_lock:
                authed_before = _tcp_authenticated
            try:
                thsdk_mod = _load_thsdk()
                if not authed_before:
                    _ensure_tcp_auth(thsdk_mod)
                    with _state_lock:
                        _tcp_authenticated = True
                data = _dispatch_tcp(thsdk_mod, method, args)
                # 仅在拿到非 None 有效返回（含合法空列表 []）时清零熔断计数，
                # 避免未知板块代码或静默空返回误把半开态提前重置为 ready。
                if data is not None:
                    with _state_lock:
                        _record_success(_tcp_state)
                return data
            except Exception as exc:
                last_err = str(exc)[:200]
                with _state_lock:
                    _tcp_authenticated = False
                logger.warning("ths_session_tcp_attempt%d_failed(%s): %s", attempt, method, exc)
        # 2026-12-18 实测：2.0.3 临时号偶发 auth() 成功后仍连续报 query_failed（单次 ~3.3s），
        # 未命中的板块已在 _dispatch_tcp 直接返回 None（不抛异常），因此异常耗尽均需触发 TCP 冷却，
        # 避免反复卡住底层 _RuntimeBridge._lock 拖慢免登问财。
        with _state_lock:
            _record_failure("tcp", _tcp_state, last_err, trip_circuit=True)
        return None


def ths_query(method: str, *args) -> list[dict[str, Any]] | None:
    """统一执行一次 THS 查询，返回历史兼容 `list[dict]` 或 `None`（fail-closed）。"""
    if method == "wencai_nlp":
        if not args:
            return None
        return _query_public_wencai(str(args[0] or ""))
    if method in _TCP_METHODS:
        if method in ("block_constituents", "market_data_block"):
            if not args or (
                not (isinstance(args[0], int) and not isinstance(args[0], bool))
                and not str(args[0] or "").strip()
            ):
                return None
        return _query_tcp(method, args)
    logger.warning("ths_session_unsupported_method: %s", method)
    return None


def get_ths_health() -> dict[str, Any]:
    """返回只读 THS 健康快照（仅持 _state_lock，绝不阻塞在 SDK 调用上）。

    顶层 `state` / `cooldown_active` / `consecutive_connect_failures` 反映免登问财
    HTTP 主轨；TCP 板块通道健康态通过 `tcp_*` 字段单独披露，互不连坐。
    """
    now_mono = time.monotonic()
    with _state_lock:
        pub_label, pub_cooling, pub_rem = _bucket_health(_public_state, False, now_mono)
        tcp_label, tcp_cooling, tcp_rem = _bucket_health(_tcp_state, _tcp_authenticated, now_mono)
        return {
            "state": pub_label,
            "connected": _tcp_authenticated,
            "cooldown_active": pub_cooling,
            "cooldown_remaining_seconds": pub_rem,
            "consecutive_connect_failures": _public_state.consecutive_failures,
            "auth_mode": _auth_mode(),
            "last_error": _public_state.last_error,
            "last_ok_at": _public_state.last_ok_at,
            "last_fail_at": _public_state.last_fail_at,
            "tcp_state": tcp_label,
            "tcp_authenticated": _tcp_authenticated,
            "tcp_cooldown_active": tcp_cooling,
            "tcp_cooldown_remaining_seconds": tcp_rem,
            "tcp_consecutive_failures": _tcp_state.consecutive_failures,
            "tcp_last_error": _tcp_state.last_error,
            "tcp_last_ok_at": _tcp_state.last_ok_at,
            "tcp_last_fail_at": _tcp_state.last_fail_at,
        }


def ths_reset() -> None:
    """清空内存会话标记、板块名缓存与双桶熔断状态（不删除磁盘 account.session）。"""
    global _tcp_authenticated
    with _public_lock:
        with _tcp_lock:
            with _state_lock:
                _public_state.reset()
                _tcp_state.reset()
                _tcp_authenticated = False
                _block_names.clear()
