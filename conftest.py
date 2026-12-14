"""根 conftest：把 backend/ 注入 sys.path，tests/ 不再需要各自 sys.path 自举。"""
import os
import sys
from pathlib import Path

# 2026-10-30 安全审查 C1 修复配套：无浏览器头的写请求（本机脚本路径）现需持
# per-install 代理密钥。测试统一用内联密钥，必须在任何 backend 模块导入前设置
# （local_security 在 import 期读 env）。真实部署走 GPGZT_WRITE_SECRET_FILE
# （安装脚本生成的 0600 密钥文件）。
os.environ.setdefault("GPGZT_WRITE_SECRET", "ci-test-secret")

BACKEND = Path(__file__).resolve().parent / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))


import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _verdict_network_off(monkeypatch):
    """盘中判词（2026-11-03）会在快照里逐股拉分钟数据：既有快照测试多数只
    打桩了行情/盘口，判词默认开会打真网络并多出 minute_data 缺口。测试环境
    默认关，判词相关测试显式 monkeypatch 打开。"""
    import pull_trap_verdict

    monkeypatch.setattr(pull_trap_verdict, "VERDICT_ENABLED", False)


@pytest.fixture(autouse=True)
def _vwap_fade_live_off(monkeypatch):
    """分时均价偏离实验灯（2026-11-20）会在快照里取 tushare 前 3 日振幅：既有快照
    测试未打桩，测试环境默认关；实验灯本身用 LiveTracker 直测。"""
    import vwap_fade

    monkeypatch.setattr(vwap_fade, "LIVE_ENABLED", False)


@pytest.fixture(autouse=True)
def _t0_engine_off(monkeypatch):
    """做T v3.1 观察灯（2026-12-09）会在快照里逐股拉分时：测试环境默认关，
    引擎相关测试显式 monkeypatch 打开。"""
    import t0_v31_engine

    monkeypatch.setattr(t0_v31_engine, "T0_ENGINE_ENABLED", False)


@pytest.fixture(autouse=True)
def _takeprofit_off(monkeypatch):
    """全天分类止盈观察灯（2026-12-10）会在快照里读取分时与本地库：测试环境默认关，
    引擎相关测试显式 monkeypatch 打开。"""
    import watch_takeprofit

    monkeypatch.setattr(watch_takeprofit, "TAKEPROFIT_ENABLED", False)
