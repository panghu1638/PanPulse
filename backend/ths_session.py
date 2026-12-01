"""THS 共享会话池（2026-10-22 L3 拍板 PASS）——采集成功率优化。

背景：全项目 5 个 thsdk 调用点各自 create→connect→query→disconnect，
全天游客注册 30-50 次触发服务端限流冷却（2026-10-22 实测 14:10-14:22
12 分钟内 ~15 次重试注册全败，分层曲线当日缺口率 19%）。

机制：模块级共享客户端——连接成功后长期复用；连接/查询失败销毁重建一次
再试（服务端踢会话/限流时自愈）。注册频率降至「失效才重建」（目标个位
数/日）。threading.Lock 串行（thsdk 线程安全未知 + 调用点低频；终审
建议 connect 收紧 max_retries=1，避免档采集在锁上卡死）。

调用方语义不变：ths_query 返回 resp.data 或 None——None 即 fail-closed
降级，由各调用点按原逻辑处理（绝不虚报、不炸采集主链）。
"""
from __future__ import annotations

import logging
import threading

logger = logging.getLogger(__name__)

_client = None
_lock = threading.Lock()


def _connect():
    from thsdk import THS

    client = THS()
    connected = client.connect(max_retries=1)
    if not getattr(connected, "success", False):
        try:
            client.disconnect()
        except Exception:
            pass
        return None
    return client


def ths_query(method: str, *args):
    """共享会话执行一次 thsdk 方法，返回 resp.data 或 None（fail-closed）。

    连接/查询失败自动销毁重建再试一次；两次都失败返回 None。调用方对
    返回值做 isinstance/空检查（各方法要求不同：wencai 要 list、
    block_constituents 要非空 list 等）。
    """
    global _client
    with _lock:
        for attempt in (1, 2):
            try:
                if _client is None:
                    _client = _connect()
                    if _client is None:
                        raise RuntimeError("THS连接失败")
                resp = getattr(_client, method)(*args)
                if not getattr(resp, "success", False):
                    raise RuntimeError(
                        getattr(resp, "error", "") or "THS查询无有效返回")
                return getattr(resp, "data", None)
            except Exception as exc:
                logger.warning("ths_session_attempt%d_failed(%s): %s",
                               attempt, method, exc)
                if _client is not None:
                    try:
                        _client.disconnect()
                    except Exception:
                        pass
                    _client = None
        return None


def ths_reset() -> None:
    """强制销毁当前会话（测试隔离用）。"""
    global _client
    with _lock:
        if _client is not None:
            try:
                _client.disconnect()
            except Exception:
                pass
            _client = None
