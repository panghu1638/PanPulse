"""静态回归锁：backend 模块不得出现未定义名字。

背景：2026-08-27 抽取 screener_base.py 的重构漏掉了 offense_screener 的
import（ensure_screener 等 4 个名字），单元测试只覆盖纯函数没拦住，
线上表现为主线前排选股器同步链路 NameError。此用例用 pyflakes 兜住
这类"运行时才爆"的回归（8-28 审查修复时补位）。
"""
import subprocess
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent / "backend"


def test_no_undefined_names_in_backend():
    # 只拦致命的 undefined name；imported but unused 等告警不在此测试职责内。
    result = subprocess.run(
        [sys.executable, "-m", "pyflakes", *sorted(str(p) for p in BACKEND.glob("*.py"))],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    undefined = [
        line for line in result.stdout.splitlines()
        if "undefined name" in line
    ]
    assert not undefined, "存在未定义名字（会在运行时 NameError）：\n" + "\n".join(undefined)
