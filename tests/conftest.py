"""全局测试隔离（2026-11-23 起；2026-11-27 补离线外网阻断；2026-12-08 补生产库告警写隔离）。"""
import socket
import sqlite3
import sys
from pathlib import Path

import pytest

_BACKEND_DIR = Path(__file__).resolve().parents[1] / "backend"
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

_PROD_DB_RESOLVED = str((_BACKEND_DIR / "reviews.db").resolve())

_REAL_SOCKET_CONNECT = socket.socket.connect
_LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost", "::ffff:127.0.0.1"}


@pytest.fixture(autouse=True)
def _isolate_prod_scheduler_and_alerts(request, monkeypatch, tmp_path):
    """防止未显式隔离 db 的单测污染生产 reviews.db 或触发真飞书告警（2026-12-08 事故根治）。

    事故复盘：test_intraday_rhythm 中调度器测试直接跑 run_intraday_snapshot_scheduler，
    未 mock scheduler_health，导致每次跑 pytest 都往生产 reviews.db 写入假连败
    （intraday_snapshot consecutive_failures=3, detail=三族全断）并经由后台进程推真飞书。
    策略：
    - 默认清掉 FEISHU_WEBHOOK_URL（测试绝不外发真飞书）；
    - 若测试自身已改 db.DB_PATH 或 mock get_conn，完全尊重测试隔离；
    - 仅当连接仍指向真实生产 backend/reviews.db 时，自动转到每用例独立临时 sqlite。
    """
    if request.node.get_closest_marker("external_data") is None:
        monkeypatch.delenv("FEISHU_WEBHOOK_URL", raising=False)

    isolated_db = tmp_path / "isolated_scheduler_alerts.db"

    import db
    import intraday_alerts
    import scheduler_health

    real_db_get_conn = db.get_conn

    def _safe_get_conn():
        try:
            current_path = str(Path(db.DB_PATH).resolve())
        except Exception:
            current_path = str(db.DB_PATH)
        if current_path != _PROD_DB_RESOLVED:
            return real_db_get_conn()
        conn = sqlite3.connect(str(isolated_db))
        conn.row_factory = sqlite3.Row
        return conn

    monkeypatch.setattr(scheduler_health, "get_conn", _safe_get_conn)
    monkeypatch.setattr(intraday_alerts, "get_conn", _safe_get_conn)
    yield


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
    """进程级共享熔断/会话状态隔离（防跨测试顺序相关假失败）。"""
    module = sys.modules.get("watchlist_monitor")
    if module is not None:
        module._push2_reset()
    em_mod = sys.modules.get("emhttp")
    if em_mod is not None and hasattr(em_mod, "reset_circuit"):
        em_mod.reset_circuit()
    ths_mod = sys.modules.get("ths_session")
    if ths_mod is not None and hasattr(ths_mod, "ths_reset"):
        ths_mod.ths_reset()
    yield
    em_mod = sys.modules.get("emhttp")
    if em_mod is not None and hasattr(em_mod, "reset_circuit"):
        em_mod.reset_circuit()
    ths_mod = sys.modules.get("ths_session")
    if ths_mod is not None and hasattr(ths_mod, "ths_reset"):
        ths_mod.ths_reset()
