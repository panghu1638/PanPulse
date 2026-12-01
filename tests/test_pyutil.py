"""pyutil 共享工具契约测试（2026-08-28 工具函数收敛）。"""
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from pyutil import scheduler_may_run, to_float


def test_to_float_none_default():
    assert to_float("1.5") == 1.5
    assert to_float(3) == 3.0
    assert to_float(None) is None
    assert to_float("") is None
    assert to_float("abc") is None
    assert to_float(float("nan")) is None      # NaN 一律视为无效
    assert to_float("nan") is None


def test_to_float_explicit_default():
    assert to_float("abc", 0.0) == 0.0
    assert to_float(None, 0.0) == 0.0
    assert to_float(float("nan"), 0.0) == 0.0
    assert to_float("2.5", 0.0) == 2.5


def test_scheduler_may_run_windows():
    sat = datetime(2026, 8, 29, 3, 0)          # 周六凌晨
    assert scheduler_may_run(sat, 15 * 60 + 15) is True   # 周末随时可跑
    wed_open = datetime(2026, 8, 26, 10, 30)   # 周三盘中
    assert scheduler_may_run(wed_open, 15 * 60 + 15) is False
    wed_early = datetime(2026, 8, 26, 8, 30)   # 周三开盘前
    assert scheduler_may_run(wed_early, 15 * 60 + 15) is True
    wed_after = datetime(2026, 8, 26, 15, 20)  # 周三 15:20 ≥ 15:15
    assert scheduler_may_run(wed_after, 15 * 60 + 15) is True
    wed_before = datetime(2026, 8, 26, 15, 10) # 周三 15:10 < 15:15
    assert scheduler_may_run(wed_before, 15 * 60 + 15) is False
